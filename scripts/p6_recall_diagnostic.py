"""Run five frozen-P5 queries under isolated strict-constraint variations (@req REQ-39)."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from time import monotonic

from p5_retrieval import _save
from b01.data.readers import iter_csv_tracks, iter_questions, make_context, read_manifest
from b01.tools.kinematics import Span, TrackSeries
from p1_retrieval import check_relation, intersects_box
from p5_candidates import NAMES, _chain, _events, _window_distance, prepare

BASE = "p5_strict"
TIME = "direct_300s"
RACE_BASE = "racetrack_2_turns"
RACE = "racetrack_1_5_turns"
HEIGHT = "height_plus_minus_200m"
TURNS = {RACE_BASE: 2.0, RACE: 1.5}


def applicable(graph):
    kinds = set()
    if any(rel[0] == "direct" and rel[3] == 75 for rel in graph["relations"]):
        kinds.add(TIME)
    if any(event[0] == "racetrack" for event in graph["events"].values()):
        kinds.add(RACE)
    if any(event[:1] == ["band"] and event[2] == "height" for event in graph["events"].values()) or any(
            rel[0] == "band_on" and rel[2] == "height" for rel in graph["relations"]):
        kinds.add(HEIGHT)
    return kinds


def select_five(bundle):
    entries = [(sample, value, applicable(value["graph"])) for sample, value in bundle["queries"].items()
               if value["candidates"][-1]["tier"] == "coverage_fill"]
    entries.sort(key=lambda item: (-item[1]["tier_counts"].get("strict", 0) / len(item[1]["candidates"]), item[0]))
    selected = []

    def add(predicate, count):
        eligible = [item for item in entries if item[0] not in selected and predicate(item[1]["graph"], item[2])]
        if len(eligible) < count:
            raise ValueError("coverage-fill pool cannot cover the required diagnostic strata")
        selected.extend(item[0] for item in eligible[:count])

    add(lambda _graph, tags: {TIME, RACE, HEIGHT} <= tags, 1)
    add(lambda _graph, tags: {RACE, HEIGHT} <= tags, 2)
    add(lambda graph, tags: RACE in tags and any(event[0] == "region" for event in graph["events"].values()), 1)
    add(lambda _graph, tags: tags == {HEIGHT}, 1)
    return selected


def variant_graph(graph, arm):
    variant = deepcopy(graph)
    for rel in variant["relations"]:
        if arm == TIME and rel[0] == "direct" and rel[3] == 75:
            rel[3] = 300
        if arm == HEIGHT and rel[0] == "band_on" and rel[2] == "height":
            rel[3:5] = [None if bound is None else bound + amount for bound, amount in zip(rel[3:5], (-200, 200))]
    if arm == HEIGHT:
        for event in variant["events"].values():
            if event[0] == "band" and event[2] == "height":
                event[3:5] = [None if bound is None else bound + amount
                              for bound, amount in zip(event[3:5], (-200, 200))]
    return variant


def case_arms(question, graph):
    tags = applicable(graph)
    arms = [BASE]
    if TIME in tags:
        arms.append(TIME)
    if RACE in tags:
        arms.extend((RACE_BASE, RACE))
    if HEIGHT in tags:
        arms.append(HEIGHT)
    return {name: prepare(question, variant_graph(graph, name)) for name in arms}


def _facts(series, span, cache):
    if span not in cache:
        cache[span] = series.facts(span)
    return cache[span]


def _turn_count(series, span, cache):
    facts = _facts(series, span, cache)
    return abs(facts.turn) / 360 if facts is not None and facts.turn is not None else None


def _track_choices(case, series, events, regions, band_cache, facts_cache, track_start, arm):
    choices = {}
    for key, (label, minimum, *args) in case.events.items():
        if label == "region":
            spans = regions[args[0]]
        elif label == "band":
            band = tuple(args)
            if band not in band_cache:
                band_cache[band] = tuple(sorted(series.band_intervals(*band), key=lambda s: (-s.seconds, s.start)))
            spans = band_cache[band]
        else:
            spans = events.get(label, ())
            if case.graph.get("time_anchor") == label:
                spans = tuple(s for s in spans if not _window_distance(track_start + timedelta(seconds=s.start),
                                                                       case.bounds))
            if label == "racetrack" and arm in TURNS:
                spans = tuple(s for s in spans if (turns := _turn_count(series, s, facts_cache)) is not None
                              and turns >= TURNS[arm])
        choices[key] = tuple(s for s in spans if s.seconds >= minimum)
    return choices


def _witness(trajectory, series, baseline, case, chain, clips, facts, arm):
    events = {}
    for key, span in chain.items():
        label = case.events[key][0]
        record = {"label": NAMES[label], "start_s": span.start, "end_s": span.end, "duration_s": span.seconds}
        if label == "racetrack":
            record["turn_proxy_rounds"] = _turn_count(series, span, facts)
        if label == "band" and case.events[key][2] == "height":
            observed = _facts(series, span, facts)
            record["height_m"] = observed.height_range if observed else None
            record["original_height_bounds_m"] = baseline.events[key][3:5]
            record["test_height_bounds_m"] = case.events[key][3:5]
        events[key] = record
    checks = []
    for (ids, tested), (_, original) in zip(case.relations, baseline.relations, strict=True):
        original_met = check_relation(original, chain, series, clips, facts)
        check = {"relation": tested, "original_relation": original, "original_met_by_witness": original_met,
                 "test_met_by_witness": check_relation(tested, chain, series, clips, facts)}
        if tested[0] == "direct":
            check["observed_gap_s"] = chain[tested[2]].start - chain[tested[1]].end
        elif tested[0] == "band_on":
            start = max(chain[key].start for key in ids)
            end = min(chain[key].end for key in ids)
            measured = _facts(series, Span(start, end), facts)
            check["observed_value_range"] = getattr(measured, f"{tested[2]}_range") if measured else None
        checks.append(check)
    return {"id": trajectory.identifier, "start_utc": trajectory.start_time.isoformat(),
            "track_duration_s": series.span.seconds, "events": events, "relations": checks,
            "min_racetrack_turns_if_tested": TURNS.get(arm)}


def scan_variants(trajectories, cases, height_resolution):
    counters = {sample: {arm: Counter() for arm in arms} for sample, arms in cases.items()}
    witnesses = {sample: {arm: [] for arm in arms} for sample, arms in cases.items()}
    labels = {event[0] for arms in cases.values() for event in arms[BASE].events.values()}
    seen = set()
    for trajectory in trajectories:
        if trajectory.identifier in seen:
            raise ValueError("duplicate track while scanning diagnostic library")
        seen.add(trajectory.identifier)
        live = {sample: arms for sample, arms in cases.items() if arms[BASE].graph.get("time_anchor")
                or _window_distance(trajectory.start_time, arms[BASE].bounds) == 0}
        if not live:
            continue
        raw_span = trajectory.sorted_observations
        raw_duration = float(raw_span[-1].offset_seconds - raw_span[0].offset_seconds)
        live = {sample: arms for sample, arms in live.items() if raw_duration >= arms[BASE].duration}
        if not live:
            continue
        series = TrackSeries.from_trajectory(trajectory)
        events = _events(series, height_resolution, labels)
        coordinates = [sample.xy for sample in series.samples if sample.xy is not None]
        if coordinates:
            xs, ys = zip(*coordinates)
            box = min(xs), min(ys), max(xs), max(ys)
        else:
            box = None
        band_cache, facts_cache, clip_cache = {}, {}, {}
        for sample, arms in live.items():
            base = arms[BASE]
            anchor = base.graph.get("time_anchor")
            if anchor and not any(_window_distance(trajectory.start_time + timedelta(seconds=s.start), base.bounds) == 0
                                  for s in events.get(anchor, ())):
                continue
            region_names = {base.events[k][2] for k in base.regions} | set(base.graph.get("negative_regions", ()))
            visits = {}
            for region in region_names:
                clip = base.clips[region]
                if clip.vertices not in clip_cache:
                    clip_cache[clip.vertices] = clip.visits(series) if box and intersects_box(box, clip.bounds) else ()
                visits[region] = clip_cache[clip.vertices]
            clips = {key: base.clips[base.events[key][2]] for key in base.regions}
            negative = any(visits[name] for name in base.graph.get("negative_regions", ()))
            for arm, case in arms.items():
                counts = counters[sample][arm]
                counts["time_and_track_duration"] += 1
                if negative:
                    counts["excluded_region_rejected"] += 1
                    continue
                choices = _track_choices(case, series, events, visits, band_cache, facts_cache, trajectory.start_time, arm)
                if not all(choices.values()):
                    for key, spans in choices.items():
                        if not spans:
                            counts[f"missing_node_{key}"] += 1
                    continue
                counts["all_required_nodes_present"] += 1
                chain = _chain(series, choices, case.relations, clips, facts_cache)
                if chain is None:
                    counts["relation_mismatch"] += 1
                else:
                    counts["strict"] += 1
                    witnesses[sample][arm].append(
                        _witness(trajectory, series, base, case, chain, clips, facts_cache, arm))
        if len(seen) % 3000 == 0:
            print(f"tracks scanned: {len(seen)}", flush=True)
    return counters, witnesses, seen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("input-dir", "p5-candidates", "p1-output", "output-dir"):
        parser.add_argument(f"--{flag}", type=Path, required=True)
    args = parser.parse_args()
    source, output = args.input_dir.resolve(), args.output_dir.resolve()
    frozen_file = args.p1_output / "frozen_calibration.json"
    baseline_path = args.p5_candidates.resolve()
    if any(output.is_relative_to(path) or path.is_relative_to(output) for path in (source, baseline_path.parent)):
        parser.error("diagnostic output must be disjoint from input and baseline")
    manifest = read_manifest(source)
    context = make_context("stage2", manifest)
    raw = baseline_path.read_bytes()
    bundle = json.loads(raw)
    frozen = json.loads(frozen_file.read_text(encoding="utf-8"))
    if manifest != bundle["manifest"] or context.version != frozen["dataset"]:
        raise ValueError("P5 and P1 evidence must match the current input")
    questions = {q.identifier: q for q in iter_questions(source, context, "retrieval")}
    samples = select_five(bundle)
    cases = {sample: case_arms(questions[sample], bundle["queries"][sample]["graph"]) for sample in samples}
    output.mkdir(parents=True)
    _save(output / "selected.json", {sample: {"query": questions[sample].instruction, "top_k": questions[sample].top_k,
                                             "arms": list(cases[sample])} for sample in samples})
    started = monotonic()
    counts, witnesses, seen = scan_variants(iter_csv_tracks(source, context), cases, frozen["tolerances"]["height"]["abs"])
    if seen != set(bundle["track_ids"]) or len(seen) != 15000 or manifest != read_manifest(source):
        raise ValueError("diagnostic library differs from P5 or changed during the scan")
    report = {}
    for sample in samples:
        top_k = questions[sample].top_k
        strict = counts[sample][BASE]["strict"]
        if strict != bundle["queries"][sample]["tier_counts"].get("strict", 0):
            raise ValueError(f"diagnostic P5 strict baseline does not reproduce for {sample}")
        arms = {}
        assert_baseline = {w["id"] for w in witnesses[sample][BASE]}
        for arm, found in witnesses[sample].items():
            reference_arm = RACE_BASE if arm == RACE else BASE
            reference = {w["id"] for w in witnesses[sample][reference_arm]}
            ids = {w["id"] for w in found}
            if arm in (TIME, HEIGHT, RACE) and not reference <= ids:
                raise ValueError(f"loosening unexpectedly reduced strict matches for {sample}: {arm}")
            for witness in found:
                witness["satisfies_p5_with_some_chain"] = witness["id"] in assert_baseline
            arms[arm] = {"strict_candidates": len(ids), "reaches_top_k": len(ids) >= top_k,
                         "reference_arm": reference_arm, "added_over_reference": len(ids - reference),
                         "funnel": dict(counts[sample][arm])}
        report[sample] = {"top_k": top_k, "query": questions[sample].instruction, "arms": arms}
    totals = {}
    for arm in (TIME, RACE, HEIGHT):
        evaluated = [row["arms"][arm] for row in report.values() if arm in row["arms"]]
        totals[arm] = {"applicable_queries": len(evaluated), "queries_reaching_top_k": sum(
            item["reaches_top_k"] for item in evaluated), "strict_candidates": sum(i["strict_candidates"] for i in evaluated)}
    summary = {"dataset": context.version, "tracks": len(seen), "p5_candidates_sha256": sha256(raw).hexdigest(),
               "wall_seconds": round(monotonic() - started, 4), "queries": report, "totals": totals,
               "turn_method": "absolute_net_turn_div_360_on_existing_racetrack_candidates"}
    _save(output / "summary.json", summary)
    _save(output / "candidate_witnesses.json", witnesses)
    print(json.dumps({"totals": totals, "counts": {sample: {arm: item["strict_candidates"]
                     for arm, item in row["arms"].items()} for sample, row in report.items()},
                      "tracks": len(seen), "wall_seconds": summary["wall_seconds"]}), flush=True)


if __name__ == "__main__":
    main()
