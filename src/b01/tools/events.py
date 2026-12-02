"""Shared, observation-based phase candidates for P1 diagnostics (@req REQ-49)."""
from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from itertools import accumulate, pairwise
from math import atan2, cos, hypot, radians, sin
from statistics import mean, pstdev

from .kinematics import Span, TrackSeries, displacement, merge_spans, signed_angle

PHASE_NAMES = {
    "ground": "地面停放", "taxi": "滑行", "takeoff": "起飞",
    "enroute_climb": "航路爬升", "cruise": "巡航", "enroute_descent": "航路下降",
    "approach": "进近", "landing": "着陆",
    "orbit": "盘旋", "racetrack": "跑道形", "figure_eight": "8字形",
    "height_hold": "高度保持", "height_up": "高度上升", "height_down": "高度下降",
    "height_stair_up": "阶梯型上升", "height_stair_down": "阶梯型下降",
    "height_fluctuation": "高度波动", "speed_hold": "速度保持",
    "accelerate": "加速", "decelerate": "减速", "speed_fluctuation": "速度波动",
}
SHAPES = frozenset(("orbit", "racetrack", "figure_eight"))


def _runs(segments, minimum):
    result = defaultdict(list)
    for label, span in segments:
        if label is not None:
            result[label].append(span)
    return {label: [span for span in merge_spans(spans) if span.seconds >= minimum]
            for label, spans in result.items()}


def _slope(left, right, seconds):
    return (right - left) / seconds if left is not None and right is not None else None


def _levels(rate, limit, deadband, names):
    if rate is None:
        return None
    up, stable, down = names
    if rate >= limit:
        return up
    if rate <= -limit:
        return down
    return stable if abs(rate) <= deadband else None


def _difference(spans, exclusions):
    pieces = list(spans)
    for excluded in exclusions:
        next_pieces = []
        for span in pieces:
            overlap = span.intersection(excluded)
            if overlap is None:
                next_pieces.append(span)
                continue
            if span.start < overlap.start:
                next_pieces.append(Span(span.start, overlap.start))
            if overlap.end < span.end:
                next_pieces.append(Span(overlap.end, span.end))
        pieces = next_pieces
    return pieces


def _stair(runs, trend):
    candidates = sorted([(s, trend) for s in runs[trend]] + [(s, "hold") for s in runs["height_hold"]])
    stairs = []
    for (a, mode_a), (b, mode_b), (c, mode_c) in zip(candidates, candidates[1:], candidates[2:]):
        if (mode_a, mode_b, mode_c) == (trend, "hold", trend) and b.seconds >= 20:
            if 0 <= b.start - a.end <= 15 and 0 <= c.start - b.end <= 15:
                stairs.append(Span(a.start, c.end))
    return merge_spans(stairs)


def _oscillation(track, up, down, field, amplitude):
    changes = sorted([(s, 1) for s in up] + [(s, -1) for s in down])
    alternations = []
    for (a, sign_a), (b, sign_b), (c, sign_c) in zip(changes, changes[1:], changes[2:]):
        if sign_a != sign_b and sign_b != sign_c and 0 <= b.start - a.end <= 240 and 0 <= c.start - b.end <= 240:
            span = Span(a.start, c.end)
            facts = track.facts(span)
            limits = getattr(facts, f"{field}_range") if facts is not None else None
            if limits is not None and limits[1] - limits[0] >= amplitude:
                alternations.append(span)
    return merge_spans(alternations)


def _aerodrome_phases(track, runs):
    ground = merge_spans(runs["ground"] + runs["taxi"])
    takeoffs, approaches, landings = [], [], []
    for stopped in ground:
        for rise in runs["height_up"]:
            if not -20 <= rise.start - stopped.end <= 120:
                continue
            segment = Span(max(stopped.start, stopped.end - 90), min(rise.start + 200, rise.end))
            facts = track.facts(segment)
            if facts and None not in (facts.first.speed, facts.last.speed, facts.first.height, facts.last.height):
                if (facts.last.speed >= 38 and facts.last.speed - facts.first.speed >= 12
                        and facts.last.height - facts.first.height >= 45):
                    takeoffs.append(segment)
        for fall in runs["height_down"]:
            if not -20 <= stopped.start - fall.end <= 150:
                continue
            segment = Span(max(fall.start, fall.end - 180), min(stopped.end, stopped.start + 60))
            facts = track.facts(segment)
            if facts and None not in (facts.first.speed, facts.last.speed, facts.first.height, facts.last.height):
                if (facts.last.speed <= 30 and facts.first.speed - facts.last.speed >= 12
                        and facts.first.height - facts.last.height >= 45):
                    landings.append(segment)
                    low = facts.last.height
                    for hspan in track.band_intervals("height", low + 30, low + 1500):
                        overlap = hspan.intersection(fall)
                        if overlap is not None and overlap.seconds >= 30:
                            approaches.append(overlap)
    return takeoffs, approaches, landings


def _signed_prefix(turns, direction):
    return list(accumulate((max(0.0, direction * d) for d in turns), initial=0.0))


def _outline(points, bearing_hint):
    xy = [p.xy for p in points]
    lon0, lat0 = xy[0]
    scale = cos(radians(lat0))
    coords = [(signed_angle(lon - lon0) * scale, lat - lat0) for lon, lat in xy]
    xmid, ymid = mean(x for x, _ in coords), mean(y for _, y in coords)
    radius = [hypot(x - xmid, y - ymid) for x, y in coords]
    radius_cv = pstdev(radius) / mean(radius) if mean(radius) else float("inf")
    dx, dy = cos(bearing_hint), sin(bearing_hint)
    along = [x * dx + y * dy for x, y in coords]
    across = [-x * dy + y * dx for x, y in coords]
    sizes = [max(along) - min(along), max(across) - min(across)]
    aspect = max(sizes) / min(sizes) if min(sizes) > 0 else float("inf")
    return radius_cv, aspect


def _opposing_straights(legs, length):
    straight = []
    distance = 0.0
    course = None
    for step, heading in legs:
        if step < 3:
            continue
        if course is None:
            course = heading
        elif abs(signed_angle(heading - course)) > 14:
            if distance >= 0.15 * length:
                straight.append(course)
            course, distance = heading, 0.0
        distance += step
    if distance >= 0.15 * length:
        straight.append(course)
    return any(abs(signed_angle(a - b)) >= 145 for i, a in enumerate(straight) for b in straight[i+1:])


def _shape_windows(track, requested):
    samples, times = track.samples, track.times
    if len(samples) < 10:
        return {}
    legs = [displacement(a.xy, b.xy) if a.xy is not None and b.xy is not None else (0.0, 0.0)
            for a, b in pairwise(samples)]
    gaps = [a.xy is None or b.xy is None or b.t - a.t > track.max_gap for a, b in pairwise(samples)]
    turns = [signed_angle(b[1] - a[1]) if a[0] >= 3 and b[0] >= 3 else 0.0
             for a, b in pairwise(legs)]
    left, right = _signed_prefix(turns, -1), _signed_prefix(turns, 1)
    ds = list(accumulate((leg[0] for leg in legs), initial=0.0))
    broken = list(accumulate(gaps, initial=0))
    windows = set()
    durations = (60, 90, 120, 180, 240, 300, 420, 600, 750, 900, 1200, 1500, 1800, 2400, 3000, 3600)
    anchors = [0]
    stride = 25 if track.span.seconds <= 3600 else 60
    for i, t in enumerate(times):
        if t >= times[anchors[-1]] + stride or i == len(times) - 1:
            anchors.append(i)
    for i in anchors:
        for duration in durations:
            j = bisect_left(times, times[i] + duration)
            if j < len(times):
                windows.add((i, j))
            j = bisect_left(times, times[i] - duration)
            if j < i:
                windows.add((j, i))
    windows.add((0, len(times) - 1))
    # Evaluate longest windows first. A contained hit adds no new event evidence.
    windows = sorted(windows, key=lambda ij: times[ij[0]] - times[ij[1]])
    candidates = defaultdict(list)
    for i, j in windows:
        span = Span(times[i], times[j])
        if j - i < 9 or span.seconds < 40 or broken[i] != broken[j] or ds[j] - ds[i] < 150:
            continue
        l, r = left[j - 1] - left[i], right[j - 1] - right[i]
        if l + r < 230:
            continue
        closure, _ = displacement(samples[i].xy, samples[j].xy)
        if closure / (ds[j] - ds[i]) > 0.24:
            continue
        labels = ()
        if min(l, r) >= 220 and abs(l - r) <= 170 and "figure_eight" in requested:
            # Each lobe must be evident, with an internal return near the joint.
            joint = any(displacement(samples[i].xy, samples[k].xy)[0] <= 0.09 * (ds[j] - ds[i])
                        and min(left[k - 1] - left[i], right[k - 1] - right[i]) <= 105
                        and max(left[k - 1] - left[i], right[k - 1] - right[i]) >= 230
                        for k in range(i + (j - i) // 4, j - (j - i) // 4 + 1))
            labels = ("figure_eight",) if joint else ()
        elif max(l, r) >= 255 and min(l, r) <= 105 and requested & {"racetrack", "orbit"}:
            midpoint = samples[(i + j) // 2].xy
            lon, lat = samples[i].xy
            bearing = atan2(midpoint[1] - lat, signed_angle(midpoint[0] - lon) * cos(radians(lat)))
            radial, aspect = _outline(samples[i:j + 1], bearing)
            oval = aspect >= 1.45 and radial >= 0.12 and _opposing_straights(legs[i:j], ds[j] - ds[i])
            labels = ("racetrack",) if oval else (
                ("orbit",) if radial <= 0.27 else ())
        for label in labels:
            if label in requested and not any(e.start <= span.start and span.end <= e.end for e in candidates[label]):
                candidates[label].append(span)
    return {label: tuple(sorted(spans)) for label, spans in candidates.items()}


def detect_events(track: TrackSeries, requested=None) -> dict[str, tuple[Span, ...]]:
    """Return temporal candidates and allow simultaneous height, speed and motion labels."""
    requested = set(PHASE_NAMES) if requested is None else set(requested)
    if not requested <= PHASE_NAMES.keys():
        raise ValueError(f"unknown event types: {sorted(requested - PHASE_NAMES.keys())}")
    samples = track.samples
    ground_points = [(p.t, p.height) for p in samples if p.speed is not None and p.speed <= 3 and p.height is not None]
    ground_times = [t for t, _ in ground_points]
    flight, vertical, velocity = [], [], []
    prev_course = None
    for a, b in pairwise(samples):
        span = Span(a.t, b.t)
        if span.seconds > track.max_gap:
            prev_course = None
            continue
        h_rate = _slope(a.height, b.height, span.seconds)
        v_rate = _slope(a.speed, b.speed, span.seconds)
        vertical.append((_levels(h_rate, 0.55, 0.18, ("height_up", "height_hold", "height_down")), span))
        velocity.append((_levels(v_rate, 0.075, 0.035, ("accelerate", "speed_hold", "decelerate")), span))
        if a.xy is None or b.xy is None:
            prev_course = None
            continue
        length, course = displacement(a.xy, b.xy)
        curvature = abs(signed_angle(course - prev_course)) if prev_course is not None and length >= 3 else 0
        prev_course = course if length >= 3 else None
        if None in (a.speed, b.speed, a.height, b.height):
            continue
        if ground_points:
            index = bisect_left(ground_times, a.t)
            choices = ground_points[max(index - 1, 0):min(index + 1, len(ground_points))]
            _, reference = min(choices, key=lambda p: abs(p[0] - a.t))
            grounded = max(abs(a.height - reference), abs(b.height - reference)) <= 45 and abs(h_rate) <= 0.65
            if grounded and max(a.speed, b.speed) <= 3 and length / span.seconds <= 3:
                flight.append(("ground", span))
            elif grounded and min(a.speed, b.speed) < 30 and max(a.speed, b.speed) <= 35:
                flight.append(("taxi", span))
        if min(a.speed, b.speed) >= 60 and abs(h_rate) <= 0.35 and curvature <= 14:
            flight.append(("cruise", span))

    runs = defaultdict(list)
    runs.update(_runs(vertical, 20))
    runs.update(_runs(velocity, 20))
    runs.update(_runs(flight, 20))
    if requested & {"takeoff", "approach", "landing", "enroute_climb", "enroute_descent"}:
        takeoffs, approaches, landings = _aerodrome_phases(track, runs)
        runs.update({"takeoff": takeoffs, "approach": approaches, "landing": landings,
                     "enroute_climb": _difference(runs["height_up"], takeoffs),
                     "enroute_descent": _difference(runs["height_down"], approaches + landings)})
    if "height_stair_up" in requested:
        runs["height_stair_up"] = _stair(runs, "height_up")
    if "height_stair_down" in requested:
        runs["height_stair_down"] = _stair(runs, "height_down")
    if "height_fluctuation" in requested:
        runs["height_fluctuation"] = _oscillation(track, runs["height_up"], runs["height_down"], "height", 25)
    if "speed_fluctuation" in requested:
        runs["speed_fluctuation"] = _oscillation(track, runs["accelerate"], runs["decelerate"], "speed", 4)
    runs.update(_shape_windows(track, requested & SHAPES) if requested & SHAPES else {})
    return {label: tuple(sorted(runs[label])) for label in sorted(requested)}
