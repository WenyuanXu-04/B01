"""Audit task-one decisions and assemble the locally validated stage2 artifact (@req REQ-39, REQ-43)."""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from b01.data.readers import iter_csv_tracks, iter_questions, make_context, read_manifest
from b01.submission import SubmissionProvenance, SubmissionSampleSpec, write_submission
from b01.submission.validator import load_submission, validate_submission
from b01.tasks.task1 import _write_atomic, load_phase_evidence, task1_input_manifest
from b01.tasks.task1_digest import split_choices


def _jsonl(path):
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream]


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _sha(path):
    return sha256(path.read_bytes()).hexdigest()


def _save(path, value):
    _write_atomic(path, (json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8"))


def task1_metrics(source, phase, task1):
    task_manifest = task1_input_manifest(source)
    context = make_context("stage2", task_manifest)
    evidence, phase_hash = load_phase_evidence(phase, task_manifest)
    run = _read(task1 / "run_manifest.json")
    decisions = _jsonl(task1 / "task1" / "decisions.jsonl")
    final_file = task1 / "task1" / "submission.jsonl"
    if (run["status"] != "complete" or run["input_manifest"] != task_manifest
            or run["policy"]["phase_evidence_sha256"] != phase_hash
            or run["decisions_sha256"] != _sha(task1 / "task1" / "decisions.jsonl")
            or run["submission_sha256"] != _sha(final_file)):
        raise ValueError("task-one artifacts do not match the run and source identities")
    questions = [q for kind in ("segment", "region") for q in iter_questions(source, context, kind)]
    specs = [SubmissionSampleSpec(q.identifier, "task1", allowed_options={letter for letter, _ in split_choices(q.instruction)[1]})
             for q in questions]
    records = validate_submission(load_submission(final_file), specs)
    if len(records) != len(decisions) or len(records) != 200:
        raise ValueError("expected all 200 task-one choices and decisions")
    groups = {}
    by_kind = {kind: [] for kind in ("segment", "region_rule", "region_event")}
    distribution = Counter()
    tie_distribution = Counter()
    no_zero, avoidable = 0, 0
    tokens = Counter()
    retained = []
    for decision, row in zip(decisions, records, strict=True):
        if (decision["样本编号"], decision["choice"]) != (row["样本编号"], row["结果"]):
            raise ValueError("task-one decision does not match the submitted choice")
        observed = evidence[row["样本编号"]]
        selected = next(option for option in observed["options"] if option["option"] == row["结果"])
        bad = any(fact["status"] == "contradicted" for fact in selected["assertions"])
        no_zero += observed["zero_contradictions"] == 0
        avoidable += bad and observed["zero_contradictions"] > 0
        by_kind[observed["kind"]].append(bad)
        distribution[row["结果"]] += 1
        if not bad and observed["zero_contradictions"] > 1:
            tie_distribution[row["结果"]] += 1
        if decision["usage"]:
            tokens.update(decision["usage"])
        if "format_error" in decision:
            retained.append(row["样本编号"])
    for kind, items in by_kind.items():
        groups[kind] = {"count": len(items), "selected_with_contradictions": sum(items)}
    return {
        "model": run["identity"]["model"], "count": len(records),
        "valid_model_format": len(records) - len(retained),
        "valid_first_completion": sum(d["attempts"] == 1 and "format_error" not in d for d in decisions),
        "first_choice_retained_after_invalid_format": retained,
        "selected_with_contradictions": sum(v["selected_with_contradictions"] for v in groups.values()),
        "questions_without_zero_contradiction_option": no_zero,
        "selected_with_contradictions_despite_zero_option": avoidable, "by_kind": groups,
        "choice_distribution": {choice: distribution[choice] for choice in "ABCD"},
        "zero_contradiction_tie_choices": {choice: tie_distribution[choice] for choice in "ABCD"},
        "mean_seconds": round(mean(row["seconds"] for row in decisions), 4),
        "total_tokens": {key: tokens[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")},
        "mean_tokens": {key: round(value / len(decisions), 2) for key, value in tokens.items()},
        "metered": sum(bool(d["usage"]) for d in decisions),
        "completion_requests_with_decision": sum(d["attempts"] for d in decisions),
        "submission_sha256": _sha(final_file),
    }, records, specs, run


def merge(source, task2, candidate_file, output, metrics, first_records, first_specs, first_run):
    source_manifest = read_manifest(source)
    context = make_context("stage2", source_manifest)
    second_run = _read(task2 / "run_manifest.json")
    rank_file = task2 / "submission.jsonl"
    candidates = _read(candidate_file)
    if second_run["dataset"] != context.version or candidates["manifest"] != source_manifest or (
            second_run["submission_sha256"] != _sha(rank_file) or second_run["candidate_sha256"] != _sha(candidate_file)):
        raise ValueError("task-two inputs and output provenance disagree")
    if first_run["identity"]["model"] != second_run["model"]:
        raise ValueError("task-one and task-two model identities differ")
    track_ids = frozenset(track.identifier for track in iter_csv_tracks(source, context))
    if len(track_ids) != 15000 or track_ids != frozenset(candidates["track_ids"]):
        raise ValueError("candidate track library differs from source")
    questions = tuple(iter_questions(source, context, "retrieval"))
    specs = [SubmissionSampleSpec(q.identifier, "task2", top_k=q.top_k, allowed_item_ids=track_ids) for q in questions]
    second_records = validate_submission(load_submission(rank_file), specs)
    for row in second_records:
        expected = {item["id"] for item in candidates["queries"][row["样本编号"]]["candidates"]}
        actual = {item["航迹编号"] for item in row["结果"]}
        subset_mode = second_run.get("candidate_mode") == "graded_shortlist"
        if not (actual <= expected if subset_mode else actual == expected):
            raise ValueError("ranked result does not cover the query's candidate set")
    if len(first_records) != 200 or len(second_records) != 100 or source_manifest != read_manifest(source):
        raise ValueError("source changed or submission does not cover all 300 questions")
    rank_provenance = _read(task2 / "submission.jsonl.manifest.json")["provenance"]
    provenance = SubmissionProvenance(
        context.version, second_run["model"],
        sha256(json.dumps([first_run["identity"]["config_sha256"], rank_provenance["config_identity"]]).encode()).hexdigest(),
        sha256(json.dumps([first_run["identity"]["code_sha256"], rank_provenance["code_identity"],
                           _sha(Path(__file__))]).encode()).hexdigest(),
    )
    records = (*first_records, *second_records)
    all_specs = [*first_specs, *specs]
    output.mkdir(parents=True)
    written = write_submission(output / "submission.jsonl", records, all_specs, provenance)
    if validate_submission(load_submission(written.path), all_specs) != records:
        raise ValueError("merged output failed readback")
    report = {"status": "validated", "submission": str(written.path), "submission_sha256": written.sha256,
              "rows": written.record_count, "task1": metrics, "task2": second_run,
              "top_k_distribution": dict(sorted(Counter(q.top_k for q in questions).items()))}
    _save(output / "validation_report.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--phase-evidence", type=Path, required=True)
    parser.add_argument("--task1-dir", type=Path, required=True)
    parser.add_argument("--task2-dir", type=Path)
    parser.add_argument("--candidate-file", type=Path)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    source = args.input_dir.resolve()
    task1 = args.task1_dir.resolve()
    if task1.is_relative_to(source) or source.is_relative_to(task1):
        parser.error("input and task-one output directories must be separate")
    metrics, records, specs, first_run = task1_metrics(source, args.phase_evidence, task1)
    if all((args.task2_dir, args.candidate_file, args.output_dir)):
        output = args.output_dir.resolve()
        if output.is_relative_to(source) or source.is_relative_to(output):
            parser.error("merge output and input directories must be separate")
        report = merge(source, args.task2_dir, args.candidate_file, output, metrics, records, specs, first_run)
    elif any((args.task2_dir, args.candidate_file, args.output_dir)):
        parser.error("merge requires task-two output, candidate file, and a new output directory")
    else:
        _save(task1 / "metrics.json", metrics)
        report = metrics
    print(json.dumps(report, ensure_ascii=True))


if __name__ == "__main__":
    main()
