"""The locally approved instrument library and patch specifications."""

from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from daw.schema import MAX_INSTRUMENTS, Alias, Fraction, GainDb, Parameters, ParamName, StrictModel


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


class InstrumentLibrary(StrictModel):
    instruments: dict[Alias, Instrument] = Field(max_length=MAX_INSTRUMENTS)
    disabled_instruments: dict[Alias, Instrument] = Field(default_factory=dict)

    @model_validator(mode="after")
    def distinct_aliases(self) -> Self:
        if self.instruments.keys() & self.disabled_instruments.keys():
            raise ValueError("An alias cannot be both enabled and disabled")
        return self
