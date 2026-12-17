"""Only local dashboard messages can arm the audio device or play live input."""

from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from daw.schema import GainDb, Pan, StrictModel
from daw.studio.models import Beat, Key, MidiByte, Version

BlockSize = Literal[64, 128, 256, 512, 1024]


class Open(Version):
    project: Key
    frames: BlockSize = 256
    output: Literal["browser", "host"] = "browser"
    device: int | None = Field(default=None, ge=0, le=65535)


class Play(StrictModel):
    action: Literal["play"]
    beat: Beat
    loop: bool = False


class Seek(StrictModel):
    action: Literal["seek"]
    beat: Beat


class Switch(StrictModel):
    action: Literal["loop", "click"]
    enabled: bool


class Button(StrictModel):
    action: Literal["pause", "stop", "panic"]


class Midi(StrictModel):
    action: Literal["midi"]
    track: Key
    # Channel-independent MIDI. Never forward SysEx, arbitrary bytes or filenames.
    kind: Literal[8, 9, 11, 13, 14]
    key: MidiByte
    value: MidiByte = 0


class Preview(StrictModel):
    action: Literal["preview"]
    track: Key
    key: MidiByte
    value: int = Field(default=96, ge=1, le=127)


class Fader(StrictModel):
    action: Literal["mix"]
    track: Key | None = None
    gain_db: GainDb | None = None
    pan: Pan | None = None


class Consumed(StrictModel):
    action: Literal["consumed"]
    blocks: int = Field(ge=1, le=128)


command = TypeAdapter(
    Annotated[
        Play | Seek | Switch | Button | Midi | Preview | Fader | Consumed,
        Field(discriminator="action"),
    ]
)
