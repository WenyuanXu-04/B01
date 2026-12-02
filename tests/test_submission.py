"""Synthetic submission contract tests; no official answers are generated."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from b01.submission import (
    SubmissionProvenance,
    SubmissionSampleSpec,
    SubmissionValidationError,
    load_submission,
    validate_submission,
    write_submission,
)


class SubmissionTests(unittest.TestCase):
    """Verify official shapes, exact coverage and safe artifact writing."""

    def setUp(self):
        """Create isolated fictional IDs and an output directory."""
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "submission.jsonl"
        self.specs = [
            SubmissionSampleSpec("segment_synthetic", "task1", allowed_options={"A", "B", "C", "D"}),
            SubmissionSampleSpec("retrieval_synthetic", "task2", top_k=2,
                                 allowed_item_ids={"track_a", "track_b", "track_c"}),
            SubmissionSampleSpec("joint_synthetic", "task3",
                                 allowed_item_ids={"text_a", "text_b"}),
        ]
        self.records = [
            {"样本编号": "segment_synthetic", "结果": "A"},
            {"样本编号": "retrieval_synthetic", "结果": [
                {"序号": 1, "航迹编号": "track_b"},
                {"序号": 2, "航迹编号": "track_a"},
            ]},
            {"样本编号": "joint_synthetic", "结果": {
                "相关文本编号": ["text_a"], "研判结论": "synthetic conclusion",
                "研判依据": "synthetic evidence",
            }},
        ]
        self.provenance = SubmissionProvenance(
            dataset_identity="synthetic-dataset-sha256",
            model_identity="synthetic-model-revision",
            config_identity="synthetic-config-sha256",
            code_identity="synthetic-git-commit",
        )

    def test_valid_submission_is_canonicalized_to_spec_order(self):
        """@req REQ-43: complete records have deterministic release order."""
        ordered = validate_submission(reversed(self.records), self.specs)
        self.assertEqual([record["样本编号"] for record in ordered],
                         [spec.sample_id for spec in self.specs])

    def test_missing_duplicate_and_unexpected_samples_are_rejected(self):
        """@req REQ-43: every release sample appears exactly once."""
        cases = [
            self.records[:-1],
            self.records + [self.records[0]],
            self.records + [{"样本编号": "unexpected", "结果": "A"}],
        ]
        for records in cases:
            with self.subTest(records=len(records)), self.assertRaises(SubmissionValidationError):
                validate_submission(records, self.specs)

    def test_top_level_unknown_or_missing_keys_are_rejected(self):
        """@req REQ-43: local metadata never leaks into the official schema."""
        for replacement in (
            {"样本编号": "segment_synthetic"},
            {"样本编号": "segment_synthetic", "结果": "A", "模型": "not allowed"},
        ):
            records = deepcopy(self.records)
            records[0] = replacement
            with self.subTest(replacement=replacement), self.assertRaises(SubmissionValidationError):
                validate_submission(records, self.specs)

    def test_task1_must_use_an_allowed_option(self):
        """@req REQ-43: task-one output is a permitted non-empty string."""
        for value in ("E", "", 1):
            records = deepcopy(self.records)
            records[0]["结果"] = value
            with self.subTest(value=value), self.assertRaises(SubmissionValidationError):
                validate_submission(records, self.specs)

    def test_task2_enforces_array_count_rank_uniqueness_and_library(self):
        """@req REQ-43: task-two follows per-question top_k and ranking schema."""
        invalid_results = [
            {"序号": 1, "航迹编号": "track_a"},
            [{"序号": 1, "航迹编号": "track_a"}],
            [{"序号": 2, "航迹编号": "track_a"}, {"序号": 1, "航迹编号": "track_b"}],
            [{"序号": 1, "航迹编号": "track_a"}, {"序号": 2, "航迹编号": "track_a"}],
            [{"序号": 1, "航迹编号": "track_a"}, {"序号": 2, "航迹编号": "unknown"}],
            [{"序号": 1, "航迹编号": "track_a", "分数": 1},
             {"序号": 2, "航迹编号": "track_b"}],
        ]
        for result in invalid_results:
            records = deepcopy(self.records)
            records[1]["结果"] = result
            with self.subTest(result=result), self.assertRaises(SubmissionValidationError):
                validate_submission(records, self.specs)

    def test_task3_public_shape_is_checked_without_semantic_judgment(self):
        """@req REQ-43: task-three structure is checked, not invented content."""
        invalid_results = [
            [],
            {"相关文本编号": ["text_a", "text_a"], "研判结论": "x", "研判依据": "y"},
            {"相关文本编号": ["unknown"], "研判结论": "x", "研判依据": "y"},
            {"相关文本编号": [], "研判结论": "", "研判依据": "y"},
        ]
        for result in invalid_results:
            records = deepcopy(self.records)
            records[2]["结果"] = result
            with self.subTest(result=result), self.assertRaises(SubmissionValidationError):
                validate_submission(records, self.specs)

    def test_invalid_specs_fail_before_records(self):
        """@req REQ-43: release-derived constraints cannot be ambiguous."""
        constructors = [
            lambda: SubmissionSampleSpec("q", "task2", top_k=0),
            lambda: SubmissionSampleSpec("q", "task1", top_k=1),
            lambda: SubmissionSampleSpec("", "task1"),
            lambda: SubmissionSampleSpec("q", "task2", top_k=1, allowed_options={"A"}),
            lambda: SubmissionSampleSpec("q", "task1", allowed_options=["A"]),
        ]
        for constructor in constructors:
            with self.subTest(constructor=constructor), self.assertRaises(SubmissionValidationError):
                constructor()

    def test_writer_outputs_utf8_lf_sha256_and_manifest(self):
        """@req REQ-44: successful output is exact, traceable and reloadable."""
        result = write_submission(self.path, self.records, self.specs, self.provenance)
        payload = self.path.read_bytes()
        self.assertFalse(payload.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"\r\n", payload)
        self.assertTrue(payload.endswith(b"\n"))
        self.assertEqual(result.sha256, hashlib.sha256(payload).hexdigest())
        self.assertEqual(load_submission(self.path), list(validate_submission(self.records, self.specs)))
        manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["submission_sha256"], result.sha256)
        self.assertEqual(manifest["record_count"], 3)
        self.assertEqual(manifest["task_counts"], {"task1": 1, "task2": 1, "task3": 1})
        self.assertEqual(manifest["provenance"], self.provenance.as_dict())
        self.assertNotIn("password", result.manifest_path.read_text(encoding="utf-8").lower())

    def test_writer_validation_failure_leaves_no_artifacts(self):
        """@req REQ-44: an invalid record never becomes a partial submission."""
        invalid = deepcopy(self.records)
        invalid[1]["结果"] = []
        with self.assertRaises(SubmissionValidationError):
            write_submission(self.path, invalid, self.specs, self.provenance)
        self.assertFalse(self.path.exists())
        self.assertFalse(self.path.with_name("submission.jsonl.manifest.json").exists())

    def test_writer_refuses_wrong_name_and_default_overwrite(self):
        """@req REQ-44: official naming and non-destructive default are enforced."""
        with self.assertRaisesRegex(SubmissionValidationError, "filename"):
            write_submission(self.root / "answer.jsonl", self.records, self.specs, self.provenance)
        write_submission(self.path, self.records, self.specs, self.provenance)
        before = self.path.read_bytes()
        with self.assertRaises(FileExistsError):
            write_submission(self.path, self.records, self.specs, self.provenance)
        self.assertEqual(self.path.read_bytes(), before)

    def test_explicit_overwrite_replaces_both_artifacts_without_backups(self):
        """@req REQ-44: an intentional rerun updates submission and manifest together."""
        write_submission(self.path, self.records, self.specs, self.provenance)
        changed = deepcopy(self.records)
        changed[0]["结果"] = "B"
        result = write_submission(
            self.path, changed, self.specs, self.provenance, overwrite=True
        )
        self.assertEqual(load_submission(self.path)[0]["结果"], "B")
        manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["submission_sha256"], result.sha256)
        self.assertEqual(list(self.root.glob("*.bak")), [])

    def test_failed_overwrite_rolls_back_both_existing_artifacts(self):
        """@req REQ-44: a mid-install failure restores the previous artifact pair."""
        original = write_submission(self.path, self.records, self.specs, self.provenance)
        before_submission = self.path.read_bytes()
        before_manifest = original.manifest_path.read_bytes()
        real_replace = os.replace

        def fail_new_submission(source, destination):
            if Path(destination) == self.path and Path(source).suffix == ".tmp":
                raise OSError("synthetic install failure")
            return real_replace(source, destination)

        changed = deepcopy(self.records)
        changed[0]["结果"] = "B"
        with mock.patch("b01.submission.writer.os.replace", side_effect=fail_new_submission):
            with self.assertRaisesRegex(OSError, "synthetic install failure"):
                write_submission(
                    self.path, changed, self.specs, self.provenance, overwrite=True
                )
        self.assertEqual(self.path.read_bytes(), before_submission)
        self.assertEqual(original.manifest_path.read_bytes(), before_manifest)

    def test_provenance_fields_are_required(self):
        """@req REQ-44: an unidentifiable run cannot claim traceability."""
        with self.assertRaises(SubmissionValidationError):
            SubmissionProvenance("dataset", "model", "", "code")

    def test_loader_rejects_blank_duplicate_key_nan_and_nonobject(self):
        """@req REQ-43: strict JSONL parsing refuses ambiguous syntax."""
        cases = [
            "\n",
            '{"样本编号":"a","样本编号":"b","结果":"A"}\n',
            '{"样本编号":"a","结果":NaN}\n',
            '["not an object"]\n',
        ]
        for raw in cases:
            self.path.write_text(raw, encoding="utf-8")
            with self.subTest(raw=raw), self.assertRaises(SubmissionValidationError):
                load_submission(self.path)


if __name__ == "__main__":
    unittest.main()
