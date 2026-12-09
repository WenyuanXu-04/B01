"""Interpolated motion facts for an explicitly bounded diagnostic window (@req REQ-49)."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from itertools import groupby, pairwise
from math import asin, atan2, cos, degrees, radians, sin, sqrt
from statistics import median
from typing import TYPE_CHECKING

from .geometry import PointLocation, prepare_polygon

if TYPE_CHECKING:
    from b01.data.schemas import Region, Trajectory

MAX_GAP_SECONDS = 120.0
EARTH_RADIUS_M = 6_371_008.8
_EPS = 1e-7


@dataclass(frozen=True, order=True, slots=True)
class Span:
    start: float
    end: float

    @property
    def seconds(self) -> float:
        return self.end - self.start

    def intersection(self, other: Span) -> Span | None:
        start, end = max(self.start, other.start), min(self.end, other.end)
        return Span(start, end) if end - start > _EPS else None


@dataclass(frozen=True, slots=True)
class Sample:
    t: float
    longitude: float | None = None
    latitude: float | None = None
    height: float | None = None
    speed: float | None = None
    heading: float | None = None

    @property
    def xy(self) -> tuple[float, float] | None:
        if self.longitude is None or self.latitude is None:
            return None
        return self.longitude, self.latitude


@dataclass(frozen=True, slots=True)
class WindowFacts:
    span: Span
    distance: float | None
    course: float | None
    turn: float | None
    turn_left: float | None
    turn_right: float | None
    height_rate: float | None
    speed_range: tuple[float, float] | None
    height_range: tuple[float, float] | None
    speed_median: float | None
    height_median: float | None
    first: Sample
    last: Sample


def signed_angle(value: float) -> float:
    return (value + 180.0) % 360.0 - 180.0


def displacement(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    """Return spherical distance in metres and initial bearing clockwise from north."""
    lon1, lat1 = map(radians, a)
    lon2, lat2 = map(radians, b)
    delta = lon2 - lon1
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin(delta / 2) ** 2
    distance = 2 * EARTH_RADIUS_M * asin(min(1.0, sqrt(max(0.0, h))))
    bearing = degrees(atan2(sin(delta) * cos(lat2),
                           cos(lat1) * sin(lat2) - sin(lat1) * cos(lat2) * cos(delta))) % 360
    return distance, bearing


def interpolate(a: Sample, b: Sample, t: float) -> Sample:
    """An analytical point on one supported edge, with original missing values preserved."""
    fraction = (t - a.t) / (b.t - a.t)

    def scalar(left, right):
        return left + fraction * (right - left) if left is not None and right is not None else None

    lon = None
    if a.longitude is not None and b.longitude is not None:
        lon = signed_angle(a.longitude + fraction * signed_angle(b.longitude - a.longitude))
    heading = None
    if a.heading is not None and b.heading is not None:
        heading = (a.heading + fraction * signed_angle(b.heading - a.heading)) % 360
    return Sample(t, lon, scalar(a.latitude, b.latitude),
                  scalar(a.height, b.height), scalar(a.speed, b.speed), heading)


def merge_spans(spans) -> tuple[Span, ...]:
    merged: list[Span] = []
    for span in sorted(spans):
        if merged and span.start <= merged[-1].end + _EPS:
            merged[-1] = Span(merged[-1].start, max(merged[-1].end, span.end))
        elif span.seconds > _EPS:
            merged.append(span)
    return tuple(merged)


def _consistent(values):
    distinct = set(values) - {None}
    return next(iter(distinct)) if len(distinct) == 1 else None


class TrackSeries:
    def __init__(self, samples, max_gap: float = MAX_GAP_SECONDS):
        self.samples = tuple(samples)
        self.times = tuple(p.t for p in self.samples)
        if not self.samples or any(a >= b for a, b in pairwise(self.times)) or max_gap <= 0:
            raise ValueError("track must have strictly ordered sample times and a positive gap limit")
        self.span = Span(self.times[0], self.times[-1])
        self.max_gap = max_gap

    @classmethod
    def from_trajectory(cls, track: Trajectory) -> TrackSeries:
        samples = []
        # Group after conversion to the numeric diagnostic scale; sub-float conflicts stay missing.
        for t, rows in groupby(track.sorted_observations, key=lambda p: float(p.offset_seconds)):
            rows = tuple(rows)
            xy = _consistent((p.longitude, p.latitude) for p in rows)
            lon, lat = map(float, xy) if xy is not None else (None, None)
            values = [_consistent(getattr(p, name) for p in rows)
                      for name in ("altitude_m", "speed_mps", "heading_degrees")]
            samples.append(Sample(t, lon, lat, *(float(v) if v is not None else None for v in values)))
        return cls(samples)

    def at(self, t: float) -> Sample:
        index = bisect_left(self.times, t)
        if index < len(self.times) and abs(self.times[index] - t) <= _EPS:
            return self.samples[index]
        if index and abs(self.times[index - 1] - t) <= _EPS:
            return self.samples[index - 1]
        if 0 < index < len(self.times):
            a, b = self.samples[index - 1:index + 1]
            if b.t - a.t <= self.max_gap:
                return interpolate(a, b, t)
        return Sample(t)

    def window(self, span: Span) -> tuple[Sample, ...]:
        if span.seconds < 0 or span.start < self.span.start - _EPS or span.end > self.span.end + _EPS:
            return ()
        if span.seconds <= _EPS:
            return (self.at(span.start),)
        first = bisect_right(self.times, span.start + _EPS)
        last = bisect_left(self.times, span.end - _EPS)
        return (self.at(span.start), *self.samples[first:last], self.at(span.end))

    def facts(self, span: Span) -> WindowFacts | None:
        points = self.window(span)
        if not points:
            return None
        first, last = points[0], points[-1]
        # A window entirely inside a long gap has missing endpoints even when it is short.
        continuous = all(b.t - a.t <= self.max_gap for a, b in pairwise(points))
        xy = [p.xy for p in points]
        distance = course = turn = left = right = None
        if continuous and len(xy) > 1 and all(value is not None for value in xy):
            legs = [displacement(a, b) for a, b in pairwise(xy)]
            distance = sum(length for length, _ in legs)
            chord, bearing = displacement(xy[0], xy[-1])
            course = bearing if chord >= 2.0 else None
            headings = [heading for length, heading in legs if length >= 2.0]
            if len(headings) >= 2:
                angles = [signed_angle(b - a) for a, b in pairwise(headings)]
                left = sum(max(0, -d) for d in angles)
                right = sum(max(0, d) for d in angles)
                turn = right - left

        def measured(name):
            values = [getattr(p, name) for p in points]
            return values if continuous and None not in values else []

        height, speed = measured("height"), measured("speed")
        height_range = (min(height), max(height)) if height else None
        speed_range = (min(speed), max(speed)) if speed else None
        height_rate = (height[-1] - height[0]) / span.seconds if height and span.seconds > _EPS else None
        return WindowFacts(span, distance, course, turn, left, right, height_rate,
            speed_range, height_range, median(speed) if speed else None,
            median(height) if height else None, first, last)

    def band_intervals(self, field: str, low: float | None, high: float | None) -> tuple[Span, ...]:
        if field not in {"height", "speed"}:
            raise ValueError(f"unsupported band field: {field}")
        low = float("-inf") if low is None else low
        high = float("inf") if high is None else high
        if low > high:
            raise ValueError("band lower bound exceeds upper bound")
        spans = []
        for a, b in pairwise(self.samples):
            va, vb = getattr(a, field), getattr(b, field)
            if va is None or vb is None or b.t - a.t > self.max_gap:
                continue
            if va == vb:
                if low <= va <= high:
                    spans.append(Span(a.t, b.t))
                continue
            x, y = sorted(((low - va) / (vb - va), (high - va) / (vb - va)))
            if max(x, 0) < min(y, 1):
                spans.append(Span(a.t + max(x, 0) * (b.t - a.t),
                                  a.t + min(y, 1) * (b.t - a.t)))
        return merge_spans(spans)


def _cross(ax, ay, bx, by):
    return ax * by - ay * bx


class RegionClip:
    """Clip piecewise-linear positions to a validated planar polygon, excluding its boundary."""

    def __init__(self, region: Region):
        self.vertices = tuple((float(x), float(y)) for x, y in prepare_polygon(region).vertices)
        self.edges = tuple(zip(self.vertices, self.vertices[1:] + self.vertices[:1]))
        xs, ys = zip(*self.vertices)
        self.bounds = min(xs), min(ys), max(xs), max(ys)

    def contains(self, xy) -> bool:
        return self.location(xy) == PointLocation.INSIDE

    def location(self, xy) -> PointLocation:
        x, y = xy
        left, bottom, right, top = self.bounds
        if not left <= x <= right or not bottom <= y <= top:
            return PointLocation.OUTSIDE
        inside = False
        for (ax, ay), (bx, by) in self.edges:
            if min(ax, bx) - 1e-10 <= x <= max(ax, bx) + 1e-10 and min(ay, by) - 1e-10 <= y <= max(ay, by) + 1e-10:
                if abs(_cross(bx - ax, by - ay, x - ax, y - ay)) <= 1e-12:
                    return PointLocation.BOUNDARY
            if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
                inside = not inside
        return PointLocation.INSIDE if inside else PointLocation.OUTSIDE

    def visits(self, track: TrackSeries) -> tuple[Span, ...]:
        return merge_spans(span for a, b in pairwise(track.samples)
                           if a.xy is not None and b.xy is not None and b.t - a.t <= track.max_gap
                           for span in self._clip_leg(a, b))

    def _clip_leg(self, a: Sample, b: Sample):
        """Intersections of one supported linear leg, mapped to the original time axis."""
        left, bottom, right, top = self.bounds
        x, y = a.xy
        bx, by = b.xy
        if max(x, bx) < left or min(x, bx) > right or max(y, by) < bottom or min(y, by) > top:
            return
        dx, dy = bx - x, by - y
        cuts = {0.0, 1.0}
        for (ex, ey), (fx, fy) in self.edges:
            ux, uy = fx - ex, fy - ey
            divisor = _cross(dx, dy, ux, uy)
            if abs(divisor) < 1e-15:
                # Along a boundary, add the ends of the collinear edge before testing interiors.
                if abs(_cross(ex - x, ey - y, dx, dy)) < 1e-15 and (dx or dy):
                    values = ((ex - x) / dx, (fx - x) / dx) if abs(dx) >= abs(dy) else (
                        (ey - y) / dy, (fy - y) / dy)
                    cuts.update(v for v in values if 0 < v < 1)
                continue
            t = _cross(ex - x, ey - y, ux, uy) / divisor
            edge = _cross(ex - x, ey - y, dx, dy) / divisor
            if 0 < t < 1 and -_EPS <= edge <= 1 + _EPS:
                cuts.add(t)
        for p, q in pairwise(sorted(cuts)):
            mid = (p + q) / 2
            if self.contains((x + mid * dx, y + mid * dy)):
                yield Span(a.t + p * (b.t - a.t), a.t + q * (b.t - a.t))

    def crossing_bracket(self, track: TrackSeries, time: float, entering: bool) -> Span | None:
        index = bisect_left(track.times, time)
        if index == 0 or index == len(track.times):
            return None
        before, after = track.samples[index - 1:index + 1]
        if abs(after.t - time) <= _EPS:
            if index + 1 == len(track.times):
                return None
            after = track.samples[index + 1]
        neighborhood = min(time - before.t, after.t - time)
        if neighborhood <= _EPS:
            return None
        delta = min(0.05, neighborhood / 4)
        left, right = track.at(time - delta), track.at(time + delta)
        if left.xy is None or right.xy is None:
            return None
        if self.contains(left.xy) == (not entering) and self.contains(right.xy) == entering:
            return Span(before.t, after.t)
        return None
