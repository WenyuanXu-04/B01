"""Continuous regional observations with crossing and gap provenance (@req REQ-49)."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from itertools import pairwise
from statistics import median

from .geometry import BoundaryPolicy, PointLocation
from .kinematics import _EPS, RegionClip, Sample, Span, TrackSeries, merge_spans


@dataclass(frozen=True, slots=True)
class Leg:
    first: Sample
    last: Sample
    bridged: bool = False

    def xy_at(self, time):
        weight = (time - self.first.t) / (self.last.t - self.first.t)
        return tuple(a + weight * (b - a) for a, b in zip(self.first.xy, self.last.xy, strict=True))


def _one_unsampled_slot(samples, i, max_gap):
    if i == 0 or i + 2 >= len(samples):
        return False
    left = [b.t - a.t for a, b in pairwise(samples[max(0, i - 3):i + 1])
            if a.xy is not None and b.xy is not None and b.t - a.t <= max_gap]
    right = [b.t - a.t for a, b in pairwise(samples[i + 1:i + 5])
             if a.xy is not None and b.xy is not None and b.t - a.t <= max_gap]
    if not left or not right:
        return False
    short, long = sorted((median(left), median(right)))
    if long > 1.5 * short:
        return False
    cadence = median(left + right)
    width = samples[i + 1].t - samples[i].t
    return 1.5 * cadence < width <= min(2.5 * cadence, 2 * max_gap)


class RegionPath:
    """Share one supported position path across polygons. Heights and speeds stay untouched."""

    def __init__(self, track: TrackSeries, *, repair_single_gap=True, blocked_times=()):
        self.track = track
        self.legs = []
        samples = track.samples
        blocked = set(blocked_times)
        for i, (a, b) in enumerate(pairwise(samples)):
            if a.xy is None:
                continue
            if b.xy is not None:
                if b.t - a.t <= track.max_gap:
                    self.legs.append(Leg(a, b))
                elif repair_single_gap and _one_unsampled_slot(samples, i, track.max_gap):
                    self.legs.append(Leg(a, b, True))
            elif repair_single_gap and b.t not in blocked and i + 2 < len(samples):
                c = samples[i + 2]
                if c.xy is not None and max(b.t - a.t, c.t - b.t) <= track.max_gap:
                    self.legs.append(Leg(a, c, True))
        self.starts = tuple(leg.first.t for leg in self.legs)

    def surrounding(self, time):
        before = bisect_left(self.starts, time - _EPS) - 1
        after = bisect_right(self.starts, time + _EPS) - 1
        if before < 0 or after < 0:
            return None
        left, right = self.legs[before], self.legs[after]
        if left.last.t + _EPS < time or right.last.t <= time + _EPS:
            return None
        return left, right


@dataclass(frozen=True, slots=True)
class Crossing:
    time: float
    entering: bool
    bracket: Span
    uses_bridge: bool
    interpolated: bool


@dataclass(slots=True)
class RegionObservation:
    clip: EvidenceRegionClip
    path: RegionPath
    visits: tuple[Span, ...]
    contact: bool
    _crossings: dict = field(default_factory=dict)

    def crossing(self, time, entering):
        key = (time, entering)
        if key in self._crossings:
            return self._crossings[key]
        supported = self.path.surrounding(time)
        index = next((i for i, span in enumerate(self.visits)
                      if abs((span.start if entering else span.end) - time) <= _EPS), None)
        result = None
        if index is not None and supported is not None:
            left, right = supported
            span = self.visits[index]
            previous_end = self.visits[index - 1].end if index else left.first.t
            next_start = self.visits[index + 1].start if index + 1 < len(self.visits) else right.last.t
            earliest, latest = (previous_end, span.end) if entering else (span.start, next_start)
            delta = min(0.05, (time - max(left.first.t, earliest)) / 4,
                        (min(right.last.t, latest) - time) / 4)
            if delta > _EPS:
                before = self.clip.membership(left.xy_at(time - delta))
                after = self.clip.membership(right.xy_at(time + delta))
                if before is (not entering) and after is entering:
                    times = self.path.track.times
                    i = bisect_left(times, time - _EPS)
                    between_samples = i == len(times) or abs(times[i] - time) > _EPS
                    bridged = left.bridged or right.bridged
                    result = Crossing(time, entering, Span(left.first.t, right.last.t),
                                      bridged, between_samples or bridged)
        self._crossings[key] = result
        return result

    def crossings(self):
        return tuple(event for span in self.visits
                     for time, entering in ((span.start, True), (span.end, False))
                     if (event := self.crossing(time, entering)) is not None)


class EvidenceRegionClip(RegionClip):
    """Keep boundary policy explicit without changing the legacy RegionClip default."""

    def __init__(self, region, boundary=BoundaryPolicy.EXCLUDE):
        super().__init__(region)
        self.boundary = BoundaryPolicy(boundary)

    def membership(self, xy):
        location = self.location(xy)
        if location == PointLocation.BOUNDARY:
            if self.boundary == BoundaryPolicy.UNRESOLVED:
                return None
            return self.boundary == BoundaryPolicy.INCLUDE
        return location == PointLocation.INSIDE

    def contains(self, xy):
        return self.membership(xy) is True

    def observe(self, path: RegionPath):
        visits = merge_spans(span for leg in path.legs for span in self._clip_leg(leg.first, leg.last))
        contact = bool(visits) or any(p.xy is not None and self.contains(p.xy) for p in path.track.samples)
        return RegionObservation(self, path, visits, contact)


@dataclass(frozen=True, slots=True)
class CrossingWindows:
    """Adapt observed timestamps or full sample brackets to the existing relation checker."""

    observation: RegionObservation
    use_estimate: bool

    @property
    def vertices(self):
        return self.observation.clip.vertices

    def crossing_bracket(self, track, time, entering):
        crossing = self.observation.crossing(time, entering)
        if crossing is None:
            return None
        return Span(crossing.time, crossing.time) if self.use_estimate else crossing.bracket


@dataclass(frozen=True, slots=True)
class SampledWindows:
    """Counterfactual visits using only consecutive in-region sampled points."""

    visits: tuple[Span, ...]
    boundaries: dict
    contact: bool

    def crossing_bracket(self, track, time, entering):
        return self.boundaries.get((time, entering))


def sampled_windows(clip, track):
    membership = [clip.membership(point.xy) if point.xy is not None else None for point in track.samples]
    ranges = []
    boundaries = {}
    i = 0
    while i < len(membership):
        if membership[i] is not True:
            i += 1
            continue
        j = i
        while (j + 1 < len(membership) and membership[j + 1] is True
               and track.times[j + 1] - track.times[j] <= track.max_gap):
            j += 1
        first, last = track.times[i], track.times[j]
        if first < last:
            ranges.append(Span(first, last))
            if i > 0 and membership[i - 1] is False and first - track.times[i - 1] <= track.max_gap:
                boundaries[first, True] = Span(track.times[i - 1], first)
            if j + 1 < len(membership) and membership[j + 1] is False and track.times[j + 1] - last <= track.max_gap:
                boundaries[last, False] = Span(last, track.times[j + 1])
        i = j + 1
    return SampledWindows(tuple(ranges), boundaries, any(item is True for item in membership))
