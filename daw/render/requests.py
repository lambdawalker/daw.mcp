"""Strict routing and render requests from clients."""

import io
from typing import Annotated, Literal, Self

import mido
from pydantic import Field, model_validator

from daw.schema import MAX_INSTRUMENTS, Alias, GainDb, Pan, Parameters, StrictModel

Channel = Annotated[int, Field(ge=0, le=15)]
ChannelKey = Annotated[str, Field(pattern=r"^(?:[0-9]|1[0-5])$")]
TrackKey = Annotated[str, Field(pattern=r"^(?:0|[1-9][0-9]{0,2})$")]


class LoadSelection(StrictModel):
    aliases: list[Alias] = Field(min_length=1, max_length=MAX_INSTRUMENTS)


class Audition(StrictModel):
    alias: Alias
    note: int = Field(ge=0, le=127)
    velocity: int = Field(default=96, ge=1, le=127)
    channel: Channel = 0
    duration_ms: int = Field(default=400, ge=30, le=3000)

    def render(self, pool):
        # At the default 120 BPM, 500 ticks per beat gives one tick per ms.
        song = mido.MidiFile(type=0, ticks_per_beat=500)
        track = song.add_track()
        track.append(
            mido.Message("note_on", channel=self.channel, note=self.note, velocity=self.velocity)
        )
        track.append(
            mido.Message(
                "note_off", channel=self.channel, note=self.note, velocity=0, time=self.duration_ms
            )
        )
        data = io.BytesIO()
        song.save(file=data)
        return pool.render(data.getvalue(), RenderOptions(instrument_id=self.alias))


class Part(StrictModel):
    instrument_id: Alias
    gain_db: GainDb = 0.0
    pan: Pan = 0.0


class RenderOptions(StrictModel):
    instrument_id: Alias | None = None
    channel: Channel | None = None
    gain_db: GainDb = 0.0
    pan: Pan = 0.0
    channels: dict[ChannelKey, Alias | Part] | None = Field(
        default=None, min_length=1, max_length=16
    )
    tracks: dict[TrackKey, Alias | Part] | None = Field(default=None, min_length=1, max_length=64)
    parameters: dict[Alias, Parameters] = Field(default_factory=dict, max_length=64)
    tail_seconds: float | None = Field(default=None, ge=0)
    response_mode: Literal["wav", "json"] = "wav"

    @model_validator(mode="after")
    def one_routing_mode(self) -> Self:
        if sum(x is not None for x in (self.instrument_id, self.channels, self.tracks)) != 1:
            raise ValueError("Specify exactly one of instrument_id, channels or tracks")
        if self.instrument_id is None and self.model_fields_set & {"channel", "gain_db", "pan"}:
            raise ValueError("Use per-part gain and pan for ensembles")
        return self

    def parts(self) -> dict[int | None, Part]:
        if self.instrument_id is not None:
            return {
                self.channel: Part(
                    instrument_id=self.instrument_id, gain_db=self.gain_db, pan=self.pan
                )
            }
        return {
            int(index): Part(instrument_id=value) if isinstance(value, str) else value
            for index, value in (self.channels or self.tracks).items()
        }
