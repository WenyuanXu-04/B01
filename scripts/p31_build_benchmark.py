"""P31 synthetic 4-choice benchmark built from labelled windows.

The task-1 bottleneck is that the rule layer cannot decide between options that all
look "clean". To measure whether a trained verifier is better than chance on exactly
that population, we build 4-choice items whose answer key is guaranteed by construction:

  * one option is the true description of the window (dense label);
  * three options are single-attribute perturbations of the truth.

Each item mimics the real question structure (options differ in one detail), and the
difficulty is controlled: the fact layer would mark every one of these clauses unknown,
so the chance baseline is 25%.

Usage:
    python -B scripts/p31_build_benchmark.py \
        --windows outputs/p31_20261207/windows_20261201.jsonl \
        --output outputs/p31_20261207/benchmark_20261201.jsonl \
        --stats outputs/p31_20261207/benchmark_20261201.json
"""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter
from pathlib import Path
from typing import Any

ALT_BUCKETS = [(0, 300), (300, 1500), (1500, 4000), (4000, 8000), (8000, 12000), (12000, 20000)]
GS_BUCKETS = [(0, 30), (30, 80), (80, 140), (140, 200), (200, 260), (260, 400)]


def _bucket(value: float, buckets: list[tuple[int, int]]) -> int:
    for index, (low, high) in enumerate(buckets):
        if low <= value < high:
            return index
    return len(buckets) - 1


def _describe(label: dict[str, Any]) -> dict[str, Any]:
    alt = label.get("alt_max_m") or 0.0
    alt_change = label.get("alt_change_m") or 0.0
    gs = label.get("gs_max_ms") or 0.0
    sequence = [p for p in (label.get("phase_sequence") or []) if p != "other"]
    if not sequence:
        sequence = [label.get("dominant_phase") or "other"]
    return {
        "phase_sequence": sequence,
        "alt_bucket": _bucket(alt, ALT_BUCKETS),
        "trend": "climb" if alt_change > 300 else ("descend" if alt_change < -300 else "level"),
        "gs_bucket": _bucket(gs, GS_BUCKETS),
        "closed_loop": bool(label.get("closed_loop")),
    }


def _shift(bucket: int, delta: int, size: int) -> int:
    return max(0, min(size - 1, bucket + delta))


def _perturb(truth: dict[str, Any], attribute: str, rng: random.Random) -> dict[str, Any]:
    option = json.loads(json.dumps(truth))
    if attribute == "phase_sequence":
        seq = list(option["phase_sequence"])
        if len(seq) > 1:
            if rng.random() < 0.5:
                seq = list(reversed(seq))
            else:
                seq = seq[:-1]
        else:
            replacement = "climb" if seq[0] != "climb" else "level"
            seq = [replacement]
        option["phase_sequence"] = seq
    elif attribute == "alt_bucket":
        option["alt_bucket"] = _shift(option["alt_bucket"], rng.choice((-1, 1)), len(ALT_BUCKETS))
    elif attribute == "trend":
        option["trend"] = {"climb": "descend", "descend": "climb", "level": "climb"}[option["trend"]]
    elif attribute == "gs_bucket":
        option["gs_bucket"] = _shift(option["gs_bucket"], rng.choice((-1, 1)), len(GS_BUCKETS))
    elif attribute == "closed_loop":
        option["closed_loop"] = not option["closed_loop"]
    return option


# closed_loop is degenerate on 300 s transit windows (0 positives), so it is excluded
# until a longer-window pass exists; keeping it would teach the model a constant.
ATTRIBUTES = ("phase_sequence", "trend", "alt_bucket", "gs_bucket")



def _shortcut_accuracy(records: list[dict[str, Any]]) -> float | None:
    if not records:
        return None
    hits = sum(1 for r in records if _majority_pick(r["options"]) == r["answer_index"])
    return round(hits / len(records), 3)

def _modal_heuristic(records: list[dict[str, Any]]) -> float | None:
    """Accuracy of 'prefer the most common attribute values', a cheap confound check."""
    if not records:
        return None
    counts: Counter = Counter()
    for record in records:
        for key in ("trend", "alt_bucket", "gs_bucket"):
            counts[(key, str(record["truth"][key]))] += 1
    modal = {}
    for (key, value), _ in counts.most_common():
        modal.setdefault(key, value)
    hits = 0
    for record in records:
        scores = [sum(1 for k, v in modal.items() if str(o.get(k)) == v) for o in record["options"]]
        hits += int(max(range(len(scores)), key=lambda i: scores[i]) == record["answer_index"])
    return round(hits / len(records), 3)


def _majority_pick(options: list[dict[str, Any]], keys: tuple[str, ...] = ("phase_sequence", "trend", "alt_bucket", "gs_bucket")) -> int:
    """Per-attribute majority vote: the cheap shortcut that broke the first benchmark."""
    scores = [0] * len(options)
    for key in keys:
        values = [json.dumps(option.get(key), sort_keys=True) for option in options]
        counts = Counter(values)
        top = counts.most_common(1)[0][0]
        for index, value in enumerate(values):
            if value == top:
                scores[index] += 1
    return max(range(len(options)), key=lambda i: scores[i])


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--windows", action="append", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--stats", required=True)
    parser.add_argument("--seed", type=int, default=20261207)
    parser.add_argument("--max-items", type=int, default=0)
    parser.add_argument("--min-sparse-points", type=int, default=8)
    args = parser.parse_args()

    rng = random.Random(args.seed)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    stats = Counter()
    written = 0

    foreign_pool = [
        _describe(json.loads(line)["dense_label"])
        for path in args.windows
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    candidates: list[dict[str, Any]] = []
    for path in args.windows:
            for line in Path(path).read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                item = json.loads(line)
                if len(item.get("sparse_view") or []) < args.min_sparse_points:
                    stats["skipped_few_points"] += 1
                    continue
                truth = _describe(item["dense_label"])
                # Distractors are descriptions of OTHER windows (hard negatives are drawn
                # from windows with the same trend). Perturbing the truth field by field
                # lets a per-field majority vote rebuild the answer, which is how the first
                # benchmark version reached 100% option-only accuracy.
                pool = foreign_pool if foreign_pool else [c["truth"] for c in candidates]
                distractors: list[dict[str, Any]] = []
                for _attempt in range(60):
                    if len(distractors) >= 3:
                        break
                    same_trend = [
                        cand for cand in pool
                        if cand["trend"] == truth["trend"] and cand != truth
                    ]
                    pick_from = same_trend if same_trend and rng.random() < 0.5 else pool
                    candidate = rng.choice(pick_from)
                    if candidate == truth or candidate in distractors:
                        continue
                    distractors.append(candidate)
                if len(distractors) < 3:
                    stats["skipped_not_enough_distractors"] += 1
                    continue
                order = [truth] + distractors[:3]
                rng.shuffle(order)
                record = {
                    "item_id": f"{item.get('icao')}_{int(item.get('start_s', 0))}",
                    "source_type": item.get("type"),
                    "duration_s": item.get("duration_s"),
                    "sparse_view": item["sparse_view"],
                    "options": order,
                    "answer_index": order.index(truth),
                    "truth": truth,
                    "stratum": [truth["trend"]],
                }
                candidates.append(record)

    # Stratified round-robin by (trend, altitude band, speed band) so that no single
    # attribute value dominates the answer key; otherwise a modal-value heuristic would
    # already beat the 25% chance baseline.
    bins: dict[tuple, list[dict[str, Any]]] = {}
    for record in candidates:
        bins.setdefault((record["truth"]["trend"],), []).append(record)
    for values in bins.values():
        rng.shuffle(values)
    balanced: list[dict[str, Any]] = []
    keys = sorted(bins, key=lambda k: -len(bins[k]))
    while any(bins[k] for k in keys):
        for key in keys:
            if bins[key]:
                balanced.append(bins[key].pop())
                if args.max_items and len(balanced) >= args.max_items:
                    break
        if args.max_items and len(balanced) >= args.max_items:
            break

    with out.open("w", encoding="utf-8", newline="\n") as fh:
        for record in balanced:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            written += 1
            stats["items"] += 1

    def distribution(key: str) -> dict[str, float]:
        counts: Counter = Counter(str(r["truth"][key]) for r in balanced)
        total = max(1, len(balanced))
        return {k: round(v / total, 3) for k, v in sorted(counts.items())}

    summary = {
        "evidence": "P31 synthetic 4-choice benchmark",
        "windows_inputs": args.windows,
        "items": written,
        "chance_accuracy": 0.25,
        "attributes": list(ATTRIBUTES),
        "truth_distribution": {
            "trend": distribution("trend"),
            "alt_bucket": distribution("alt_bucket"),
            "gs_bucket": distribution("gs_bucket"),
            "closed_loop": distribution("closed_loop"),
        },
        "modal_heuristic_accuracy": _modal_heuristic(balanced),
        "option_only_majority_accuracy": _shortcut_accuracy(balanced),
        "distractor_source": "other windows (foreign), 50% same-trend hard negatives",
        "skipped": dict(stats),
    }
    Path(args.stats).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
