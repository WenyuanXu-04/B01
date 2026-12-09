"""Replay strict evidence, diagnose ten zero queries and count three isolated relaxations."""
from __future__ import annotations

import argparse
from bisect import insort
from collections import Counter
import json
from pathlib import Path
from random import Random
import sys
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from b01.data.readers import iter_csv_tracks, iter_questions, make_context, read_manifest
from b01.tools.continuous_events import merge_compatible_events
from b01.tools.kinematics import TrackSeries
from p5_candidates import _events, prepare
from p5_retrieval import _save
from p7_retrieval import _choices, _track_clock, observed_visits, strict_chain
from p12_distances import audit_row, chain_misses, classification, nearest_chain

GROUPS = {"duration_090": ("duration", 0.9), "direct_150": ("direct", 1.5), "overlap_080": ("coincide", 0.8)}
SEED = 20261203


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def relax(case, operation, factor):
    """Change one family of existing bounds while keeping query geometry intact."""
    graph = case.graph
    if operation == "duration":
        graph = {**graph, "events": {key: [label, minimum * factor, *args]
                                    for key, (label, minimum, *args) in graph["events"].items()}}
        if "min_span" in graph:
            graph["min_span"] *= factor
    else:
        graph = {**graph, "relations": [[*rel[:-1], rel[-1] * factor] if rel[0] == operation else rel
                                       for rel in graph["relations"]]}
    return prepare(case.question, graph) if graph != case.graph else None


def _bounds(track):
    xy = [point.xy for point in track.samples if point.xy is not None]
    if not xy:
        return None
    xs, ys = zip(*xy)
    return min(xs), min(ys), max(xs), max(ys)


def _collect(trajectories, cases, selected, resolution):
    requested = {spec[0] for case in cases for spec in case.events.values()}
    variants = {case.question.identifier: {name: altered for name, (op, scale) in GROUPS.items()
                                           if (altered := relax(case, op, scale)) is not None} for case in cases}
    gap_near = {case.question.identifier: relax(case, "direct", 1.2) for case in cases}
    floors = {case.question.identifier: min([case.duration, *(v.duration for v in variants[case.question.identifier].values())])
              for case in cases}
    near_pools = {key: [] for key in selected}
    strict = {case.question.identifier: [] for case in cases}
    new = {case.question.identifier: {name: [] for name in GROUPS} for case in cases}
    tracks = set()
    for trajectory in trajectories:
        track_id = trajectory.identifier
        if track_id in tracks:
            raise ValueError("duplicate trajectory")
        tracks.add(track_id)
        track = TrackSeries.from_trajectory(trajectory)
        box = _bounds(track)
        merged = None
        zones, bands, facts, crossings = {}, {}, {}, {}
        for case in cases:
            sample = case.question.identifier
            diagnose = sample in near_pools
            if not diagnose and track.span.seconds < floors[sample]:
                continue
            required = {case.events[key][2] for key in case.regions}
            excluded = set(case.graph.get("negative_regions", ()))
            visited = {}
            for name in required | excluded:
                clip = case.clips[name]
                if clip.vertices not in zones:
                    zones[clip.vertices] = observed_visits(track, clip, box)
                visited[name] = zones[clip.vertices]
            unavoidable = any(not visited[name] for name in required) or any(visited[name] for name in excluded)
            if unavoidable and not diagnose:
                continue
            if merged is None:
                merged = merge_compatible_events(track, _events(track, resolution, requested), resolution)
            local = {key: case.clips[case.events[key][2]] for key in case.regions}
            choices = _choices(track, case, merged, visited, bands)
            clock = _track_clock(trajectory, merged, case)
            can_match = (not unavoidable and all(choices.values()) and clock == 0)
            exact = None
            if can_match and track.span.seconds >= case.duration:
                exact = strict_chain(trajectory, track, case, choices, local, set(), clock, facts)
                if exact is not None:
                    strict[sample].append(track_id)
            if exact is None and can_match:
                for name, option in variants[sample].items():
                    if track.span.seconds < option.duration:
                        continue
                    chain = strict_chain(trajectory, track, option, choices, local, set(), clock, facts)
                    if chain is None:
                        continue
                    misses = chain_misses(trajectory, track, case, chain, visited, local, facts, crossings)
                    if name == "direct_150" and classification(misses) != "near":
                        near = strict_chain(trajectory, track, gap_near[sample], choices, local, set(), clock, facts)
                        if near is not None:
                            chain = near
                            misses = chain_misses(trajectory, track, case, chain, visited, local, facts, crossings)
                    if not misses:
                        raise AssertionError("relaxed hit already satisfies all original constraints")
                    new[sample][name].append(audit_row(track_id, chain, misses))
            if diagnose:
                pool = near_pools[sample]
                cutoff = pool[-1][0][:-1] if len(pool) == 5 else None
                result = nearest_chain(trajectory, track, case, choices, visited, local, facts, crossings, cutoff)
                if result is not None:
                    score, chain, misses = result
                    order = (*score, track_id)
                    if len(pool) < 5 or order < pool[-1][0]:
                        insort(pool, (order, audit_row(track_id, chain, misses)), key=lambda entry: entry[0])
                        del pool[5:]
        if len(tracks) % 1000 == 0:
            print(f"tracks scanned: {len(tracks)}", flush=True)
    return tracks, strict, new, {key: [item for _, item in pool] for key, pool in near_pools.items()}


def _totals(strict, new, cases):
    info = {}
    for name in GROUPS:
        counts = {sample: len(strict[sample]) + len(records[name]) for sample, records in new.items()}
        picks = [row for record in new.values() for row in record[name]]
        classes = Counter(row["class"] for row in picks)
        info[name] = {"new_candidates": len(picks), "new_near": classes["near"], "new_by_class": classes,
                      "zero_to_nonzero": [key for key, n in counts.items() if not strict[key] and n],
                      "cross_10": [key for key, n in counts.items() if len(strict[key]) < 10 <= n],
                      "cross_top_k": [key for key, n in counts.items()
                                      if len(strict[key]) < cases[key].question.top_k <= n],
                      "below_10_after": sum(n < 10 for n in counts.values())}
    return info


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    p8 = ROOT / "outputs/p8_20261202/retrieval_scan"
    bundle = _read(p8 / "shortlists.json")
    resolution = _read(p8 / "strict_report.json")["height_resolution_m"]
    baseline = _read(ROOT / "outputs/p11_20261203/retrieval_scan.json")
    manifest = read_manifest(args.input_dir)
    context = make_context("stage2", manifest)
    if manifest != bundle["manifest"] or context.version != baseline["dataset"]:
        raise ValueError("P12 requires the exact P11 release")
    cases = {question.identifier: prepare(question, baseline["by_query"][question.identifier]["graph"])
             for question in iter_questions(args.input_dir, context, "retrieval")}
    if len(cases) != 100:
        raise ValueError("expected 100 queries")
    zeros = sorted(sample for sample, row in baseline["by_query"].items() if row["after"] == 0)
    selected = sorted(Random(SEED).sample(zeros, 10))
    start = monotonic()
    tracks, strict, new, nearest = _collect(iter_csv_tracks(args.input_dir, context), list(cases.values()),
                                           selected, resolution)
    if tracks != set(bundle["track_ids"]) or any(len(ids) != baseline["by_query"][sample]["after"]
                                                  for sample, ids in strict.items()):
        raise ValueError("P12 strict baseline or library differs from P11")
    if any(len(rows) != 5 for rows in nearest.values()):
        raise ValueError("each selected query needs five distinct audited trajectories")
    classes = Counter(row["class"] for rows in nearest.values() for row in rows)
    counts = _totals(strict, new, cases)
    result = {"dataset": context.version, "tracks": len(tracks), "queries": len(cases),
              "seed": SEED, "zero_queries": len(zeros), "sample": selected, "sample_classes": classes,
              "variants": counts, "elapsed_seconds": round(monotonic() - start, 2),
              "nearest": nearest, "strict_ids": strict, "added_by_query": new}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    _save(args.output, result)
    print(json.dumps({key: value for key, value in result.items()
                      if key not in ("nearest", "strict_ids", "added_by_query")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
