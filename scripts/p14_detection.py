"""Cadence-aware motion evidence for the P14 diagnostic rescan (@req REQ-49)."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from itertools import accumulate, pairwise
from statistics import median

from p13_rescan import main as rescan
from b01.tools.continuous_events import _legs, merge_compatible_events
from b01.tools.event_coverage import _continuous_blocks
from b01.tools.kinematics import Span, TrackSeries, displacement, merge_spans, signed_angle
from p5_candidates import _events


MOTION_STEP_SECONDS = 5
STABILITY_CONTEXT_SECONDS = 6
STABILITY_RATES = {"height": 0.18, "speed": 0.035}


def motion_samples(track):
    """Measure per-leg rates at a consistent scale, without hiding missing observations."""
    points = track.samples
    if len(points) < 3 or median(b.t - a.t for a, b in pairwise(points)) >= MOTION_STEP_SECONDS:
        return track
    result = [points[0]]

    def complete(point):
        return None not in (point.xy, point.height, point.speed)

    for a, b in pairwise(points):
        if not complete(a) or not complete(b) or b.t - a.t > track.max_gap:
            if result[-1].t < a.t:
                result.append(a)
            result.append(b)
        elif b.t - result[-1].t >= MOTION_STEP_SECONDS:
            result.append(b)
    if result[-1].t < points[-1].t:
        result.append(points[-1])
    return TrackSeries(result, max_gap=track.max_gap)


def cruise_turn_boundaries(track, cruise):
    """End a straight cruise before an observed, sustained change of heading."""
    if not cruise:
        return ()
    legs = _legs(track)
    times, points = track.times, track.samples
    prefix = tuple(accumulate((leg[0] if leg else 0 for leg in legs), initial=0.0))
    broken = tuple(accumulate((leg is None or leg[0] < 3 for leg in legs), initial=0))
    ends = []
    for i, (left, right) in enumerate(pairwise(legs), 1):
        if left is None or right is None or abs(signed_angle(right[1] - left[1])) < 2:
            continue
        a = bisect_right(times, times[i] - 25) - 1
        b = bisect_left(times, times[i] + 25)
        if a < 0 or b >= len(times) or broken[b] != broken[a]:
            continue
        earlier = [signed_angle(leg[1] - left[1]) for leg in legs[a:i]]
        later = [signed_angle(leg[1] - left[1]) for leg in legs[i:b]]
        direction = 1 if later[-1] > 0 else -1
        if (max(map(abs, earlier)) <= 5 and 18 <= abs(later[-1]) <= 95
                and all(direction * delta >= -3 for delta in later)):
            ends.append(i - 1)  # the last complete straight leg ends before the turning sample
    recovered = set()
    for span in cruise:
        start = bisect_left(times, span.start)
        for j in ends:
            if not span.start + 90 <= times[j] < span.end or broken[j] != broken[start]:
                continue
            chord, _ = displacement(points[start].xy, points[j].xy)
            if chord >= 0.96 * (prefix[j] - prefix[start]):
                recovered.add(Span(span.start, times[j]))
    return tuple(sorted(recovered))


def observed_plateaus(track, field):
    """Confirm steady motion over neighbouring observations on both sides of a leg."""
    checked = []
    rate = STABILITY_RATES[field]
    for block in _continuous_blocks(track, (field,)):
        if block[-1].t - block[0].t < 20:
            continue
        times = [p.t for p in block]
        values = [getattr(p, field) for p in block]
        for i, (start, end) in enumerate(pairwise(times)):
            a = max(0, bisect_right(times, start - STABILITY_CONTEXT_SECONDS, 0, i + 1) - 1)
            b = min(len(times) - 1, bisect_left(times, end + STABILITY_CONTEXT_SECONDS, i + 1))
            local = values[a:b + 1]
            if max(local) - min(local) <= rate * (times[b] - times[a]):
                checked.append(Span(start, end))
    return tuple(span for span in merge_spans(checked) if span.seconds >= 20)


def detect(track, resolution, requested):
    motion = motion_samples(track)
    events = merge_compatible_events(motion, _events(motion, resolution, requested), resolution)
    for field, label in (("height", "height_hold"), ("speed", "speed_hold")):
        if label in requested:
            stable = observed_plateaus(track, field)
            events[label] = tuple(sorted(set(events[label]) | set(stable),
                                         key=lambda span: (-span.seconds, span.start, span.end)))
    if "cruise" in requested:
        cruise = events["cruise"]
        events["cruise"] = tuple(sorted(set(cruise) | set(cruise_turn_boundaries(motion, cruise)),
                                        key=lambda span: (-span.seconds, span.start, span.end)))
    return events


if __name__ == "__main__":
    rescan(event_detector=detect)
