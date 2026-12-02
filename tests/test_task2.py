"""Integration tests using fictional release records and precomputed vectors."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))

from b01.data.readers import CSV_COLUMNS, make_context, read_manifest
from b01.retrieval import IndexIdentity
from b01.retrieval.embedding_cache import open_embedding_cache
from b01.submission import load_submission
from b01.tasks.task2 import run


class Task2Tests(unittest.TestCase):
    """Exercise REQ-39 and REQ-40 across readers, ranking and submission."""

    def setUp(self):
        """Create a release-shaped fixture with no competition records."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.stage = root / "input"
        (self.stage / "task1").mkdir(parents=True)
        (self.stage / "task2").mkdir()
        for file in ("01_segment_questions.jsonl", "02_region_questions.jsonl"):
            (self.stage / "task1" / file).touch()
        (self.stage / "task2/02_tracks.csv").write_text(
            ",".join(CSV_COLUMNS) + "\n"
            + "".join(f"{item},2026-01-01T00:00:00Z,0,0,,\n" for item in ("b", "a")),
            encoding="utf-8",
        )
        self.questions = [
            {"样本编号": "q2", "文本查询": "Synthetic question two", "top_k": 2},
            {"样本编号": "q1", "文本查询": "Synthetic question one", "top_k": 1},
        ]
        self.vectors = root / "vectors.json"
        self.output = root / "output"
        self.bundle = {
            "schema_version": 1,
            "identity": {
                "stage": "stage1", "dataset_version": "",
                "model_id": "fictional-model", "model_revision": "v1",
                "representation_id": "fixture", "vector_dimension": 2,
            },
            "tracks": {"a": [1, 0], "b": [0, 1]},
            "queries": {"q1": [0, 1], "q2": [1, 0]},
        }
        self.write_release()

    def write_release(self):
        """Refresh the fixture and bind vectors to the exact input version."""
        path = self.stage / "task2/01_retrieval_questions.jsonl"
        path.write_text(
            "".join(json.dumps(q, ensure_ascii=False) + "\n" for q in self.questions),
            encoding="utf-8",
        )
        self.bundle["identity"]["dataset_version"] = make_context(
            "stage1", read_manifest(self.stage)
        ).version
        self.write_vectors()

    def write_vectors(self):
        """Save the precomputed vector fixture outside the release."""
        self.vectors.write_text(json.dumps(self.bundle), encoding="utf-8")

    def test_cli_preserves_source_order_and_variable_top_k(self):
        """@req REQ-39 @req REQ-40: exercise the normal CLI and its artifacts."""
        before = read_manifest(self.stage)
        result = subprocess.run(
            [
                sys.executable, "-m", "b01.tasks.task2", "--stage-root", str(self.stage),
                "--stage", "stage1", "--vectors", str(self.vectors),
                "--output-dir", str(self.output),
            ],
            env={**os.environ, "PYTHONPATH": str(SRC)},
            capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        records = load_submission(self.output / "submission.jsonl")
        self.assertEqual([row["样本编号"] for row in records], ["q2", "q1"])
        self.assertEqual(records[0]["结果"], [{"序号": 1, "航迹编号": "a"},
                                             {"序号": 2, "航迹编号": "b"}])
        self.assertEqual(records[1]["结果"], [{"序号": 1, "航迹编号": "b"}])
        manifest = json.loads((self.output / "submission.jsonl.manifest.json").read_bytes())
        sha = hashlib.sha256((self.output / "submission.jsonl").read_bytes()).hexdigest()
        self.assertEqual(report["submission_sha256"], sha)
        self.assertEqual(manifest["submission_sha256"], sha)
        self.assertEqual(manifest["task_counts"], {"task2": 2})
        self.assertEqual(before, read_manifest(self.stage))

    def test_release_mismatch_rejected_before_output(self):
        """@req REQ-40: reject both another stage and stale same-stage data."""
        with self.assertRaisesRegex(ValueError, "stage or dataset version"):
            run(self.stage, "stage2", self.vectors, self.output)
        self.bundle["identity"]["dataset_version"] = "stale"
        self.write_vectors()
        with self.assertRaisesRegex(ValueError, "stage or dataset version"):
            run(self.stage, "stage1", self.vectors, self.output)
        self.assertFalse(self.output.exists())

    def test_missing_track_and_extra_query_fail_closed(self):
        """@req REQ-39: reject incomplete or extra vector IDs before output."""
        del self.bundle["tracks"]["a"]
        self.write_vectors()
        with self.assertRaisesRegex(ValueError, "track vectors"):
            run(self.stage, "stage1", self.vectors, self.output)
        self.bundle["tracks"]["a"] = [1, 0]
        self.bundle["queries"]["extra"] = [1, 0]
        self.write_vectors()
        with self.assertRaisesRegex(ValueError, "query vectors"):
            run(self.stage, "stage1", self.vectors, self.output)
        self.assertFalse(self.output.exists())

    def test_regions_require_explicit_experiment_mode(self):
        """@req REQ-39: report an omitted regional constraint explicitly."""
        self.questions[0]["区域"] = [
            {"区域编号": "A", "类型": "多边形", "坐标": [[0, 0], [0, 1], [1, 0]]}
        ]
        self.write_release()
        with self.assertRaisesRegex(ValueError, "region-aware ranking"):
            run(self.stage, "stage1", self.vectors, self.output)
        self.assertFalse(self.output.exists())
        report = run(self.stage, "stage1", self.vectors, self.output, ignore_regions=True)
        self.assertEqual(report["configuration"]["region_queries_ignored"], 1)

    def test_output_must_be_new_and_outside_release(self):
        """@req REQ-40: protect source and pre-existing run directories."""
        with self.assertRaisesRegex(ValueError, "outside"):
            run(self.stage, "stage1", self.vectors, self.stage / "results")
        self.output.mkdir()
        with self.assertRaises(FileExistsError):
            run(self.stage, "stage1", self.vectors, self.output)
        self.assertFalse((self.stage / "results").exists())
        self.assertEqual(list(self.output.iterdir()), [])

    def test_cache_vectors_feed_task2_bundle(self):
        """@req REQ-02 @req REQ-39: produce the offline bundle with cached batches."""
        identity = IndexIdentity(**self.bundle["identity"])
        config_sha = hashlib.sha256(b"fictional-encoder-v1").hexdigest()
        before = read_manifest(self.stage)
        with open_embedding_cache(
            self.output.parent / "vectors.sqlite3", identity, config_sha256=config_sha
        ) as cache:
            self.bundle["tracks"] = cache.encode(
                "track", {"a": b"A", "b": b"B"}, lambda batch: [(1, 0), (0, 1)],
                batch_size=2,
            )
            self.bundle["queries"] = cache.encode(
                "query", {"q1": b"first", "q2": b"second"}, lambda batch: [(0, 1), (1, 0)],
                batch_size=2,
            )
        self.write_vectors()
        report = run(self.stage, "stage1", self.vectors, self.output)
        records = load_submission(self.output / "submission.jsonl")
        self.assertEqual(report["query_count"], 2)
        self.assertEqual(records[0]["结果"][0]["航迹编号"], "a")
        self.assertEqual(records[1]["结果"][0]["航迹编号"], "b")
        self.assertEqual(read_manifest(self.stage), before)
