"""Small deterministic stereo voices that work before any native VST is approved."""

from time import monotonic

import numpy as np

from daw.studio.models import ProjectError
from daw.studio.sequence import notes_in

# Attack, natural decay, release, level and harmonic spectrum.
VOICES = {
    "keys": (0.006, 1.7, 0.28, 0.16, (1, 0.34, 0.15, 0.05)),
    "bass": (0.009, 3.1, 0.08, 0.32, (1, 0.26, 0.12, 0.08, 0.045)),
    "pluck": (0.002, 0.19, 0.16, 0.19, (1, 0.52, 0.23, 0.11, 0.07, 0.035)),
    "pad": (0.31, 6.0, 0.56, 0.095, (1, 0.31, 0.23, 0.14, 0.06)),
}


def drum(pitch, t, rng):
    if pitch in (35, 36):
        phase = 2 * np.pi * (49 * t + 3.1 * (1 - np.exp(-45 * t)))
        return 0.57 * np.sin(phase) * np.exp(-10 * t)
    noise = rng.uniform(-1, 1, len(t))
    if pitch in (38, 40, 37, 39):
        return (0.42 * noise + 0.21 * np.sin(2 * np.pi * 189 * t)) * np.exp(-19 * t)
    if pitch in (42, 44, 46, 49, 51, 55, 57):
        return (
            0.15
            * np.diff(noise, prepend=0)
            * np.exp((-10 if pitch in (46, 49, 51, 55, 57) else -64) * t)
        )
    return 0.34 * np.sin(2 * np.pi * 110 * 2 ** ((pitch - 36) / 12) * t) * np.exp(-11 * t)


def synthesize(track, frames, rate, start, end, seconds, deadline):
    audio = np.zeros((2, frames), dtype=np.float32)
    rng = np.random.default_rng(7)
    voice = VOICES.get(track.instrument)
    work = 0
    for begin, finish, note in notes_in(track, start, end):
        if monotonic() >= deadline:
            raise TimeoutError
        offset = round(begin * seconds * rate)
        held = (finish - begin) * seconds
        duration = held + voice[2] if voice else 0.55
        count = min(frames - offset, round(duration * rate))
        work += count
        if work > 200_000_000:
            raise ProjectError("Dense synth part. Render a shorter range.")
        for i in range(0, count, 65536):
            t = np.arange(i, min(i + 65536, count)) / rate
            segment = audio[:, offset + i : offset + i + len(t)]
            mix_voice(segment, track.instrument, note.pitch, note.velocity, t, held, rate, rng)
    return audio


def mix_voice(segment, instrument, pitch, strength, t, held, rate, rng):
    """Accumulate a slice of one voice, with t relative to the note onset."""
    voice = VOICES.get(instrument)
    freq = 440 * 2 ** ((pitch - 69) / 12)
    velocity = (strength / 127) ** 1.35
    if not voice:
        segment += drum(pitch, t, rng) * velocity
        return
    attack, decay, release, level, harmonics = voice
    env = np.minimum(t / attack, 1) * np.exp(-t / decay)
    env *= np.maximum(0, 1 - np.maximum(0, t - held) / release) ** 2
    phase = 2 * np.pi * freq * t
    mono = np.zeros_like(phase)
    for h, weight in enumerate(harmonics, 1):
        if h * freq < 0.48 * rate:
            mono += np.sin(phase * h) * (weight if h == 1 else weight * velocity)
    env *= level * velocity
    segment += env * mono
    if instrument in ("pad", "keys") and freq < 0.47 * rate:
        detune = 0.003 if instrument == "pad" else 0.0009
        for ch, direction in enumerate((-1, 1)):
            segment[ch] += env * 0.33 * np.sin(phase * (1 + direction * detune))
