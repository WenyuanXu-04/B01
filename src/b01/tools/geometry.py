"""Exact observed-point region facts for simple planar longitude/latitude rings.

This is not a geodesic distance or continuous-motion model. It produces no
semantic classes, question answers, estimated entry instants or dwell times.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from fractions import Fraction

from b01.data.schemas import Region, Trajectory
from .temporal import TimeWindow, group_observations

ExactNumber = Decimal | Fraction | int | str
Coordinate = tuple[Fraction, Fraction]


class GeometryError(ValueError):
    """Input is invalid or unsupported under the declared planar model."""


class PointLocation(str, Enum):
    """Keep boundary separate from interior and exterior."""
    INSIDE = "inside"
    OUTSIDE = "outside"
    BOUNDARY = "boundary"


class BoundaryPolicy(str, Enum):
    """Caller policy, not a claim about the competition's official convention."""
    UNRESOLVED = "unresolved"
    INCLUDE = "include"
    EXCLUDE = "exclude"


def _fraction(value: ExactNumber) -> Fraction:
    """Convert exact values without accepting implicit binary floating point."""
    if isinstance(value, bool) or not isinstance(value, (Decimal, Fraction, int, str)):
        raise TypeError("coordinate requires an exact number, not float/bool")
    try:
        return Fraction(value)
    except (ValueError, OverflowError, ZeroDivisionError) as exc:
        raise GeometryError("invalid or nonfinite coordinate") from exc


def _coordinate(longitude: ExactNumber, latitude: ExactNumber) -> Coordinate:
    """Validate coordinate order/ranges before exact plane calculations."""
    x, y = _fraction(longitude), _fraction(latitude)
    if not -180 <= x <= 180 or not -90 <= y <= 90:
        raise GeometryError("longitude/latitude outside global bounds")
    return x, y


def _cross(a: Coordinate, b: Coordinate, c: Coordinate) -> Fraction:
    """Return the exact orientation determinant."""
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment(a: Coordinate, b: Coordinate, p: Coordinate) -> bool:
    """Include both segment endpoints without a numerical epsilon."""
    return (_cross(a, b, p) == 0 and min(a[0], b[0]) <= p[0] <= max(a[0], b[0])
            and min(a[1], b[1]) <= p[1] <= max(a[1], b[1]))


def _intersects(a: Coordinate, b: Coordinate, c: Coordinate, d: Coordinate) -> bool:
    """Detect proper crossings, endpoint touches and collinear overlap."""
    ab_c, ab_d, cd_a, cd_b = _cross(a, b, c), _cross(a, b, d), _cross(c, d, a), _cross(c, d, b)
    if ((ab_c > 0) != (ab_d > 0) and (cd_a > 0) != (cd_b > 0)
            and all(value != 0 for value in (ab_c, ab_d, cd_a, cd_b))):
        return True
    return (_on_segment(a, b, c) or _on_segment(a, b, d)
            or _on_segment(c, d, a) or _on_segment(c, d, b))


@dataclass(frozen=True, slots=True)
class PreparedPolygon:
    """Validated simple ring; construct with prepare_polygon."""
    identifier: str
    vertices: tuple[Coordinate, ...]
    coordinate_field: str
    model: str = "longitude_latitude_plane"


def prepare_polygon(region: Region) -> PreparedPolygon:
    """Validate a single ring, rejecting self-intersection and date-line wrapping."""
    if region.geometry_type != "多边形":
        raise GeometryError("only a single polygon ring is supported")
    vertices = tuple(_coordinate(x, y) for x, y in region.vertices)
    if len(vertices) > 1 and vertices[0] == vertices[-1]:
        vertices = vertices[:-1]
    if len(vertices) < 3 or len(set(vertices)) != len(vertices):
        raise GeometryError("polygon needs at least three distinct unrepeated vertices")
    if max(x for x, _ in vertices) - min(x for x, _ in vertices) > 180:
        raise GeometryError("antimeridian/hemisphere-spanning rings require another model")
    n = len(vertices)
    for i, current in enumerate(vertices):
        previous, following = vertices[i - 1], vertices[(i + 1) % n]
        dot = ((previous[0] - current[0]) * (following[0] - current[0])
               + (previous[1] - current[1]) * (following[1] - current[1]))
        if _cross(previous, current, following) == 0 and dot > 0:
            raise GeometryError("adjacent polygon edges overlap")
        for j in range(i + 1, n):
            if j == i + 1 or (i == 0 and j == n - 1):
                continue
            if _intersects(current, following, vertices[j], vertices[(j + 1) % n]):
                raise GeometryError("polygon ring is not simple")
    area_twice = sum(a[0] * b[1] - b[0] * a[1]
                     for a, b in zip(vertices, vertices[1:] + vertices[:1]))
    if area_twice == 0:
        raise GeometryError("polygon area is zero")
    return PreparedPolygon(region.identifier, vertices, region.coordinate_field)


def point_location(longitude: ExactNumber, latitude: ExactNumber,
                   polygon: PreparedPolygon) -> PointLocation:
    """Classify an observed coordinate with exact winding-number predicates."""
    point = _coordinate(longitude, latitude)
    winding = 0
    for a, b in zip(polygon.vertices, polygon.vertices[1:] + polygon.vertices[:1]):
        if _on_segment(a, b, point):
            return PointLocation.BOUNDARY
        if a[1] <= point[1] < b[1] and _cross(a, b, point) > 0:
            winding += 1
        elif b[1] <= point[1] < a[1] and _cross(a, b, point) < 0:
            winding -= 1
    return PointLocation.INSIDE if winding else PointLocation.OUTSIDE


def _membership(location: PointLocation, policy: BoundaryPolicy) -> bool | None:
    """Resolve a boundary only when the caller explicitly chose a policy."""
    if location == PointLocation.INSIDE:
        return True
    if location == PointLocation.OUTSIDE:
        return False
    if policy == BoundaryPolicy.UNRESOLVED:
        return None
    return policy == BoundaryPolicy.INCLUDE


@dataclass(frozen=True, slots=True)
class ObservationEvidence:
    """Trace a location fact and missing-value mask to an original observation."""
    source_row: int
    location: PointLocation
    validity_mask: tuple[bool, bool, bool]


@dataclass(frozen=True, slots=True)
class GroupMembership:
    """Aggregate only consistent same-time membership; retain uncertainty flags."""
    offset_seconds: Decimal
    membership: bool | None
    evidence: tuple[ObservationEvidence, ...]
    flags: tuple[str, ...]
    exact_duplicate_count: int


@dataclass(frozen=True, slots=True)
class SampleStateChange:
    """Different observed states at two samples, never an exact crossing event."""
    direction: str
    left_seconds: Decimal
    right_seconds: Decimal


@dataclass(frozen=True, slots=True)
class RegionFacts:
    """Observed evidence with explicit model, time window and boundary policy."""
    trajectory_key: tuple[str, str, str]
    region_id: str
    source_path: str
    source_line: int
    window: TimeWindow | None
    boundary_policy: BoundaryPolicy
    groups: tuple[GroupMembership, ...]
    state_changes: tuple[SampleStateChange, ...]

    def as_dict(self) -> dict:
        """Serialize a tool response, not an official submission or semantic label."""
        return {
            "trajectory_key": list(self.trajectory_key), "region_id": self.region_id,
            "source": {"path": self.source_path, "line": self.source_line},
            "geometry_model": "longitude_latitude_plane",
            "scope": "observed_samples_only", "interpolation": "none",
            "window": self.window.as_dict() if self.window is not None else None,
            "boundary_policy": self.boundary_policy.value,
            "no_observations": not self.groups,
            "groups": [{"offset_seconds": str(group.offset_seconds),
                "membership": group.membership, "flags": list(group.flags),
                "exact_duplicate_count": group.exact_duplicate_count,
                "evidence": [{"source_row": e.source_row, "location": e.location.value,
                              "validity_mask": list(e.validity_mask)} for e in group.evidence]}
                       for group in self.groups],
            "sample_state_changes": [{"direction": change.direction,
                "left_seconds": str(change.left_seconds), "right_seconds": str(change.right_seconds)}
                                     for change in self.state_changes],
            "continuous_entry_times": None, "continuous_dwell_seconds": None,
            "continuous_estimate_reason": "no_continuous_motion_or_interpolation_policy",
        }


def region_observation_facts(track: Trajectory, region: Region, *,
                             window: TimeWindow | None,
                             boundary_policy: BoundaryPolicy) -> RegionFacts:
    """Compute sample facts; never infer movement between missing/uncertain samples."""
    policy = BoundaryPolicy(boundary_policy)
    polygon = prepare_polygon(region)
    groups = []
    for time_group in group_observations(track.observations, window):
        evidence = tuple(ObservationEvidence(point.source_row,
            point_location(point.longitude, point.latitude, polygon), point.validity_mask)
            for point in time_group.observations)
        states = {_membership(e.location, policy) for e in evidence}
        flags = set()
        if time_group.has_conflict:
            flags.add("conflicting_observations")
        if time_group.exact_duplicate_count:
            flags.add("exact_duplicate_observations")
        if None in states:
            flags.add("unresolved_boundary")
        if len(states - {None}) > 1:
            flags.add("membership_conflict")
        membership = next(iter(states)) if len(states) == 1 and None not in states else None
        groups.append(GroupMembership(time_group.offset_seconds, membership, evidence,
                                      tuple(sorted(flags)), time_group.exact_duplicate_count))
    changes = []
    for left, right in zip(groups, groups[1:]):
        if left.membership is None or right.membership is None:
            continue
        if left.membership != right.membership:
            changes.append(SampleStateChange(
                "outside_to_inside" if right.membership else "inside_to_outside",
                left.offset_seconds, right.offset_seconds))
    return RegionFacts(track.key, region.identifier, track.source.path, track.source.line,
                       window, policy, tuple(groups), tuple(changes))
