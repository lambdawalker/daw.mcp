"""Process-owned VST instances for simultaneous loads and live playback.

Only the trusted mixer sends commands. Owners return bounded JSON or raw stereo
blocks, never plugin objects. One owner can serve several independent tracks.
"""

import json
import os
from contextlib import suppress
from multiprocessing.connection import wait

import numpy as np

from daw.realtime.voices import Instrument
from daw.render.midi import InvalidRender

MAX_SCHEMA = 4 * 1024**2


class LoadFailure(RuntimeError):
    def __init__(self, track):
        self.track = track.id
        self.alias = track.alias
        super().__init__("Check the instrument, patch and license.")


def serve_instruments(pipe):
    """Run every native call on this process's main thread, including teardown."""
    os.environ.pop("DAW_API_TOKEN", None)
    voices = {}
    # Live owners receive one private startup pipe and a dedicated audio
    # connection. Strict preview owners keep using a single shared connection.
    pipe, audio = pipe if isinstance(pipe, tuple) else (pipe, None)
    with pipe, suppress(EOFError, BrokenPipeError, ConnectionError):
        try:
            while True:
                action, data = pipe.recv()
                if action == "load":
                    key, spec, rate, frames, values = data
                    voices[key] = Instrument(spec, rate, frames)
                    voices[key].configure(values)
                    schema = json.dumps(voices[key].parameters, allow_nan=False).encode()
                    pipe.send_bytes(schema if len(schema) <= MAX_SCHEMA else b"{}")
                    if audio is not None:
                        pipe.close()
                        pipe = audio
                elif action == "drop":
                    del voices[data]
                    if audio is not None:
                        return
                elif action == "configure":
                    key, values = data
                    voices[key].configure(values)
                    pipe.send_bytes(b"ok")
                elif action == "reset":
                    voices[data].reset_fx()
                elif action == "block":
                    # One packet per owner, regardless of the number of tracks.
                    blocks = [
                        voices[key].process(events, voices[key].frames) for key, events in data
                    ]
                    audio = blocks[0] if len(blocks) == 1 else np.stack(blocks)
                    pipe.send_bytes(np.ascontiguousarray(audio, dtype=np.float32))
        except InvalidRender:
            pipe.send_bytes(b"invalid")
        except (EOFError, OSError):
            return
        except Exception:
            pipe.send_bytes(b"failed")


class RemoteInstrument:
    def __init__(self, pipe, track, schema):
        self.pipe = pipe
        self.key = track.id
        self.values = track.parameters
        self.parameters = schema

    def configure(self, values):
        if values != self.values:
            self.pipe.send(("configure", (self.key, values)))
            if self.pipe.recv_bytes(16) != b"ok":
                raise InvalidRender("Check the live instrument parameters.")
            self.values = values

    def reset_fx(self):
        self.pipe.send(("reset", self.key))

    def close(self):
        self.pipe.send(("drop", self.key))


def open_remote(pipe, track, settings, frames):
    spec = settings.instruments[track.alias]
    pipe.send(("load", (track.id, spec, settings.sample_rate, frames, track.parameters)))


def read_schema(pipe):
    schema = json.loads(pipe.recv_bytes(MAX_SCHEMA))
    if not isinstance(schema, dict):
        raise ValueError("Invalid instrument controls")
    return schema


def load_instruments(ports, tracks, settings, frames):
    """Refill the first available owner without waiting for slower instruments."""
    if not ports or len(tracks) < 2:
        # A single open has no work to overlap. Keep that instrument local.
        for track in tracks:
            yield track, Instrument(settings.instruments[track.alias], settings.sample_rate, frames)
        return

    waiting = iter(tracks)
    pending = {}

    def dispatch(pipe):
        if track := next(waiting, None):
            pending[pipe] = track
            try:
                open_remote(pipe, track, settings, frames)
            except (EOFError, OSError):
                raise LoadFailure(track) from None

    for pipe in ports[: len(tracks)]:
        dispatch(pipe)
    while pending:
        for pipe in wait(pending):
            track = pending.pop(pipe)
            try:
                source = RemoteInstrument(pipe, track, read_schema(pipe))
            except (EOFError, OSError, ValueError):
                raise LoadFailure(track) from None
            yield track, source
            dispatch(pipe)


class ParallelAudio:
    """Schedule one shared frame interval, then collect the unscaled tracks in mix order."""

    def __init__(self, channels, frames):
        self.groups = {}
        self.frames = frames
        for channel in channels:
            if isinstance(channel.source, RemoteInstrument):
                self.groups.setdefault(channel.source.pipe, []).append(channel)

    def render(self, regions):
        for pipe, channels in self.groups.items():
            pipe.send(("block", [(c.track.id, c.take_events(regions)) for c in channels]))
        result = {}
        for pipe, channels in self.groups.items():
            size = len(channels) * self.frames * 8
            data = pipe.recv_bytes(size)
            if len(data) != size:
                raise RuntimeError("Invalid live instrument block")
            audio = np.frombuffer(data, dtype=np.float32).reshape(len(channels), 2, self.frames)
            for i, channel in enumerate(channels):
                result[channel.track.id] = audio[i].copy()
        return result
