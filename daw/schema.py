"""Shared types for the renderer, API and local library."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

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


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
