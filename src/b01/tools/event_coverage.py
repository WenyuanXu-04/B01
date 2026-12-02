"""Supplement detector coverage with independently observable motion evidence (@req REQ-50)."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from itertools import pairwise
from statistics import median

from .events import SHAPES
from .kinematics import Span, displacement, merge_spans


def _continuous_blocks(track, fields):
    blocks = []
    first = None
    samples = track.samples
    for i, point in enumerate(samples):
        complete = all(getattr(point, field) is not None for field in fields)
        gap = i > 0 and point.t - samples[i-1].t > track.max_gap
        if first is not None and (not complete or gap):
            blocks.append(samples[first:i])
            first = None
        if complete and first is None:
            first = i
    if first is not None:
        blocks.append(samples[first:])
    return blocks


def _repeated_shapes(track, baseline):
    additions = {}
    for label in SHAPES:
        spans = sorted(baseline.get(label, ()))
        joined = []
        group = []
        envelope = None
        for span in spans:
            hit = envelope.intersection(span) if envelope else None
            if hit is None or hit.seconds < min(30.0, span.seconds / 4):
                if len(group) > 1 and envelope.seconds > max(s.seconds for s in group):
                    joined.append(envelope)
                group, envelope = [span], span
                continue
            earlier = track.facts(envelope)
            later = track.facts(span)
            expanded = Span(envelope.start, max(envelope.end, span.end))
            both = track.facts(expanded)
            consistent = label == "figure_eight" or (
                earlier.turn is not None and later.turn is not None and earlier.turn * later.turn > 0)
            if both.distance is not None and consistent:
                group.append(span)
                envelope = expanded
            else:
                if len(group) > 1 and envelope.seconds > max(s.seconds for s in group):
                    joined.append(envelope)
                group, envelope = [span], span
        if len(group) > 1 and envelope.seconds > max(s.seconds for s in group):
            joined.append(envelope)
        if joined:
            additions[label] = tuple(joined)
    return additions


def _moving_departure(track, height_resolution):
    """Recover departures with an observed flat taxi lead-in and a continuous initial climb."""
    results = []
    for block in _continuous_blocks(track, ("xy", "height", "speed")):
        for i in range(len(block) - 3):
            a, b = block[i:i+2]
            if a.speed > 15 or b.speed <= a.speed or b.speed > 35:
                continue
            if abs(b.height - a.height) > height_resolution or b.t - a.t > 45:
                continue
            stop = min(i + 8, len(block))
            for j in range(i + 3, stop):
                end = block[j]
                seconds = end.t - a.t
                if seconds > 100:
                    break
                if seconds < 20 or end.speed < 38 or end.speed - a.speed < 12 or end.height - a.height < 45:
                    continue
                rising = block[i+1:j+1]
                slopes = [(v.height - u.height) / (v.t - u.t) for u, v in pairwise(rising)]
                if len(slopes) < 2 or any(rate < 0.55 or rate > 45 for rate in slopes):
                    continue
                motion = track.facts(Span(a.t, end.t))
                chord = displacement(a.xy, end.xy)[0]
                if motion.distance and chord / motion.distance >= 0.75:
                    results.append(Span(a.t, end.t))
                    break
    return merge_spans(results)


def _sustained_motion(track):
    """Use median observations over contiguous time bins to corroborate long, noisy trends."""
    height_events = defaultdict(list)
    for block in _continuous_blocks(track, ("height",)):
        if block[-1].t - block[0].t < 360:
            continue
        bins = defaultdict(list)
        for sample in block:
            bins[int((sample.t - block[0].t) // 60)].append(sample)
        for index, middle in bins.items():
            group = [bins.get(key, ()) for key in range(index-2, index+3)]
            if any(len(bucket) < 2 or bucket[-1].t - bucket[0].t < 10 for bucket in group):
                continue
            heights = [median(p.height for p in bucket) for bucket in group]
            times = [median(p.t for p in bucket) for bucket in group]
            elapsed = times[-1] - times[0]
            rate = (heights[-1] - heights[0]) / elapsed
            if (max(heights) - min(heights)) / elapsed <= 0.18:
                label = "height_hold"
            elif rate >= 0.55 and all(b >= a for a, b in pairwise(heights)):
                label = "height_up"
            elif rate <= -0.55 and all(b <= a for a, b in pairwise(heights)):
                label = "height_down"
            else:
                continue
            lo = block[0].t + index * 60
            height_events[label].append(Span(max(lo, block[0].t), min(lo + 60, block[-1].t)))
    events = {label: tuple(span for span in merge_spans(spans) if span.seconds >= 180)
              for label, spans in height_events.items()}
    ground = [point.height for point in track.samples
              if point.height is not None and point.speed is not None and point.speed <= 12]
    cruises = []
    if ground:
        reference = median(ground)
        for plateau in events.get("height_hold", ()):
            lo, hi = plateau.start, plateau.end
            spans = []
            for index in range(int((hi - lo) // 60)):
                s = Span(lo + index * 60, lo + (index + 1) * 60)
                facts = track.facts(s)
                if facts is None or not facts.distance or None in (facts.first.xy, facts.last.xy,
                                                                   facts.speed_median, facts.turn,
                                                                   facts.height_median):
                    continue
                chord = displacement(facts.first.xy, facts.last.xy)[0]
                if (facts.height_median >= reference + 150 and facts.speed_median > 35
                        and chord / facts.distance >= 0.9 and abs(facts.turn) <= 25):
                    spans.append(s)
            cruises.extend(s for s in merge_spans(spans) if s.seconds >= 180)
    events["cruise"] = tuple(cruises)
    return events


def recover_events(track, baseline, height_resolution):
    """Return only evidence that extends the frozen detector; its candidates stay intact."""
    results = _repeated_shapes(track, baseline)
    results.update(_sustained_motion(track))
    results["takeoff"] = _moving_departure(track, height_resolution)
    return {label: tuple(span for span in spans
                        if not any(old.start <= span.start and span.end <= old.end for old in baseline.get(label, ())))
            for label, spans in results.items() if spans}
