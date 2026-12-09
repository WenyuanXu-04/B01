"""Quantify violations on one coherent trajectory assignment (@req REQ-39)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from p1_retrieval import common_span
from p5_candidates import _window_distance


@dataclass(frozen=True, slots=True)
class Miss:
    key: str
    kind: str
    gap: float | None
    scale: float
    unit: str
    observed: object
    required: object
    reason: str = ""

    @property
    def relative(self):
        return self.gap / self.scale if self.gap is not None else None

    def record(self):
        return {"id": self.key, "type": self.kind, "missing": self.gap is None,
                "gap": None if self.gap is None else round(self.gap, 6), "unit": self.unit,
                "relative": None if self.relative is None else round(self.relative, 6),
                "observed": self.observed, "required": self.required, "reason": self.reason}


def key_for(misses):
    distances = [miss.relative for miss in misses if miss.gap is not None]
    return (len(misses), len(misses) - len(distances), max(distances, default=0), sum(distances))


def duration_miss(key, kind, span, minimum, *, needs_duration=False):
    if span is None or (needs_duration and span <= 0):
        return Miss(key, kind, None, 1, "s", span, minimum, "未检出可用区间")
    if span < minimum:
        return Miss(key, kind, minimum - span, minimum, "s", span, minimum)
    return None


def clock_miss(moment, bounds):
    if not bounds:
        return None
    width = max(1, (bounds[1] - bounds[0]).total_seconds())
    required = [time.isoformat() for time in bounds]
    if moment is None:
        return Miss("UTC", "utc", None, width, "s", None, required, "缺时间锚点")
    if (distance := _window_distance(moment, bounds)) > 0:
        return Miss("UTC", "utc", distance, width, "s", moment.isoformat(), required)
    return None


def static_misses(track, case, visited, start):
    misses = [duration_miss("D", "track_duration", track.span.seconds, case.duration)]
    if not case.graph.get("time_anchor"):
        misses.append(clock_miss(start, case.bounds))
    for zone in case.graph.get("negative_regions", ()):
        if visited[zone]:
            misses.append(Miss("avoid:" + zone, "avoid_region", 1, 1, "", True, False, "进入排除区域"))
    return [item for item in misses if item is not None]


def _range_miss(key, op, a, b, low, high, unit):
    gap = max(0, low - a if low is not None else 0, b - high if high is not None else 0)
    if gap <= 0:
        return None
    width = (high - low if low is not None and high is not None
             else abs(low if low is not None else high))
    return Miss(key, op, gap, max(1e-6, width), unit, [a, b], [low, high])


def relation_miss(key, requires, rule, chain, track, clips, facts, crossings):
    op, *args = rule
    if missing := [node for node in sorted(requires) if node in chain and chain[node] is None]:
        return Miss(key, op, None, 1, "s", None, rule, f"缺事件区间 {','.join(missing)}")
    if op == "direct":
        before, after, maximum = args
        gap = chain[after].start - chain[before].end
        return _range_miss(key, op, gap, gap, 0, maximum, "s")
    if op == "after":
        a, b = (chain[node] for node in args)
        gap = a.start - b.end
        return Miss(key, op, -gap, max(1, min(a.seconds, b.seconds)), "s", gap, 0) if gap < 0 else None
    if op == "contains":
        outer, inner = (chain[node] for node in args)
        if outer.start <= inner.start and inner.end <= outer.end:
            return None
        inside = common_span((outer, inner))
        uncovered = inner.seconds - (inside.seconds if inside else 0)
        return Miss(key, op, uncovered, max(1, inner.seconds), "s",
                    {"outer": [outer.start, outer.end], "inner": [inner.start, inner.end],
                     "head_outside_s": max(0, outer.start - inner.start),
                     "tail_outside_s": max(0, inner.end - outer.end)}, inner.seconds)
    if op in ("coincide", "band_on"):
        window = common_span([chain[node] for node in args[0]])
        if op == "coincide":
            minimum = args[1]
            if window is None and minimum == 0:
                return Miss(key, op, None, 1, "s", 0, ">0", "没有同时覆盖的观测窗")
            return duration_miss(key, op, window.seconds if window else 0, minimum)
        field, low, high = args[1:]
        unit = "m" if field == "height" else "m/s"
        if window is None:
            return Miss(key, op, None, 1, unit, None, [low, high], "没有同时覆盖的观测窗")
        if window not in facts:
            facts[window] = track.facts(window)
        limits = getattr(facts[window], field + "_range", None)
        if limits is None:
            return Miss(key, op, None, 1, unit, None, [low, high], "窗口缺相应观测")
        return _range_miss(key, op, *limits, low, high, unit)
    if op == "boundary_offset":
        direction, node, anchors, low, high = args
        entering = direction == "enter"
        span = chain[node]
        at = span.start if entering else span.end
        clip = clips[node]
        cache_key = (clip.vertices, at, entering)
        if cache_key not in crossings:
            crossings[cache_key] = clip.crossing_bracket(track, at, entering)
        bracket = crossings[cache_key]
        if bracket is None:
            return Miss(key, op, None, max(1, high - low), "s", None, [low, high], "缺跨界采样夹逼")
        origin = max(chain[node].start for node in anchors)
        return _range_miss(key, op, bracket.start - origin, bracket.end - origin, low, high, "s")
    edge_a, node_a, edge_b, node_b, low, high = args
    offset = getattr(chain[node_a], edge_a) - getattr(chain[node_b], edge_b)
    return _range_miss(key, op, offset, offset, low, high, "s")


def chain_misses(trajectory, track, case, chain, visited, clips, facts, crossings):
    misses = static_misses(track, case, visited, trajectory.start_time)
    anchor = case.graph.get("time_anchor")
    for key, (label, minimum, *_) in case.events.items():
        span = chain[key]
        if miss := duration_miss("E" + key, label, span.seconds if span else None, minimum,
                                 needs_duration=label == "region"):
            misses.append(miss)
        if label == anchor and case.bounds:
            moment = trajectory.start_time + timedelta(seconds=span.start) if span else None
            if miss := clock_miss(moment, case.bounds):
                misses.append(miss)
    for number, (requires, rule) in enumerate(case.relations, 1):
        if miss := relation_miss(f"R{number}", requires, rule, chain, track, clips, facts, crossings):
            misses.append(miss)
    return misses


def nearest_chain(trajectory, track, case, choices, visited, clips, facts, crossings, cutoff=None):
    """Search all observed interval choices with objective bounds and reuse partial checks."""
    fixed = static_misses(track, case, visited, trajectory.start_time)
    missing = {key for key, spans in choices.items() if not spans}
    keys = sorted(choices, key=lambda key: (len(choices[key]), key))
    index = {key: i for i, key in enumerate(keys)}
    after = [[] for _ in keys]
    for number, (requires, rule) in enumerate(case.relations, 1):
        key = f"R{number}"
        if requires & missing:
            fixed.append(relation_miss(key, requires, rule, dict.fromkeys(requires & missing, None),
                                       track, clips, facts, crossings))
            continue
        after[max(index[key] for key in requires)].append((key, requires, rule))
    anchor = case.graph.get("time_anchor")
    options = []
    for key in keys:
        label, minimum, *_ = case.events[key]
        proposals = []
        for span in choices[key] or (None,):
            checks = [duration_miss("E" + key, label, span.seconds if span else None, minimum,
                                    needs_duration=label == "region")]
            if label == anchor and case.bounds:
                moment = trajectory.start_time + timedelta(seconds=span.start) if span else None
                checks.append(clock_miss(moment, case.bounds))
            proposals.append((span, tuple(miss for miss in checks if miss is not None)))
        options.append(sorted(proposals, key=lambda proposal: key_for(proposal[1])))
    force_counts = [0] * (len(keys) + 1)
    for i in range(len(keys) - 1, -1, -1):
        force_counts[i] = force_counts[i+1] + len(options[i][0][1])
    best = None
    search_limit = cutoff
    chain = {}
    cache = {}

    def visit(i, misses):
        nonlocal best, search_limit
        if search_limit is not None and len(misses) + force_counts[i] > search_limit[0]:
            return
        if i == len(keys):
            score = key_for(misses)
            if search_limit is None or score < search_limit or best is None and score == search_limit:
                best = (score, dict(chain), misses)
                search_limit = score
            return
        for span, node_misses in options[i]:
            if search_limit is not None and len(misses) + len(node_misses) + force_counts[i+1] > search_limit[0]:
                break
            chain[keys[i]] = span
            extra = []
            for key, requires, rule in after[i]:
                cache_key = (key, *(chain[node] for node in sorted(requires)))
                if cache_key not in cache:
                    cache[cache_key] = relation_miss(key, requires, rule, chain, track, clips, facts, crossings)
                if (miss := cache[cache_key]) is not None:
                    extra.append(miss)
            visit(i + 1, (*misses, *node_misses, *extra))
    visit(0, tuple(fixed))
    return best


def classification(misses):
    if not misses:
        return "strict"
    if all(miss.relative is not None and miss.relative <= 0.2 + 1e-9 for miss in misses):
        return "near"
    if any(miss.gap is None for miss in misses):
        return "missing_evidence"
    return "large_deficit"


def audit_row(track_id, chain, misses):
    return {"track_id": track_id, "chain": {key: [span.start, span.end] if span else None
                                           for key, span in chain.items()},
            "class": classification(misses), "ranking_key": key_for(misses),
            "gaps": [miss.record() for miss in misses]}
