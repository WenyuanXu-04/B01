"""Measure phase coverage and resolved P9 ties against the frozen Stage 2 evidence (@req REQ-50)."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from b01.data.readers import iter_questions, make_context, read_manifest
from b01.tasks.task1 import _write_atomic
from p2_assertions import evaluate
import p10_phases


def read_jsonl(path, key):
    with path.open(encoding="utf-8") as stream:
        return {row[key]: row for line in stream if (row := json.loads(line))}


def counts(row):
    return Counter(assertion["kind"] for option in row["options"] for assertion in option["assertions"]
                   if assertion["status"] == "unknown")


def zero_options(row):
    return [x["option"] for x in row["options"]
            if all(fact["status"] != "contradicted" for fact in x["assertions"])]


def compare(prior, current, samples):
    before = Counter()
    after = Counter()
    for sample in samples:
        before.update(counts(prior[sample]))
        after.update(counts(current[sample]))
    rows = [{"sample_id": sample, "kind": prior[sample]["kind"], "cohort": prior[sample]["cohort"],
             "unknown_before": counts(prior[sample]).total(), "unknown_after": counts(current[sample]).total(),
             "before": zero_options(prior[sample]), "after": zero_options(current[sample])} for sample in samples]
    return {"n": len(rows), "unknown_before": before.total(), "unknown_after": after.total(),
            "unknown_reduction": before.total() - after.total(), "unknown_before_by_kind": before,
            "unknown_after_by_kind": after, "zero_before": Counter(len(x["before"]) for x in rows),
            "zero_after": Counter(len(x["after"]) for x in rows),
            "ties_to_unique": sum(len(x["before"]) > 1 and len(x["after"]) == 1 for x in rows),
            "ties_to_no_zero": sum(len(x["before"]) > 1 and not x["after"] for x in rows),
            "still_tied_narrowed": sum(1 < len(x["after"]) < len(x["before"]) for x in rows),
            "prior_unique_lost": sum(len(x["before"]) == 1 and x["before"] != x["after"] for x in rows),
            "rows": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    source, output = args.input_dir.resolve(), args.output_dir.resolve()
    if output.is_relative_to(source) or not output.is_relative_to(ROOT / "outputs"):
        parser.error("write the diagnostic to a separate run under outputs")
    manifest = read_manifest(source)
    context = make_context("stage2", manifest)
    p1, p2 = (ROOT / "outputs" / f"{stage}_20261202" for stage in ("p1", "p2"))
    calibration = json.loads((p1 / "frozen_calibration.json").read_text(encoding="utf-8"))
    reference = json.loads((p2 / "run_phase.json").read_text(encoding="utf-8"))
    if context.version != calibration["dataset"] or manifest != reference["source_manifest"]:
        raise ValueError("require the frozen stage2 release")
    before = read_jsonl(p2 / "phase_assertions.jsonl", "sample_id")
    p1_rows = read_jsonl(p1 / "task1_assertions.jsonl", "sample_id")
    p9 = json.loads((ROOT / "outputs/p9_20261203/task1_ties.json").read_text(encoding="utf-8"))
    subset = [row["sample_id"] for row in p9["rows"] if row["selected_from_tie"]]
    questions = [q for kind in ("segment", "region") for q in iter_questions(source, context, kind)]
    if len(questions) != 200 or len(subset) != 105 or any(q.has_answer_field for q in questions):
        raise ValueError("require 200 unlabeled questions and the P9 cohort")
    after = {q.identifier: evaluate(q, p1_rows[q.identifier], calibration["tolerances"],
                                    phase_policy=p10_phases) for q in questions}
    metrics = {"all": compare(before, after, list(after)), "p9_105": compare(before, after, subset),
               "dataset": context.version, "source_sha256": sha256((p2 / "phase_assertions.jsonl").read_bytes()).hexdigest()}
    output.mkdir(parents=True, exist_ok=True)
    evidence = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in after.values()).encode("utf-8")
    metrics["phase_assertions_sha256"] = sha256(evidence).hexdigest()
    _write_atomic(output / "phase_assertions.jsonl", evidence)
    _write_atomic(output / "task1_summary.json", (json.dumps(metrics, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    run = {"dataset": context.version, "source_manifest": manifest, "phase_policy": "p10",
           "phase_assertions_sha256": metrics["phase_assertions_sha256"],
           "p2_evidence_sha256": metrics["source_sha256"]}
    _write_atomic(output / "run_phase.json", (json.dumps(run, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    print(json.dumps({key: {k: v for k, v in metrics[key].items() if k != "rows"} for key in ("all", "p9_105")},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
