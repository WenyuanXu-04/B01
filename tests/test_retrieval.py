"""Synthetic vector retrieval tests; no competition questions or answers."""
from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from b01.retrieval import IndexIdentity, RetrievalIndexError, VectorIndex, rank_query
from b01.submission import SubmissionSampleSpec, validate_submission


class RetrievalTests(unittest.TestCase):
    """Verify identity isolation, cosine ranking and official projection."""

    def identity(self, **changes):
        """Return a fictional fully identified two-dimensional index."""
        fields = {
            "stage": "synthetic-stage",
            "dataset_version": "dataset-sha256",
            "model_id": "synthetic/model",
            "model_revision": "model-revision",
            "representation_id": "synthetic-representation-v1",
            "vector_dimension": 2,
        }
        fields.update(changes)
        return IndexIdentity(**fields)

    def index(self):
        """Build three simple directions with deliberately unsorted IDs."""
        return VectorIndex(self.identity(), {
            "track_c": [0.0, 1.0],
            "track_b": [1.0, 1.0],
            "track_a": [1.0, 0.0],
        })

    def test_cosine_top_k_and_official_projection(self):
        """@req REQ-37: rank by cosine and emit only official task-two fields."""
        result = rank_query(self.index(), "query_synthetic", [1.0, 0.0], top_k=2)
        self.assertEqual([hit.item_id for hit in result.hits], ["track_a", "track_b"])
        self.assertAlmostEqual(result.hits[0].score, 1.0)
        self.assertAlmostEqual(result.hits[1].score, 1 / math.sqrt(2))
        self.assertEqual(result.to_submission_result(), [
            {"序号": 1, "航迹编号": "track_a"},
            {"序号": 2, "航迹编号": "track_b"},
        ])
        self.assertNotIn("score", str(result.to_submission_result()))

    def test_projection_passes_submission_contract(self):
        """@req REQ-37 @req REQ-43: ranking output joins the submission boundary."""
        result = rank_query(self.index(), "query_synthetic", [1.0, 0.0], top_k=2)
        records = [{"样本编号": result.query_id, "结果": result.to_submission_result()}]
        specs = [SubmissionSampleSpec(
            result.query_id, "task2", top_k=2, allowed_item_ids=set(self.index().item_ids)
        )]
        self.assertEqual(validate_submission(records, specs)[0], records[0])

    def test_ties_use_item_id_not_input_order(self):
        """@req REQ-37: equal scores are deterministic across construction order."""
        embeddings = [("z", [1.0, 0.0]), ("a", [2.0, 0.0])]
        first = VectorIndex(self.identity(), embeddings)
        second = VectorIndex(self.identity(), reversed(embeddings))
        self.assertEqual([hit.item_id for hit in first.search([1, 0], top_k=2)], ["a", "z"])
        self.assertEqual([hit.item_id for hit in second.search([1, 0], top_k=2)], ["a", "z"])
        self.assertEqual(first.digest, second.digest)

    def test_candidate_subset_is_exact_and_traced(self):
        """@req REQ-37: exact-tool candidates constrain but do not rewrite scores."""
        result = rank_query(
            self.index(), "query_synthetic", [1, 0], top_k=2,
            candidate_ids=["track_b", "track_c"],
        )
        self.assertEqual(result.candidate_policy, "explicit")
        self.assertEqual([hit.item_id for hit in result.hits], ["track_b", "track_c"])
        self.assertEqual(result.as_evidence()["index_digest"], self.index().digest)

    def test_invalid_candidates_and_top_k_fail(self):
        """@req REQ-37: no unknown, duplicate or fabricated candidates are allowed."""
        index = self.index()
        invalid = [[], ["track_a", "track_a"], ["unknown"]]
        for candidates in invalid:
            with self.subTest(candidates=candidates), self.assertRaises(RetrievalIndexError):
                index.search([1, 0], top_k=1, candidate_ids=candidates)
        for top_k in (0, True, 4):
            with self.subTest(top_k=top_k), self.assertRaises(RetrievalIndexError):
                index.search([1, 0], top_k=top_k)  # type: ignore[arg-type]

    def test_vector_validation_rejects_dimension_zero_nonfinite_and_bool(self):
        """@req REQ-37: malformed embeddings never enter or query the index."""
        invalid_vectors = ([1], [0, 0], [float("nan"), 0], [True, 0])
        for vector in invalid_vectors:
            with self.subTest(vector=vector), self.assertRaises(RetrievalIndexError):
                VectorIndex(self.identity(), {"track": vector})
        with self.assertRaises(RetrievalIndexError):
            self.index().search([1], top_k=1)

    def test_non_sequence_numeric_iterables_are_supported(self):
        """@req REQ-37: array-like model output need not be a Python list."""
        vector = (value for value in (1.0, 0.0))
        index = VectorIndex(self.identity(), [("track", vector)])
        hits = index.search((value for value in (1.0, 0.0)), top_k=1)
        self.assertEqual(hits[0].item_id, "track")

    def test_duplicate_and_empty_item_ids_fail(self):
        """@req REQ-37: index membership is unambiguous."""
        with self.assertRaisesRegex(RetrievalIndexError, "duplicate"):
            VectorIndex(self.identity(), [("track", [1, 0]), ("track", [0, 1])])
        with self.assertRaises(RetrievalIndexError):
            VectorIndex(self.identity(), [("", [1, 0])])

    def test_digest_changes_with_identity_or_vector_content(self):
        """@req REQ-38: release/model/vector changes invalidate index identity."""
        base = VectorIndex(self.identity(), {"track": [1, 0]})
        changed_data = VectorIndex(
            self.identity(dataset_version="different-dataset"), {"track": [1, 0]}
        )
        changed_model = VectorIndex(
            self.identity(model_revision="different-model"), {"track": [1, 0]}
        )
        changed_vector = VectorIndex(self.identity(), {"track": [1, 1]})
        self.assertEqual(len({base.digest, changed_data.digest, changed_model.digest,
                              changed_vector.digest}), 4)

    def test_evidence_retains_query_and_limitations(self):
        """@req REQ-38: internal evidence cannot be confused with an official score."""
        evidence = rank_query(self.index(), "query_synthetic", [0, 1], top_k=1).as_evidence()
        self.assertEqual(evidence["query_id"], "query_synthetic")
        self.assertEqual(evidence["index_identity"], self.identity().as_dict())
        self.assertIn("not an official metric", evidence["limitation"])
        self.assertIn("cosine_score", evidence["hits"][0])

    def test_incomplete_identity_and_query_id_fail(self):
        """@req REQ-38: upstream identity cannot be omitted."""
        with self.assertRaises(RetrievalIndexError):
            self.identity(model_revision="")
        with self.assertRaises(RetrievalIndexError):
            rank_query(self.index(), "", [1, 0], top_k=1)


if __name__ == "__main__":
    unittest.main()
