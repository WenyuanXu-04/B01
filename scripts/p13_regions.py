"""Trace P12 missing region intervals back to the frozen source trajectories (@req REQ-49)."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from b01.data.readers import iter_csv_tracks, iter_questions, make_context, read_manifest
from b01.tools.geometry import PointLocation, point_location, prepare_polygon
from b01.tools.kinematics import RegionClip, TrackSeries
from p5_retrieval import _save

CAUSES = ("no_inside_or_crossing", "insufficient_interior_duration", "uninterpolated_crossing",
          "sampling_gap", "boundary_excluded")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def diagnosis(source, context, questions, baseline):
    missing = defaultdict(list)
    p12 = read(ROOT / "outputs/p12_20261203/diagnostics.json")
    for query, ranked in p12["nearest"].items():
        graph = baseline[query]["graph"]
        for row in ranked:
            for gap in row["gaps"]:
                if gap["type"] == "region" and gap["missing"]:
                    _, minimum, zone = graph["events"][gap["id"][1:]]
                    missing[row["track_id"]].append((query, zone, minimum))

    rows = []
    for trajectory in iter_csv_tracks(source, context):
        if trajectory.identifier not in missing:
            continue
        track = TrackSeries.from_trajectory(trajectory)
        unlimited = TrackSeries(track.samples, max_gap=float("inf"))
        for query, zone, minimum in missing.pop(trajectory.identifier):
            region = next(r for r in questions[query].regions if r.identifier == zone)
            polygon = prepare_polygon(region)
            positions = Counter(point_location(str(p.longitude), str(p.latitude), polygon)
                                for p in track.samples if p.xy is not None)
            clip = RegionClip(region)
            strict = clip.visits(track)
            unchecked_gaps = clip.visits(unlimited)
            inside = positions[PointLocation.INSIDE]
            boundary = positions[PointLocation.BOUNDARY]
            if strict:
                raise ValueError(f"{query}/{trajectory.identifier}: legacy positive dwell differs from P12")
            if inside and unchecked_gaps:
                cause = "sampling_gap"
            elif inside:
                cause = "insufficient_interior_duration"
            elif unchecked_gaps:
                cause = "uninterpolated_crossing"
            elif boundary:
                cause = "boundary_excluded"
            else:
                cause = "no_inside_or_crossing"
            rows.append({"query": query, "track_id": trajectory.identifier, "region": zone, "reason": cause,
                         "positions": {loc.value: positions[loc] for loc in PointLocation},
                         "missing_xy": len(track.samples) - positions.total(),
                         "required_s": minimum, "legacy_visits": list(map(asdict, strict)),
                         "unbounded_gap_slack_only_visits": list(map(asdict, unchecked_gaps)),
                         "largest_sample_gap_s": max((b-a for a, b in zip(track.times, track.times[1:])), default=0)})
        if not missing:
            break
    if missing or len(rows) != 27:
        raise ValueError("expected the 27 P12 missing-region examples")
    counts = Counter(row["reason"] for row in rows)
    return {"dataset": context.version, "counts": {name: counts[name] for name in CAUSES},
            "rows": sorted(rows, key=lambda row: (row["query"], row["track_id"]))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    baseline = read(ROOT / "outputs/p11_20261203/retrieval_scan.json")
    manifest = read_manifest(args.input_dir)
    context = make_context("stage2", manifest)
    if context.version != baseline["dataset"]:
        raise ValueError("require the exact P11 release")
    questions = {question.identifier: question for question in iter_questions(args.input_dir, context, "retrieval")}
    result = diagnosis(args.input_dir, context, questions, baseline["by_query"])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    _save(args.output, result)
    print(json.dumps(result["counts"], ensure_ascii=False))


if __name__ == "__main__":
    main()
