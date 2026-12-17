"""Musical time is measured in quarter-note beats. Source times are clip-relative."""

from typing import Annotated, Literal, Self
from uuid import uuid4

from pydantic import Field, model_validator

from daw.schema import Fraction, GainDb, Pan, Parameters, StrictModel

MAX_BEATS = 16384
MAX_TRACKS = 64
MAX_CLIPS = 2048
MAX_EVENTS = 150_000
MAX_DOCUMENT = 8 * 1024 * 1024
MAX_UPLOAD = 128 * 1024 * 1024
MAX_AUDIO = 1024 * 1024 * 1024
COLORS = ("#55d8b2", "#a795ff", "#f4aa68", "#61b9f4", "#f080ad", "#e5d267")

Key = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,48}$")]
Name = Annotated[str, Field(min_length=1, max_length=96, pattern=r"^[^\x00-\x1f\x7f]+$")]
Beat = Annotated[float, Field(ge=0, le=MAX_BEATS)]
Length = Annotated[float, Field(gt=0, le=MAX_BEATS)]
MidiByte = Annotated[int, Field(ge=0, le=127)]
Decibels = Annotated[float, Field(ge=-18, le=18)]


def key() -> str:
    return uuid4().hex[:16]


class Note(StrictModel):
    start: Beat
    length: Length
    pitch: MidiByte
    velocity: int = Field(default=96, ge=1, le=127)


class Control(StrictModel):
    start: Beat
    type: Literal["cc", "bend", "program", "pressure"]
    control: MidiByte = 0
    value: int = Field(ge=-8192, le=8191)

    @model_validator(mode="after")
    def range_check(self) -> Self:
        if self.type != "bend" and not 0 <= self.value <= 127:
            raise ValueError("Non-bend values must be in 0–127")
        return self


class Point(StrictModel):
    beat: Beat
    gain_db: GainDb


class Marker(StrictModel):
    beat: Beat
    name: Name


class Effects(StrictModel):
    low_db: Decibels = 0
    mid_db: Decibels = 0
    high_db: Decibels = 0
    compression: Fraction = 0
    delay: Fraction = 0
    reverb: Fraction = 0


class Clip(StrictModel):
    id: Key = Field(default_factory=key)
    name: Name = "Phrase"
    start: Beat = 0
    length: Length = 4
    offset: Beat = 0
    audio_id: Key | None = None
    notes: list[Note] = Field(default_factory=list, max_length=75000)
    events: list[Control] = Field(default_factory=list, max_length=MAX_EVENTS)
    gain_db: GainDb = 0
    fade_in: Beat = 0
    fade_out: Beat = 0

    @model_validator(mode="after")
    def bounds(self) -> Self:
        if self.start + self.length > MAX_BEATS:
            raise ValueError("Clip extends past the project limit")
        if self.audio_id and (self.events or self.notes):
            raise ValueError("Audio clips cannot contain MIDI")
        if not self.audio_id and (self.gain_db or self.fade_in or self.fade_out):
            raise ValueError("Clip gain and fades apply to audio only")
        return self


class Track(StrictModel):
    id: Key = Field(default_factory=key)
    name: Name = "Track"
    color: str = Field(default=COLORS[0], pattern=r"^#[0-9a-fA-F]{6}$")
    instrument: str = Field(
        default="keys", pattern=r"^(keys|bass|pad|pluck|drums|audio|vst:[a-z][a-z0-9_-]{0,47})$"
    )
    channel: int = Field(default=0, ge=0, le=15)
    gain_db: GainDb = 0
    pan: Pan = 0
    mute: bool = False
    solo: bool = False
    parameters: Parameters = Field(default_factory=dict)
    fx: Effects = Field(default_factory=Effects)
    automation: list[Point] = Field(default_factory=list, max_length=2048)
    clips: list[Clip] = Field(default_factory=list, max_length=MAX_CLIPS)

    @property
    def alias(self) -> str | None:
        return self.instrument[4:] if self.instrument.startswith("vst:") else None

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if len({c.id for c in self.clips}) != len(self.clips):
            raise ValueError("Clip IDs must be unique on each track")
        if any(bool(c.audio_id) != (self.instrument == "audio") for c in self.clips):
            raise ValueError("Use a separate track for audio and MIDI")
        if self.parameters and not self.alias:
            raise ValueError("Instrument parameters require a VST alias")
        if any(
            a.beat >= b.beat for a, b in zip(self.automation, self.automation[1:], strict=False)
        ):
            raise ValueError("Automation beats must be strictly increasing")
        return self


class Song(StrictModel):
    name: Name = "Untitled"
    bpm: float = Field(default=120, ge=20, le=400)
    beats_per_bar: int = Field(default=4, ge=1, le=12)
    master_db: GainDb = 0
    loop_start: Beat = 0
    loop_end: Length = 16
    markers: list[Marker] = Field(default_factory=list, max_length=512)
    tracks: list[Track] = Field(default_factory=list, max_length=MAX_TRACKS)

    @property
    def end(self) -> float:
        return max((c.start + c.length for t in self.tracks for c in t.clips), default=0.0)

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.loop_start >= self.loop_end:
            raise ValueError("The loop end must follow the start")
        if len({t.id for t in self.tracks}) != len(self.tracks):
            raise ValueError("Track IDs must be unique")
        clips = [c for t in self.tracks for c in t.clips]
        if (
            len(clips) > MAX_CLIPS
            or sum(2 * len(c.notes) + len(c.events) for c in clips) > MAX_EVENTS
        ):
            raise ValueError("Project clip or event limit exceeded")
        return self


class NewProject(StrictModel):
    song: Song | None = None
    template: Literal["groove"] | None = None


class Version(StrictModel):
    revision: int = Field(ge=1)


class Share(Version):
    shared: bool


class Bounce(Version):
    start: Beat = 0
    end: Length | None = None
    track: Key | None = None
    tail_seconds: float | None = Field(default=None, ge=0, le=30)


class Operation(StrictModel):
    op: Literal[
        "set_song",
        "add_track",
        "set_track",
        "remove_track",
        "move_track",
        "add_clip",
        "set_clip",
        "remove_clip",
        "append_notes",
    ]
    track: Key | None = None
    clip: Key | None = None
    values: dict = Field(default_factory=dict)


class Edits(Version):
    operations: list[Operation] = Field(min_length=1, max_length=256)


class ProjectError(Exception):
    def __init__(self, detail: str, status: int = 422):
        super().__init__(detail)
        self.status = status


class Import(Version):
    start: Beat = 0
    name: Name = "Audio"
    track: Key | None = None
