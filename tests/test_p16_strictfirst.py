"""Regression tests for strict membership, ranking and evaluation (@req REQ-39)."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from p16_strictfirst import build_audit, rerank, summarize


class StrictFirstTests(unittest.TestCase):
    def test_promotes_past_tenth_and_missing_strict_items(self):
        old = [f"t{i}" for i in range(1, 13)]
        strict = {"q": {"t1", "t12", "outside"}}
        margins = {"q": {"t1": {"minimum": .05, "mean": .3},
                          "t12": {"minimum": .3, "mean": .4},
                          "outside": {"minimum": .2, "mean": .5}}}
        near = {"q": {"t8": {"key": (1, 0, .18, .18)}, "near": {"key": (1, 0, .12, .12)}}}
        _, evidence = build_audit({"q": old}, strict, margins, near)
        row = evidence["q"]
        self.assertEqual(row["ranked_ids"][:5], ["t12", "outside", "t1", "near", "t8"])
        self.assertEqual((row["before_top10"], row["after_top10"], row["denominator"]), (1, 3, 3))
        self.assertEqual(row["before_ranks"]["t12"], 12)

    def test_dense_group_preserves_p8_strict_membership(self):
        old = [f"t{i}" for i in range(12)]
        strict = set(old) | {"outside"}
        margins = {ident: {"minimum": .1, "mean": .2} for ident in old}
        margins["outside"] = {"minimum": .9, "mean": .9}
        groups = rerank(old, strict, margins, {})
        self.assertEqual(groups, (old, [], []))
        _, rows = build_audit({"q": old}, {"q": strict}, {"q": margins}, {"q": {}})
        self.assertEqual(rows["q"]["denominator"], 12)
        self.assertEqual(rows["q"]["after_proxy"], 10 / 12)

    def test_zero_hits_do_not_enter_proxy_denominator(self):
        old = [f"t{i}" for i in range(10)]
        _, rows = build_audit({"q": old}, {"q": set()}, {"q": {}}, {"q": {}})
        self.assertEqual(rows["q"]["ranked_ids"], old)
        self.assertIsNone(rows["q"]["before_proxy"])
        self.assertIsNone(summarize(list(rows.values()))["after_proxy"])


if __name__ == "__main__":
    unittest.main()
