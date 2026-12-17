"""Import, arrange and export using one beat-based representation."""

import heapq
import io
from collections import defaultdict, deque

import mido

from daw.config.models import Settings
from daw.render.midi import _absolute, read_smf
from daw.studio.models import (
    COLORS,
    MAX_TRACKS,
    Clip,
    Control,
    Marker,
    Note,
    ProjectError,
    Song,
    Track,
)


def clean(text: str, fallback: str) -> str:
    return "".join(c for c in text if c.isprintable()).strip()[:96] or fallback


def import_midi(song: Song, data: bytes, start: float, settings: Settings) -> Song:
    """Flatten tempo changes into beat positions preserving elapsed performance time."""
    midi = read_smf(data, settings)
    streams = (_absolute(i, t) for i, t in enumerate(midi.tracks))
    events = heapq.merge(*streams, key=lambda item: item[0])
    first = not song.tracks
    previous, elapsed, tempo = 0, 0, 500000
    held = defaultdict(deque)
    notes = defaultdict(list)
    controls = defaultdict(list)
    names = {}
    parts = {}
    beat = 0.0
    for tick, index, m in events:
        elapsed += (tick - previous) * tempo
        previous = tick
        beat = elapsed * song.bpm / (midi.ticks_per_beat * 60_000_000)
        if m.is_meta:
            if m.type == "set_tempo":
                if not m.tempo:
                    raise ProjectError("Invalid MIDI tempo")
                tempo = m.tempo
                if first and tick == 0:
                    song.bpm = round(min(400, max(20, 60_000_000 / tempo)), 6)
            elif m.type == "track_name":
                names[index] = clean(m.name, f"Part {index + 1}")
            elif (
                m.type == "time_signature"
                and first
                and tick == 0
                and m.denominator == 4
                and m.numerator <= 12
            ):
                song.beats_per_bar = m.numerator
            elif m.type == "marker" and len(song.markers) < 512:
                song.markers.append(Marker(beat=start + beat, name=clean(m.text, "Marker")))
            continue
        part = (index, m.channel)
        parts[part] = None
        if len(parts) + len(song.tracks) > MAX_TRACKS:
            raise ProjectError("Import would exceed 64 tracks")
        if m.type == "note_on" and m.velocity:
            held[part, m.note].append((beat, m.velocity))
        elif m.type in ("note_off", "note_on"):
            if held[part, m.note]:
                at, vel = held[part, m.note].popleft()
                notes[part].append(
                    Note(start=at, pitch=m.note, length=max(1 / 960, beat - at), velocity=vel)
                )
        elif m.type == "control_change":
            controls[part].append(Control(start=beat, type="cc", control=m.control, value=m.value))
        elif m.type == "pitchwheel":
            controls[part].append(Control(start=beat, type="bend", value=m.pitch))
        elif m.type == "program_change":
            controls[part].append(Control(start=beat, type="program", value=m.program))
        elif m.type == "aftertouch":
            controls[part].append(Control(start=beat, type="pressure", value=m.value))
    for (part, pitch), starts in held.items():
        for at, vel in starts:
            notes[part].append(
                Note(start=at, length=max(beat - at, 0.25), velocity=vel, pitch=pitch)
            )
    if not any(notes.values()):
        raise ProjectError("MIDI contains no notes")
    for part in parts:
        index, channel = part
        if not notes[part] and not controls[part]:
            continue
        name = names.get(index, f"Channel {channel + 1}")
        length = max(beat, 1 / 960, max((n.start + n.length for n in notes[part]), default=0))
        clip = Clip(
            name=name,
            start=start,
            length=length,
            notes=sorted(notes[part], key=lambda n: n.start),
            events=controls[part],
        )
        song.tracks.append(
            Track(
                name=name,
                color=COLORS[len(song.tracks) % len(COLORS)],
                channel=channel,
                instrument="drums" if channel == 9 else "keys",
                clips=[clip],
            )
        )
    return Song.model_validate(song.model_dump())


def notes_in(track: Track, start: float, end: float):
    """Clips are windows on a source. Rearticulate a sustained note at the left cut."""
    for clip in track.clips:
        left = max(start, clip.start)
        right = min(end, clip.start + clip.length)
        if right <= left:
            continue
        for note in clip.notes:
            at = clip.start - clip.offset + note.start
            begin = max(left, at)
            finish = min(right, at + note.length)
            if finish > begin + 1e-9:
                yield begin - start, finish - start, note


def control_bytes(event: Control, channel: int) -> bytes:
    if event.type == "cc":
        return bytes([176 + channel, event.control, event.value])
    if event.type == "program":
        return bytes([192 + channel, event.value])
    if event.type == "pressure":
        return bytes([208 + channel, event.value])
    value = event.value + 8192
    return bytes([224 + channel, value & 127, value >> 7])


def messages(track: Track, start: float, end: float):
    out = []
    ch = track.channel
    for begin, finish, n in notes_in(track, start, end):
        out.extend(
            [
                (begin, 2, bytes([144 + ch, n.pitch, n.velocity])),
                (finish, 0, bytes([128 + ch, n.pitch, 0])),
            ]
        )
    for clip in track.clips:
        left = max(start, clip.start)
        right = min(end, clip.start + clip.length)
        if left >= right:
            continue
        state = {}
        for event in clip.events:
            beat = event.start + clip.start - clip.offset
            if beat < left:
                label = (event.type, event.control)
                if label not in state or state[label].start <= event.start:
                    state[label] = event
            elif beat < right:
                out.append((beat - start, 1, control_bytes(event, ch)))
        out.extend((left - start, 0, control_bytes(e, ch)) for e in state.values())
    return sorted(out, key=lambda item: item[:2])


def export_midi(song: Song) -> bytes:
    ppqn = 960
    midi = mido.MidiFile(type=1, ticks_per_beat=ppqn, charset="utf-8")
    master = midi.add_track()
    master.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(song.bpm)))
    master.append(mido.MetaMessage("time_signature", numerator=song.beats_per_bar, denominator=4))
    last = 0
    for marker in sorted(song.markers, key=lambda m: m.beat):
        tick = round(marker.beat * ppqn)
        master.append(mido.MetaMessage("marker", time=tick - last, text=marker.name))
        last = tick
    master.append(mido.MetaMessage("end_of_track", time=max(0, round(song.end * ppqn) - last)))
    for track in song.tracks:
        if track.instrument == "audio":
            continue
        part = midi.add_track(name=track.name)
        last = 0
        for at, _, payload in messages(track, 0, song.end):
            tick = round(at * ppqn)
            part.append(mido.Message.from_bytes(payload, time=tick - last))
            last = tick
    if len(midi.tracks) == 1:
        raise ProjectError("Add a MIDI track before exporting MIDI")
    buf = io.BytesIO()
    midi.save(file=buf)
    return buf.getvalue()
