"""Paired P11/P13 retrieval scan with counterfactual region evidence (@req REQ-39)."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path
from time import monotonic

from p13_regions import ROOT, read
from b01.data.readers import iter_csv_tracks, iter_questions, make_context, read_manifest
from b01.tools.continuous_events import merge_compatible_events
from b01.tools.geometry import BoundaryPolicy
from b01.tools.kinematics import TrackSeries
from b01.tools.region_intervals import CrossingWindows, EvidenceRegionClip, RegionObservation, RegionPath, sampled_windows
from p1_retrieval import intersects_box
from p5_candidates import _events, prepare
from p5_retrieval import _save
from p7_retrieval import _choices, _track_clock, strict_chain


def _exact(trajectory, track, case, merged, observations, clock, band, facts, *, use_estimate):
    if any(not observations[case.events[key][2]].visits for key in case.regions):
        return None
    negative = {zone for zone in case.graph.get("negative_regions", ())
                if observations[zone].contact}
    if negative:
        return None
    visits = {zone: observation.visits for zone, observation in observations.items()}
    choices = _choices(track, case, merged, visits, band)
    regions = {}
    for key in case.regions:
        observation = observations[case.events[key][2]]
        regions[key] = (CrossingWindows(observation, use_estimate)
                        if isinstance(observation, RegionObservation) else observation)
    return strict_chain(trajectory, track, case, choices, regions, set(), clock, facts)


def _new_evidence(trajectory, track, case, events, local, clock, band, facts, chain, use_estimate):
    no_bridge = RegionPath(track, repair_single_gap=False)
    clips = {zone: observation.clip for zone, observation in local.items()}
    conservative = _exact(trajectory, track, case, events, local, clock, band, facts, use_estimate=False)
    without_gap_repair = _exact(trajectory, track, case, events,
                                {zone: clip.observe(no_bridge) for zone, clip in clips.items()},
                                clock, band, facts, use_estimate=use_estimate)
    sample_only = _exact(trajectory, track, case, events,
                         {zone: sampled_windows(clip, track) for zone, clip in clips.items()},
                         clock, band, facts, use_estimate=False)
    events_used = {}
    for key in case.regions:
        zone = case.events[key][2]
        span = chain[key]
        used = local[zone]
        events_used[key] = {
            "region": zone, "stay": [span.start, span.end],
            "enter": asdict(event) if (event := used.crossing(span.start, True)) is not None else None,
            "exit": asdict(event) if (event := used.crossing(span.end, False)) is not None else None,
        }
    return {"track_id": trajectory.identifier, "chain": {key: [span.start, span.end] for key, span in chain.items()},
            "region_evidence": events_used, "uses_crossing_estimate": use_estimate,
            "requires_interpolation_vs_sample_only": sample_only is None,
            "requires_point_instead_of_bracket": conservative is None,
            "requires_single_sample_bridge": without_gap_repair is None}


def _detect(track, resolution, requested):
    return merge_compatible_events(track, _events(track, resolution, requested), resolution)


def scan(trajectories, cases, baseline, resolution, boundary, *, event_detector=None):
    detect = event_detector or _detect
    requested = {spec[0] for case in cases for spec in case.events.values()}
    geometries = {}
    specifications = []
    for case in cases:
        zones = {case.events[key][2] for key in case.regions}
        zones.update(case.graph.get("negative_regions", ()))
        mapping = {}
        for zone in sorted(zones):
            vertices = case.clips[zone].vertices
            if vertices not in geometries:
                region = next(region for region in case.question.regions if region.identifier == zone)
                geometries[vertices] = EvidenceRegionClip(region, boundary)
            mapping[zone] = geometries[vertices]
        # Phrases that explicitly ask for the *observation interval* retain the raw bracket.
        observations_only = "观测时间范围" in case.question.instruction
        specifications.append((case, mapping, not observations_only))
    hits = {key: set() for key in baseline}
    added = {key: [] for key in baseline}
    tracks = set()
    bridges = 0
    for trajectory in trajectories:
        track_id = trajectory.identifier
        if track_id in tracks:
            raise ValueError("duplicate trajectory")
        tracks.add(track_id)
        track = TrackSeries.from_trajectory(trajectory)
        points = [p.xy for p in track.samples if p.xy is not None]
        box = None
        if points:
            xs, ys = zip(*points)
            box = min(xs), min(ys), max(xs), max(ys)
        path = events = None
        observations, band, facts = {}, {}, {}
        for case, clip_map, use_estimate in specifications:
            if track.span.seconds < case.duration:
                continue
            required = {case.events[key][2] for key in case.regions}
            if any(box is None or not intersects_box(box, clip_map[zone].bounds) for zone in required):
                continue
            local = {}
            for zone, clip in clip_map.items():
                if clip.vertices not in observations:
                    if path is None:
                        # The CSV requires coordinates. Unknown grouped positions here are conflicts.
                        path = RegionPath(track, blocked_times=(p.t for p in track.samples if p.xy is None))
                        bridges += sum(leg.bridged for leg in path.legs)
                    observations[clip.vertices] = clip.observe(path)
                local[zone] = observations[clip.vertices]
            if any(not local[zone].visits for zone in required):
                continue
            if any(local[zone].contact for zone in case.graph.get("negative_regions", ())):
                continue
            if events is None:
                events = detect(track, resolution, requested)
            clock = _track_clock(trajectory, events, case)
            if clock > 0:
                continue
            chain = _exact(trajectory, track, case, events, local, clock, band, facts, use_estimate=use_estimate)
            if chain is None:
                continue
            sample = case.question.identifier
            hits[sample].add(track_id)
            if track_id not in baseline[sample]:
                added[sample].append(_new_evidence(trajectory, track, case, events, local, clock, band, facts,
                                                    chain, use_estimate))
        if len(tracks) % 1000 == 0:
            print(f"tracks scanned: {len(tracks)}", flush=True)
    return tracks, hits, added, bridges


def main(*, event_detector=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--boundary", choices=[policy.value for policy in BoundaryPolicy], default="exclude")
    args = parser.parse_args()
    original = read(ROOT / "outputs/p11_20261203/retrieval_scan.json")
    p8 = ROOT / "outputs/p8_20261202/retrieval_scan"
    reference = read(p8 / "shortlists.json")
    p12 = read(ROOT / "outputs/p12_20261203/diagnostics.json")
    resolution = read(p8 / "strict_report.json")["height_resolution_m"]
    context = make_context("stage2", read_manifest(args.input_dir))
    if not context.version == original["dataset"] == p12["dataset"] == reference["dataset"]:
        raise ValueError("require the same P11 and P12 release")
    baseline = {key: set(ids) for key, ids in p12["strict_ids"].items()}
    if any(len(ids) != original["by_query"][key]["after"] for key, ids in baseline.items()):
        raise ValueError("P12 per-query ID baseline does not match P11")
    cases = [prepare(question, original["by_query"][question.identifier]["graph"])
             for question in iter_questions(args.input_dir, context, "retrieval")]
    start = monotonic()
    tracks, hits, additions, bridge_count = scan(iter_csv_tracks(args.input_dir, context), cases, baseline,
                                                 resolution, BoundaryPolicy(args.boundary), event_detector=event_detector)
    if tracks != set(reference["track_ids"]):
        raise ValueError("did not cover the exact P11 track library")
    rows = {}
    for case in cases:
        sample = case.question.identifier
        lost = sorted(baseline[sample] - hits[sample])
        if event_detector is None and not (case.regions or case.graph.get("negative_regions")) and (lost or additions[sample]):
            raise ValueError(f"non-region query changed: {sample}")
        rows[sample] = {"before": len(baseline[sample]), "after": len(hits[sample]), "lost": lost,
                        "added": additions[sample], "top_k": case.question.top_k}
    new = [item for row in rows.values() for item in row["added"]]
    recovered = [key for key, row in rows.items() if row["before"] == 0 < row["after"]]
    crossed = [key for key, row in rows.items() if row["before"] < 10 <= row["after"]]
    result = {"dataset": context.version, "tracks": len(tracks), "queries": len(rows),
              "region_queries": sum(bool(c.regions or c.graph.get("negative_regions")) for c in cases),
              "boundary_policy": args.boundary, "zero_to_nonzero": recovered, "cross_10": crossed,
              "event_detector": event_detector.__name__ if event_detector else "baseline",
              "cross_top_k": [key for key, row in rows.items() if row["before"] < row["top_k"] <= row["after"]],
              "strict_before": sum(row["before"] for row in rows.values()),
              "strict_after": sum(row["after"] for row in rows.values()),
              "new_pairs": len(new), "lost_pairs": sum(len(row["lost"]) for row in rows.values()),
              "attribution": {key: sum(item[key] for item in new) for key in (
                  "requires_interpolation_vs_sample_only", "requires_point_instead_of_bracket",
                  "requires_single_sample_bridge")},
              "regional_position_bridges": bridge_count, "elapsed_seconds": round(monotonic() - start, 2),
              "by_query": rows}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    _save(args.output, result)
    print(json.dumps({key: value for key, value in result.items() if key != "by_query"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
