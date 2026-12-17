"""Audio tools shared by the headless host and the downloadable Python client."""

import math
import re
import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np


def db(value):
    return 20 * math.log10(value) if value > 0 else None


def samples(data):
    if not data or len(data) % 8:
        raise ValueError("Expected complete stereo float32 frames")
    block = np.frombuffer(data, "<f4").reshape(-1, 2)
    if not np.isfinite(block).all():
        raise ValueError("Invalid PCM samples")
    return block


def pitch(block, rate):
    """Estimate a single fundamental from a strong, periodic 100 ms window."""
    signal = block[:, np.argmax(np.sum(block**2, axis=0))].astype(float)
    signal -= signal.mean()
    if len(signal) < rate // 20 or np.max(abs(signal)) < 0.0001:
        return None
    # Normalized autocorrelation. Take the earliest strong local peak to reduce octave errors.
    energy = np.r_[0.0, np.cumsum(signal**2)]
    lags = np.arange(1, min(len(signal) // 2, rate // 40 + 2))
    corr = np.fft.irfft(abs(np.fft.rfft(signal, 2 * len(signal))) ** 2)[lags]
    corr /= np.sqrt(np.maximum(1e-24, energy[-1 - lags] * (energy[-1] - energy[lags])))
    peaks = np.flatnonzero((corr[1:-1] > corr[:-2]) & (corr[1:-1] >= corr[2:])) + 1
    peaks = peaks[lags[peaks] >= rate / 1800]
    if not len(peaks) or corr[peaks].max() < 0.8:
        return None
    i = peaks[corr[peaks] >= 0.97 * corr[peaks].max()][0]
    a, b, c = corr[i - 1 : i + 2]
    return round(float(rate / (lags[i] + 0.5 * (a - c) / (a - 2 * b + c))), 2)


class Analyzer:
    """Bounded memory even for complete songs. All times are relative to the first frame."""

    def __init__(self):
        self.rate = self.frames = 0
        self.peak = self.previous = self.strongest = 0.0
        self.cross = np.zeros((2, 2))
        self.total = np.zeros(2)
        self.pending = np.empty((0, 2), np.float32)
        self.onsets = []
        self.example = None

    def add_pcm(self, data, rate):
        self.add(samples(data), rate)

    def process(self, block):
        self.add(block.samples, block.sample_rate)

    def add(self, data, rate):
        if self.rate and self.rate != rate:
            raise ValueError("Sample rate changed")
        if not self.rate:
            self.rate = rate
            self.width = round(rate * 0.1)
            self.hop = round(rate * 0.01)
            self.window = np.hanning(self.width)[:, None]
            self.power = np.zeros(self.width // 2 + 1)
        x = data.astype(float)
        self.peak = max(self.peak, float(np.abs(x).max()))
        self.total += x.sum(axis=0)
        self.cross += x.T @ x
        offset = self.frames - len(self.pending)
        self.frames += len(data)
        batch = np.concatenate((self.pending, data))
        filled = len(batch) // self.width * self.width
        for i in range(0, filled, self.width):
            part = batch[i : i + self.width]
            self.power += self.spectrum(part)
            level = np.sum(part**2)
            if level > self.strongest:
                self.example = part.copy()
                self.strongest = level
            self.attacks(part, offset + i, self.onsets)
        self.pending = batch[filled:].copy()

    def spectrum(self, data):
        return (abs(np.fft.rfft(data * self.window[: len(data)], n=self.width, axis=0)) ** 2).sum(
            axis=1
        )

    def attacks(self, data, offset, output):
        previous = self.previous
        for j in range(0, len(data), self.hop):
            level = float(np.max(np.abs(data[j : j + self.hop])))
            at = (offset + j) / self.rate
            if (
                len(output) < 64
                and level > max(0.001, previous * 2.5)
                and (not output or at - output[-1] >= 0.05)
            ):
                output.append(round(at, 4))
            previous = max(level, previous * 0.7)
        if output is self.onsets:
            self.previous = previous

    def result(self):
        if not self.frames:
            raise ValueError("No audio to analyze")
        rms = math.sqrt(self.cross.trace() / (2 * self.frames))
        cov = self.cross - np.outer(self.total, self.total) / self.frames
        norm = math.sqrt(max(0, cov[0, 0]) * max(0, cov[1, 1]))
        power = self.power.copy()
        onsets = self.onsets.copy()
        example = self.example
        if len(self.pending):
            power += self.spectrum(self.pending)
            self.attacks(self.pending, self.frames - len(self.pending), onsets)
            if example is None:
                example = self.pending
        freq = np.fft.rfftfreq(self.width, 1 / self.rate)
        power[0] = 0
        total = power.sum()
        bands = np.split(power, np.searchsorted(freq, [250, 2000]))
        return dict(
            frames=self.frames,
            sample_rate=self.rate,
            duration_seconds=self.frames / self.rate,
            silent=self.peak < 0.0001,
            peak_dbfs=db(self.peak),
            rms_dbfs=db(rms),
            crest_db=db(self.peak / rms) if rms else None,
            stereo_correlation=float(np.clip(cov[0, 1] / norm, -1, 1)) if norm > 1e-15 else None,
            onset_seconds=onsets,
            dominant_hz=float(freq[np.argmax(power)]) if total else None,
            pitch_hz=pitch(example, self.rate) if example is not None else None,
            spectral_centroid_hz=float(freq @ power / total) if total else None,
            band_power_percent={
                k: round(float(100 * part.sum() / total), 2)
                for k, part in zip(("low", "mid", "high"), bands, strict=True)
            }
            if total
            else None,
        )


@dataclass(frozen=True, repr=False)
class Audio:
    samples: np.ndarray
    sample_rate: int
    revision: int
    start_frame: int
    bpm: float
    cycle: int = 0

    @property
    def beat(self):
        return self.start_frame * self.bpm / (60 * self.sample_rate)

    def analyze(self):
        analyzer = Analyzer()
        for i in range(0, len(self.samples), 16384):
            analyzer.add(self.samples[i : i + 16384], self.sample_rate)
        return analyzer.result()

    def save(self, path):
        """Write a stereo PCM16 excerpt locally. The server never receives a filename."""
        with wave.open(str(path), "wb") as f:
            f.setparams((2, 2, self.sample_rate, 0, "NONE", ""))
            for i in range(0, len(self.samples), 65536):
                data = np.clip(self.samples[i : i + 65536], -1, 1)
                f.writeframesraw(np.rint(data * 32767).astype("<i2").tobytes())
        return Path(path)

    def loudness(self):
        """Optional local FFmpeg EBU R128 integrated loudness, range and true peak."""
        command = [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-nostats",
            "-loglevel",
            "info",
            "-f",
            "f32le",
            "-ar",
            str(self.sample_rate),
            "-ac",
            "2",
            "-i",
            "pipe:0",
            "-af",
            "ebur128=peak=true:framelog=verbose",
            "-f",
            "null",
            "-",
        ]
        report = subprocess.run(
            command,
            input=self.samples.astype("<f4", copy=False).tobytes(),
            capture_output=True,
            check=True,
            timeout=180,
        ).stderr.decode(errors="replace")
        summary = report.rsplit("Summary:", 1)[-1]

        def read(label):
            match = re.search(r"\b" + label + r":\s+(-?[\d.]+|-inf)\s", summary)
            if not match:
                raise ValueError("Missing FFmpeg EBU R128 measurement")
            return None if match[1] == "-inf" else float(match[1])

        return dict(
            integrated_lufs=read("I"), loudness_range_lu=read("LRA"), true_peak_dbtp=read("Peak")
        )

    def spectrogram(self, path="spectrogram.png"):
        """Save a time/frequency plot with optional Matplotlib, including on a headless VM."""
        from matplotlib.figure import Figure

        width = 2048
        length = len(self.samples)
        count = min(1600, max(1, math.ceil(length / 256)))
        window = np.hanning(width)[:, None]
        power = np.empty((width // 2 + 1, count))
        padded = np.pad(self.samples, ((width // 2, width // 2), (0, 0)))
        for i, start in enumerate(np.linspace(0, length - 1, count, dtype=int)):
            spectrum = np.fft.rfft(padded[start : start + width] * window, axis=0)
            power[:, i] = np.mean(abs(spectrum) ** 2, axis=1) * 4 / window.sum() ** 2
        fig = Figure(figsize=(11, 5), layout="constrained")
        ax = fig.subplots()
        plot = ax.imshow(
            10 * np.log10(np.maximum(power, 1e-10)),
            origin="lower",
            aspect="auto",
            extent=(0, length / self.sample_rate, 0, self.sample_rate / 2),
            vmin=-90,
            vmax=0,
            cmap="magma",
        )
        ax.set(
            xlabel="Excerpt time (seconds)",
            ylabel="Frequency (Hz)",
            title=f"Studio · revision {self.revision} · beat {self.beat:.2f}",
        )
        fig.colorbar(plot, ax=ax, label="dBFS")
        fig.savefig(path, dpi=145)
        return Path(path)
