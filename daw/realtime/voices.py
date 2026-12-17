"""Persistent stereo voices. All VST access stays on the worker's main thread."""

from dataclasses import asdict, dataclass

import numpy as np

from daw.plugins.instruments import apply_values, validate_values
from daw.render.engine import Slot
from daw.studio.synth import VOICES, mix_voice


@dataclass
class Voice:
    pitch: int
    velocity: int
    start: int
    end: int | None = None
    released: bool = False


class Synth:
    """Evaluate only the sounding slice. Keep held notes and release tails between blocks."""

    def __init__(self, name, rate):
        self.name = name
        self.rate = rate
        self.position = 0
        self.voices = []
        self.rng = np.random.default_rng(7)
        self.pedal = False
        self.drum = name == "drums"
        self.tail = round(rate * (0.55 if self.drum else VOICES[name][2]))

    def event(self, data, at):
        kind, key, value = data[0] >> 4, data[1], data[-1]
        if kind == 9 and value:
            if len(self.voices) >= 64:
                self.voices.pop(0)
            self.voices.append(Voice(key, value, at, at if self.drum else None))
        elif kind in (8, 9) and not self.drum:
            for voice in self.voices:
                if voice.pitch == key and not voice.released:
                    voice.released = True
                    if not self.pedal:
                        voice.end = at
                    break
        elif kind == 11 and key == 64:
            self.pedal = value >= 64
            if not self.pedal:
                for voice in self.voices:
                    if voice.released and voice.end is None:
                        voice.end = at
        elif kind == 11 and key in (120, 123):
            for voice in self.voices:
                if voice.end is None:
                    voice.end = at
                if key == 120:
                    voice.end = at - self.tail

    def process(self, events, frames):
        for frame, data in events:
            self.event(data, self.position + frame)
        result = np.zeros((2, frames), np.float32)
        stop = self.position + frames
        active = []
        for voice in self.voices:
            begin = max(voice.start, self.position)
            end = stop if voice.end is None else min(stop, voice.end + self.tail)
            if end > begin:
                segment = result[:, begin - self.position : end - self.position]
                t = np.arange(begin - voice.start, end - voice.start) / self.rate
                held = ((voice.end if voice.end is not None else stop) - voice.start) / self.rate
                mix_voice(
                    segment, self.name, voice.pitch, voice.velocity, t, held, self.rate, self.rng
                )
            if voice.end is None or voice.end + self.tail > stop:
                active.append(voice)
        self.voices = active
        self.position = stop
        return result


class Instrument:
    def __init__(self, spec, rate, frames):
        self.rate = rate
        self.frames = frames
        self.slot = Slot.load(spec, rate)
        self.values = {}
        # Pedalboard converts duration to frames by truncating float32 arithmetic.
        self.duration = float(np.nextafter(np.float32(frames / rate), np.float32(np.inf)))

    @property
    def parameters(self):
        return {name: asdict(value) for name, value in self.slot.schema.items()}

    def reset_fx(self):
        self.slot.fx.reset()

    def configure(self, values):
        if values == self.values:
            return
        schema = self.slot.schema
        validate_values(schema, values)
        restored = {key: schema[key].value for key in self.values.keys() - values.keys()}
        apply_values(self.slot.plugin, restored | values)
        self.values = dict(values)

    def process(self, events, frames):
        messages = [(msg, offset / self.rate) for offset, msg in events]
        audio = self.slot.plugin(
            messages,
            duration=self.duration,
            sample_rate=self.rate,
            num_channels=2,
            buffer_size=self.frames,
            reset=False,
        )
        if len(self.slot.fx):
            audio = self.slot.fx(audio, self.rate, buffer_size=self.frames, reset=False)
        if audio.shape != (2, frames):
            raise RuntimeError("Incomplete VST audio block")
        return audio
