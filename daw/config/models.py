"""Host controls and the renderer's configuration snapshot."""

from typing import Annotated, Literal

from pydantic import Field, PrivateAttr

from daw.plugins.models import InstrumentLibrary
from daw.schema import MAX_MIDI_BYTES, StrictModel

type Stamp = tuple[int, int, int] | None
type Sources = tuple[Stamp, Stamp]


class Master(StrictModel):
    ceiling_db: Annotated[float, Field(ge=-24, le=-0.01)] = -1.0
    # With no limiter release set, use transparent peak protection alone.
    limiter_release_ms: Annotated[float, Field(gt=0, le=5000)] | None = None


class HostSettings(StrictModel):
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

    @property
    def default_tail_seconds(self) -> float:
        return min(1.0, self.max_tail_seconds)


class Settings(HostSettings, InstrumentLibrary):
    """Combined snapshot passed to the renderer and isolated VST processes."""

    _source_stamp: Sources | None = PrivateAttr(default=None)

    def same_instruments_as(self, previous: "Settings") -> bool:
        return self.sample_rate == previous.sample_rate and self.instruments == previous.instruments
