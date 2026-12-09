"""P10 phase observations and sample-bounded sequence evidence (@req REQ-50)."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import asdict
from itertools import combinations, pairwise
import re

from b01.tools.continuous_events import _legs, _level_straights, _turn_chains
from b01.tools.event_timeline import fields_for
from b01.tools.kinematics import Span, displacement, signed_angle
from p2_assertions import ORDER, PHASES, _parallel_windows, _sequence_groups, _strong, check_sequence, encode

labels = {**PHASES, "直线飞行": "straight_level", "往返巡航": "out_and_back"}
SEQUENCE_ORDER = re.compile(ORDER.pattern + r"|转换为|转变为|切换为")
SHORT_SEQUENCE = re.compile(r"→|—|阶段\s*\d+[：:]|先.+(?:随后|然后|最后)|之后|转换为")


def observations(track, baseline, additions, resolution):
    legs = _legs(track)
    straight = _level_straights(track, legs, resolution)
    race = set(baseline.get("racetrack", ())) | set(additions.get("racetrack", ()))
    race.update(_turn_chains(track, legs, baseline)["racetrack"])
    # A distinct, adjacent outbound/return pair can establish a reversal without a closed lap.
    for outbound, inbound in pairwise(straight):
        if not 0 <= inbound.start - outbound.end <= 180:
            continue
        a, b, c, d = (track.at(t).xy for t in (outbound.start, outbound.end, inbound.start, inbound.end))
        if None in (a, b, c, d):
            continue
        length_a, bearing_a = displacement(a, b)
        length_b, bearing_b = displacement(c, d)
        length = min(length_a, length_b)
        joined = Span(outbound.start, inbound.end)
        if (length >= 150 and abs(signed_angle(bearing_b - bearing_a)) >= 145
                and displacement(b, c)[0] <= length / 3 and displacement(a, d)[0] <= length / 2
                and track.facts(joined).distance is not None):
            race.add(joined)
    return {**additions, "straight_level": straight, "out_and_back": sorted(race)}


def parse_sequence(text):
    return _sequence_groups(text, labels, order=SEQUENCE_ORDER)


def _sample_transition(track, left, right):
    if right.start >= left.end:
        return True
    # The end and onset can overlap inside one observed interval. Probable phases
    # with substantial shared duration should never be turned into an ordering.
    start = bisect_right(track.times, right.start) - 1
    end = bisect_left(track.times, left.end)
    return (left.start < right.start < left.end < right.end
            and start >= 0 and end == start + 1
            and left.end - right.start <= min(track.max_gap, left.seconds / 4, right.seconds / 4))


def _observed_alternatives(timeline, labels, visits):
    alternatives = None
    for label in dict.fromkeys(labels):
        spans = {event.span for event in _strong(timeline.candidates(label, visits))}
        if alternatives is None:
            alternatives = spans
        else:
            alternatives = {intersection for old in alternatives for span in spans
                            if (intersection := old.intersection(span)) is not None and intersection.seconds > 0}
    return sorted(alternatives or ())


def _ordered_witness(track, alternatives, groups):
    reachable = [(span,) for span in alternatives[0]]
    for index, spans in enumerate(alternatives[1:], 1):
        next_chains = []
        for span in spans:
            valid = (chain for chain in reachable if _sample_transition(track, chain[-1], span)
                     and (groups[index] != groups[index - 1] or chain[-1].end < span.start))
            if (chain := min(valid, key=lambda option: option[-1].end, default=None)) is not None:
                next_chains.append((*chain, span))
        reachable = next_chains
    return min(reachable, key=lambda chain: chain[-1].end, default=())


def verify_sequence(timeline, text, groups, visits=None):
    initial = check_sequence(timeline, text, groups, visits)
    if initial["status"] != "unknown" or visits == () or any(None in group for group in groups):
        return initial
    alternatives = [_observed_alternatives(timeline, group, visits) for group in groups]
    fields = {field for group in groups for label in group for field in fields_for(label)}
    if all(alternatives) and (witness := _ordered_witness(timeline.track, alternatives, groups)):
        return encode("phase_sequence", text, "supported", mode="sequence", phase_groups=groups,
                      actual=[asdict(span) for span in witness], boundary_policy="separate_observed_hypotheses")
    if len(text) > 110 or not SHORT_SEQUENCE.search(text) or (visits is not None and len(visits) != 1):
        return initial
    scope = timeline.track.span if visits is None else visits[0]
    if timeline.coverage(scope, sorted(fields)) < 0.95:
        return initial
    windows = [_parallel_windows(timeline, group, visits) for group in groups]
    # Only positive, disjoint observations in the reverse order can refute a pair.
    # A stage not detected, or an overlapping possible occurrence, stays unknown.
    for (i, before), (j, after) in combinations(enumerate(windows), 2):
        if (not before or not after or set(groups[i]) & set(groups[j])
                or max(s.end for s in after) > min(s.start for s in before)):
            continue
        possible_before = [event for label in groups[i] for event in timeline.candidates(label, visits)]
        possible_after = [event for label in groups[j] for event in timeline.candidates(label, visits)]
        if any(event.confidence < 0.8 for event in possible_before + possible_after):
            continue
        return encode("phase_sequence", text, "contradicted", mode="sequence", phase_groups=groups,
                      actual=[[asdict(s) for s in spans] for spans in (before, after)],
                      reversed_group_indices=[i, j], coverage=round(timeline.coverage(scope, sorted(fields)), 4))
    return initial
