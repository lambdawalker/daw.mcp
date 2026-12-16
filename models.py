"""Strict, separate schemas for host configuration and untrusted render requests."""

import os
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

CONFIG_FILE = Path(__file__).resolve().with_name("config.yaml")
MAX_MIDI_BYTES = 1_048_576
MAX_TRACKS = 256
MAX_INSTRUMENTS = 64

Alias = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,47}$")]
ParamName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,95}$")]
Value = bool | float | Annotated[str, Field(min_length=1, max_length=128)]
Parameters = Annotated[dict[ParamName, Value], Field(max_length=128)]
GainDb = Annotated[float, Field(ge=-96, le=24)]
Pan = Annotated[float, Field(ge=-1, le=1)]
Fraction = Annotated[float, Field(ge=0, le=1)]
Channel = Annotated[int, Field(ge=0, le=15)]
ChannelKey = Annotated[str, Field(pattern=r"^(?:[0-9]|1[0-5])$")]
TrackKey = Annotated[str, Field(pattern=r"^(?:0|[1-9][0-9]{0,2})$")]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class LoadSelection(StrictModel):
    aliases: list[Alias] = Field(min_length=1, max_length=MAX_INSTRUMENTS)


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


class Reverb(StrictModel):
    type: Literal["reverb"]
    room_size: Fraction = 0.4
    damping: Fraction = 0.5
    wet_level: Fraction = 0.12
    dry_level: Fraction = 0.9
    width: Fraction = 1.0


class Compressor(StrictModel):
    type: Literal["compressor"]
    threshold_db: Annotated[float, Field(ge=-96, le=0)] = -18.0
    ratio: Annotated[float, Field(ge=1, le=100)] = 2.0
    attack_ms: Annotated[float, Field(gt=0, le=5000)] = 10.0
    release_ms: Annotated[float, Field(gt=0, le=5000)] = 100.0


class Gain(StrictModel):
    type: Literal["gain"]
    gain_db: GainDb


Effect = Annotated[Reverb | Compressor | Gain, Field(discriminator="type")]


class Instrument(StrictModel):
    vst3: str
    plugin_name: str | None = None  # Select an instrument in a multi-plugin bundle.
    preset: str | None = None
    state: str | None = None
    defaults: Parameters = Field(default_factory=dict)
    expose: list[ParamName] | None = None
    fx: list[Effect] = Field(default_factory=list, max_length=16)

    @model_validator(mode="after")
    def local_files(self) -> Self:
        if self.preset and self.state:
            raise ValueError("Choose preset or state")
        for name, suffix in (
            (self.vst3, ".vst3"),
            (self.preset, ".vstpreset"),
            (self.state, ".vststate"),
        ):
            if name is None:
                continue
            if (
                Path(name).suffix.lower() != suffix
                or name.startswith(("\\\\", "//"))
                or "\x00" in name
            ):
                raise ValueError(f"Expected a local {suffix} path")
        return self


class Master(StrictModel):
    ceiling_db: Annotated[float, Field(ge=-24, le=-0.01)] = -1.0
    # With no limiter release set, use transparent peak protection alone.
    limiter_release_ms: Annotated[float, Field(gt=0, le=5000)] | None = None


class Settings(StrictModel):
    sample_rate: int = Field(default=44100, ge=8000, le=96000)
    bit_depth: Literal[16, 24] = 24
    max_midi_bytes: int = Field(default=MAX_MIDI_BYTES, ge=1, le=MAX_MIDI_BYTES)
    max_events: int = Field(default=60_000, ge=1, le=150_000)
    max_parts: int = Field(default=16, ge=1, le=64)
    max_duration_seconds: float = Field(default=180.0, gt=0, le=600)
    max_tail_seconds: float = Field(default=5.0, ge=0, le=30)
    parallel_loads: int | None = Field(default=None, ge=1, le=8)
    render_timeout_seconds: float = Field(default=300.0, gt=0, le=3600)
    max_saved_bytes: int = Field(default=1_073_741_824, ge=0)
    max_saved_files: int = Field(default=256, ge=0)
    master: Master = Field(default_factory=Master)
    instruments: dict[Alias, Instrument] = Field(max_length=MAX_INSTRUMENTS)
    disabled_instruments: dict[Alias, Instrument] = Field(default_factory=dict)
    _source_stamp: tuple[int, int, int] | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def distinct_aliases(self) -> Self:
        if self.instruments.keys() & self.disabled_instruments.keys():
            raise ValueError("An alias cannot be both enabled and disabled")
        return self


class _ConfigLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep=deep)
        if len(mapping) != len(node.value):
            raise ValueError(f"Duplicate configuration key near line {node.start_mark.line + 1}")
        return mapping


def config_stamp(stat: os.stat_result) -> tuple[int, int, int]:
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def parse_config(content: bytes, path: Path) -> Settings:
    settings = Settings.model_validate(yaml.load(content.decode("utf-8"), Loader=_ConfigLoader))
    for spec in (*settings.instruments.values(), *settings.disabled_instruments.values()):
        for field in ("vst3", "state", "preset"):
            value = getattr(spec, field)
            if value is not None:
                setattr(spec, field, str((path.parent / value).resolve()))
    return settings


def read_config(path: Path = CONFIG_FILE) -> Settings:
    with path.open("rb") as file:
        stamp = config_stamp(os.fstat(file.fileno()))
        settings = parse_config(file.read(), path)
    settings._source_stamp = stamp
    return settings
