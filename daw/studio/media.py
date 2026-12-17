"""Only PCM WAV enters the host. The browser decodes other supported formats locally."""

import io
import wave

import numpy as np

from daw.studio.models import COLORS, Clip, ProjectError, Song, Track, key


def samples(wav, frames):
    width = wav.getsampwidth()
    raw = wav.readframes(frames)
    if len(raw) != frames * wav.getnchannels() * width:
        raise ProjectError("Incomplete PCM samples")
    if width == 3:
        b = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        pcm = ((b[:, 0] << 8) | (b[:, 1] << 16) | (b[:, 2] << 24)) >> 8
    elif width == 1:
        pcm = np.frombuffer(raw, dtype=np.uint8).astype(np.int16) - 128
    else:
        pcm = np.frombuffer(raw, dtype=f"<i{width}")
    return (pcm.astype(np.float32) / (1 << (width * 8 - 1))).reshape(-1, wav.getnchannels())


def inspect_wav(data: bytes) -> dict:
    with wave.open(io.BytesIO(data), "rb") as wav:
        channels, width, rate, frames, compression, _ = wav.getparams()
        if (
            channels not in (1, 2)
            or width not in (1, 2, 3, 4)
            or compression != "NONE"
            or not 8000 <= rate <= 96000
            or not 1 <= frames <= rate * 1800
            or frames * channels * width > len(data)
        ):
            raise ProjectError("Expected a mono or stereo PCM WAV, 8–96 kHz, up to 30 minutes")
        peaks = []
        for i in range(min(512, frames)):
            end = (i + 1) * frames // min(512, frames)
            peaks.append(round(float(np.max(np.abs(samples(wav, end - wav.tell())))), 4))
        return {
            "id": key(),
            "seconds": frames / rate,
            "rate": rate,
            "channels": channels,
            "peaks": peaks,
        }


def import_audio(song: Song, info, start, name, track_id):
    if track_id:
        track = next((t for t in song.tracks if t.id == track_id and t.instrument == "audio"), None)
        if not track:
            raise ProjectError("Choose an existing audio track")
    else:
        track = Track(name=name, instrument="audio", color=COLORS[len(song.tracks) % len(COLORS)])
        song.tracks.append(track)
    track.clips.append(
        Clip(name=name, start=start, length=info["seconds"] * song.bpm / 60, audio_id=info["id"])
    )
    return Song.model_validate(song.model_dump())


def place(audio, data: bytes, clip: Clip, start: float, end: float, seconds: float, rate: int):
    left = max(clip.start, start)
    right = min(clip.start + clip.length, end)
    if left >= right:
        return
    with wave.open(io.BytesIO(data), "rb") as wav:
        src_rate = wav.getframerate()
        dest = round((left - start) * seconds * rate)
        count = round((right - start) * seconds * rate) - dest
        source = (clip.offset + left - clip.start) * seconds * src_rate
        # Iterate in small windows. Never build a resampled copy of the source file.
        for i in range(0, count, 65536):
            indices = source + np.arange(i, min(i + 65536, count)) * (src_rate / rate)
            indices = indices[indices < wav.getnframes()]
            if not indices.size:
                break
            offset = int(indices[0])
            wav.setpos(offset)
            pcm = samples(wav, min(wav.getnframes(), int(indices[-1]) + 2) - offset)
            scale = np.arange(len(pcm))
            local = (indices / src_rate / seconds) - clip.offset
            gain = np.full(indices.shape, 10 ** (clip.gain_db / 20))
            if clip.fade_in:
                gain *= np.clip(local / clip.fade_in, 0, 1)
            if clip.fade_out:
                gain *= np.clip((clip.length - local) / clip.fade_out, 0, 1)
            for ch in range(2):
                audio[ch, dest + i : dest + i + len(indices)] += (
                    np.interp(indices - offset, scale, pcm[:, ch % pcm.shape[1]]) * gain
                )
