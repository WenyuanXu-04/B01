"""Count track contact before the other task-two constraints (@req REQ-39)."""
from __future__ import annotations

import argparse
from collections import defaultdict
from pathlib import Path
from statistics import median
from time import monotonic

from p13_regions import ROOT, read
from b01.data.readers import iter_csv_tracks, iter_questions, make_context, read_manifest
from b01.tools.kinematics import TrackSeries
from b01.tools.region_intervals import EvidenceRegionClip, RegionPath
from p1_retrieval import intersects_box
from p5_candidates import prepare
from p5_retrieval import _save


def contact_counts(source, context, cases, expected_ids):
    clips = {}
    for case in cases:
        for region in case.question.regions:
            vertices = case.clips[region.identifier].vertices
            if vertices not in clips:
                clips[vertices] = EvidenceRegionClip(region)
    contacts = defaultdict(set)
    durations = {}
    for trajectory in iter_csv_tracks(source, context):
        track = TrackSeries.from_trajectory(trajectory)
        durations[trajectory.identifier] = track.span.seconds
        points = [p.xy for p in track.samples if p.xy is not None]
        if points:
            xs, ys = zip(*points)
            box = min(xs), min(ys), max(xs), max(ys)
            path = None
            for vertices, clip in clips.items():
                if not intersects_box(box, clip.bounds):
                    continue
                if path is None:
                    path = RegionPath(track, blocked_times=(p.t for p in track.samples if p.xy is None))
                if clip.observe(path).contact:
                    contacts[vertices].add(trajectory.identifier)
        if len(durations) % 3000 == 0:
            print(f"tracks scanned: {len(durations)}", flush=True)
    if durations.keys() != expected_ids:
        raise ValueError("did not cover the frozen stage2 library")
    rows = {}
    for case in cases:
        required = sorted({case.events[node][2] for node in case.regions})
        forbidden = sorted(case.graph.get("negative_regions", ()))
        per_zone = {zone: contacts[clip.vertices] for zone, clip in case.clips.items()}
        required_contact = set.intersection(*(per_zone[zone] for zone in required)) if required else None
        forbidden_contact = set.union(set(), *(per_zone[zone] for zone in forbidden))
        with_avoid = (required_contact if required else durations.keys()) - forbidden_contact
        rows[case.question.identifier] = {
            "top_k": case.question.top_k,
            "required_regions": required,
            "forbidden_regions": forbidden,
            "contact_by_region": {zone: len(ids) for zone, ids in per_zone.items()},
            "contact_all_required": len(required_contact) if required else None,
            "contact_and_avoid": len(with_avoid),
            "contact_avoid_and_track_duration": sum(durations[key] >= case.duration for key in with_avoid),
        }
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    comparison = read(ROOT / "outputs/p11_20261203/retrieval_scan.json")
    reference = read(ROOT / "outputs/p8_20261202/retrieval_scan/shortlists.json")
    context = make_context("stage2", read_manifest(args.input_dir))
    if not context.version == comparison["dataset"] == reference["dataset"]:
        raise ValueError("require the same stage2 release")
    questions = (question for question in iter_questions(args.input_dir, context, "retrieval") if question.regions)
    cases = [prepare(question, comparison["by_query"][question.identifier]["graph"]) for question in questions]
    start = monotonic()
    by_query = contact_counts(args.input_dir, context, cases, set(reference["track_ids"]))
    counts = {key: row["contact_all_required"] for key, row in by_query.items()
              if row["contact_all_required"] is not None}
    result = {"dataset": context.version, "tracks": len(reference["track_ids"]), "region_queries": len(by_query),
              "boundary": "exclude", "contact_median": median(counts.values()),
              "contact_min": min(counts.values()), "contact_max": max(counts.values()),
              "under_10_contact": [key for key, count in counts.items() if count < 10],
              "under_top_k_contact": [key for key, count in counts.items() if count < by_query[key]["top_k"]],
              "elapsed_seconds": round(monotonic() - start, 2), "by_query": by_query}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    _save(args.output, result)
    print({key: value for key, value in result.items() if key != "by_query"}, flush=True)


if __name__ == "__main__":
    main()
