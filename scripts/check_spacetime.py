"""Verify exact spacetime tools on synthetic evidence and optional input capabilities.

Release checks only convert timestamps and validate polygon shapes. They never
classify official tracks against regions or generate question answers.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from b01.data.readers import QUESTION_FILES, iter_questions, make_context, read_manifest
from b01.data.schemas import DatasetContext, Observation, Region, SourceLocation, Trajectory
from b01.tools.geometry import BoundaryPolicy, GeometryError, prepare_polygon, region_observation_facts
from b01.tools.temporal import (TimePrecisionError, TimeWindow, absolute_epoch_seconds,
                                absolute_time, decimal_seconds, parse_utc, relative_seconds)


def synthetic_demo() -> dict:
    """Show explicit uncertainty using handmade observations, not official inputs."""
    def point(t: int, x: int, row: int) -> Observation:
        """Construct a synthetic coordinate with absent altitude and speed."""
        return Observation(decimal_seconds(t), decimal_seconds(x), decimal_seconds(1),
                           None, None, None, row)

    start = parse_utc("2026-01-31T23:59:59.5Z")
    context = DatasetContext("synthetic", "fixture-v1")
    track = Trajectory(context, "synthetic-track", start,
        (point(0, -1, 1), point(5, 0, 2), point(10, 1, 3),
         point(15, 1, 4), point(15, 3, 5), point(20, 3, 6)),
        SourceLocation("handmade-fixture", 1), start.isoformat(), "synthetic")
    vertices = tuple((decimal_seconds(x), decimal_seconds(y))
                     for x, y in [(0, 0), (2, 0), (2, 2), (0, 2)])
    region = Region("synthetic-region", "多边形", vertices, "坐标")
    facts = region_observation_facts(track, region,
        window=TimeWindow(0, 20, True, True), boundary_policy=BoundaryPolicy.UNRESOLVED)
    actual = [group.membership for group in facts.groups]
    if actual != [False, None, True, None, False]:
        raise RuntimeError("synthetic uncertainty contract failed")
    return {"fixture": "handmade; not competition data",
            "utc_cross_month": absolute_time(start, "0.75").isoformat(),
            "region_facts": facts.as_dict()}


def check_release(data_root: Path, stage: str) -> dict:
    """Check all embedded times and polygon representations, not task answers."""
    stage_root = data_root / stage
    manifest = read_manifest(stage_root)
    context = make_context(stage, manifest)
    counts: Counter = Counter()
    errors: Counter = Counter()
    examples: list[dict] = []
    for kind in QUESTION_FILES:
        for question in iter_questions(stage_root, context, kind):
            counts["questions"] += 1
            if question.trajectory is not None:
                tr = question.trajectory
                for point in tr.observations:
                    counts["relative_times_checked"] += 1
                    # This rational remains exact even when datetime cannot represent it.
                    instant = absolute_epoch_seconds(tr.start_time, point.offset_seconds)
                    if instant.denominator <= 0:
                        raise RuntimeError("invalid exact instant")
                    try:
                        utc = tr.time_at(point)
                        if relative_seconds(tr.start_time, utc) != point.offset_seconds:
                            raise RuntimeError("UTC/relative time roundtrip changed value")
                        counts["datetime_roundtrips"] += 1
                    except TimePrecisionError:
                        counts["datetime_unrepresentable_offsets"] += 1
            for region in question.regions:
                counts["polygons_checked"] += 1
                try:
                    prepare_polygon(region)
                    counts["simple_planar_polygons"] += 1
                except GeometryError as exc:
                    errors[str(exc)] += 1
                    if len(examples) < 5:
                        examples.append({"sample": question.identifier,
                                         "region": region.identifier, "reason": str(exc)})
    unchanged = manifest == read_manifest(stage_root)
    return {"dataset_version": context.version, "counts": dict(counts),
            "unsupported_geometry": dict(errors), "examples": examples,
            "sources_unchanged": unchanged,
            "status": "ok" if unchanged and not errors else "requires_review"}


def main(argv: list[str] | None = None) -> int:
    """Write a synthetic demonstration and optional release-compatibility report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path)
    parser.add_argument("--stage", action="append", choices=["stage1", "stage2"])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    output = args.output.resolve()
    protected = [ROOT / "data/raw"]
    if args.data_root is not None:
        protected.append(args.data_root)
    if any(output.is_relative_to(path.resolve()) for path in protected):
        parser.error("output must be outside immutable raw data")
    result = {"report_version": 1, "synthetic_demo": synthetic_demo(), "stages": {},
              "policy": {"release_membership_computed": False,
                         "continuous_motion_inferred": False}}
    code = 0
    if args.data_root is not None:
        for stage in dict.fromkeys(args.stage or ["stage1", "stage2"]):
            try:
                item = check_release(args.data_root, stage)
                if item["status"] != "ok":
                    code = max(code, 1)
                print(f"{stage}: {item['counts']}; {item['status']}", flush=True)
            except (ValueError, OSError) as exc:
                item = {"status": "read_failed", "error": str(exc)}
                code = 2
                print(f"{stage}: {exc}", file=sys.stderr)
            result["stages"][stage] = item
    output.parent.mkdir(parents=True, exist_ok=True)
    temp = output.with_name(output.name + ".tmp")
    temp.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(output)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
