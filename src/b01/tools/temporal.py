"""Exact UTC/relative-time tools, without natural-language interpretation."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext
from fractions import Fraction
from typing import TYPE_CHECKING, Iterable

if TYPE_CHECKING:
    from b01.data.schemas import Observation

Seconds = Decimal | int | str


class TimePrecisionError(ValueError):
    """A time cannot be represented by datetime without rounding."""


def decimal_seconds(value: Seconds) -> Decimal:
    """Accept finite exact seconds; refuse floats and bools to avoid coercion."""
    if isinstance(value, bool) or not isinstance(value, (Decimal, int, str)):
        raise TypeError("seconds require Decimal, int or decimal string")
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("invalid decimal seconds") from exc
    if not result.is_finite():
        raise ValueError("seconds must be finite")
    return result


def as_utc(value: datetime) -> datetime:
    """Require an aware datetime and normalize its represented instant to UTC."""
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("an explicit timezone is required")
    return value.astimezone(timezone.utc)


def parse_utc(text: str) -> datetime:
    """Parse aware ISO time and reject unrepresentable significant fractions."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("expected nonempty ISO timestamp")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:\d{2})", text):
        raise ValueError("expected extended ISO timestamp with explicit timezone")
    fractional = re.search(r"T\d{2}:\d{2}:\d{2}[.,](\d+)", text)
    if fractional and fractional.group(1)[6:].strip("0"):
        raise TimePrecisionError("timestamp exceeds microsecond precision")
    return as_utc(datetime.fromisoformat(text.replace("Z", "+00:00")))


def absolute_time(start: datetime, offset_seconds: Seconds) -> datetime:
    """Add exact relative seconds; never silently round below a microsecond."""
    micros = Fraction(decimal_seconds(offset_seconds)) * 1_000_000
    if micros.denominator != 1:
        raise TimePrecisionError("datetime cannot represent sub-microsecond offsets")
    return as_utc(start) + timedelta(microseconds=micros.numerator)


def relative_seconds(start: datetime, instant: datetime) -> Decimal:
    """Convert an aware instant to exact decimal seconds relative to start."""
    delta = as_utc(instant) - as_utc(start)
    micros = (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
    with localcontext() as context:
        context.prec = max(28, len(str(abs(micros))) + 6)
        return Decimal(micros) / Decimal(1_000_000)


def absolute_epoch_seconds(start: datetime, offset_seconds: Seconds) -> Fraction:
    """Expose exact sub-microsecond instants as rationals, without datetime loss."""
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    return Fraction(relative_seconds(epoch, start)) + Fraction(decimal_seconds(offset_seconds))


@dataclass(frozen=True, slots=True)
class TimeWindow:
    """Relative-second window with caller-specified endpoint conventions."""
    start: Decimal
    end: Decimal
    include_start: bool
    include_end: bool

    def __post_init__(self) -> None:
        """Normalize exact bounds and reject invalid endpoint policies."""
        object.__setattr__(self, "start", decimal_seconds(self.start))
        object.__setattr__(self, "end", decimal_seconds(self.end))
        if type(self.include_start) is not bool or type(self.include_end) is not bool:
            raise TypeError("endpoint inclusion must be explicit booleans")
        if self.end < self.start:
            raise ValueError("window end precedes start")

    def contains(self, seconds: Seconds) -> bool:
        """Test an observed instant without interpolating surrounding samples."""
        value = decimal_seconds(seconds)
        left = value >= self.start if self.include_start else value > self.start
        right = value <= self.end if self.include_end else value < self.end
        return left and right

    def as_dict(self) -> dict:
        """Serialize exact bounds and explicitly chosen endpoints."""
        return {"start_seconds": str(self.start), "end_seconds": str(self.end),
                "include_start": self.include_start, "include_end": self.include_end}


@dataclass(frozen=True, slots=True)
class TimeGroup:
    """All observations at one instant, in original relative input order."""
    offset_seconds: Decimal
    observations: tuple[Observation, ...]

    @property
    def has_conflict(self) -> bool:
        """Distinguish differing observations from exact repeated measurements."""
        return len({point.measurements for point in self.observations}) > 1

    @property
    def exact_duplicate_count(self) -> int:
        """Count repeated measurements beyond their first occurrence."""
        return len(self.observations) - len({p.measurements for p in self.observations})


def select_observations(points: Iterable[Observation], window: TimeWindow | None) -> tuple[Observation, ...]:
    """Select observed points only, preserving source order and all duplicates."""
    return tuple(point for point in points
                 if window is None or window.contains(point.offset_seconds))


def group_observations(points: Iterable[Observation], window: TimeWindow | None) -> tuple[TimeGroup, ...]:
    """Return sorted time groups without deleting or resolving observations."""
    groups: dict[Decimal, list[Observation]] = {}
    for point in select_observations(points, window):
        seconds = decimal_seconds(point.offset_seconds)
        groups.setdefault(seconds, []).append(point)
    return tuple(TimeGroup(seconds, tuple(groups[seconds])) for seconds in sorted(groups))
