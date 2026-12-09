"""Scan the track library with the P1 graph relations and progressive relaxation (@req REQ-39)."""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

from b01.tools.event_coverage import recover_events
from b01.tools.events import PHASE_NAMES, detect_events
from b01.tools.kinematics import RegionClip, Span, TrackSeries
from p1_retrieval import check_relation, duration_floor, intersects_box, relation_ids

TIERS = ("strict", "timing", "duration", "region_overlap", "coverage_fill")
TIME_RELATIONS = frozenset(("direct", "after", "boundary_offset", "event_offset"))
NAMES = {**PHASE_NAMES, "band": "数值区间", "region": "区域停留", "complex_motion": "其他复杂机动",
         "speed_stair_up": "阶梯加速", "speed_stair_down": "阶梯减速", "slow_motion": "低速"}


@dataclass(slots=True)
class Case:
    question: object
    graph: dict
    clips: dict
    events: dict
    regions: set
    relations: list
    layers: tuple
    bounds: tuple
    duration: float


def prepare(question, graph):
    clips = {region.identifier: RegionClip(region) for region in question.regions}
    events = graph["events"]
    regions = {key for key, event in events.items() if event[0] == "region"}
    relations = [(relation_ids(rel), rel) for rel in graph["relations"]]
    if any(not keys <= events.keys() for keys, _ in relations):
        raise ValueError("graph relation names an undefined event")
    if any(name not in clips for name in [events[key][2] for key in regions]
           + list(graph.get("negative_regions", ()))):
        raise ValueError("graph names an undefined region")
    if any(label not in NAMES or minimum < 0 for label, minimum, *_ in events.values()):
        raise ValueError("graph contains an invalid event type or duration")
    layers = []
    for tier in range(4):
        active = events.keys() - regions if tier >= 3 else events.keys()
        rules = []
        for args, rel in relations:
            if not args <= active or (tier >= 1 and rel[0] in TIME_RELATIONS):
                continue
            rules.append((args, [*rel[:2], 0] if tier >= 2 and rel[0] == "coincide" else rel))
        layers.append((active, rules))
    bounds = tuple(datetime.fromisoformat(t) for t in graph.get("start_utc", ()))
    floor = duration_floor(graph) if events else 0
    return Case(question, graph, clips, events, regions, relations, tuple(layers), bounds, floor)


def _chain(series, choices, rules, clips, facts_cache, *, relation_check=check_relation):
    if any(not spans for spans in choices.values()):
        return None
    keys = sorted(choices, key=lambda k: (len(choices[k]), k))
    by_key = {key: [(ids, rel) for ids, rel in rules if key in ids] for key in keys}
    found = {}

    def visit(index):
        if index == len(keys):
            return True
        key = keys[index]
        for span in choices[key]:
            found[key] = span
            if all(not ids <= found.keys() or relation_check(rel, found, series, clips, facts_cache)
                   for ids, rel in by_key[key]) and visit(index + 1):
                return True
        found.pop(key, None)
        return False

    return found if visit(0) else None


def _window_distance(moment, bounds):
    if not bounds:
        return 0.0
    return max(0.0, (bounds[0] - moment).total_seconds(), (moment - bounds[1]).total_seconds())


def _stair_speed(events, trend):
    runs = sorted([(s, True) for s in events[trend]] + [(s, False) for s in events["speed_hold"]])
    return tuple(Span(a.start, c.end)
                 for (a, up), (b, hold), (c, again) in zip(runs, runs[1:], runs[2:])
                 if up and not hold and again and b.seconds >= 20
                 and 0 <= b.start - a.end <= 15 and 0 <= c.start - b.end <= 15)


def _events(series, height_resolution, requested):
    base = detect_events(series)
    extra = recover_events(series, base, height_resolution)
    observed = {label: tuple(set(spans + extra.get(label, ()))) for label, spans in base.items()}
    if "speed_stair_up" in requested:
        observed["speed_stair_up"] = _stair_speed(observed, "accelerate")
    if "speed_stair_down" in requested:
        observed["speed_stair_down"] = _stair_speed(observed, "decelerate")
    if "slow_motion" in requested:
        observed["slow_motion"] = series.band_intervals("speed", 0, 20)
    return {label: tuple(sorted(spans, key=lambda s: (-s.seconds, s.start, s.end)))
            for label, spans in observed.items()}


def _candidate(series, case, choices, clips, negative, distance, facts_cache):
    best = None
    if distance == 0:
        for tier, (active, relations) in enumerate(case.layers):
            if (negative and tier < 3) or (tier == 0 and series.span.seconds < case.duration):
                continue
            observed = {key: tuple(span for span in choices[key] if tier >= 2 or span.seconds >= case.events[key][1])
                        for key in active}
            selected = _chain(series, observed, relations, clips, facts_cache)
            if selected is not None:
                best = tier, selected
                break
    if best is None:
        best = 4, {}
    tier, selected = best
    # Excluded regional nodes still expose observations in the evidence sent to the model.
    chain = {key: selected.get(key, spans[0]) for key, spans in choices.items() if spans}
    checks = {f"E{key}": key in chain and chain[key].seconds >= spec[1] for key, spec in case.events.items()}
    checks.update({f"R{i}": ids <= chain.keys() and check_relation(rel, chain, series, clips, facts_cache)
                   for i, (ids, rel) in enumerate(case.relations, 1)})
    if case.bounds:
        checks["UTC"] = distance == 0
    for zone in case.graph.get("negative_regions", ()):
        checks[f"避{zone}"] = zone not in negative
    spatial = sum(key in chain for key in case.regions)
    phases = sum(key in chain for key in case.events if key not in case.regions)
    in_window = sum(checks.values())
    proximity = distance if case.bounds else 0.0
    # Coverage completion keeps explicit UTC matches ahead of out-of-window tracks.
    quality = (tier, distance > 0, -in_window, -phases, -spatial, proximity)
    return quality, chain, checks


def _span(span):
    return [round(span.start, 1), round(span.end, 1), round(span.seconds, 1)]


def _evidence(trajectory, series, case, events, chain, visits, quality, checks):
    timeline = []
    for key, span in sorted(chain.items(), key=lambda row: (row[1].start, row[0])):
        spec = case.events[key]
        overlaps = {name: round(sum(piece.seconds for visit in spans if (piece := span.intersection(visit))), 1)
                    for name, spans in visits.items()}
        timeline.append({"event": key, "label": spec[2] if spec[0] == "region" else NAMES[spec[0]],
                         "span": _span(span), "overlap_s": overlaps})
    used = {case.events[key][0] for key in chain}
    context = [(NAMES[label], spans[0]) for label, spans in events.items()
               if spans and label not in used and label in {"cruise", "takeoff", "racetrack", "orbit", "figure_eight",
                                                             "approach", "enroute_climb", "enroute_descent", "taxi"}]
    context.sort(key=lambda item: (-item[1].seconds, item[0]))
    return {"id": trajectory.identifier, "tier": TIERS[quality[0]], "start": trajectory.start_time.isoformat(),
            "track_span": _span(series.span), "timeline": timeline,
            "region_visits": {name: {"count": len(spans), "seconds": round(sum(s.seconds for s in spans), 1),
                                     "longest": _span(max(spans, key=lambda x: x.seconds)) if spans else None}
                              for name, spans in visits.items()},
            "other_phases": [[name, *_span(span)] for name, span in context[:4]],
            "satisfied": [key for key, met in checks.items() if met],
            "unmet": [key for key, met in checks.items() if not met]}


def scan(trajectories, cases, height_resolution):
    """Bound storage to top_k evidence per query while counting every track's best tier."""
    retained = {case.question.identifier: [] for case in cases}
    counts = {case.question.identifier: Counter() for case in cases}
    requested = {spec[0] for case in cases for spec in case.events.values()}
    ids = set()
    for trajectory in trajectories:
        if trajectory.identifier in ids:
            raise ValueError("duplicate trajectory identifier")
        ids.add(trajectory.identifier)
        series = TrackSeries.from_trajectory(trajectory)
        events = _events(series, height_resolution, requested)
        coordinates = [sample.xy for sample in series.samples if sample.xy is not None]
        if coordinates:
            xs, ys = zip(*coordinates)
            box = min(xs), min(ys), max(xs), max(ys)
        else:
            box = None
        zone_cache, band_cache, facts_cache = {}, {}, {}
        for case in cases:
            pool = retained[case.question.identifier]
            anchor = case.graph.get("time_anchor")
            distance = (_window_distance(trajectory.start_time, case.bounds) if not anchor else min(
                (_window_distance(trajectory.start_time + timedelta(seconds=span.start), case.bounds)
                 for span in events.get(anchor, ())), default=float("inf")))
            if distance and len(pool) >= case.question.top_k and pool[-1][0][0] < 4:
                counts[case.question.identifier]["coverage_fill"] += 1
                continue
            visits = {}
            active_regions = {case.events[key][2] for key in case.regions} | set(case.graph.get("negative_regions", ()))
            for name in active_regions:
                clip = case.clips[name]
                if clip.vertices not in zone_cache:
                    zone_cache[clip.vertices] = (clip.visits(series)
                        if box and intersects_box(box, clip.bounds) else ())
                visits[name] = zone_cache[clip.vertices]
            local_clips = {key: case.clips[case.events[key][2]] for key in case.regions}
            choices = {}
            for key, (label, _minimum, *parameters) in case.events.items():
                if label == "region":
                    choices[key] = visits[parameters[0]]
                elif label == "band":
                    band = tuple(parameters)
                    if band not in band_cache:
                        band_cache[band] = tuple(sorted(series.band_intervals(*band),
                                                       key=lambda s: (-s.seconds, s.start)))
                    choices[key] = band_cache[band]
                else:
                    source = events.get(label, ())
                    choices[key] = tuple(span for span in source if not _window_distance(
                        trajectory.start_time + timedelta(seconds=span.start), case.bounds)
                    ) if anchor == label and distance == 0 else source
            negative = {name for name in case.graph.get("negative_regions", ()) if visits[name]}
            quality, chain, checks = _candidate(series, case, choices, local_clips, negative, distance, facts_cache)
            counts[case.question.identifier][TIERS[quality[0]]] += 1
            rank = (*quality, trajectory.identifier)
            position = bisect_left(pool, rank, key=lambda value: value[0])
            if position < case.question.top_k:
                evidence = _evidence(trajectory, series, case, events, chain, visits, quality, checks)
                pool.insert(position, (rank, evidence))
                del pool[case.question.top_k:]
        if len(ids) % 3000 == 0:
            print(f"tracks scanned: {len(ids)}", flush=True)
    if any(len(retained[case.question.identifier]) != case.question.top_k for case in cases):
        raise ValueError("library does not cover a requested top_k")
    return {case.question.identifier: {"graph": case.graph, "tier_counts": dict(counts[case.question.identifier]),
                                      "candidates": [value for _, value in retained[case.question.identifier]]}
            for case in cases}, ids
