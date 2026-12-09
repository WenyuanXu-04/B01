"""P30: anatomy of task-1 ties, recomputed from the frozen P2 assertion record.

Answers three questions with evidence:
  1. Where is task-1 loss concentrated (which question type, how many options tie)?
  2. When options tie, is it because assertions were *refuted nowhere* but also
     *proven nowhere* (unknown-heavy), or because they are genuinely indistinguishable?
  3. Which assertion kinds account for the unknown mass, i.e. which claim types the
     current fact layer cannot decide?

Read-only over outputs/p2_20261202/phase_assertions.jsonl; writes JSON evidence only.

Usage:
    python -B scripts/p30_tie_anatomy.py \
        --assertions outputs/p2_20261202/phase_assertions.jsonl \
        --output outputs/p30_20261204/tie_anatomy.json
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--assertions",
        default="outputs/p2_20261202/phase_assertions.jsonl",
    )
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    rows: list[dict[str, Any]] = []
    with Path(args.assertions).open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))

    zero_dist: Counter[int] = Counter()
    zero_dist_by_kind: dict[str, Counter[int]] = defaultdict(Counter)
    status_by_kind: dict[str, Counter[str]] = defaultdict(Counter)
    unknown_in_zero_option: Counter[str] = Counter()
    per_question: list[dict[str, Any]] = []

    for row in rows:
        kind = str(row.get("kind"))
        zero = int(row.get("zero_contradictions", -1))
        zero_dist[zero] += 1
        zero_dist_by_kind[kind][zero] += 1

        option_summaries = []
        for option in row.get("options", []):
            counts: Counter[str] = Counter()
            for assertion in option.get("assertions", []):
                assert_kind = str(assertion.get("kind"))
                status = str(assertion.get("status"))
                counts[status] += 1
                status_by_kind[assert_kind][status] += 1
                if status in ("unknown", "unsupported", "indeterminate") and zero in (2, 3, 4):
                    unknown_in_zero_option[assert_kind] += 1
            option_summaries.append(
                {
                    "option": option.get("option"),
                    "n_assertions": sum(counts.values()),
                    "supported": counts.get("supported", 0),
                    "contradicted": counts.get("contradicted", 0),
                    "unknown": counts.get("unknown", 0)
                    + counts.get("unsupported", 0)
                    + counts.get("indeterminate", 0),
                }
            )

        per_question.append(
            {
                "sample_id": row.get("sample_id"),
                "kind": kind,
                "cohort": row.get("cohort"),
                "zero_contradictions": zero,
                "unique_zero": row.get("unique_zero"),
                "options": option_summaries,
            }
        )

    # For fully tied questions (4 clean options), how many assertions are unknown per option?
    tied = [q for q in per_question if q["zero_contradictions"] == 4]
    tied_option_unknown = [
        option["unknown"] for question in tied for option in question["options"]
    ]
    tied_option_supported = [
        option["supported"] for question in tied for option in question["options"]
    ]

    unknown_share_by_kind = {
        kind: {
            "total": sum(counter.values()),
            "unknown": counter.get("unknown", 0)
            + counter.get("unsupported", 0)
            + counter.get("indeterminate", 0),
            "supported": counter.get("supported", 0),
            "contradicted": counter.get("contradicted", 0),
            "unknown_share": round(
                (
                    counter.get("unknown", 0)
                    + counter.get("unsupported", 0)
                    + counter.get("indeterminate", 0)
                )
                / max(1, sum(counter.values())),
                4,
            ),
        }
        for kind, counter in sorted(
            status_by_kind.items(), key=lambda kv: -sum(kv[1].values())
        )
    }

    payload = {
        "evidence": "task-1 tie anatomy from frozen P2 assertions",
        "source": str(args.assertions),
        "questions": len(rows),
        "zero_contradiction_option_counts": {str(k): v for k, v in sorted(zero_dist.items())},
        "zero_contradiction_option_counts_by_kind": {
            kind: {str(k): v for k, v in sorted(counter.items())}
            for kind, counter in zero_dist_by_kind.items()
        },
        "fully_tied_questions": len(tied),
        "fully_tied_option_assertion_stats": {
            "unknown_per_option_mean": round(
                sum(tied_option_unknown) / max(1, len(tied_option_unknown)), 2
            ),
            "supported_per_option_mean": round(
                sum(tied_option_supported) / max(1, len(tied_option_supported)), 2
            ),
        },
        "assertion_kinds": unknown_share_by_kind,
        "phase_family": _family(
            unknown_share_by_kind, ("phase", "phase_sequence", "phase_duration_order", "rule_boundary_phase")
        ),
        "region_family": _family(
            unknown_share_by_kind,
            tuple(k for k in unknown_share_by_kind if k.startswith(("observed_", "sample_")) or k == "instant_membership"),
        ),
        "unknown_mass_in_tied_options_by_kind": dict(
            sorted(unknown_in_zero_option.items(), key=lambda kv: -kv[1])
        ),
        "questions": per_question,
    }

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        json.dumps(
            {
                "questions": payload["questions"],
                "zero_counts": payload["zero_contradiction_option_counts"],
                "by_kind": payload["zero_contradiction_option_counts_by_kind"],
                "fully_tied_option_stats": payload["fully_tied_option_assertion_stats"],
                "phase_family": payload["phase_family"],
                "region_family": payload["region_family"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    print("\ntop assertion kinds by unknown share:")
    for kind, stats in list(unknown_share_by_kind.items())[:8]:
        print(
            f"  {kind:<24} n={stats['total']:<5} unknown={stats['unknown_share']:.1%} "
            f"supported={stats['supported']} contradicted={stats['contradicted']}"
        )
    return 0


def _family(by_kind: dict[str, dict[str, float]], members: tuple[str, ...]) -> dict[str, Any]:
    total = sum(int(by_kind.get(name, {}).get("total", 0)) for name in members)
    unknown = sum(int(by_kind.get(name, {}).get("unknown", 0)) for name in members)
    supported = sum(int(by_kind.get(name, {}).get("supported", 0)) for name in members)
    contradicted = sum(int(by_kind.get(name, {}).get("contradicted", 0)) for name in members)
    all_unknown = sum(int(stats["unknown"]) for stats in by_kind.values())
    return {
        "kinds": list(members),
        "total": total,
        "unknown": unknown,
        "supported": supported,
        "contradicted": contradicted,
        "unknown_share": round(unknown / max(1, total), 4),
        "share_of_all_unknown": round(unknown / max(1, all_unknown), 4),
    }


if __name__ == "__main__":
    raise SystemExit(main())
