"""P0 diagnostics and local format validation. CPU-only, no submission or model calls."""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from b01.data.readers import iter_csv_tracks, iter_questions, make_context, read_manifest
from b01.data.schemas import DatasetContext, Observation, Question, Region, SourceLocation, Trajectory
from b01.submission.validator import (
    SubmissionSampleSpec, SubmissionValidationError, load_submission, validate_submission,
)
from b01.submission.writer import SubmissionProvenance, write_submission
from b01.tools.geometry import BoundaryPolicy
from p0_task1 import audit_question, split_options, summarize_ratios
from p0_task2 import Interval, KinematicView, audit_tracks, has_consistent_chain

SCHEMAS = Path(__file__).with_name("p0_retrieval_cases.json")
CODE_FILES = [Path(__file__), Path(__file__).with_name("p0_task1.py"),
              Path(__file__).with_name("p0_task2.py"), SCHEMAS]
QUESTIONS = {"segment": 100, "region": 100, "retrieval": 100}
TRACKS = 15_000


def write_json(path, data):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, default=str)
        stream.write("\n")


def summarize_questions(rows):
    summary = {}
    for kind in ("all", "segment", "region_rule", "region_event"):
        group = [r for r in rows if kind == "all" or r["kind"] == kind]
        options = [o for row in group for o in row["options"]]
        summary[kind] = {
            "questions": len(group), "options": len(options),
            "all_options_checked": sum(row["all_options_checked"] for row in group),
            "all_options_resolved": sum(row["all_options_resolved"] for row in group),
            "unique_zero": sum(row["unique_zero"] for row in group),
            "unique_zero_all_options_resolved": sum(
                row["unique_zero"] and row["all_options_resolved"] for row in group),
            "unique_minimum": sum(row["unique_minimum"] for row in group),
            "unique_minimum_all_options_checked": sum(
                row["unique_minimum"] and row["all_options_checked"] for row in group),
            "unique_minimum_all_options_resolved": sum(
                row["unique_minimum"] and row["all_options_resolved"] for row in group),
            "zero_contradiction_options": dict(Counter(row["zero_contradictions"] for row in group)),
            "assertions": dict(Counter(a["status"] for o in options for a in o["assertions"])),
            "options_without_checked_assertions": sum(
                not (o["counts"].get("supported") or o["counts"].get("contradicted")) for o in options),
            "clause_positions_different": dict(Counter(
                str(row["different_clause_positions"]) for row in group)),
            "semicolon_positions_different": dict(Counter(
                str(row["different_semicolon_positions"]) for row in group)),
        }
    return summary


def task1_report(questions, output):
    comparisons = {}
    rows = [audit_question(question, comparisons) for question in questions]
    with (output / "task1_assertions.jsonl").open("x", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
    # Recompute only the geometry-based cohort with the alternate boundary policy.
    event_questions = [q for q in questions if q.kind == "region" and "[区域规则]" not in q.instruction]
    include = [audit_question(q, {}, BoundaryPolicy.INCLUDE) for q in event_questions]
    sensitivity = summarize_questions(include)["region_event"]
    ratios = list(comparisons.values())
    result = {"primary": summarize_questions(rows),
              "region_event_sensitivity_include_boundary": sensitivity,
              "speed_ratios": summarize_ratios(ratios), "speed_comparisons": ratios}
    write_json(output / "task1_summary.json", result)
    return result


def validate_format(output, questions, track_ids, dataset_digest, code_digest):
    """Exercise /input -> /output with local placeholders only (@req REQ-43, REQ-44)."""
    ids = frozenset(track_ids)
    ordered_tracks = sorted(ids)
    records, specs = [], []
    for question in questions:
        if question.kind == "retrieval":
            specs.append(SubmissionSampleSpec(question.identifier, "task2",
                         top_k=question.top_k, allowed_item_ids=ids))
            result = [{"序号": i, "航迹编号": track_id}
                      for i, track_id in enumerate(ordered_tracks[:question.top_k], 1)]
        else:
            _, choices = split_options(question.instruction)
            specs.append(SubmissionSampleSpec(question.identifier, "task1", allowed_options=set(choices)))
            result = "A"
        records.append({"样本编号": question.identifier, "结果": result})

    target = output / "submission.jsonl"
    artifact = write_submission(target, records, specs, SubmissionProvenance(
        dataset_digest, "LOCAL_FORMAT_PLACEHOLDERS_DO_NOT_UPLOAD", "p0-format-only", code_digest,
    ))
    restored = load_submission(artifact.path)
    if validate_submission(restored, specs) != tuple(records):
        raise RuntimeError("readback did not match validated placeholders")
    manifest = json.loads(artifact.manifest_path.read_text(encoding="utf-8"))
    actual_sha256 = sha256(artifact.path.read_bytes()).hexdigest()
    if actual_sha256 != artifact.sha256 or manifest["submission_sha256"] != actual_sha256:
        raise RuntimeError("readback digest disagrees with manifest")
    first_retrieval = next(i for i, spec in enumerate(specs) if spec.task == "task2")
    record = restored[first_retrieval]
    original = record["结果"]
    short = {**record, "结果": original[:-1]}
    wrong_rank = {**record, "结果": [{**original[0], "序号": 2}, *original[1:]]}
    negative_checks = {}
    for name, rows, reason in (
        ("missing_sample", restored[:-1], "missing"),
        ("wrong_top_k", restored[:first_retrieval] + [short] + restored[first_retrieval + 1:], "exactly"),
        ("wrong_rank", restored[:first_retrieval] + [wrong_rank] + restored[first_retrieval + 1:],
         "consecutive"),
    ):
        try:
            validate_submission(rows, specs)
        except SubmissionValidationError as error:
            if reason not in str(error).lower():
                raise
            negative_checks[name] = str(error)
        else:
            raise RuntimeError(f"validator accepted invalid case {name}")
    result = {"status": "local_format_only_do_not_upload", "submission": str(artifact.path),
              "sha256": actual_sha256, "record_count": artifact.record_count,
              "task_counts": manifest["task_counts"],
              "top_k_distribution": dict(sorted(Counter(s.top_k for s in specs if s.task == "task2").items())),
              "ranks_contiguous_from_one": True, "unique_full_coverage": True,
              "negative_checks": negative_checks}
    write_json(output / "format_validation.json", result)
    return result


def synthetic_examples():
    """Independently specified answers for analytical cases, never official items."""
    context = DatasetContext("synthetic", "p0-fixtures-v1")
    source = SourceLocation("synthetic", 1)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    points = tuple(Observation(Decimal(t), Decimal(x), Decimal(1), Decimal(100),
                               Decimal(10), None, row)
                   for row, (t, x) in enumerate([(0, -1), (10, 1), (20, 3), (30, 4)], 1))
    track = Trajectory(context, "toy-track", start, points, source, start.isoformat(), "fixture")
    speed = Question(context, "toy-speed", "segment",
        "以下哪项符合该时刻的观测？\nA. 00时00分10秒速度为77 km/h。\nB. 00时00分10秒速度为36 km/h。"
        "\nC. 00时00分10秒速度为16 m/s。\nD. 00时00分10秒速度为20 m/s。",
        "fixture", (), track, None, source)
    area = Region("区域a", "多边形", tuple((Decimal(x), Decimal(y))
                  for x, y in [(0, 0), (2, 0), (2, 2), (0, 2)]), "坐标")
    other = Region("b", "多边形", tuple((x + 10, y) for x, y in area.vertices), "坐标")
    membership = replace(speed, identifier="toy-membership", kind="region", regions=(area, other),
                         instruction="在相对时刻10秒，目标位于哪些区域？仅考虑区域a、区域b。\n"
                         "A. 目标不在任何待判断区域内。\nB. 目标位于区域a内。\n"
                         "C. 目标位于区域b内。\nD. 目标位于区域a、区域b内。")
    results = []
    for question, reason in (
        (speed, "36 km/h ÷ 3.6 = 10 m/s，与10秒处速度观测相同。"),
        (membership, "10秒观测坐标为(1,1)，严格位于[0,2]×[0,2]内。"),
    ):
        row = audit_question(question, {})
        winners = [o["option"] for o in row["options"] if not o["counts"].get("contradicted")]
        if winners != ["B"] or not row["all_options_resolved"]:
            raise RuntimeError(f"synthetic verification failed: {row}")
        results.append({"example": question.identifier, "expected": "B", "verified": winners[0], "reason": reason})
    view = KinematicView(points, [0, 10, 20, 30])
    relations = [["overlap", "event", "visit", 10], ["exit_offset", "visit", "event", 10, 20]]
    candidates = [
        {"event": [Interval(0, 2)], "visit": [Interval(1, 2, 3)]},
        {"event": [Interval(1, 3)], "visit": [Interval(1, 2, 3)]},
        {"event": [Interval(0, 1)], "visit": [Interval(1, 2, 3)]},
    ]
    checks = [has_consistent_chain(view, candidate, relations) for candidate in candidates]
    if checks != [False, True, False]:
        raise RuntimeError(f"synthetic interval verification failed: {checks}")
    results.append({"example": "toy-joint-relations", "expected": [False, True, False], "verified": checks,
                    "reason": "只有第二条同时有10秒重叠，并使整个离开夹逼区间落在机动开始后10–20秒。"})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, default=Path("/input"))
    parser.add_argument("--output-dir", type=Path, default=Path("/output"))
    parser.add_argument("--mode", choices=("all", "evidence", "format", "examples"), default="all")
    args = parser.parse_args()
    if args.mode == "examples":
        print(json.dumps(synthetic_examples(), ensure_ascii=True))
        return
    input_dir, output = args.input_dir.resolve(), args.output_dir.resolve()
    if output.is_relative_to(input_dir) or input_dir.is_relative_to(output):
        parser.error("use separate input and output directories")
    output.mkdir(parents=True, exist_ok=True)
    begun = monotonic()
    hashes = read_manifest(input_dir)
    context = make_context("stage2", hashes)
    code_digest = sha256(b"".join(path.read_bytes() for path in CODE_FILES)).hexdigest()
    by_task = {kind: list(iter_questions(input_dir, context, kind)) for kind in QUESTIONS}
    counts = {kind: len(questions) for kind, questions in by_task.items()}
    if counts != QUESTIONS or any(q.has_answer_field for group in by_task.values() for q in group):
        raise ValueError("expected the official 100/100/100 release without answer fields")
    task1 = by_task["segment"] + by_task["region"]
    tracks = iter_csv_tracks(input_dir, context)
    if args.mode != "format":
        examples = synthetic_examples()
        write_json(output / "synthetic_examples.json", examples)
        t1 = task1_report(task1, output)
        print(json.dumps({"task1": t1["primary"]["all"], "speed": t1["speed_ratios"]}, ensure_ascii=True),
              flush=True)
        cases = json.loads(SCHEMAS.read_text(encoding="utf-8"))
        t2, track_ids = audit_tracks(tracks, by_task["retrieval"], cases)
        write_json(output / "task2_summary.json", t2)
        print(json.dumps({"task2": t2["primary_distribution"]}), flush=True)
    else:
        track_ids = {track.identifier for track in tracks}
    if len(track_ids) != TRACKS:
        raise ValueError(f"expected {TRACKS} distinct trajectories, found {len(track_ids)}")
    if args.mode != "evidence":
        format_out = output if args.mode == "format" else output / "FORMAT_ONLY_DO_NOT_UPLOAD" / "output"
        format_report = validate_format(format_out, task1 + by_task["retrieval"],
                                        track_ids, context.version, code_digest)
        print(json.dumps({"format": format_report}, ensure_ascii=True), flush=True)
    if hashes != read_manifest(input_dir):
        raise RuntimeError("input release changed during the run")
    write_json(output / "p0_run.json", {"dataset_manifest": hashes, "dataset_digest": context.version,
               "code_digest": code_digest, "input_dir": str(input_dir), "mode": args.mode,
               "elapsed_seconds": round(monotonic() - begun, 2), "original_input_unchanged": True})


if __name__ == "__main__":
    main()
