import io

import mido
import numpy as np
from mido import Message, MetaMessage

from daw.config.models import Settings


def settings(**kwargs):
    return Settings(
        instruments={"piano": {"vst3": "piano.vst3"}, "bass": {"vst3": "bass.vst3"}},
        **kwargs,
    )


def smf(*tracks):
    song = mido.MidiFile(type=0 if len(tracks) == 1 else 1, ticks_per_beat=480)
    for track in tracks:
        song.add_track().extend(track)
    out = io.BytesIO()
    song.save(file=out)
    return out.getvalue()


def melody(channel=0):
    return [
        Message("note_on", channel=channel, note=60, velocity=96),
        Message("note_off", channel=channel, note=60, time=480),
    ]


def ensemble():
    return smf(
        [MetaMessage("set_tempo", tempo=1_000_000, time=240)],
        melody(0),
        [Message("program_change", program=2, channel=1, time=120), *melody(1)],
    )


class Control:
    type = float
    raw_value = 0.5
    min_value = 0
    max_value = 1
    step_size = 0.01
    units = "%"

    def get_raw_value_for(self, value):
        return value


class Synth:
    """Deterministic instrument double. FX, audio encoding and MIDI are real."""

    is_instrument = True

    def __init__(self):
        self.parameters = {"dynamics": Control(), "_hidden": Control(), "raw_state": Control()}
        self.reset_count = 0
        self.calls = []
        self.fail = False

    def __getattr__(self, name):
        if name == "dynamics":
            return self.parameters[name].raw_value
        raise AttributeError(name)

    @property
    def raw_state(self):
        return str(self.dynamics).encode()

    @raw_state.setter
    def raw_state(self, data):
        self.parameters["dynamics"].raw_value = float(data)

    def reset(self):
        self.reset_count += 1

    def __call__(self, messages, *, duration, sample_rate, num_channels, reset):
        assert not reset
        if self.fail:
            raise RuntimeError("native failure")
        if messages:
            self.calls.append((messages, self.dynamics))
        return np.full((num_channels, int(duration * sample_rate)), self.dynamics, dtype=np.float32)
