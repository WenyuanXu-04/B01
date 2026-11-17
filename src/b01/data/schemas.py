"""Exact, immutable inputs shared by B01 tasks; no answers are generated."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

from b01.tools.temporal import absolute_time

TaskKind = Literal["segment", "region", "retrieval"]


@dataclass(frozen=True, slots=True)
class DatasetContext:
    """Namespace identifiers by release and source-content version."""
    stage: str
    version: str
    speed_unit: str = "m/s"

    def key(self, identifier: str) -> tuple[str, str, str]:
        """Return a collision-safe cache/index key."""
        return self.stage, self.version, identifier


@dataclass(frozen=True, slots=True)
class SourceLocation:
    """Locate a record in a source file; lines are one-based."""
    path: str
    line: int


@dataclass(frozen=True, slots=True)
class Observation:
    """Keep exact values, absence, original order and optional raw timestamp."""
    offset_seconds: Decimal
    longitude: Decimal
    latitude: Decimal
    altitude_m: Decimal | None
    speed_mps: Decimal | None
    heading_degrees: Decimal | None
    source_row: int
    source_timestamp: str | None = None

    @property
    def validity_mask(self) -> tuple[bool, bool, bool]:
        """Expose altitude/speed/heading availability without imputation."""
        return (self.altitude_m is not None, self.speed_mps is not None,
                self.heading_degrees is not None)

    @property
    def measurements(self) -> tuple[Decimal | None, ...]:
        """Return observed values without provenance for duplicate detection."""
        return (self.longitude, self.latitude, self.altitude_m,
                self.speed_mps, self.heading_degrees)


@dataclass(frozen=True, slots=True)
class Trajectory:
    """Retain source order, exposing stable chronological order separately."""
    context: DatasetContext
    identifier: str
    start_time: datetime
    observations: tuple[Observation, ...]
    source: SourceLocation
    source_start_time: str
    unit_source: str

    @property
    def key(self) -> tuple[str, str, str]:
        """Return the versioned trajectory identity."""
        return self.context.key(self.identifier)

    @property
    def sorted_observations(self) -> tuple[Observation, ...]:
        """Sort stably by time and retain every same-time observation."""
        return tuple(sorted(self.observations, key=lambda p: p.offset_seconds))

    def time_at(self, point: Observation) -> datetime:
        """Convert to UTC, rejecting sub-microsecond rounding."""
        return absolute_time(self.start_time, point.offset_seconds)


@dataclass(frozen=True, slots=True)
class Region:
    """Preserve polygon input order and its original coordinate field."""
    identifier: str
    geometry_type: str
    vertices: tuple[tuple[Decimal, Decimal], ...]
    coordinate_field: str


@dataclass(frozen=True, slots=True)
class Question:
    """Represent a question without loading its possible answer value."""
    context: DatasetContext
    identifier: str
    kind: TaskKind
    instruction: str
    instruction_field: str
    regions: tuple[Region, ...]
    trajectory: Trajectory | None
    top_k: int | None
    source: SourceLocation
    has_answer_field: bool = False

    @property
    def key(self) -> tuple[str, str, str]:
        """Return a release-specific question identity."""
        return self.context.key(self.identifier)
