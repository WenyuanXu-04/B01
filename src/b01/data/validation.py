"""Input validation and streaming dataset inspection, without semantic answers."""
from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from .readers import (DataFormatError, QUESTION_FILES, iter_csv_tracks,
                      iter_questions, make_context, read_manifest)
from .schemas import Question, Trajectory


@dataclass
class Diagnostics:
    """Count all issues and bound examples per issue to keep reports small."""
    errors: Counter = field(default_factory=Counter)
    warnings: Counter = field(default_factory=Counter)
    examples: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def add(self, code: str, *, error: bool = False, **location: Any) -> None:
        """Record a factual issue without altering observations."""
        (self.errors if error else self.warnings)[code] += 1
        examples = self.examples.setdefault(code, [])
        if len(examples) < 3:
            examples.append(location)

    def as_dict(self) -> dict[str, Any]:
        """Export aggregate counts and bounded source references."""
        return {"errors": dict(self.errors), "warnings": dict(self.warnings),
                "examples": self.examples}


def _distribution(values: list[int]) -> dict[str, int | float] | None:
    """Summarize per-track sizes without keeping all observations in memory."""
    if not values:
        return None
    return {"min": min(values), "median": statistics.median(values), "max": max(values)}


@dataclass
class TrajectoryStats:
    """Accumulate structural and numerical quality facts in one pass."""
    trajectories: int = 0
    rows: int = 0
    sizes: list[int] = field(default_factory=list)
    missing: Counter = field(default_factory=Counter)
    numeric_ranges: dict[str, tuple[Decimal, Decimal]] = field(default_factory=dict)
    raw_time_descents: int = 0
    tracks_with_raw_time_descents: int = 0
    duplicate_timestamps: int = 0
    tracks_with_duplicate_timestamps: int = 0
    exact_duplicate_rows: int = 0
    conflicting_timestamp_rows: int = 0
    negative_speed: int = 0
    negative_altitude: int = 0

    def add(self, track: Trajectory, diagnostics: Diagnostics) -> None:
        """Inspect original-order observations; never drop, fill or reorder them."""
        self.trajectories += 1
        self.rows += len(track.observations)
        self.sizes.append(len(track.observations))
        where = {"path": track.source.path, "trajectory": track.identifier}
        if not track.observations:
            diagnostics.add("empty_trajectory", error=True, **where)
        previous = None
        unordered = False
        repeated = False
        seen: dict[Decimal, set[tuple[Decimal | None, ...]]] = {}
        for point in track.observations:
            loc = {**where, "row": point.source_row}
            if previous is not None and point.offset_seconds < previous:
                self.raw_time_descents += 1
                unordered = True
                diagnostics.add("raw_time_descent", **loc)
            previous = point.offset_seconds
            if point.offset_seconds < 0:
                diagnostics.add("negative_time_offset", error=True, **loc)
            measurements = point.measurements
            if point.offset_seconds in seen:
                repeated = True
                self.duplicate_timestamps += 1
                if measurements in seen[point.offset_seconds]:
                    self.exact_duplicate_rows += 1
                    diagnostics.add("exact_duplicate_observation", **loc)
                else:
                    self.conflicting_timestamp_rows += 1
                    diagnostics.add("same_time_conflicting_observation", **loc)
                seen[point.offset_seconds].add(measurements)
            else:
                seen[point.offset_seconds] = {measurements}
            for name, value in (("经度", point.longitude), ("纬度", point.latitude),
                                ("高度", point.altitude_m), ("速度", point.speed_mps)):
                if value is None:
                    self.missing[name] += 1
                    continue
                low, high = self.numeric_ranges.get(name, (value, value))
                self.numeric_ranges[name] = (min(low, value), max(high, value))
            if not -180 <= point.longitude <= 180 or not -90 <= point.latitude <= 90:
                diagnostics.add("coordinate_out_of_range", error=True, **loc)
            if point.heading_degrees is not None and not 0 <= point.heading_degrees <= 360:
                diagnostics.add("heading_out_of_range", error=True, **loc)
            if point.speed_mps is not None and point.speed_mps < 0:
                self.negative_speed += 1
                diagnostics.add("negative_speed", **loc)
            if point.altitude_m is not None and point.altitude_m < 0:
                self.negative_altitude += 1
        self.tracks_with_raw_time_descents += int(unordered)
        self.tracks_with_duplicate_timestamps += int(repeated)

    def as_dict(self) -> dict[str, Any]:
        """Export counts and decimal ranges as exact strings."""
        return {
            "trajectories": self.trajectories, "rows": self.rows,
            "points_per_track": _distribution(self.sizes),
            "missing_cells": dict(self.missing),
            "numeric_ranges": {k: [str(a), str(b)] for k, (a, b) in self.numeric_ranges.items()},
            "raw_time_descents": self.raw_time_descents,
            "tracks_with_raw_time_descents": self.tracks_with_raw_time_descents,
            "duplicate_timestamps": self.duplicate_timestamps,
            "tracks_with_duplicate_timestamps": self.tracks_with_duplicate_timestamps,
            "exact_duplicate_rows": self.exact_duplicate_rows,
            "conflicting_timestamp_rows": self.conflicting_timestamp_rows,
            "negative_speed": self.negative_speed, "negative_altitude": self.negative_altitude,
        }


def validate_question(question: Question, diagnostics: Diagnostics) -> None:
    """Check polygon representation and duplicate region identities."""
    seen = set()
    for region in question.regions:
        loc = {"path": question.source.path, "line": question.source.line,
               "sample": question.identifier, "region": region.identifier}
        if region.identifier in seen:
            diagnostics.add("duplicate_region_id", error=True, **loc)
        seen.add(region.identifier)
        if region.geometry_type != "多边形":
            diagnostics.add("unsupported_geometry", error=True, **loc)
        if len(set(region.vertices)) < 3:
            diagnostics.add("polygon_under_3_unique_vertices", error=True, **loc)
        for longitude, latitude in region.vertices:
            if not -180 <= longitude <= 180 or not -90 <= latitude <= 90:
                diagnostics.add("region_coordinate_out_of_range", error=True, **loc)


def validate_trajectory(track: Trajectory) -> dict[str, Any]:
    """Return quality statistics and diagnostics for a single trajectory."""
    diagnostics = Diagnostics()
    stats = TrajectoryStats()
    stats.add(track, diagnostics)
    return {"statistics": stats.as_dict(), "diagnostics": diagnostics.as_dict()}


def inspect_stage(stage_root: Path, stage: str) -> dict[str, Any]:
    """Read every input and hash before/after to detect concurrent source changes."""
    started = time.monotonic()
    manifest = read_manifest(stage_root)
    context = make_context(stage, manifest)
    diagnostics = Diagnostics()
    questions = {}
    seen_ids: set[str] = set()
    for kind in QUESTION_FILES:
        records = answer_fields = 0
        top_k: Counter = Counter()
        region_counts: Counter = Counter()
        point_stats = TrajectoryStats()
        for question in iter_questions(stage_root, context, kind):
            records += 1
            answer_fields += int(question.has_answer_field)
            if question.identifier in seen_ids:
                diagnostics.add("duplicate_sample_id", error=True,
                                path=question.source.path, line=question.source.line,
                                sample=question.identifier)
            seen_ids.add(question.identifier)
            validate_question(question, diagnostics)
            region_counts[len(question.regions)] += 1
            if question.top_k is not None:
                top_k[question.top_k] += 1
            if question.trajectory is not None:
                point_stats.add(question.trajectory, diagnostics)
        if not records:
            diagnostics.add("empty_question_file", error=True, kind=kind)
        questions[kind] = {"records": records, "answer_fields_present": answer_fields,
            "top_k_counts": dict(top_k), "region_count_distribution": dict(region_counts),
            "trajectory_statistics": point_stats.as_dict()}
    csv_stats = TrajectoryStats()
    for track in iter_csv_tracks(stage_root, context):
        csv_stats.add(track, diagnostics)
    if not csv_stats.trajectories:
        diagnostics.add("empty_track_library", error=True)
    unchanged = manifest == read_manifest(stage_root)
    if not unchanged:
        diagnostics.add("source_changed_during_inspection", error=True)
    return {"stage": stage, "dataset_version": context.version,
            "status": "invalid" if diagnostics.errors else
                      "ok_with_warnings" if diagnostics.warnings else "ok",
            "speed_unit": context.speed_unit,
            "question_count": sum(item["records"] for item in questions.values()),
            "unique_question_count": len(seen_ids), "questions": questions,
            "tracks": csv_stats.as_dict(), "diagnostics": diagnostics.as_dict(),
            "sources_unchanged": unchanged, "manifest": manifest,
            "elapsed_seconds": round(time.monotonic() - started, 3)}


def main(argv: list[str] | None = None) -> int:
    """Write an input-quality report; exit 1 on validation errors, 2 on read failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--stage", action="append", choices=("stage1", "stage2"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    data_root, output = args.data_root.resolve(), args.output.resolve()
    if output.is_relative_to(data_root):
        parser.error("output must be outside the immutable input data root")
    result: dict[str, Any] = {"report_version": 1, "stages": {},
        "policy": {"missing_values": "preserve; no interpolation",
                   "duplicates": "retain and report", "source_order": "preserve",
                   "numeric_ranges": "decimal strings", "answers": "not generated"}}
    exit_code = 0
    for stage in dict.fromkeys(args.stage or ["stage1", "stage2"]):
        try:
            item = inspect_stage(data_root / stage, stage)
            if item["status"] == "invalid":
                exit_code = max(exit_code, 1)
            print(f"{stage}: {item['question_count']} questions, "
                  f"{item['tracks']['trajectories']} tracks, {item['tracks']['rows']} points; "
                  f"{item['status']}", flush=True)
        except (OSError, ValueError, csv.Error) as exc:
            item = {"stage": stage, "status": "read_failed", "error": str(exc)}
            exit_code = 2
            print(f"{stage}: {exc}", file=sys.stderr, flush=True)
        result["stages"][stage] = item
    output.parent.mkdir(parents=True, exist_ok=True)
    # Write atomically so an interrupted run never appears as a complete report.
    temporary = output.with_name(output.name + ".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(output)
    return exit_code



if __name__ == "__main__":
    raise SystemExit(main())
