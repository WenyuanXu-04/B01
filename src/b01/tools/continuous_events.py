"""Recover maximal, observation-compatible event intervals for retrieval (@req REQ-50)."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from itertools import pairwise
from math import atan2, cos, radians
from statistics import median

from .event_coverage import _continuous_blocks
from .events import _difference, _opposing_straights, _outline
from .kinematics import Span, displacement, signed_angle

FLAT_RATE_MPS = 0.35
FLAT_RANGE_M = 65.0
STRAIGHT_HEADING_DEG = 22.0
MIN_CRUISE_SPEED_MPS = 60.0
VERTICAL_RATE_MPS = 0.55
VERTICAL_BRIDGE_SECONDS = 90.0
TURN_SIGN_DEG = 4.0
TURN_REVERSAL_DEG = 12.0
TURN_STRAIGHT_SECONDS = 180.0
MIN_PHASE_SECONDS = 20.0
LOW_CRUISE_SPEED_MPS = 40.0
HEIGHT_BIN_SECONDS = 60
MAX_EXCURSION_GAP_SECONDS = 300


def _low_speed_cruise(track, baseline, height_resolution):
    """Require sustained altitude and chord/path agreement at slower flight speeds."""
    transitions = {span.start for label in ("orbit", "racetrack", "figure_eight")
                   for span in baseline.get(label, ())}
    threshold = max(100.0, 4 * height_resolution)
    results = set()
    for block in _continuous_blocks(track, ("xy", "height", "speed")):
        if block[-1].t - block[0].t < 180 or min(p.speed for p in block) >= MIN_CRUISE_SPEED_MPS:
            continue
        times = [p.t for p in block]
        path = [0.0]
        low = [0]
        for a, b in pairwise(block):
            path.append(path[-1] + displacement(a.xy, b.xy)[0])
            low.append(low[-1] + (b.speed < LOW_CRUISE_SPEED_MPS - 5))
        previous_end = float("-inf")
        for end, stop in enumerate(block):
            if end == 0 or (stop.t - previous_end < 30 and stop.t not in transitions and end != len(block) - 1):
                continue
            previous_end = stop.t
            for duration in (180, 300, 600):
                start = bisect_right(times, stop.t - duration, 0, end) - 1
                if start < 0 or low[end] != low[start] or block[start].speed < LOW_CRUISE_SPEED_MPS - 5:
                    continue
                first = block[start]
                elapsed = stop.t - first.t
                chord, _ = displacement(first.xy, stop.xy)
                if chord < max(0.94 * (path[end] - path[start]), 30 * elapsed):
                    continue
                heights = [point.height for point in block[start:end + 1]]
                if max(heights) - min(heights) > threshold:
                    continue
                speeds = [point.speed for point in block[start:end + 1]]
                if (LOW_CRUISE_SPEED_MPS <= median(speeds) < MIN_CRUISE_SPEED_MPS
                        and abs(stop.height - first.height) <= max(30.0, 0.12 * elapsed)):
                    results.add(Span(first.t, stop.t))
    excluded = (*baseline.get("ground", ()), *baseline.get("taxi", ()))
    return {s for s in results if not any((hit := s.intersection(g)) is not None and hit.seconds > 0 for g in excluded)}


def _height_excursions(bins, amplitude):
    pivot = peak = bins[0]
    sign = 0
    for point in bins[1:]:
        delta = point[1] - peak[1]
        if not sign:
            if abs(delta) >= amplitude:
                sign = 1 if delta > 0 else -1
                peak = point
        elif sign * delta > 0:
            peak = point
        elif sign * delta <= -amplitude:
            yield Span(pivot[0], peak[0]), sign
            pivot, peak, sign = peak, point, -sign
    if sign:
        yield Span(pivot[0], peak[0]), sign


def _sustained_height_fluctuation(track, height_resolution):
    """Corroborate sustained variation with repeated excursions in sampled windows."""
    windows = set()
    amplitude = max(25.0, 4 * height_resolution)
    for block in _continuous_blocks(track, ("height",)):
        if block[-1].t - block[0].t < 240:
            continue
        buckets = defaultdict(list)
        for point in block:
            buckets[int((point.t - block[0].t) // HEIGHT_BIN_SECONDS)].append(point)
        bins = [(median(p.t for p in points), median(p.height for p in points)) for points in buckets.values()]
        chain = []
        for span, sign in _height_excursions(bins, amplitude):
            if span.seconds > MAX_EXCURSION_GAP_SECONDS:
                chain.clear()
                continue
            if chain and (span.start > chain[-1][0].end or sign == chain[-1][1]):
                chain.clear()
            chain.append((span, sign))
            if len(chain) < 3:
                continue
            # Use observed turning points as boundary alternatives for compound queries.
            for first, _ in chain[:-2]:
                if span.end - first.start >= 240:
                    windows.add(Span(first.start, span.end))
    return windows


def _legs(track):
    return [(displacement(a.xy, b.xy) if a.xy is not None and b.xy is not None
             and b.t - a.t <= track.max_gap else None) for a, b in pairwise(track.samples)]


def _level_straights(track, legs, height_resolution):
    start = None
    low = high = reference = length = 0.0
    spans = []
    points = track.samples
    maximum_range = max(FLAT_RANGE_M, 4 * height_resolution)

    def finish(end):
        if start is None or points[end].t - points[start].t < MIN_PHASE_SECONDS or not length:
            return
        chord, _ = displacement(points[start].xy, points[end].xy)
        if chord >= 0.90 * length:
            spans.append(Span(points[start].t, points[end].t))

    for index, (a, b) in enumerate(pairwise(points)):
        leg = legs[index]
        if (leg is None or leg[0] < 3 or None in (a.height, b.height, a.speed, b.speed)
                or min(a.speed, b.speed) < MIN_CRUISE_SPEED_MPS
                or abs(b.height - a.height) > max(height_resolution, FLAT_RATE_MPS * (b.t - a.t))):
            finish(index)
            start = None
            continue
        distance, bearing = leg
        next_low, next_high = min(a.height, b.height), max(a.height, b.height)
        if start is not None and (abs(signed_angle(bearing - reference)) > STRAIGHT_HEADING_DEG
                or max(high, next_high) - min(low, next_low) > maximum_range):
            finish(index)
            start = None
        if start is None:
            start, low, high, reference, length = index, next_low, next_high, bearing, distance
        else:
            low, high, length = min(low, next_low), max(high, next_high), length + distance
    finish(len(points) - 1)
    return spans


def _monotonic(track, direction, height_resolution):
    spans = []
    start = last_motion = None
    peak = 0.0

    def finish():
        if start is None or last_motion.t - start.t < MIN_PHASE_SECONDS:
            return
        duration = last_motion.t - start.t
        if direction * (last_motion.height - start.height) >= 0.35 * duration:
            spans.append(Span(start.t, last_motion.t))

    for a, b in pairwise(track.samples):
        seconds = b.t - a.t
        if seconds > track.max_gap or a.height is None or b.height is None:
            finish()
            start = None
            continue
        delta = direction * (b.height - a.height)
        strong = delta >= VERTICAL_RATE_MPS * seconds
        reversed_motion = delta < -height_resolution or (start is not None
            and direction * b.height < peak - 2 * height_resolution)
        if start is not None and (reversed_motion or a.t - last_motion.t > VERTICAL_BRIDGE_SECONDS):
            finish()
            start = None
        if strong:
            if start is None:
                start, peak = a, direction * b.height
            last_motion = b
        if start is not None:
            peak = max(peak, direction * b.height)
    finish()
    return spans


def _turn_chains(track, legs, baseline):
    points = track.samples
    spans = {"orbit": [], "racetrack": []}
    start = last = None
    sign = 0
    rotation = 0.0

    def finish():
        if start is None or last - start < 9 or abs(rotation) < 255:
            return
        segment = legs[start:last]
        length = sum(distance for distance, _ in segment)
        if length < 150 or points[last].t - points[start].t < 40:
            return
        chord, _ = displacement(points[start].xy, points[last].xy)
        if chord > 0.24 * length:
            return
        span = Span(points[start].t, points[last].t)
        middle = points[(start + last) // 2]
        lon, lat = points[start].xy
        direction = atan2(middle.latitude - lat, signed_angle(middle.longitude - lon) * cos(radians(lat)))
        radial, aspect = _outline(points[start:last + 1], direction)
        # Existing shape evidence can corroborate a local lap when opposing straight legs
        # account for a smaller share of the full multi-lap interval.
        race_witness = any(span.start <= item.start and item.end <= span.end
                           for item in baseline.get("racetrack", ()))
        orbit_witness = any(span.start <= item.start and item.end <= span.end
                            for item in baseline.get("orbit", ()))
        if (aspect >= 1.45 and radial >= 0.12 and
                (race_witness or _opposing_straights(segment, length))):
            spans["racetrack"].append(span)
        elif radial <= 0.27 and (aspect < 1.45 or orbit_witness):
            spans["orbit"].append(span)

    for index, (left, right) in enumerate(pairwise(legs)):
        if left is None or right is None or min(left[0], right[0]) < 3:
            finish()
            start = None
            continue
        turn = signed_angle(right[1] - left[1])
        if abs(turn) < TURN_SIGN_DEG:
            continue
        direction = 1 if turn > 0 else -1
        if start is not None and direction != sign and abs(turn) < TURN_REVERSAL_DEG:
            rotation += turn
            continue
        if start is not None and (direction != sign or points[index + 1].t - points[last - 1].t > TURN_STRAIGHT_SECONDS):
            finish()
            start = None
        if start is None:
            start, sign, rotation = index, direction, 0.0
        last = index + 2
        rotation += turn
    finish()
    return spans


def _racetrack_onsets(track, legs, detected):
    """Recover a preceding observed turn that leads into an established race pattern."""
    extensions = set()
    for span in detected:
        final = bisect_left(track.times, span.start)
        first = max(1, bisect_left(track.times, span.start - TURN_STRAIGHT_SECONDS))
        run_start = run_end = None
        sign = total = 0
        for index in range(first, final):
            left, right = legs[index - 1:index + 1]
            if left is None or right is None or min(left[0], right[0]) < 3:
                run_start = run_end = None
                sign = total = 0
                continue
            delta = signed_angle(right[1] - left[1])
            if abs(delta) < TURN_SIGN_DEG:
                continue
            trend = 1 if delta > 0 else -1
            if sign and trend != sign and abs(delta) < TURN_REVERSAL_DEG:
                continue
            if trend != sign or track.times[index] - run_end > 45:
                run_start, total, sign = track.times[index], 0, trend
            run_end = track.times[index + 1]
            total += abs(delta)
        if run_start is None or total < 90 or span.start - run_end > 60:
            continue
        joined = Span(run_start, span.end)
        facts = track.facts(joined)
        if facts and facts.distance and abs(facts.turn or 0) >= 255:
            chord, _ = displacement(facts.first.xy, facts.last.xy)
            if chord <= 0.35 * facts.distance:
                extensions.add(joined)
    return extensions


def _maximal(original, recovered):
    # Older detected windows may share an end while proposing different onsets.
    # Only a raw-compatible new interval may replace one of those hypotheses.
    candidates = sorted(set(recovered), key=lambda span: (span.start, -span.end))
    result = []
    for span in candidates:
        if not result or span.end > result[-1].end:
            result.append(span)
    preserved = {span for span in original if not any(verified.start <= span.start and span.end <= verified.end
                                                      for verified in result)}
    return tuple(sorted(set(result) | preserved, key=lambda span: (-span.seconds, span.start, span.end)))


def merge_compatible_events(track, baseline, height_resolution):
    """Extend each phase using raw compatibility and retain non-subsumed detections."""
    legs = _legs(track)
    level = _level_straights(track, legs, height_resolution)
    up = _monotonic(track, 1, height_resolution)
    down = _monotonic(track, -1, height_resolution)
    additions = {**_turn_chains(track, legs, baseline),
                 "cruise": level, "height_hold": level, "height_up": up, "height_down": down,
                 "enroute_climb": _difference(up, baseline.get("takeoff", ())),
                 "enroute_descent": _difference(down, (*baseline.get("approach", ()), *baseline.get("landing", ())))}
    events = {**baseline, **{label: _maximal(baseline.get(label, ()), spans)
                            for label, spans in additions.items()}}
    recovered = {
        "cruise": _low_speed_cruise(track, events, height_resolution),
        "height_fluctuation": _sustained_height_fluctuation(track, height_resolution),
        "racetrack": _racetrack_onsets(track, legs, events["racetrack"]),
    }
    for label, spans in recovered.items():
        events[label] = tuple(sorted(set(events.get(label, ())) | spans,
                                     key=lambda span: (-span.seconds, span.start, span.end)))
    return events
