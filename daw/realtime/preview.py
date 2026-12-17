"""Headless, pull-driven use of the Studio mixer. No transport or device commands."""

import os
from contextlib import suppress
from typing import Literal

import numpy as np
from pydantic import Field

from daw.realtime.engine import Engine
from daw.render.midi import InvalidRender
from daw.studio.models import MAX_TRACKS, Beat, Key, Length, ProjectError, Version
from daw.studio.store import Studio

BLOCK = 256
PACKET = 16 * BLOCK
STRIDE = 2 * np.dtype("<f4").itemsize


class Preview(Version):
    start: Beat = 0
    end: Length | None = None
    track: Key | None = None
    tracks: list[Key] | None = Field(default=None, min_length=1, max_length=MAX_TRACKS)
    format: Literal["pcm_f32le"] = "pcm_f32le"
    sample_rate: int | None = Field(default=None, ge=8000, le=96000)
    speed: Literal["maximum", "realtime"] = "maximum"
    loop: bool = False


def select(song, options):
    """An explicit selection is a group of isolated stems, independent of mute/solo."""
    if options.track and options.tracks:
        raise ProjectError("Choose track or tracks")
    ids = [options.track] if options.track else options.tracks
    if ids is None:
        return song
    selected = [
        t.model_copy(update={"mute": False, "solo": False}) for t in song.tracks if t.id in ids
    ]
    if len(selected) != len(ids):
        raise ProjectError("Unknown or duplicate track ID")
    return song.model_copy(update={"tracks": selected})


class Timeline:
    """Use integer frame boundaries. Preserve the beat across live tempo changes."""

    def __init__(self, options, song, rate):
        if options.sample_rate not in (None, rate):
            raise ProjectError("Use the host sample rate from /limits")
        self.options = options
        self.rate = rate
        self.end = song.end if options.end is None else options.end
        if self.end > song.end:
            raise ProjectError("The preview ends beyond the project")
        self.cycle = 0
        self.advance_version(options.revision, song, options.start)

    def advance_version(self, revision, song, beat):
        self.revision = revision
        self.bpm = song.bpm
        self.per_beat = (60 / song.bpm) * self.rate
        self.first = round(self.options.start * self.per_beat)
        self.stop = round(self.end * self.per_beat)
        self.position = round(beat * self.per_beat)
        if self.stop <= self.first:
            raise ProjectError("Choose a nonempty preview range")
        if self.options.loop and self.stop - self.first < BLOCK:
            raise ProjectError("Choose a longer loop")

    def metadata(self):
        return dict(
            format=self.options.format,
            sample_rate=self.rate,
            channels=2,
            revision=self.revision,
            bpm=self.bpm,
            start_frame=self.first,
            frames=self.stop - self.first,
            packet_frames=PACKET,
        )

    def next_packet(self):
        if self.position >= self.stop:
            if not self.options.loop:
                return None
            self.cycle += 1
            self.position = self.first
        frames = min(PACKET, self.stop - self.position)
        info = dict(
            type="block",
            revision=self.revision,
            bpm=self.bpm,
            beat=self.position / self.per_beat,
            start_frame=self.position,
            frames=frames,
            cycle=self.cycle,
        )
        self.position += frames
        return info


def packet(engine, start, frames, song):
    if song is not None:
        engine.update(song)
    if engine.position != start:
        if engine.playing:
            engine.release(True)
        engine.position = start
    engine.playing = True
    # A selected stem may end before the rest of the arrangement.
    engine.finish = start + frames
    output = np.empty((frames, 2), dtype="<f4")
    for offset in range(0, frames, BLOCK):
        count = min(BLOCK, frames - offset)
        output[offset : offset + count] = engine.block(count)[:, :count].T
    if not np.isfinite(output).all():
        raise InvalidRender("Non-finite preview samples")
    return output.tobytes()


def serve_preview(pipe, settings, project, folder, song, ports=()):
    """Run third-party code on a dedicated process main thread, even for HTTP."""
    os.environ.pop("DAW_API_TOKEN", None)
    with pipe, suppress(EOFError, BrokenPipeError, ConnectionError):
        try:
            store = Studio(folder)
            engine = Engine(
                settings, BLOCK, lambda key: store.audio(False, project, key), ports=ports
            )
            engine.update(song)
            while True:
                # The parent sends only its own frame counts and validated project snapshots.
                start, frames, update = pipe.recv()
                pipe.send_bytes(b"\0" + packet(engine, start, frames, update))
        except (ProjectError, InvalidRender):
            pipe.send_bytes(b"invalid")
        except Exception:
            pipe.send_bytes(b"failed")
