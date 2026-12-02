"""Compare the shuffled task-one run against the frozen P5 release results (@req REQ-52)."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from p5_submission import _jsonl, _save, task1_metrics
from b01.tasks.task1 import load_phase_evidence, option_order_for, task1_input_manifest


def compare(source, evidence_dir, baseline, trial):
    previous, original, _, old_run = task1_metrics(source, evidence_dir, baseline)
    current, updated, _, new_run = task1_metrics(source, evidence_dir, trial)
    if previous["model"] != current["model"] or old_run["policy"].get("option_order") is not None:
        raise ValueError("expected the original P5 model and unpermuted baseline")
    if new_run["policy"].get("option_order") != "sample_sha256_shuffle_v1":
        raise ValueError("trial must use deterministic per-question option shuffling")
    if old_run["policy"] != {k: v for k, v in new_run["policy"].items() if k != "option_order"}:
        raise ValueError("run settings differ beyond option order")
    evidence, _ = load_phase_evidence(evidence_dir, task1_input_manifest(source))
    decisions = _jsonl(trial / "task1" / "decisions.jsonl")
    visible = Counter()
    bijections = Counter()
    transitions = Counter()
    for old, new, decision in zip(original, updated, decisions, strict=True):
        sample = old["样本编号"]
        label_map = dict(zip("ABCD", option_order_for(sample), strict=True))
        if not (sample == new["样本编号"] == decision["样本编号"]
                and label_map == decision["presented_to_original"]
                and label_map[decision["model_choice"]] == new["结果"]):
            raise ValueError("trial decision failed sample or original-letter checks")
        visible[decision["model_choice"]] += 1
        bijections.update(label_map.items())
        contradicted = {o["option"] for o in evidence[sample]["options"]
                        if any(a["status"] == "contradicted" for a in o["assertions"])}
        transitions[(old["结果"] in contradicted, new["结果"] in contradicted)] += 1
    count = previous["count"]
    return {
        "model": previous["model"], "questions": count, "p5": previous, "p6": current,
        "p6_displayed_choice_distribution": {letter: visible[letter] for letter in "ABCD"},
        "displayed_to_original_counts": {letter: {original: bijections[(letter, original)] for original in "ABCD"}
                                         for letter in "ABCD"},
        "contradiction_changes": {"resolved": transitions[(True, False)], "introduced": transitions[(False, True)]},
        "selected_contradiction_rate": {
            "p5": previous["selected_with_contradictions"] / count,
            "p6": current["selected_with_contradictions"] / count,
        },
        "adopt_permuted": current["selected_with_contradictions"] <= previous["selected_with_contradictions"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("input-dir", "phase-evidence", "baseline-dir", "trial-dir"):
        parser.add_argument(f"--{flag}", type=Path, required=True)
    args = parser.parse_args()
    trial = args.trial_dir.resolve()
    baseline, source = args.baseline_dir.resolve(), args.input_dir.resolve()
    if any(trial.is_relative_to(path) or path.is_relative_to(trial) for path in (baseline, source)):
        parser.error("trial, baseline, and source directories must be disjoint")
    report = compare(source, args.phase_evidence, baseline, trial)
    _save(trial / "comparison.json", report)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
