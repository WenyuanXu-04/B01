"""Run P2 phase and uncertainty diagnostics against the frozen P1 baseline (@req REQ-15)."""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from b01.data.readers import iter_questions, make_context, read_manifest
from p0_audit import write_json
from p1_audit import version as p1_version
from p2_assertions import REASONS, evaluate

P1_OUTPUT = ROOT / "outputs/p1_20261202"


def _no_facts(option):
    return all(record["status"] == "unknown" for record in option["assertions"])


def summarize(rows, prior):
    groups = {key: [r for r in rows if key == "all" or r["kind"] == key]
              for key in ("all", "segment", "region_rule", "region_event")}
    for cohort in ("calibration", "holdout", "audit"):
        groups[cohort] = [r for r in rows if r["cohort"] == cohort]
    summary = {}
    for key, records in groups.items():
        options = [option for row in records for option in row["options"]]
        phase = [assertion for option in options for assertion in option["assertions"]
                 if assertion["kind"] == "phase"]
        all_unknown = [assertion for option in options for assertion in option["assertions"]
                       if assertion["status"] == "unknown"]
        reasons = Counter(a["unknown_reason"] for a in all_unknown)
        if any(reason not in REASONS for reason in reasons):
            raise ValueError("invalid P2 unknown reason")
        unfounded = [option for option in options if _no_facts(option)]
        previously_unfounded = []
        for row in records:
            for old, new in zip(prior[row["sample_id"]]["options"], row["options"], strict=True):
                if old["option"] != new["option"]:
                    raise ValueError("P1/P2 option order differs")
                if _no_facts(old):
                    previously_unfounded.append(new)
        remaining = [option for option in previously_unfounded if _no_facts(option)]
        unsupported_of_old = Counter("+".join(sorted({a["unknown_reason"] for a in option["assertions"]}))
                                    for option in remaining)
        reason_facet = Counter(reason for option in remaining
                               for reason in set(a["unknown_reason"] for a in option["assertions"]))
        by_mode = {}
        for mode in ("window", "onset", "presence"):
            by_mode[mode] = dict(Counter(a["status"] for a in phase if a["mode"] == mode))
        summary[key] = {
            "questions": len(records),
            "p1_unique_zero": sum(prior[x["sample_id"]]["unique_zero"] for x in records),
            "p1_unique_minimum": sum(prior[x["sample_id"]]["unique_minimum"] for x in records),
            "unique_zero": sum(x["unique_zero"] for x in records),
            "unique_minimum": sum(x["unique_minimum"] for x in records),
            "unique_zero_all_options_checked": sum(x["unique_zero"] and x["all_options_checked"] for x in records),
            "unique_minimum_all_options_checked": sum(x["unique_minimum"] and x["all_options_checked"] for x in records),
            "zero_contradictions_distribution": dict(sorted(Counter(x["zero_contradictions"] for x in records).items())),
            "phase_status": dict(Counter(a["status"] for a in phase)),
            "phase_modes": by_mode,
            "phase_unknown_reasons": dict(Counter(a["unknown_reason"] for a in phase if a["status"] == "unknown")),
            "all_unknown_reasons": dict(reasons),
            "p1_options_without_facts": len(previously_unfounded),
            "p1_no_facts_now_supported_or_contradicted": len(previously_unfounded) - len(remaining),
            "p1_no_facts_still_unknown": len(remaining),
            "p1_no_facts_remaining_reason_combinations": dict(unsupported_of_old),
            "p1_no_facts_remaining_reason_facets": dict(reason_facet),
            "p2_options_without_facts": len(unfounded),
            "p2_newly_without_facts": len(unfounded) - len(remaining),
        }
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--p1-output", type=Path, default=P1_OUTPUT)
    args = parser.parse_args()
    origin, output, baseline = args.input_dir.resolve(), args.output_dir.resolve(), args.p1_output.resolve()
    if origin.is_relative_to(output) or output.is_relative_to(origin) or output == baseline:
        parser.error("input, baseline and output must stay separate")
    output.mkdir(parents=True, exist_ok=True)
    start = monotonic()
    manifest = read_manifest(origin)
    context = make_context("stage2", manifest)
    frozen = json.loads((baseline / "frozen_calibration.json").read_text(encoding="utf-8"))
    p1_run = json.loads((baseline / "run_task1.json").read_text(encoding="utf-8"))
    if not context.version == frozen["dataset"] == p1_run["dataset"] or (
        not frozen["rules_sha256"] == p1_run["rules_sha256"] == p1_version()
    ):
        raise ValueError("P1 evidence must match the tagged code and current release")
    prior_path = baseline / "task1_assertions.jsonl"
    prior = {}
    with prior_path.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            prior[row["sample_id"]] = row
    questions = [q for group in ("segment", "region") for q in iter_questions(origin, context, group)]
    if len(questions) != 200 or {q.identifier for q in questions} != prior.keys() or any(q.has_answer_field for q in questions):
        raise ValueError("P1 and P2 inputs must have the same 200 unlabeled questions")
    rows = [evaluate(q, prior[q.identifier], frozen["tolerances"]) for q in questions]
    summary = summarize(rows, prior)
    save = {"dataset": context.version, "p1_sha256": sha256(prior_path.read_bytes()).hexdigest(),
            "p1_rules": frozen["rules_sha256"], "groups": summary, "question_count": len(rows)}
    with (output / "phase_assertions.jsonl").open("x", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
    write_json(output / "phase_summary.json", save)
    if manifest != read_manifest(origin):
        raise RuntimeError("raw input changed during the run")
    write_json(output / "run_phase.json", {"dataset": context.version, "source_manifest": manifest,
               "elapsed_seconds": round(monotonic() - start, 2), "p1_baseline_sha256": save["p1_sha256"]})
    print(json.dumps({k: {field: v[field] for field in ("questions", "unique_zero", "unique_minimum",
                 "p1_no_facts_now_supported_or_contradicted", "p2_options_without_facts", "phase_status")}
                 for k, v in summary.items()}))


if __name__ == "__main__":
    main()
