"""Freeze a calibration split and run P1 CPU diagnostics (@req REQ-15, REQ-49)."""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import pairwise
from math import ceil
from pathlib import Path
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from b01.data.readers import iter_csv_tracks, iter_questions, make_context, read_manifest
from b01.tools.kinematics import TrackSeries, displacement, interpolate, signed_angle
from p0_audit import write_json
from p1_assertions import analyze_question
from p1_retrieval import audit_retrieval

CASE_FILE = Path(__file__).with_name("p1_retrieval_cases.json")
P0_BASELINE = ROOT / "outputs/p0_20261202/results/task1_assertions.jsonl"
INPUT_COUNTS = {"segment": 100, "region": 100, "retrieval": 100}
FROZEN_COMPONENTS = [
    Path(__file__), Path(__file__).with_name("p1_assertions.py"),
    Path(__file__).with_name("p1_retrieval.py"), CASE_FILE,
    ROOT / "src/b01/tools/kinematics.py", ROOT / "src/b01/tools/events.py",
    Path(__file__).with_name("p0_task1.py"),
]
STRATA = {"segment": 25, "region_rule": 5, "region_event": 20}
SPLIT_SALT = "b01-p1-20261202-v1"


def version():
    return sha256(b"".join(sha256(p.read_bytes()).digest() for p in FROZEN_COMPONENTS)).hexdigest()


def kind_of(question):
    if question.kind != "region":
        return question.kind
    return "region_rule" if "[区域规则]" in question.instruction.partition("A.")[0] else "region_event"


def split(questions):
    cohorts = {"calibration": [], "holdout": [], "audit": []}
    for kind, size in STRATA.items():
        ordered = sorted((q for q in questions if kind_of(q) == kind),
                         key=lambda q: sha256(f"{SPLIT_SALT}:{kind}:{q.identifier}".encode()).digest())
        if len(ordered) != size * 4:
            raise ValueError(f"unexpected input count for stratum {kind}")
        cohorts["calibration"].extend(ordered[:size])
        cohorts["holdout"].extend(ordered[size:2*size])
        cohorts["audit"].extend(ordered[2*size:])
    return cohorts


def ids(cohorts):
    return {name: [q.identifier for q in group] for name, group in cohorts.items()}


def quantile(values, probability):
    values = sorted(values)
    if not values:
        raise ValueError("no calibration observations for the requested field")
    return values[max(0, ceil(probability * len(values)) - 1)]


def calibration_parameters(questions):
    """Use observation resolution, without scoring answer choices."""
    residuals = defaultdict(list)
    for question in questions:
        track = TrackSeries.from_trajectory(question.trajectory)
        points = track.samples
        for a, b in pairwise(points):
            gap = b.t - a.t
            if gap <= track.max_gap:
                residuals["duration"].append((gap / 2, gap / 2))
        for a, center, b in zip(points, points[1:], points[2:]):
            if b.t - a.t > track.max_gap:
                continue
            estimate = interpolate(a, b, center.t)
            for field, floor in (("speed", 1.0), ("height", 10.0)):
                actual, predicted = getattr(center, field), getattr(estimate, field)
                if actual is not None and predicted is not None:
                    residuals[field].append((abs(actual - predicted), max(abs(actual), floor)))
            if center.heading is not None and estimate.heading is not None:
                residuals["heading"].append((abs(signed_angle(center.heading - estimate.heading)), 1))
            if a.height is not None and center.height is not None and b.height is not None:
                measured_rate = (center.height - a.height) / (center.t - a.t)
                following_rate = (b.height - center.height) / (b.t - center.t)
                chord_rate = (b.height - a.height) / (b.t - a.t)
                # Opposing slopes represent a transition, not an uncertainty estimate for one stable rate.
                if measured_rate * following_rate > 0:
                    residuals["height_rate"].append((abs(measured_rate - chord_rate), abs(chord_rate)))
            if a.xy is not None and center.xy is not None and b.xy is not None:
                measured = displacement(a.xy, center.xy)[0] + displacement(center.xy, b.xy)[0]
                chord = displacement(a.xy, b.xy)[0]
                residuals["distance"].append((abs(measured - chord), max(measured, 1.0)))
    parameters = {}
    for field in ("duration", "speed", "height", "height_rate", "heading", "distance"):
        data = residuals[field]
        absolute = quantile([error for error, _ in data], 0.9 if field in {"heading", "duration"} else 0.5)
        relative = (quantile([error / reference for error, reference in data], 0.90)
                    if field not in {"duration", "heading"} else 0.0)
        parameters[field] = {"abs": absolute, "rel": relative, "observations": len(data)}
    return parameters


def report_group(rows, prior):
    groups = {"all": rows, **{kind: [row for row in rows if row["kind"] == kind] for kind in STRATA}}
    output = {}
    for name, selected in groups.items():
        by_kind = defaultdict(Counter)
        uncovered = 0
        for row in selected:
            for option in row["options"]:
                assertions = option["assertions"]
                uncovered += not any(a["status"] != "unknown" for a in assertions)
                for assertion in assertions:
                    by_kind[assertion["kind"]][assertion["status"]] += 1
        former_ties = [row for row in selected if prior[row["sample_id"]] == 4]
        output[name] = {
            "questions": len(selected), "options": 4 * len(selected),
            "unique_zero": sum(r["unique_zero"] for r in selected),
            "unique_minimum": sum(r["unique_minimum"] for r in selected),
            "unique_zero_with_all_options_checked": sum(r["unique_zero"] and r["all_options_checked"] for r in selected),
            "unique_minimum_with_all_options_checked": sum(r["unique_minimum"] and r["all_options_checked"] for r in selected),
            "all_options_checked": sum(r["all_options_checked"] for r in selected),
            "all_options_resolved": sum(r["all_options_resolved"] for r in selected),
            "zero_contradiction_option_distribution": dict(sorted(Counter(r["zero_contradictions"] for r in selected).items())),
            "options_without_facts": uncovered,
            "p0_four_zero": len(former_ties),
            "p0_four_zero_to_unique_zero": sum(r["unique_zero"] for r in former_ties),
            "p0_four_zero_to_unique_minimum": sum(r["unique_minimum"] for r in former_ties),
            "p0_four_zero_to_unique_minimum_with_all_options_checked": sum(
                r["unique_minimum"] and r["all_options_checked"] for r in former_ties),
            "assertion_types": {k: dict(v) for k, v in sorted(by_kind.items())},
        }
    return output


def task1(questions, cohorts, output, frozen, baseline):
    prior = {}
    with baseline.open(encoding="utf-8") as stream:
        for line in stream:
            old = json.loads(line)
            prior[old["sample_id"]] = old["zero_contradictions"]
    if prior.keys() != {q.identifier for q in questions} or list(prior.values()).count(4) != 116:
        raise ValueError("P0 release identities or 116 all-zero diagnostic rows are inconsistent")
    results = {}
    by_cohort = {}
    for name in ("calibration", "holdout", "audit"):
        rows = [analyze_question(q, frozen["tolerances"]) for q in cohorts[name]]
        results[name] = report_group(rows, prior)
        by_cohort[name] = rows
    all_rows = [row for rows in by_cohort.values() for row in rows]
    results["total"] = report_group(all_rows, prior)
    with (output / "task1_assertions.jsonl").open("x", encoding="utf-8", newline="\n") as stream:
        for name, rows in by_cohort.items():
            for row in rows:
                stream.write(json.dumps({"cohort": name, **row}, ensure_ascii=False, default=str) + "\n")
    write_json(output / "task1_summary.json", {"p0_assertions_sha256": sha256(baseline.read_bytes()).hexdigest(),
               "cohorts": results, "winner_selection": "none_same_contradiction_counter"})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--mode", required=True, choices=("freeze", "task1", "retrieval"))
    parser.add_argument("--p0-assertions", type=Path, default=P0_BASELINE)
    args = parser.parse_args()
    origin, output = args.input_dir.resolve(), args.output_dir.resolve()
    if origin.is_relative_to(output) or output.is_relative_to(origin):
        parser.error("input and output directories must be disjoint")
    output.mkdir(parents=True, exist_ok=True)
    started = monotonic()
    hashes = read_manifest(origin)
    ctx = make_context("stage2", hashes)
    digest = version()
    groups = {name: tuple(iter_questions(origin, ctx, name)) for name in INPUT_COUNTS}
    if {k: len(v) for k, v in groups.items()} != INPUT_COUNTS or any(
            q.has_answer_field for group in groups.values() for q in group):
        raise ValueError("expected official stage2 without labels")
    questions = groups["segment"] + groups["region"]
    cohorts = split(questions)
    snapshot = output / "frozen_calibration.json"
    if args.mode == "freeze":
        frozen = {"dataset": ctx.version, "rules_sha256": digest, "split_salt": SPLIT_SALT,
                  "split": ids(cohorts), "tolerances": calibration_parameters(cohorts["calibration"]),
                  "basis": "leave-one-interior-observation residuals on 50 calibration questions",
                  "method": ("median absolute plus p90 relative for approximate values; angle and time p90 absolute; "
                             "vertical-rate residuals only on concordant adjacent slopes"),
                  "used_official_correct_choices": False}
        write_json(snapshot, frozen)
        print(json.dumps({"frozen": {k: len(v) for k, v in frozen["split"].items()},
                          "tolerances": frozen["tolerances"]}), flush=True)
    else:
        frozen = json.loads(snapshot.read_text(encoding="utf-8"))
        if (frozen["dataset"], frozen["rules_sha256"], frozen["split"]) != (ctx.version, digest, ids(cohorts)):
            raise ValueError("calibration was not frozen with this dataset, split and code")
        if args.mode == "task1":
            counts = task1(questions, cohorts, output, frozen, args.p0_assertions)
            print(json.dumps({name: {k: g["all"][k] for k in ("questions", "unique_zero", "unique_minimum",
                              "p0_four_zero_to_unique_minimum")} for name, g in counts.items()}), flush=True)
        else:
            cases = json.loads(CASE_FILE.read_text(encoding="utf-8"))
            result = audit_retrieval(iter_csv_tracks(origin, ctx), groups["retrieval"], cases)
            if result["tracks"] != 15_000:
                raise ValueError(f"unexpected count for stage2 CSV: {result['tracks']}")
            write_json(output / "task2_summary.json", result)
            print(json.dumps({"distribution": result["distribution"], "tracks": result["tracks"]}), flush=True)
    if hashes != read_manifest(origin):
        raise RuntimeError("the input release changed")
    write_json(output / f"run_{args.mode}.json", {"source_manifest": hashes, "dataset": ctx.version,
               "rules_sha256": digest, "elapsed_seconds": round(monotonic() - started, 2)})


if __name__ == "__main__":
    main()
