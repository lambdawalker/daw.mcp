"""A sample-clock sequencer and stereo mixer for one active Studio project."""

import bisect
import math

import numpy as np

from daw.realtime.parallel import ParallelAudio, RemoteInstrument, load_instruments
from daw.realtime.voices import Synth
from daw.render.engine import dbfs, peak
from daw.studio.bounce import effects
from daw.studio.limits import check_live
from daw.studio.media import place
from daw.studio.models import ProjectError
from daw.studio.sequence import messages


def chase(events, frame):
    """Recover sustained notes, expression and program at a seek or a loop boundary."""
    controls, notes = {}, {}
    pedal = False
    for at, data in events:
        if at >= frame:
            break
        kind, key = data[0] >> 4, data[1]
        if kind == 9:
            notes[key] = (data, False)
        elif kind == 8:
            if pedal and key in notes:
                notes[key] = (notes[key][0], True)
            else:
                notes.pop(key, None)
        else:
            if kind == 11 and key == 64:
                pedal = data[-1] >= 64
                if not pedal:
                    notes = {n: v for n, v in notes.items() if not v[1]}
            if kind == 11 and key in (120, 123):
                notes.clear()
                continue
            controls[kind, key if kind == 11 else None] = data
    result = list(controls.values())
    for data, up in notes.values():
        result.append(data)
        if up:
            result.append(bytes((data[0] - 16, data[1], 0)))
    return result


class Channel:
    def __init__(self, track, settings, frames, source=None):
        self.rate = settings.sample_rate
        self.frames = frames
        self.source = source
        if not track.alias and track.instrument != "audio":
            self.source = Synth(track.instrument, self.rate)
        self.track = None
        self.pending = []
        self.preview = {}
        self.position = None
        self.level = 0.0
        self.held = set()
        self.gains = None

    def configure(self, track, seconds, end):
        old = self.track
        tempo = old is None or self.seconds != seconds
        if tempo or old.fx != track.fx:
            self.fx = effects(track, self.rate, seconds)
        self.seconds = seconds
        self.per_beat = seconds * self.rate
        if track.alias and self.source is not None:
            self.source.configure(track.parameters)
        if tempo or old.channel != track.channel or old.clips != track.clips:
            if old is not None and (self.position is not None or old.channel != track.channel):
                self.release(0)
            self.position = None
            self.events = [
                (round(beat * self.per_beat), msg) for beat, _, msg in messages(track, 0, end)
            ]
            self.cached_chase = {}
            for i in range(100, len(self.events)):
                if self.events[i][0] == self.events[i - 100][0]:
                    raise ProjectError("Too many simultaneous events on a track")
        self.curve = None
        if track.automation:
            self.curve = (
                [p.beat * self.per_beat for p in track.automation],
                [p.gain_db for p in track.automation],
            )
        self.track = track
        self.gain_db, self.pan = track.gain_db, track.pan

    def midi(self, kind, key, value, offset=0):
        if not self.source:
            return
        data = bytes([kind * 16 + self.track.channel, key] + ([] if kind == 13 else [value]))
        self.pending.append((offset, data))

    def release(self, offset):
        # Release pedal and keys on transport jumps. Keep the VST and its patch loaded.
        # Some VSTs ignore all-notes-off, so release held pitches explicitly as well.
        for key in self.held:
            self.midi(8, key, 0, offset)
        self.held.clear()
        self.midi(11, 64, 0, offset)
        self.midi(11, 123, 0, offset)
        self.position = None
        self.preview.clear()

    def schedule(self, start, count, offset):
        if self.position != start:
            if self.position is not None:
                self.release(offset)
            self.cursor = bisect.bisect_left(self.events, (start, b""))
            if start:
                if start not in self.cached_chase:
                    self.cached_chase = {start: chase(self.events, start)}
                self.pending.extend((offset, data) for data in self.cached_chase[start])
        stop = start + count
        while self.cursor < len(self.events):
            frame, data = self.events[self.cursor]
            if frame >= stop:
                break
            self.pending.append((offset + frame - start, data))
            self.cursor += 1
        self.position = stop

    def take_events(self, regions):
        for key, remaining in list(self.preview.items()):
            if remaining < self.frames:
                self.midi(8, key, 0, remaining)
                del self.preview[key]
            else:
                self.preview[key] -= self.frames
        for start, count, offset in regions:
            self.schedule(start, count, offset)
        if len(self.pending) > 1:
            self.pending.sort(key=lambda pair: pair[0])
        for _, data in self.pending:
            kind = data[0] >> 4
            if kind == 9 and data[2]:
                self.held.add(data[1])
            elif kind in (8, 9):
                self.held.discard(data[1])
            elif kind == 11 and data[1] in (120, 123):
                self.held.clear()
        events, self.pending = self.pending, []
        return events

    def process(self, regions, position, assets, enabled, audio=None):
        if audio is None and self.source:
            audio = self.source.process(self.take_events(regions), self.frames)
        elif audio is None:
            audio = np.zeros((2, self.frames), np.float32)
            for start, count, offset in regions:
                a, b = start / self.per_beat, (start + count) / self.per_beat
                for clip in self.track.clips:
                    if clip.start < b and clip.start + clip.length > a:
                        place(
                            audio[:, offset : offset + count],
                            assets[clip.audio_id],
                            clip,
                            a,
                            b,
                            self.seconds,
                            self.rate,
                        )
        if len(self.fx):
            audio = self.fx(audio, self.rate, buffer_size=self.frames, reset=False)
        if self.curve is not None:
            for start, count, offset in regions or [(position, self.frames, 0)]:
                db = np.interp(start + np.arange(count), *self.curve)
                audio[:, offset : offset + count] *= 10 ** (db / 20)
        gain = 10 ** (self.gain_db / 20) if enabled else 0.0
        target = (gain * (1 - max(self.pan, 0)), gain * (1 + min(self.pan, 0)))
        for i, g in enumerate(target):
            if self.gains is not None and g != self.gains[i]:
                audio[i] *= np.linspace(self.gains[i], g, self.frames, dtype=np.float32)
            else:
                audio[i] *= g
        self.gains = target
        self.level = max(self.level, peak(audio))
        return audio


class Engine:
    """Fixed-size audio blocks, with all timeline offsets measured in sample frames."""

    def __init__(self, settings, frames, read_audio=None, *, ports=()):
        self.settings = settings
        self.frames = frames
        self.rate = settings.sample_rate
        self.read_audio = read_audio
        self.playing = self.loop = self.click = False
        self.ports = ports
        self.parallel = None
        self.channels = {}
        self.assets = {}
        self.position = 0
        self.per_beat = 1.0
        self.level = 0.0
        self.limit = 10 ** (settings.master.ceiling_db / 20)
        self.protection = 1.0
        release = (settings.master.limiter_release_ms or 80) / 1000
        self.recover = math.exp(-frames / (self.rate * release))
        self.last_gain = None
        self.remaining = 0
        self.inputs = set()
        self.tick = np.arange(round(0.032 * self.rate)) / self.rate

    def update(self, song, *, background=False):
        check_live(song, self.settings)
        if not background and any(
            t.alias and t.alias not in self.settings.instruments for t in song.tracks
        ):
            raise ProjectError("A live instrument is unavailable. Choose an enabled sound.")
        self.song = song
        self.master_db = song.master_db
        seconds = 60 / song.bpm
        beat = self.beat
        self.per_beat = seconds * self.rate
        self.position = round(beat * self.per_beat)
        self.start = round(song.loop_start * self.per_beat)
        self.end = round(song.loop_end * self.per_beat)
        self.finish = round(song.end * self.per_beat)
        if self.loop and self.end - self.start < self.frames:
            raise ProjectError("Loop must span at least one audio buffer.")
        used = {c.audio_id for t in song.tracks for c in t.clips if c.audio_id}
        self.assets = {k: v for k, v in self.assets.items() if k in used}
        total = sum(map(len, self.assets.values()))
        for key in used - self.assets.keys():
            data = self.read_audio(key)
            total += len(data)
            if total > 256 * 1024**2:
                raise ProjectError("Live monitoring allows 256 MiB of audio sources per project.")
            self.assets[key] = data
        channels = {}
        pending = []
        end = song.end
        for track in song.tracks:
            channel = self.channels.get(track.id)
            if channel is None or channel.track.instrument != track.instrument:
                if track.alias and not background:
                    pending.append(track)
                    continue
                channel = Channel(track, self.settings, self.frames)
            channel.configure(track, seconds, end)
            channels[track.id] = channel
        for key, old in self.channels.items():
            if channels.get(key) is not old and isinstance(old.source, RemoteInstrument):
                old.source.close()

        for track, source in load_instruments(self.ports, pending, self.settings, self.frames):
            channel = Channel(track, self.settings, self.frames, source)
            channel.configure(track, seconds, end)
            channels[track.id] = channel
        # Completion order never changes summation order or the project timeline.
        self.channels = {t.id: channels[t.id] for t in song.tracks}
        self.parallel = ParallelAudio(self.channels.values(), self.frames)
        self.inputs = {pair for pair in self.inputs if pair[0] in channels}
        self.solo = any(t.solo for t in song.tracks)
        if self.loop and self.playing and not self.start <= self.position < self.end:
            self.position = self.start

    def attach(self, channel, source):
        # A silent channel hasn't consumed any events. Its first block chases
        # the current playhead, including held notes and controller changes.
        source.configure(channel.track.parameters)
        channel.source = source
        if self.playing:
            channel.gains = (0.0, 0.0)
        self.parallel = ParallelAudio(self.channels.values(), self.frames)

    @property
    def beat(self):
        return self.position / self.per_beat

    def release(self, panic=False):
        for c in self.channels.values():
            c.release(0)
            if panic:
                c.midi(11, 120, 0)
                c.fx.reset()
                if c.track.alias and c.source is not None:
                    c.source.reset_fx()
        self.inputs.clear()
        self.remaining = 0 if panic else round(self.rate * self.settings.default_tail_seconds)

    def control(self, cmd):
        action = cmd.action
        if action in ("play", "pause", "stop", "panic", "seek"):
            self.release(True)
            if action in ("play", "seek"):
                self.position = round(cmd.beat * self.per_beat)
            if action == "play":
                self.loop = cmd.loop
                if self.loop and self.end - self.start < self.frames:
                    raise ProjectError("Loop must span at least one audio buffer.")
                if self.position >= (self.end if self.loop else self.finish):
                    self.position = self.start if self.loop else 0
                self.playing = True
            elif action != "seek":
                self.playing = False
                if action == "stop":
                    self.position = self.start if self.loop else 0
            if self.loop and not self.start <= self.position < self.end:
                self.position = self.start
        elif action == "loop":
            if cmd.enabled and self.end - self.start < self.frames:
                raise ProjectError("Loop must span at least one audio buffer.")
            self.loop = cmd.enabled
            if self.loop:
                self.position = self.start
                self.release(True)
        elif action == "click":
            self.click = cmd.enabled
        elif action == "mix":
            if cmd.track is None and cmd.gain_db is not None:
                self.master_db = cmd.gain_db
            elif c := self.channels.get(cmd.track):
                if cmd.gain_db is not None:
                    c.gain_db = cmd.gain_db
                if cmd.pan is not None:
                    c.pan = cmd.pan
        elif action in ("midi", "preview") and (c := self.channels.get(cmd.track)) and c.source:
            # Keep the stream armed between takes, sleeping silent instruments after release.
            self.remaining = round(self.rate * (1 + self.settings.default_tail_seconds))
            if action == "midi":
                key = (cmd.track, cmd.key)
                if cmd.kind == 9 and cmd.value:
                    self.inputs.add(key)
                elif cmd.kind in (8, 9):
                    self.inputs.discard(key)
                elif cmd.kind == 11 and cmd.key == 64:
                    sustain = (cmd.track, "pedal")
                    if cmd.value >= 64:
                        self.inputs.add(sustain)
                    else:
                        self.inputs.discard(sustain)
                elif cmd.kind == 11 and cmd.key in (120, 123):
                    self.inputs = {pair for pair in self.inputs if pair[0] != cmd.track}
            if cmd.key in c.preview and (action == "preview" or cmd.kind in (8, 9)):
                c.midi(8, cmd.key, 0)
                del c.preview[cmd.key]
            if action == "preview":
                c.midi(9, cmd.key, cmd.value)
                c.preview[cmd.key] = round(0.24 * self.rate)
            else:
                c.midi(cmd.kind, cmd.key, cmd.value)

    def regions(self, valid_frames=None):
        if not self.playing:
            return []
        if not self.loop:
            if self.position >= self.finish:
                self.playing = False
                self.release()
                return []
            # Run through to the end of this block to deliver note-offs exactly at song.end.
            count = valid_frames or self.frames
            result = [(self.position, count, 0)]
            self.position = min(self.finish, self.position + count)
            return result
        first = min(self.frames, self.end - self.position)
        result = [(self.position, first, 0)]
        self.position += first
        if self.position >= self.end:
            self.position = self.start
            if self.frames > first:
                result.append((self.start, self.frames - first, first))
                self.position += self.frames - first
        return result

    def metronome(self, audio, regions):
        for start, count, offset in regions:
            index = math.floor(start / self.per_beat)
            for beat in (index, index + 1):
                at = round(beat * self.per_beat) - start
                if at >= count or at + len(self.tick) <= 0:
                    continue
                begin = max(at, 0)
                end = min(count, at + len(self.tick))
                t = self.tick[begin - at : end - at]
                freq = 1500 if beat % self.song.beats_per_bar == 0 else 990
                audio[:, offset + begin : offset + end] += (
                    0.13 * np.sin(2 * np.pi * freq * t) * np.exp(-125 * t)
                )

    def block(self, valid_frames=None):
        position = self.position
        regions = self.regions(valid_frames)
        result = np.zeros((2, self.frames), np.float32)
        silent = not self.playing and not self.inputs and self.remaining <= 0
        if silent and not any(c.pending for c in self.channels.values()):
            return result
        self.remaining = max(0, self.remaining - self.frames)
        audio = self.parallel.render(regions) if self.parallel.groups else {}
        for channel in self.channels.values():
            track = channel.track
            if track.alias and channel.source is None:
                continue
            enabled = not track.mute and (track.solo or not self.solo)
            result += channel.process(regions, position, self.assets, enabled, audio.get(track.id))
        if silent:
            # Deliver pending note-offs even when a plugin has a long release tail.
            result.fill(0)
            return result
        if self.click:
            self.metronome(result, regions)
        master = 10 ** (self.master_db / 20)
        if self.last_gain is None or self.last_gain == master:
            result *= master
        else:
            result *= np.linspace(self.last_gain, master, self.frames, dtype=np.float32)
        self.last_gain = master
        # A partial preview block must not be attenuated by samples beyond the cut.
        value = peak(result if valid_frames is None else result[:, :valid_frames])
        self.protection = min(
            1 - (1 - self.protection) * self.recover, self.limit / max(value, 1e-12)
        )
        result *= self.protection
        self.level = max(self.level, value * self.protection)
        return result

    def meters(self):
        values = {
            "peak": dbfs(self.level),
            "peaks": {k: dbfs(c.level) for k, c in self.channels.items()},
        }
        self.level = 0.0
        for c in self.channels.values():
            c.level = 0.0
        return values
