"""Counterexamples for independent semantic alternatives (@req REQ-39)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import sys
import unittest

from b01.tools.kinematics import Span

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from p5_candidates import prepare
from p18_semantics import alternatives, cumulative_evidence, next_after_check, ordered_check, overlap_variant


class SemanticVariantsTests(unittest.TestCase):
    def test_cumulative_union_deduplicates_overlap_without_counting_a_gap(self):
        choices = {"a": (Span(0, 70), Span(40, 100), Span(180, 230))}
        case = SimpleNamespace(events={"a": ["cruise", 150]})
        row = cumulative_evidence(case, choices)["a"]
        self.assertEqual(row["union_s"], 150)
        self.assertEqual(row["parts"], [[0, 100], [180, 230]])
        case.events["a"][1] = 151
        self.assertIsNone(cumulative_evidence(case, choices))

    def test_next_event_can_be_late_but_cannot_skip_to_another_episode(self):
        rule = ["direct", "a", "b", 75]
        first = Span(210, 220)
        alternative = Span(215, 260)
        later = Span(400, 520)
        check = next_after_check({"b": (first, later, alternative)})
        self.assertTrue(check(rule, {"a": Span(0, 100), "b": alternative}, None, {}, {}))
        self.assertFalse(check(rule, {"a": Span(0, 100), "b": later}, None, {}, {}))
        self.assertTrue(ordered_check(rule, {"a": Span(0, 100), "b": later}, None, {}, {}))

    def test_overlap_preserves_explicit_minimum_and_duration_variant_is_separate(self):
        q = SimpleNamespace(identifier="example", regions=())
        graph = {"events": {"a": ["orbit", 600], "b": ["height_hold", 300]},
                 "relations": [["contains", "a", "b"], ["coincide", ["a", "b"], 180]]}
        case = prepare(q, graph)
        variants = alternatives(case)
        self.assertEqual(variants["overlap"].relations[0][1], ["coincide", ["a", "b"], 180])
        self.assertEqual(variants["overlap"].events, case.events)
        self.assertEqual(variants["cumulative"].relations, case.relations)
        naked = prepare(q, {**graph, "relations": [["contains", "a", "b"]]})
        self.assertEqual(overlap_variant(naked).relations[0][1][-1], 0)
        self.assertEqual(overlap_variant(naked, require_inner_minimum=True).relations[0][1][-1], 300)


if __name__ == "__main__":
    unittest.main()
