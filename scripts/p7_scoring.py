"""Score one coherent chain without requiring every optional query constraint."""
from __future__ import annotations

from datetime import timedelta
from functools import lru_cache
from itertools import islice

from p1_retrieval import check_relation, common_span
from p5_candidates import _window_distance

NODE_WEIGHTS = {"region": 3, "band": 2}
UTC_WEIGHT = 4
RELATION_WEIGHT = 2
BEAM_WIDTH = 6
INTERVAL_SHORTLIST = 5


def _overlap(spans):
    return max(0.0, min(s.end for s in spans) - max(s.start for s in spans))


def _partial(ratio):
    return min(0.8, max(0.0, ratio))


def _near(value, low, high, tolerance):
    distance = max(low - value, value - high, 0)
    return _partial(1 - distance / tolerance)


def _record(key, value, weight, observed):
    status = "满足" if value == 1 else "部分" if value > 0 else "不满足"
    return {"id": key, "status": status, "value": round(value, 6), "weight": weight, "observed": observed}


def _node(key, spec, span):
    label, minimum, *_ = spec
    weight = NODE_WEIGHTS.get(label, 3)
    value = 0 if span is None else (1 if span.seconds >= minimum else _partial(span.seconds / minimum))
    return _record(f"E{key}", value, weight,
                   {"phase": label, "duration_s": None if span is None else round(span.seconds, 3),
                    "minimum_s": minimum})


def _relations_score(relation, chain, track, clips, facts_cache, band_cache):
    op, *args = relation
    full = check_relation(relation, chain, track, clips, facts_cache)
    if op == "direct":
        gap = chain[args[1]].start - chain[args[0]].end
        return (1 if full else _near(gap, 0, args[2], 300)), {"gap_s": round(gap, 3), "allowed_s": [0, args[2]]}
    if op == "after":
        gap = chain[args[0]].start - chain[args[1]].end
        return (1 if full else _partial(1 + gap / 120)), {"gap_s": round(gap, 3), "minimum_s": 0}
    if op == "contains":
        inner = chain[args[1]]
        shared = _overlap([chain[args[0]], inner])
        score = _partial(shared / inner.seconds) if inner.seconds else 0
        return (1 if full else score), {"overlap_s": round(shared, 3), "required_s": round(inner.seconds, 3)}
    if op == "coincide":
        seconds = _overlap([chain[k] for k in args[0]])
        score = _partial(seconds / args[1]) if args[1] else 0
        return (1 if full else score), {"overlap_s": round(seconds, 3), "minimum_s": args[1]}
    if op == "band_on":
        span = common_span([chain[k] for k in args[0]])
        if span is None:
            return 0, {"overlap_s": 0, "required_band": args[1:]}
        band = tuple(args[1:])
        if band not in band_cache:
            band_cache[band] = track.band_intervals(*band)
        seconds = sum(_overlap([part, span]) for part in band_cache[band])
        return (1 if full else _partial(seconds / span.seconds)), {
            "in_band_s": round(seconds, 3), "duration_s": round(span.seconds, 3), "required_band": args[1:]}
    if op == "boundary_offset":
        boundary, key, uses, low, high = args
        entering = boundary == "enter"
        at = chain[key].start if entering else chain[key].end
        bracket = clips[key].crossing_bracket(track, at, entering)
        if bracket is None:
            return 0, {"boundary": boundary, "observed_window_s": None, "allowed_s": [low, high]}
        origin = max(chain[k].start for k in uses)
        offsets = [bracket.start - origin, bracket.end - origin]
        midpoint = sum(offsets) / 2
        return (1 if full else _near(midpoint, low, high, 300)), {
            "boundary": boundary, "observed_window_s": [round(x, 3) for x in offsets], "allowed_s": [low, high]}
    edge_a, key_a, edge_b, key_b, low, high = args
    offset = getattr(chain[key_a], edge_a) - getattr(chain[key_b], edge_b)
    return (1 if full else _near(offset, low, high, 300)), {
        "observed_offset_s": round(offset, 3), "allowed_s": [low, high]}


def static_checks(case, utc_distance, negative_hits):
    rows = []
    if case.bounds:
        score = 1 if utc_distance == 0 else _partial(1 - utc_distance / 3600)
        rows.append(_record("UTC", score, UTC_WEIGHT, {
            "seconds_outside": round(utc_distance, 3) if utc_distance != float("inf") else None,
            "bounds": [t.isoformat() for t in case.bounds], "anchor": case.graph.get("time_anchor")}))
    for zone in case.graph.get("negative_regions", ()):
        rows.append(_record(f"避{zone}", float(zone not in negative_hits), 3,
                            {"entered": zone in negative_hits}))
    return rows


def _weighted(rows):
    return sum(row["value"] * row["weight"] for row in rows)


def upper_bound(case, choices, fixed):
    nodes = [_node(key, spec, max(choices[key], key=lambda s: s.seconds, default=None))
             for key, spec in case.events.items()]
    positive = sum(all(choices[key] for key in keys) for keys, _ in case.relations)
    total = sum(row["weight"] for row in (*fixed, *nodes)) + RELATION_WEIGHT * len(case.relations)
    return (_weighted((*fixed, *nodes)) + RELATION_WEIGHT * positive) / max(total, 1)


def _interval_proposals(spans):
    if len(spans) <= INTERVAL_SHORTLIST:
        return spans
    return tuple(dict.fromkeys((*islice(spans, INTERVAL_SHORTLIST - 2),
                               min(spans, key=lambda s: s.start), max(spans, key=lambda s: s.end))))


def score_chain(track, case, choices, clips, facts_cache, band_cache, fixed, *, exact=None, start_utc=None):
    """Keep alternatives in a small beam and score relations on one common assignment."""
    keys = sorted(case.events, key=lambda key: (len(choices[key]), key))
    index = {key: i for i, key in enumerate(keys)}
    after = {key: [] for key in keys}
    for number, (requires, relation) in enumerate(case.relations, 1):
        ordered = tuple(sorted(requires, key=index.__getitem__))
        after[ordered[-1]].append((number, ordered, relation))

    @lru_cache(maxsize=128)
    def relation_check(number, assigned):
        requires, relation = case.relations[number - 1]
        ordered = sorted(requires, key=index.__getitem__)
        if any(span is None for span in assigned):
            value, info = 0, {"missing_required_phase": True}
        else:
            value, info = _relations_score(relation, dict(zip(ordered, assigned, strict=True)), track,
                                           clips, facts_cache, band_cache)
        return _record(f"R{number}", value, RELATION_WEIGHT, {"relation": relation, **info})

    anchor = case.graph.get("time_anchor")
    dynamic = next((key for key in keys if case.events[key][0] == anchor), None) if case.bounds else None
    fixed = [row for row in fixed if row["id"] != "UTC" or dynamic is None]
    beam = [(0.0, {}, [])]
    for key in keys:
        options = (exact[key],) if exact is not None else (_interval_proposals(choices[key]) or (None,))
        expanded = []
        for _, chain, checks in beam:
            for span in options:
                assigned = {**chain, key: span}
                node = _node(key, case.events[key], span)
                relations = [relation_check(number, tuple(assigned[k] for k in requires))
                             for number, requires, _ in after[key]]
                if key == dynamic:
                    distance = (_window_distance(start_utc + timedelta(seconds=span.start), case.bounds)
                                if span is not None else float("inf"))
                    utc_evidence = next(row for row in static_checks(case, distance, ()) if row["id"] == "UTC")
                    evidence = [*checks, node, utc_evidence, *relations]
                else:
                    evidence = [*checks, node, *relations]
                expanded.append((_weighted(evidence), assigned, evidence))
        beam = sorted(expanded, key=lambda item: -item[0])[:BEAM_WIDTH]
    _, chain, checks = beam[0]
    checks = [*fixed, *checks]
    normalized = _weighted(checks) / max(1, sum(row["weight"] for row in checks))
    return normalized, {key: span for key, span in chain.items() if span is not None}, checks
