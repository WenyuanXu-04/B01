"""CPU-only counts for manually decomposed queries. No candidate ranking (@req REQ-15)."""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from itertools import accumulate, groupby
from math import atan2, cos, degrees, hypot, radians
from statistics import median

from b01.tools.geometry import PointLocation, point_location, prepare_polygon

MAX_SAMPLE_GAP_S = 120

@dataclass(frozen=True)
class Interval:
    first: int
    last: int
    next_outside: int | None = None


def boxes_intersect(a, b):
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def bounds(xs, ys):
    return min(xs), min(ys), max(xs), max(ys)


def prepare_cases(questions, cases):
    by_id = {q.identifier: q for q in questions}
    prepared = []
    for case in cases:
        query = by_id[case["sample_id"]]
        region_ids = {spec[2] for spec in case["events"].values() if spec[0] == "region"}
        regions = {}
        for region in query.regions:
            if region.identifier in region_ids:
                xs, ys = zip(*region.vertices)
                regions[region.identifier] = (prepare_polygon(region), bounds(xs, ys))
        if set(regions) != region_ids:
            raise ValueError(f"{query.identifier}: manual schema region does not match the release")
        start_window = tuple(datetime.fromisoformat(x) for x in case.get("start_window", []))
        prepared.append((case, regions, start_window))
    if not 5 <= len(prepared) <= 10 or len({case["sample_id"] for case, _, _ in prepared}) != len(prepared):
        raise ValueError("P0 requires five to ten distinct retrieval schemas")
    return prepared


def region_visits(points, times, polygon, box, include_boundary):
    visits = []
    first = None
    inside_locations = {PointLocation.INSIDE}
    if include_boundary:
        inside_locations.add(PointLocation.BOUNDARY)
    for _, group in groupby(range(len(points)), key=times.__getitem__):
        indices = list(group)
        index = indices[0]
        if first is not None and times[index] - times[index - 1] > MAX_SAMPLE_GAP_S:
            visits.append(Interval(first, index - 1))
            first = None
        states = set()
        for i in indices:
            point = points[i]
            in_box = box[0] <= point.longitude <= box[2] and box[1] <= point.latitude <= box[3]
            location = point_location(point.longitude, point.latitude, polygon) if in_box else PointLocation.OUTSIDE
            states.add(None if not include_boundary and location == PointLocation.BOUNDARY
                       else location in inside_locations)
        if states == {True} and first is None:
            first = index
        elif states != {True} and first is not None:
            visits.append(Interval(first, index - 1, index if states == {False} else None))
            first = None
    if first is not None:
        visits.append(Interval(first, len(points) - 1))
    return visits


class KinematicView:
    """Compute interval statistics once. Thresholds are exploratory diagnostics."""

    def __init__(self, points, times):
        self.points = points
        self.times = times
        self.heights = [float(p.altitude_m) if p.altitude_m is not None else None for p in points]
        self.speeds = [float(p.speed_mps) if p.speed_mps is not None else None for p in points]
        latitude = radians(float(points[0].latitude))
        self.xs = [float(p.longitude - points[0].longitude) * cos(latitude) * 111_195 for p in points]
        self.ys = [float(p.latitude - points[0].latitude) * 111_195 for p in points]
        legs = [(b - a, d - c) for a, b, c, d in zip(self.xs, self.xs[1:], self.ys, self.ys[1:])]
        self.distances = [hypot(x, y) for x, y in legs]
        headings = [degrees(atan2(y, x)) if d >= 10 else None for (x, y), d in zip(legs, self.distances)]
        self.turns = [(b - a + 180) % 360 - 180 if a is not None and b is not None else 0
                      for a, b in zip(headings, headings[1:])]
        self.distance_sum = list(accumulate(self.distances, initial=0))
        self.left_sum = list(accumulate((max(t, 0) for t in self.turns), initial=0))
        self.right_sum = list(accumulate((max(-t, 0) for t in self.turns), initial=0))
        self.straight_sum = list(accumulate((abs(t) <= 12 for t in self.turns), initial=0))
        self.gap_sum = list(accumulate((b - a > MAX_SAMPLE_GAP_S or b == a
                                       for a, b in zip(times, times[1:])), initial=0))

    def event_intervals(self, event, minimum, anchors, stride):
        """Enumerate observed windows near a duration floor and include region anchors."""
        if event == "takeoff":
            return self.takeoff_intervals()
        times = self.times
        candidates = set(anchors)
        last = float("-inf")
        for index, time in enumerate(times):
            if time >= last + stride:
                candidates.add(index)
                last = time
        windows = set()
        for index in candidates:
            for slack in (0, 60, 180, 360, 720):
                duration = minimum + slack
                end = bisect_left(times, times[index] + duration)
                if end < len(times):
                    windows.add((index, end))
                start = bisect_left(times, times[index] - duration)
                if start > 0 and times[index] - times[start] < duration:
                    start -= 1
                if start < index and times[index] - times[start] >= minimum:
                    windows.add((start, index))
        return [Interval(first, last) for first, last in sorted(windows)
                if self.matches_motion(event, first, last)]

    def matches_motion(self, event, first, last):
        if last - first < 5 or self.gap_sum[last] != self.gap_sum[first]:
            return False
        distance = self.distance_sum[last] - self.distance_sum[first]
        if distance < 500:
            return False
        chord = hypot(self.xs[last] - self.xs[first], self.ys[last] - self.ys[first])
        left = self.left_sum[last - 1] - self.left_sum[first]
        right = self.right_sum[last - 1] - self.right_sum[first]
        straight = (self.straight_sum[last - 1] - self.straight_sum[first]) / (last - first - 1)
        if event == "cruise":
            height = self.heights[first:last + 1]
            speed = self.speeds[first:last + 1]
            return (all(h is not None for h in height) and all(v is not None for v in speed)
                    and max(height) - min(height) <= 350 and median(speed) >= 60
                    and chord / distance >= 0.78 and left + right <= 105)
        if event == "figure_eight":
            return min(left, right) >= 200 and abs(left - right) <= 180 and chord / distance <= 0.35
        if event in {"racetrack", "orbit"}:
            closed_turn = 260 <= max(left, right) <= 650 and min(left, right) <= 95
            return closed_turn and chord / distance <= 0.32 and (
                straight >= 0.35 if event == "racetrack" else straight < 0.65)
        raise ValueError(f"unknown motion proxy: {event}")

    def takeoff_intervals(self):
        results = []
        for first, t in enumerate(self.times):
            last = bisect_left(self.times, t + 120)
            if last >= len(self.times):
                break
            h1, h2 = self.heights[first], self.heights[last]
            v1, v2 = self.speeds[first], self.speeds[last]
            if None not in (h1, h2, v1, v2) and self.gap_sum[last] == self.gap_sum[first]:
                if h1 <= 250 and h2 - h1 >= 120 and v1 <= 45 and v2 - v1 >= 18:
                    results.append(Interval(first, last))
        return results

    def check_relation(self, relation, chain):
        operator, key, *args = relation
        interval = chain[key]
        start, end = (self.times[i] for i in (interval.first, interval.last))
        if operator in {"band", "some_point_band"}:
            field, low, high = args
            data = self.heights if field == "height" else self.speeds
            scale = 3.6 if field == "speed_kmh" else 1
            return (all if operator == "band" else any)(
                x is not None and (low is None or low <= x * scale)
                and (high is None or x * scale <= high) for x in data[interval.first:interval.last + 1]
            )
        other = chain[args[0]]
        other_start, other_end = (self.times[i] for i in (other.first, other.last))
        if operator == "direct":
            return 0 <= other_start - end <= 75
        if operator == "overlap":
            return min(end, other_end) - max(start, other_start) >= args[1]
        if operator == "contains":
            return start <= other_start and other_end <= end
        if operator == "exit_offset":
            if interval.next_outside is None:
                return False
            # Entire observed exit bracket must be within the query window.
            outside = self.times[interval.next_outside]
            return args[1] <= end - other_start <= outside - other_start <= args[2]
        raise ValueError(f"unknown relation: {operator}")


def has_consistent_chain(view, events, relations):
    """Check whether a single assignment satisfies all selected constraints."""
    names = sorted(events, key=lambda name: len(events[name]))
    requirements = []
    for relation in relations:
        operator, name, *args = relation
        keys = {name} if operator in {"band", "some_point_band"} else {name, args[0]}
        requirements.append((keys, relation))

    def search(index, chain):
        if index == len(names):
            return True
        name = names[index]
        for interval in events[name]:
            chain[name] = interval
            if all(name not in keys or not keys <= chain.keys() or view.check_relation(rel, chain)
                   for keys, rel in requirements) and search(index + 1, chain):
                return True
        chain.pop(name, None)
        return False

    return search(0, {})


def audit_tracks(tracks, queries, cases):
    prepared = prepare_cases(queries, cases)
    report = {case["sample_id"]: {"schema": case, "duration_and_start": 0, "region_box": 0,
              "observed_region_visit": 0, "all_proxy_primary": 0, "all_proxy_sensitivity": 0,
              "has_semantic_proxy": any(spec[0] != "region" for spec in case["events"].values())}
              for case, _, _ in prepared}
    durations = []
    ids = set()
    disorder = 0
    for track in tracks:
        ids.add(track.identifier)
        raw = track.observations
        disorder += sum(a.offset_seconds > b.offset_seconds for a, b in zip(raw, raw[1:]))
        duration = max(p.offset_seconds for p in raw) - min(p.offset_seconds for p in raw)
        durations.append(float(duration))
        eligible = []
        for case, regions, start_window in prepared:
            if duration >= case["duration_lower_bound_s"] and (
                not start_window or start_window[0] <= track.start_time <= start_window[1]
            ):
                eligible.append((case, regions))
                report[case["sample_id"]]["duration_and_start"] += 1
        if not eligible:
            continue
        xs, ys = zip(*[(p.longitude, p.latitude) for p in raw])
        box = bounds(xs, ys)
        viable = [(case, regions) for case, regions in eligible
                  if all(boxes_intersect(box, spec[1]) for spec in regions.values())]
        if not viable:
            continue
        points = track.sorted_observations
        times = [float(p.offset_seconds) for p in points]
        view = None
        event_cache = {}
        visit_cache = {}
        for case, regions in viable:
            counts = report[case["sample_id"]]
            counts["region_box"] += 1
            for include, stride, col in ((False, 60, "all_proxy_primary"),
                                         (True, 30, "all_proxy_sensitivity")):
                events = {}
                anchors = set()
                for key, (event, minimum, *args) in case["events"].items():
                    if event == "region":
                        polygon, region_box = regions[args[0]]
                        cache_key = (polygon.vertices, include)
                        if cache_key not in visit_cache:
                            visit_cache[cache_key] = region_visits(points, times, polygon, region_box, include)
                        events[key] = [v for v in visit_cache[cache_key]
                                       if times[v.last] - times[v.first] >= minimum]
                        for visit in events[key]:
                            anchors.update((visit.first, visit.last))
                if not all(events.values()):
                    continue
                if not include:
                    counts["observed_region_visit"] += 1
                if view is None:
                    view = KinematicView(points, times)
                for key, (event, minimum, *_) in case["events"].items():
                    if key in events:
                        continue
                    cache_key = (event, minimum, frozenset(anchors), stride)
                    if cache_key not in event_cache:
                        event_cache[cache_key] = view.event_intervals(event, minimum, anchors, stride)
                    events[key] = event_cache[cache_key]
                if all(events.values()) and has_consistent_chain(view, events, case["relations"]):
                    counts[col] += 1
    primary = [r["all_proxy_primary"] for r in report.values()]
    return {
        "tracks": len(ids), "adjacent_timestamp_decreases": disorder,
        "track_span_seconds": {"median": median(durations),
                               "at_least_30_min": sum(x >= 1800 for x in durations),
                               "at_least_60_min": sum(x >= 3600 for x in durations)},
        "queries": report, "primary_distribution": dict(Counter(primary)),
        "policies": {"max_adjacent_gap_seconds": MAX_SAMPLE_GAP_S,
                     "primary_stride_seconds": 60, "sensitivity_stride_seconds": 30,
                     "primary_boundary": "unresolved", "sensitivity_boundary": "included",
                     "no_interpolation": True, "semantic_motion_unvalidated": True},
    }, ids
