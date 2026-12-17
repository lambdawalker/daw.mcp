"""Bounded SMF parsing, absolute timing and routing. No native plugin calls."""

import heapq
import io
import struct
from dataclasses import dataclass

import mido

from daw.config.models import Settings
from daw.render.requests import Part, RenderOptions
from daw.schema import MAX_TRACKS

Event = tuple[bytes, float]


class InvalidRender(ValueError):
    """Safe, fixed messages that can be returned to the client."""


@dataclass
class Score:
    frames: int
    parts: list[tuple[Part, list[Event]]]


def _vlq(data: bytes, pos: int) -> tuple[int, int]:
    # Mido accepts arbitrarily long variable-length integers. Enforce the
    # four-byte SMF maximum before it can build a very large Python integer.
    value = 0
    for _ in range(4):
        byte = data[pos]
        pos += 1
        value = (value << 7) | (byte & 127)
        if byte < 128:
            return value, pos
    raise InvalidRender("Invalid MIDI variable-length integer")


_FIXED_META_LENGTHS = {0x20: 1, 0x21: 1, 0x2F: 0, 0x51: 3, 0x54: 5, 0x58: 4, 0x59: 2}


def _preflight(data: bytes, remaining: int) -> None:
    """Bound the object count and verify chunk boundaries before Mido allocates tracks."""
    magic, size, fmt, count, ppqn = struct.unpack_from(">4sIHHH", data)
    if magic != b"MThd" or size != 6 or fmt not in (0, 1) or not 0 < ppqn < 0x8000:
        raise InvalidRender("Expected a type 0 or 1 MIDI file with ticks per quarter note")
    if not 1 <= count <= MAX_TRACKS or (fmt == 0 and count != 1):
        raise InvalidRender("Invalid MIDI track count")

    pos = 14
    for _ in range(count):
        tag, length = struct.unpack_from(">4sI", data, pos)
        pos += 8
        end = pos + length
        if tag != b"MTrk" or end > len(data):
            raise InvalidRender("Invalid MIDI track")
        running = None
        ended = False
        while pos < end:
            remaining -= 1
            if remaining < 0:
                raise InvalidRender("MIDI event limit exceeded")
            _, pos = _vlq(data, pos)
            status = data[pos]
            if status >= 128:
                pos += 1
            elif running is not None:
                status = running
            else:
                raise InvalidRender("Invalid MIDI running status")

            if status == 0xFF:
                kind = data[pos]
                length, pos = _vlq(data, pos + 1)
                if _FIXED_META_LENGTHS.get(kind, length) != length:
                    raise InvalidRender("Invalid MIDI meta event")
                pos += length
                if kind == 0x2F:
                    ended = True
                    break
            elif status in (0xF0, 0xF7):
                # Opaque vendor/system data is outside the native instrument API.
                raise InvalidRender("System-exclusive MIDI messages are not accepted")
            elif status < 0xF0:
                running = status
                pos += 1 if 0xC0 <= status < 0xE0 else 2
            else:
                raise InvalidRender("Invalid MIDI status")
        if not ended or pos != end:
            raise InvalidRender("Missing or misplaced end of MIDI track")
    if pos != len(data):
        raise InvalidRender("Trailing MIDI data")


def _absolute(index: int, track: mido.MidiTrack):
    tick = 0
    for message in track:
        tick += message.time
        yield tick, index, message


def read_smf(data: bytes, settings: Settings) -> mido.MidiFile:
    if not 0 < len(data) <= settings.max_midi_bytes:
        raise InvalidRender("Invalid MIDI size")
    try:
        _preflight(data, settings.max_events)
        return mido.MidiFile(file=io.BytesIO(data), clip=False)
    except InvalidRender:
        raise
    except (EOFError, OSError, ValueError, TypeError, LookupError, OverflowError, struct.error):
        raise InvalidRender("Malformed MIDI file") from None


def parse_midi(data: bytes, options: RenderOptions, settings: Settings) -> Score:
    tail = options.tail_seconds
    if tail is None:
        tail = settings.default_tail_seconds
    if tail > settings.max_tail_seconds:
        raise InvalidRender("Tail limit exceeded")
    routes = options.parts()
    if len(routes) > settings.max_parts:
        raise InvalidRender("Part limit exceeded")
    midi = read_smf(data, settings)
    if options.tracks and any(int(i) >= len(midi.tracks) for i in options.tracks):
        raise InvalidRender("Track index out of range")
    events: dict[int | None, list[Event]] = {key: [] for key in routes}

    # Stable merge keeps the original track index, even for simultaneous events.
    # Accumulate integer tick-microseconds to avoid drift across tempo changes.
    streams = (_absolute(i, track) for i, track in enumerate(midi.tracks))
    tempo, previous, elapsed = 500_000, 0, 0
    scale = midi.ticks_per_beat * 1_000_000
    for tick, index, message in heapq.merge(*streams, key=lambda item: item[0]):
        elapsed += (tick - previous) * tempo
        previous = tick
        if elapsed / scale + tail > settings.max_duration_seconds:
            raise InvalidRender("Duration including tail exceeds limit")
        if message.is_meta:
            if message.type == "set_tempo":
                if message.tempo <= 0:
                    raise InvalidRender("Invalid MIDI tempo")
                tempo = message.tempo
            continue
        key = index if options.tracks else message.channel
        if None in routes:
            key = None
        if key in routes:
            timestamp = elapsed / scale
            part = events[key]
            # Pedalboard's delta-time heuristic rejects a sequence with >100
            # messages at the same timestamp. Check before any native calls.
            if len(part) >= 100 and part[-100][1] == timestamp:
                raise InvalidRender("More than 100 simultaneous MIDI events on one route")
            part.append((bytes(message.bytes()), timestamp))

    active = [(routes[k], messages) for k, messages in events.items() if messages]
    if not active:
        raise InvalidRender("No MIDI channel events matched the selected routes")
    frames = round((elapsed / scale + tail) * settings.sample_rate)
    if frames < 3 or frames > settings.max_duration_seconds * settings.sample_rate:
        raise InvalidRender("Invalid rendered duration")
    return Score(frames, active)
