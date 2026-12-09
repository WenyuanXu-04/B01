"""Isolate event, geometry and temporal constraints in the frozen P8 zero-hit queries (@req REQ-39)."""
from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import Counter
from dataclasses import asdict
from itertools import product
import json
from pathlib import Path
import sys
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from b01.data.readers import iter_csv_tracks, iter_questions, make_context, read_manifest
from b01.tools.continuous_events import merge_compatible_events
from b01.tools.kinematics import TrackSeries
from p0_audit import write_json
from p1_retrieval import check_relation, common_span
from p5_candidates import _chain, _events, prepare
from p7_retrieval import _choices, observed_visits


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _relation_pass(track, eligible, clips, relation, cache):
    keys, rule = relation
    if rule[0] == "direct":
        _, before, after, maximum = rule
        starts = sorted(span.start for span in eligible[after])
        return any((i := bisect_left(starts, span.end)) < len(starts)
                   and starts[i] - span.end <= maximum for span in eligible[before])
    return any(check_relation(rule, dict(zip(keys, spans, strict=True)), track, clips, cache)
               for spans in product(*(eligible[key] for key in keys)))


def _span_options(choices, case):
    return {key: tuple(span for span in spans if span.seconds >= case.events[key][1]
                      and (case.events[key][0] != "region" or span.seconds > 0))
            for key, spans in choices.items()}


def _prepare_variant(case):
    """Literal source corrections for the two graph mismatches found in this diagnostic."""
    graph = case.graph
    title = case.question.instruction
    if ("复杂机动结束前1分钟至结束后1分钟" in title and
            graph["events"].get("e1", [None])[0] == "complex_motion"):
        return prepare(case.question, {**graph, "relations": [
            *graph["relations"], ["event_offset", "start", "e3", "end", "e1", -60, 60]]})
    if ("该停留与航路巡航重叠时长至少5分钟" in title and
            graph["events"].get("e2", [None])[0] == "complex_motion"):
        return prepare(case.question, {**graph, "relations": [
            ["direct", "e1", "e2", 75], ["coincide", ["r1", "e1"], 300],
            ["boundary_offset", "exit", "r1", ["e1"], 180, 540]]})
    return None


def _inspect(track, choices, eligible, clips, case, witness_ids):
    facts = {}
    stages = {key: [asdict(span) for span in spans[:8]] for key, spans in choices.items()}
    full = track.facts(track.span)
    pairs = {}
    for idx, (_, rule) in enumerate(case.relations, 1):
        op, *args = rule
        if op == "direct":
            gaps = sorted({round(b.start - a.end, 3) for a, b in product(eligible[args[0]], eligible[args[1]])},
                          key=lambda gap: max(0, -gap, gap - args[2]))
            pairs[f"R{idx}"] = {"closest_gaps_s": gaps[:6], "allowed_s": [0, args[2]]}
        elif op in {"coincide", "band_on", "boundary_offset"}:
            keys = args[0] if op in {"coincide", "band_on"} else [args[1], *args[2]]
            combinations = product(*(eligible[key] for key in keys))
            best, ranges, offsets = 0, [], []
            for spans in combinations:
                if op == "boundary_offset":
                    enter = args[0] == "enter"
                    origin = max(s.start for s in spans[1:])
                    bracket = clips[args[1]].crossing_bracket(track, spans[0].start if enter else spans[0].end, enter)
                    if bracket is not None:
                        offsets.append([round(bracket.start - origin, 3), round(bracket.end - origin, 3)])
                elif (span := common_span(spans)) is not None:
                    best = max(best, span.seconds)
                    if op == "band_on":
                        if span not in facts:
                            facts[span] = track.facts(span)
                        if facts[span] and (limits := getattr(facts[span], args[1] + "_range")) is not None:
                            ranges.append(limits)
            if offsets:
                offsets.sort(key=lambda br: max(0, args[-2] - br[0], br[1] - args[-1]))
            pairs[f"R{idx}"] = {"maximum_overlap_s": round(best, 3), "observed_ranges": ranges[:6],
                                "closest_offset_brackets_s": offsets[:6]}
    return {"track_id": witness_ids, "duration_s": track.span.seconds, "phase_windows": stages,
            "track_height_range": full.height_range if full else None, "track_speed_range": full.speed_range if full else None,
            "relations": pairs}


def _result(case):
    return {"query": case.question.instruction, "graph": case.graph, "duration_floor_s": case.duration,
            "definitions": {"duration": ["duration", case.duration],
                            **{f"contact_{key}": ["contact", spec[2]] for key, spec in case.events.items() if key in case.regions},
                            **{f"E{key}": list(spec) for key, spec in case.events.items()},
                            **{f"R{i}": rule for i, (_, rule) in enumerate(case.relations, 1)}},
            "independent": Counter(), "ordered_funnel": Counter(), "event_present": Counter(),
            "strict_recovered_without": Counter(), "eligible_witnesses": []}


def _verify_track(track, case, result, choices, clips, *, detail, track_id):
    eligible = _span_options(choices, case)
    facts = {}
    gates = {"duration": track.span.seconds >= case.duration,
             **{f"contact_{key}": bool(choices[key]) for key in case.regions}}
    checks = {**gates, **{f"E{key}": bool(spans) for key, spans in eligible.items()},
              **{f"R{i}": _relation_pass(track, eligible, clips, relation, facts)
                 for i, relation in enumerate(case.relations, 1)}}
    result["independent"].update(key for key, ok in checks.items() if ok)
    result["event_present"].update(f"E{key}" for key, value in choices.items() if value)
    if all(checks.values()) and _chain(track, eligible, case.relations, clips, facts) is not None:
        result["strict"] = result.get("strict", 0) + 1
    failed = [key for key, ok in checks.items() if not ok]
    if all(gates.values()) or len(failed) <= 1:
        for key in checks:
            if any(not ok for name, ok in gates.items() if name != key):
                continue
            nodes = {event: choices[event] if "E" + event == key else spans for event, spans in eligible.items()}
            relations = [rel for i, rel in enumerate(case.relations, 1) if f"R{i}" != key]
            if _chain(track, nodes, relations, clips, facts) is not None:
                result["strict_recovered_without"][key] += 1
    passed = True
    prefix = []
    for key, ok in checks.items():
        passed = passed and ok
        if not passed:
            break
        if key.startswith("R"):
            prefix.append(case.relations[int(key[1:]) - 1])
            if _chain(track, eligible, prefix, clips, facts) is None:
                break
        result["ordered_funnel"][key] += 1
    if detail or all(gates.values()):
        result["eligible_witnesses"].append({**_inspect(track, choices, eligible, clips, case, track_id),
            "all_necessary_gates": all(gates.values()), "passed": [key for key, ok in checks.items() if ok]})


def scan(trajectories, targets, variants, resolution, requested, detail_ids):
    results = {case.question.identifier: _result(case) for case in targets}
    comparisons = {case.question.identifier: _result(case) for case in variants}
    total = 0
    for trajectory in trajectories:
        total += 1
        track = TrackSeries.from_trajectory(trajectory)
        xy = [point.xy for point in track.samples if point.xy is not None]
        box = None
        if xy:
            xs, ys = zip(*xy, strict=True)
            box = (min(xs), min(ys), max(xs), max(ys))
        events = merge_compatible_events(track, _events(track, resolution, requested), resolution)
        band_cache, zone_cache = {}, {}
        for case, results_map in [(case, results) for case in targets] + [(case, comparisons) for case in variants]:
            sample = case.question.identifier
            visits = {}
            for zone, clip in case.clips.items():
                if clip.vertices not in zone_cache:
                    zone_cache[clip.vertices] = observed_visits(track, clip, box)
                visits[zone] = zone_cache[clip.vertices]
            local_clips = {key: case.clips[case.events[key][2]] for key in case.regions}
            choices = _choices(track, case, events, visits, band_cache)
            _verify_track(track, case, results_map[sample], choices, local_clips,
                          detail=trajectory.identifier in detail_ids[sample], track_id=trajectory.identifier)
        if total % 1000 == 0:
            print(f"Scanned {total} tracks", flush=True)
    for result in (*results.values(), *comparisons.values()):
        for key in result["definitions"]:
            for name in ("independent", "ordered_funnel", "strict_recovered_without"):
                result[name].setdefault(key, 0)
        result.setdefault("strict", 0)
    return results, comparisons, total


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    manifest = read_manifest(args.input_dir)
    context = make_context("stage2", manifest)
    p8 = ROOT / "outputs/p8_20261202/retrieval_scan"
    reference = read(p8 / "strict_report.json")
    shortlist = read(p8 / "shortlists.json")
    if shortlist["manifest"] != manifest:
        raise ValueError("require the exact P8 release")
    questions = {q.identifier: q for q in iter_questions(args.input_dir, context, "retrieval")}
    wanted = [row["sample_id"] for row in read(ROOT / "outputs/p9_20261203/task2_ranking.json")["rows"]
              if row["category"] == "fill" and row["full_library_strict"] == 0]
    targets = [prepare(questions[i], shortlist["queries"][i]["graph"]) for i in wanted]
    if len(targets) != 11 or any(case.bounds or case.graph.get("negative_regions") for case in targets):
        raise ValueError("expect the unanchored P9 zero-result cohort")
    variants = [corrected for case in targets if (corrected := _prepare_variant(case)) is not None]
    requested = {event[0] for q in shortlist["queries"].values() for event in q["graph"]["events"].values()}
    detail_ids = {key: {item["id"] for item in shortlist["queries"][key]["candidates"][:3]} for key in wanted}
    started = monotonic()
    results, corrected, total = scan(iter_csv_tracks(args.input_dir, context), targets, variants,
                                     reference["height_resolution_m"], requested, detail_ids)
    if total != 15000 or any(result["strict"] != reference["queries"][key]["p7_strict"]
                             or sum(x["all_necessary_gates"] for x in result["eligible_witnesses"])
                             != reference["queries"][key]["necessary_pool"] for key, result in results.items()):
        raise ValueError("diagnostic diverged from P8 strict or necessary counts")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    write_json(args.output, {"dataset": context.version, "tracks": total, "questions": results,
                             "literal_graph_variants": corrected, "elapsed_seconds": round(monotonic() - started, 2)})


if __name__ == "__main__":
    main()
