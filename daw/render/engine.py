"""Single-owner stereo synthesis, mixdown, peak protection and WAV encoding."""

import io
import logging
import math
from dataclasses import asdict, dataclass

import numpy as np
import pedalboard as pb
from pedalboard.io import AudioFile

from daw.config.models import Settings
from daw.plugins.instruments import (
    Parameter,
    apply_values,
    inspect_parameters,
    open_instrument,
    validate_values,
)
from daw.plugins.models import Instrument
from daw.render.midi import Event, InvalidRender, Score, parse_midi
from daw.render.requests import Part, RenderOptions
from daw.schema import Parameters

log = logging.getLogger(__name__)
SILENCE_PEAK = 1e-4
EFFECTS = {"reverb": pb.Reverb, "compressor": pb.Compressor, "gain": pb.Gain}


class InstrumentUnavailable(Exception):
    pass


def peak(audio: np.ndarray) -> float:
    amplitude = max(abs(float(audio.min())), abs(float(audio.max())))
    if not math.isfinite(amplitude):
        raise RuntimeError("Non-finite audio from processor")
    return amplitude


def dbfs(amplitude: float) -> float | None:
    return round(20.0 * math.log10(amplitude), 4) if amplitude else None


def analyze(audio: np.ndarray, sample_rate: int, pre_peak: float) -> dict:
    """Full-file stereo sample metrics before quantization. Zero amplitude has no finite dB."""
    maximum = peak(audio)
    energy = np.einsum("ij,ij->", audio, audio, dtype=np.float64)
    rms = math.sqrt(float(energy) / audio.size)
    silent = maximum < SILENCE_PEAK
    return {
        "pre_limiter_peak_dbfs": dbfs(pre_peak),
        "clipped_before_limiting": pre_peak > 1.0,
        "peak_dbfs": dbfs(maximum),
        "rms_dbfs": dbfs(rms),
        "crest_factor_db": dbfs(maximum / rms) if rms else None,
        "silent": silent,
        "warnings": ["Near-silent mix. Check notes, MIDI channels and patches."] if silent else [],
        "duration_seconds": audio.shape[1] / sample_rate,
        "frames": audio.shape[1],
        "sample_rate": sample_rate,
    }


@dataclass
class Slot:
    plugin: pb.VST3Plugin
    fx: pb.Pedalboard
    state: bytes
    schema: dict[str, Parameter]

    @classmethod
    def load(cls, spec: Instrument, rate: int) -> "Slot":
        plugin = open_instrument(spec)
        # Some processors commit pending state/parameter updates only on processBlock.
        plugin([], duration=512 / rate, sample_rate=rate, num_channels=2, reset=False)
        schema = inspect_parameters(plugin) if spec.expose != [] else {}
        if spec.expose is not None:
            if set(spec.expose) - schema.keys():
                raise ValueError("Configured parameter is unavailable")
            schema = {key: schema[key] for key in spec.expose}
        board = pb.Pedalboard(
            [EFFECTS[effect.type](**effect.model_dump(exclude={"type"})) for effect in spec.fx]
        )
        state = bytes(plugin.raw_state)
        if not state:
            raise ValueError("Plugin cannot provide a restorable baseline")
        return cls(plugin, board, state, schema)

    def reset(self) -> None:
        self.plugin.reset()
        # Reapply *after* reset. A native reinitialization can recover stale
        # DSP state even when the controller already shows the default value.
        self.plugin.raw_state = self.state
        self.fx.reset()

    def synthesize(
        self, messages: list[Event], values: Parameters, frames: int, rate: int
    ) -> np.ndarray:
        # Pedalboard multiplies two float32s and truncates to a frame count.
        # Round duration upward one ULP, then trim to our exact frame count.
        duration = float(np.nextafter(np.float32(frames / rate), np.float32(np.inf)))
        try:
            apply_values(self.plugin, values)
            audio = self.plugin(
                messages, duration=duration, sample_rate=rate, num_channels=2, reset=False
            )
            if len(self.fx):
                audio = self.fx(audio, rate, reset=False)
            if audio.ndim != 2 or audio.shape[0] != 2 or audio.shape[1] < frames:
                raise RuntimeError("Expected a complete stereo buffer")
            return audio[:, :frames]
        finally:
            # reset() alone preserves parameter/program changes. Restore the
            # trusted snapshot even on errors and when reusing an alias.
            self.plugin.raw_state = self.state


def mix_part(mix: np.ndarray, audio: np.ndarray, part: Part) -> None:
    gain = 10 ** (part.gain_db / 20)
    # Stereo balance. At center preserve the instrument's own stereo image.
    audio[0] *= gain * (1 - max(0.0, part.pan))
    audio[1] *= gain * (1 + min(0.0, part.pan))
    mix += audio


class AudioEngine:
    """Created and used exclusively on the render process's main thread."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.slots: dict[str, Slot] = {}
        self.configure(settings)

    def configure(self, settings: Settings) -> None:
        # Only a host configuration change can enter this method. Unrelated
        # aliases keep their native processors and preloaded samples.
        for alias in list(self.slots):
            if self.settings.sample_rate != settings.sample_rate or self.settings.instruments[
                alias
            ] != settings.instruments.get(alias):
                del self.slots[alias]
        self.settings = settings
        for alias, spec in settings.instruments.items():
            if alias in self.slots:
                continue
            try:
                self.slots[alias] = Slot.load(spec, settings.sample_rate)
            except Exception:
                log.exception("Instrument %s is unavailable", alias)

    def catalog(self) -> dict:
        return {
            alias: {
                "loaded": alias in self.slots,
                "parameters": {
                    name: asdict(param) for name, param in self.slots[alias].schema.items()
                }
                if alias in self.slots
                else {},
            }
            for alias in self.settings.instruments
        }

    def render(self, data: bytes, options: RenderOptions) -> tuple[bytes, dict]:
        score = prepare_score(data, options, self.settings)
        if {part.instrument_id for part in options.parts().values()} - self.slots.keys():
            raise InstrumentUnavailable
        for alias, values in options.parameters.items():
            validate_values(self.slots[alias].schema, values)
        for slot in self.slots.values():
            slot.reset()
        used = set()

        def synthesize(alias, messages):
            slot = self.slots[alias]
            if alias in used:
                slot.reset()
            used.add(alias)
            return slot.synthesize(
                messages, options.parameters.get(alias, {}), score.frames, self.settings.sample_rate
            )

        return mix_score(score, self.settings, synthesize)


def prepare_score(data: bytes, options: RenderOptions, settings: Settings) -> Score:
    """Validate the MIDI and routing before starting any native loads."""
    score = parse_midi(data, options, settings)
    aliases = {part.instrument_id for part in options.parts().values()}
    if aliases - settings.instruments.keys():
        raise InvalidRender("Unknown instrument")
    if options.parameters.keys() - aliases:
        raise InvalidRender("Parameters supplied for an unrouted instrument")
    return score


def mix_score(score: Score, settings: Settings, synthesize) -> tuple[bytes, dict]:
    """Apply per-route gain and pan before a single master bus and PCM conversion."""
    mix = np.zeros((2, score.frames), dtype=np.float32)
    silent_parts = []
    for part, messages in score.parts:
        alias = part.instrument_id
        audio = synthesize(alias, messages)
        if len(score.parts) > 1 and peak(audio) < SILENCE_PEAK:
            silent_parts.append(alias)
        mix_part(mix, audio, part)
        del audio

    return finish_mix(mix, settings, silent_parts)


def finish_mix(mix: np.ndarray, settings: Settings, silent_parts: list[str]) -> tuple[bytes, dict]:
    """Use the same master protection, metering and PCM format for every output."""
    rate = settings.sample_rate
    master = settings.master
    ceiling = 10 ** (master.ceiling_db / 20)
    pre_peak = peak(mix)
    if master.limiter_release_ms is not None and pre_peak > ceiling:
        limiter = pb.Limiter(threshold_db=master.ceiling_db, release_ms=master.limiter_release_ms)
        mix = limiter(mix, rate, reset=False)
    maximum = peak(mix)
    if maximum > ceiling:
        mix *= ceiling / maximum
    metrics = analyze(mix, rate, pre_peak)
    if silent_parts:
        metrics["warnings"].append("Near-silent routes: " + ", ".join(silent_parts))
    output = io.BytesIO()
    with AudioFile(output, "w", rate, 2, bit_depth=settings.bit_depth, format="wav") as wav:
        wav.write(mix)
    return output.getvalue(), metrics
