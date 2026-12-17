"""The locally approved instrument library and patch specifications."""

from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import Field, PrivateAttr, field_validator, model_validator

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
    _configured: "Preset | None" = PrivateAttr(default=None)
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


class Articulation(StrictModel):
    note: int = Field(ge=0, le=127)
    name: str = Field(min_length=1, max_length=64)

    @field_validator("name")
    @classmethod
    def label(cls, value):
        if not value.strip() or not value.isprintable():
            raise ValueError("Give the articulation a name")
        return value.strip()


class Sound(StrictModel):
    source: Alias
    description: str = Field(default="", max_length=320)
    articulations: list[Articulation] = Field(default_factory=list, max_length=128)

    @model_validator(mode="after")
    def distinct_notes(self) -> Self:
        if len({item.note for item in self.articulations}) != len(self.articulations):
            raise ValueError("Map each note only once")
        return self


class Preset(Sound):
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")

    def public(self):
        return {"configured": True, **self.model_dump(exclude={"digest"})}

    def path(self, library: Path) -> Path:
        return library.parent / "patches" / "configured" / (self.digest + ".vststate")

    def resolve(self, base: Instrument, library: Path) -> Instrument:
        # The captured state already contains any source preset and defaults.
        spec = base.model_copy(
            update={"state": str(self.path(library)), "preset": None, "defaults": {}}
        )
        spec._configured = self
        return spec


class InstrumentLibrary(StrictModel):
    instruments: dict[Alias, Instrument] = Field(max_length=MAX_INSTRUMENTS)
    disabled_instruments: dict[Alias, Instrument] = Field(default_factory=dict)
    configured_instruments: dict[Alias, Preset] = Field(default_factory=dict)

    @model_validator(mode="after")
    def distinct_aliases(self) -> Self:
        if self.instruments.keys() & self.disabled_instruments.keys():
            raise ValueError("An alias cannot be both enabled and disabled")
        if self.configured_instruments.keys() & (
            self.instruments.keys() | self.disabled_instruments.keys()
        ):
            raise ValueError("A configured sound needs its own unique alias")
        return self
