"""Independent synthetic checks for local metric definitions; no test answers."""
from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from b01.evaluation.metrics import (
    MetricInputError,
    accuracy,
    ndcg_at_k,
    recall_at_k,
)


class MetricTests(unittest.TestCase):
    """Verify hand-computable values, explicit conventions and failures."""

    def test_accuracy_exact_match_and_metadata(self):
        """@req REQ-41: task-one labels use macro exact matching."""
        report = accuracy(
            {"q1": "A", "q2": "B", "q3": "C"},
            {"q1": "A", "q2": "D", "q3": "C"},
        )
        self.assertAlmostEqual(report.value, 2 / 3)
        self.assertEqual(report.per_query, {"q1": 1.0, "q2": 0.0, "q3": 1.0})
        self.assertEqual(report.as_dict()["average"], "macro")

    def test_accuracy_rejects_query_mismatch_and_invalid_labels(self):
        """@req REQ-41: missing labels cannot be hidden in a denominator."""
        with self.assertRaisesRegex(MetricInputError, "query identifiers differ"):
            accuracy({"q1": "A"}, {"q2": "A"})
        for label in ("", 1, None):
            with self.subTest(label=label), self.assertRaises(MetricInputError):
                accuracy({"q": "A"}, {"q": label})  # type: ignore[arg-type]

    def test_recall_at_k_uses_positive_relevance_and_macro_average(self):
        """@req REQ-41: set recall is independently hand-computable."""
        truth = {"q1": {"a": 2, "b": 1, "c": 0}, "q2": {"d": 1}}
        predicted = {"q1": ["a", "x", "b"], "q2": ["x", "d"]}
        report = recall_at_k(truth, predicted, k=2)
        self.assertEqual(report.per_query, {"q1": 0.5, "q2": 1.0})
        self.assertEqual(report.value, 0.75)
        self.assertEqual(report.k, 2)
        self.assertEqual(report.empty_target, "error")

    def test_ndcg_matches_manual_discount(self):
        """@req REQ-41: exponential-gain nDCG matches its written formula."""
        truth = {"q": {"a": 3, "b": 2, "c": 1}}
        predicted = {"q": ["b", "a", "missing"]}
        actual = ndcg_at_k(truth, predicted, k=3, gain="exp2")
        dcg = 3 / math.log2(2) + 7 / math.log2(3)
        ideal = 7 / math.log2(2) + 3 / math.log2(3) + 1 / math.log2(4)
        self.assertAlmostEqual(actual.value, dcg / ideal)
        self.assertEqual(actual.gain, "exp2")

    def test_ndcg_gain_scheme_is_not_implicit(self):
        """@req REQ-42: alternative gain conventions remain distinguishable."""
        truth = {"q": {"a": 3, "b": 1}}
        predicted = {"q": ["b", "a"]}
        linear = ndcg_at_k(truth, predicted, k=2, gain="linear")
        exponential = ndcg_at_k(truth, predicted, k=2, gain="exp2")
        self.assertNotEqual(linear.value, exponential.value)
        self.assertEqual(linear.as_dict()["gain"], "linear")
        self.assertEqual(exponential.as_dict()["gain"], "exp2")

    def test_empty_relevance_requires_explicit_policy(self):
        """@req REQ-41: undefined queries fail unless zero policy is selected."""
        truth = {"q": {"a": 0}}
        predicted = {"q": ["a"]}
        with self.assertRaisesRegex(MetricInputError, "no positively relevant"):
            recall_at_k(truth, predicted)
        self.assertEqual(recall_at_k(truth, predicted, empty_target="zero").value, 0)
        self.assertEqual(ndcg_at_k(truth, predicted, empty_target="zero").value, 0)

    def test_duplicate_ranked_items_are_rejected(self):
        """@req REQ-41: duplicates are errors, not silent free recall."""
        for metric in (recall_at_k, ndcg_at_k):
            with self.subTest(metric=metric.__name__), self.assertRaisesRegex(
                MetricInputError, "duplicate"
            ):
                metric({"q": {"a": 1}}, {"q": ["a", "a"]})

    def test_invalid_relevance_is_rejected(self):
        """@req REQ-41: bool, negative and non-finite grades never score."""
        for grade in (True, -1, float("nan"), float("inf")):
            with self.subTest(grade=grade), self.assertRaises(MetricInputError):
                recall_at_k({"q": {"a": grade}}, {"q": ["a"]})

    def test_invalid_k_and_gain_are_rejected(self):
        """@req REQ-42: metric definitions reject malformed configuration."""
        for k in (0, -1, True, 1.5):
            with self.subTest(k=k), self.assertRaises(MetricInputError):
                recall_at_k({"q": {"a": 1}}, {"q": ["a"]}, k=k)  # type: ignore[arg-type]
        with self.assertRaisesRegex(MetricInputError, "gain"):
            ndcg_at_k({"q": {"a": 1}}, {"q": ["a"]}, gain="unknown")  # type: ignore[arg-type]
        for metric in (recall_at_k, ndcg_at_k):
            with self.subTest(metric=metric.__name__), self.assertRaisesRegex(
                MetricInputError, "empty_target"
            ):
                metric({"q": {"a": 1}}, {"q": ["a"]}, empty_target="unknown")  # type: ignore[arg-type]

    def test_short_rankings_are_scored_without_padding(self):
        """@req REQ-41: absent ranks contribute no fabricated items."""
        truth = {"q": {"a": 1, "b": 1}}
        self.assertEqual(recall_at_k(truth, {"q": ["a"]}, k=10).value, 0.5)


if __name__ == "__main__":
    unittest.main()
