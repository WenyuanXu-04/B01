"""Replay all P8 queries with recomputed event evidence and explicit anchors."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from b01.data.readers import iter_csv_tracks, iter_questions, make_context, read_manifest
from p5_candidates import prepare
from p5_graphs import bind_explicit_relations
from p5_retrieval import _save
from p7_retrieval import scan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    p8 = ROOT / "outputs/p8_20261202/retrieval_scan"
    shortlist = json.loads((p8 / "shortlists.json").read_text(encoding="utf-8"))
    reference = json.loads((p8 / "strict_report.json").read_text(encoding="utf-8"))
    p10 = json.loads((ROOT / "outputs/p10_20261203/task2_scan.json").read_text(encoding="utf-8"))
    manifest = read_manifest(args.input_dir)
    context = make_context("stage2", manifest)
    if manifest != shortlist["manifest"] or context.version != p10["dataset"]:
        raise ValueError("P11 needs the exact diagnostic release")
    questions = list(iter_questions(args.input_dir, context, "retrieval"))
    old_graphs = {row.identifier: shortlist["queries"][row.identifier]["graph"] for row in questions}
    cases = [prepare(row, bind_explicit_relations(row, old_graphs[row.identifier])) for row in questions]
    # Reproduce the diagnostic's two literal graph corrections through the shared parser.
    for case in cases:
        sample = case.question.identifier
        if sample in p10["literal_graph_variants"] and (
            case.graph["relations"] != p10["literal_graph_variants"][sample]["graph"]["relations"]
        ):
            raise ValueError(f"explicit anchors failed to bind for {sample}")
    start = monotonic()
    hits, counts, tracks = scan(iter_csv_tracks(args.input_dir, context), cases,
                               reference["height_resolution_m"], strict_only=True)
    if tracks != set(shortlist["track_ids"]):
        raise ValueError("P11 did not scan the exact P8 library")
    rows = {}
    for case in cases:
        sample = case.question.identifier
        before, after = reference["queries"][sample]["p7_strict"], counts[sample]["strict"]
        rows[sample] = {"before": before, "after": after, "examples": hits[sample],
                        "graph": case.graph, "graph_changed": case.graph != old_graphs[sample],
                        "has_unsupported_complex_motion": any(event[0] == "complex_motion" for event in case.events.values())}
    result = {"dataset": context.version, "tracks": len(tracks), "queries": len(rows),
              "p10_zero_cohort": list(p10["questions"]),
              "p10_zeros_recovered": [sample for sample in p10["questions"] if rows[sample]["after"] > 0],
              "all_zeros_recovered": [sample for sample, row in rows.items() if row["before"] == 0 < row["after"]],
              "regressed_queries": [sample for sample, row in rows.items() if row["after"] < row["before"]],
              "elapsed_seconds": round(monotonic() - start, 2), "by_query": rows}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    _save(args.output, result)
    print(json.dumps({key: value for key, value in result.items() if key != "by_query"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
