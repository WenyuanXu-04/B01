"""Count P1 candidate chains with shared events and continuous constraints (@req REQ-15)."""
from __future__ import annotations

from collections import Counter
from datetime import datetime

from b01.tools.events import PHASE_NAMES, detect_events
from b01.tools.kinematics import RegionClip, Span, TrackSeries


def common_span(spans):
    start = max(s.start for s in spans)
    end = min(s.end for s in spans)
    return Span(start, end) if start < end else None


def relation_ids(relation):
    op, *args = relation
    if op in {"direct", "after", "contains"}:
        return set(args[:2])
    if op in {"coincide", "band_on"}:
        return set(args[0])
    if op == "boundary_offset":
        return {args[1], *args[2]}
    if op == "event_offset":
        return {args[1], args[3]}
    raise ValueError(f"unknown relation {op}")


def check_relation(rel, chain, series, region_clips, facts_cache):
    op, *args = rel
    if op in {"direct", "after", "contains"}:
        a, b = [chain[k] for k in args[:2]]
        if op == "direct":
            return 0 <= b.start - a.end <= args[2]
        if op == "after":
            return a.start >= b.end
        return a.start <= b.start and b.end <= a.end
    if op in {"coincide", "band_on"}:
        span = common_span([chain[k] for k in args[0]])
        if span is None:
            return False
        if op == "coincide":
            return span.seconds >= args[1]
        if span not in facts_cache:
            facts_cache[span] = series.facts(span)
        field, low, high = args[1:]
        facts = facts_cache[span]
        observed = getattr(facts, f"{field}_range") if facts else None
        return observed is not None and (low is None or low <= observed[0]) and (high is None or observed[1] <= high)
    if op == "boundary_offset":
        boundary, key, anchors, low, high = args
        entering = boundary == "enter"
        offset = (chain[key].start if entering else chain[key].end)
        bracket = region_clips[key].crossing_bracket(series, offset, entering)
        origin = max(chain[k].start for k in anchors)
        return bracket is not None and low <= bracket.start - origin <= bracket.end - origin <= high
    edge_a, a, edge_b, b, low, high = args
    return low <= getattr(chain[a], edge_a) - getattr(chain[b], edge_b) <= high


def match_chain(series, events, relations, region_clips, facts_cache=None):
    if any(not spans for spans in events.values()):
        return False
    keys = sorted(events, key=lambda k: len(events[k]))
    constraints = [(relation_ids(rel), rel) for rel in relations]
    cache = {} if facts_cache is None else facts_cache
    chain = {}

    def visit(index):
        if index == len(keys):
            return True
        key = keys[index]
        for span in events[key]:
            chain[key] = span
            if all(key not in ids or not ids <= chain.keys() or check_relation(rel, chain, series, region_clips, cache)
                   for ids, rel in constraints) and visit(index + 1):
                return True
        chain.pop(key, None)
        return False

    return visit(0)


def duration_floor(case):
    """Only sum ordered non-overlapping chains. Concurrent events use individual bounds."""
    lengths = {key: event[1] for key, event in case["events"].items()}
    paths = dict(lengths)
    direct = [(rel[1], rel[2]) for rel in case["relations"] if rel[0] == "direct"]
    for _ in lengths:
        changed = False
        for a, b in direct:
            if paths[b] < paths[a] + lengths[b]:
                paths[b] = paths[a] + lengths[b]
                changed = True
        if not changed:
            return max(*paths.values(), case.get("min_span", 0))
    raise ValueError("direct relations form a cycle")


def prepare_cases(queries, schemas):
    cases = []
    questions = {q.identifier: q for q in queries}
    if len(schemas) != 30 or len({schema["sample_id"] for schema in schemas}) != 30:
        raise ValueError("expected 30 distinct P1 query schemas")
    for case in schemas:
        question = questions[case["sample_id"]]
        regions = {r.identifier: RegionClip(r) for r in question.regions}
        region_map = {key: regions[values[2]] for key, values in case["events"].items() if values[0] == "region"}
        event_keys = case["events"].keys()
        for relation in case["relations"]:
            if not relation_ids(relation) <= event_keys:
                raise ValueError(f"unknown event in {case['sample_id']} relation")
        for label, minimum, *_ in case["events"].values():
            if label not in PHASE_NAMES and label not in {"region", "band"} or minimum < 0:
                raise ValueError(f"invalid event {label!r} in {case['sample_id']}")
        start = [datetime.fromisoformat(t) for t in case.get("start_utc", ())]
        cases.append((case, region_map, duration_floor(case), start))
    return cases


def intersects_box(outer, inner):
    return outer[0] <= inner[2] and inner[0] <= outer[2] and outer[1] <= inner[3] and inner[1] <= outer[3]


def audit_retrieval(trajectories, queries, schemas):
    cases = prepare_cases(queries, schemas)
    report = {case["sample_id"]: {
        "schema": case, "conservative_duration_floor_s": floor,
        "duration_and_start": 0, "region_box": 0, "continuous_region": 0, "all_events_present": 0,
        "all_constraints": 0, "overlap_sensitivity": {str(s): 0 for s in case.get("overlap_sensitivity_s", ())},
    } for case, _, floor, _ in cases}
    total = 0
    for trajectory in trajectories:
        total += 1
        slots = trajectory.observations
        duration = max(point.offset_seconds for point in slots)
        eligible, regional = [], False
        for case, regions, floor, start in cases:
            if duration >= floor and (not start or start[0] <= trajectory.start_time <= start[1]):
                report[case["sample_id"]]["duration_and_start"] += 1
                eligible.append((case, regions))
                regional |= bool(regions)
        if not eligible:
            continue
        if regional:
            xs, ys = zip(*[(p.longitude, p.latitude) for p in slots])
            box = min(xs), min(ys), max(xs), max(ys)
            eligible = [(case, regions) for case, regions in eligible
                        if all(intersects_box(box, region.bounds) for region in regions.values())]
        if not eligible:
            continue
        series = TrackSeries.from_trajectory(trajectory)
        ready, requested = [], set()
        zone_cache, band_cache, facts_cache = {}, {}, {}
        for case, regions in eligible:
            counts = report[case["sample_id"]]
            counts["region_box"] += 1
            observed = {}
            for key, (label, minimum, *args) in case["events"].items():
                if label == "region":
                    clip = regions[key]
                    if clip.vertices not in zone_cache:
                        zone_cache[clip.vertices] = clip.visits(series)
                    observed[key] = [span for span in zone_cache[clip.vertices] if span.seconds >= minimum]
            if not all(observed.values()):
                continue
            counts["continuous_region"] += 1
            ready.append((case, regions, observed))
            requested.update(spec[0] for spec in case["events"].values() if spec[0] in PHASE_NAMES)
        motion = detect_events(series, requested) if requested else {}
        for case, regions, events in ready:
            counts = report[case["sample_id"]]
            for key, (label, minimum, *args) in case["events"].items():
                if label == "region":
                    continue
                if label == "band":
                    cache_key = tuple(args)
                    if cache_key not in band_cache:
                        band_cache[cache_key] = series.band_intervals(*args)
                    source = band_cache[cache_key]
                else:
                    source = motion[label]
                events[key] = [span for span in source if span.seconds >= minimum]
            if not all(events.values()):
                continue
            counts["all_events_present"] += 1
            if match_chain(series, events, case["relations"], regions, facts_cache):
                counts["all_constraints"] += 1
            for minimum in case.get("overlap_sensitivity_s", ()):
                relations = [(*r[:2], minimum) if r[0] == "coincide" else r for r in case["relations"]]
                if match_chain(series, events, relations, regions, facts_cache):
                    counts["overlap_sensitivity"][str(minimum)] += 1
    return {"tracks": total, "queries": report,
            "distribution": dict(sorted(Counter(x["all_constraints"] for x in report.values()).items())),
            "overlap_uses_continuous_intervals": True,
            "semantic_labels": "diagnostic_synthetic_validation_only_no_ranking"}
