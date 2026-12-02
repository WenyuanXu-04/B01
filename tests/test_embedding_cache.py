"""Exercise the task-two cache boundary with a deterministic fictional encoder."""
from dataclasses import replace
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from b01.retrieval import IndexIdentity
from b01.retrieval.embedding_cache import open_embedding_cache


CONFIG = "a" * 64


class EmbeddingCacheTests(unittest.TestCase):
    """Exercise REQ-01 and REQ-02 without loading a model or release."""

    def setUp(self):
        """Create an empty cache path inside an isolated temporary directory."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "vectors.sqlite3"
        self.identity = IndexIdentity("stage1", "data-v1", "fictional", "r1", "views-v1", 2)

    def test_resume_reuses_successful_batch_after_interruption(self):
        """Reopening skips the first two records and encodes only the tail."""
        inputs = {"a": b"A", "b": b"B", "c": b"C"}
        first = Mock(side_effect=[[(1, 0), (2, 0)], RuntimeError("interrupted")])
        with open_embedding_cache(self.path, self.identity, config_sha256=CONFIG) as cache:
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                cache.encode("track", inputs, first, batch_size=2)
        self.assertEqual(first.call_count, 2)

        resumed = Mock(return_value=[(0, 3)])
        with open_embedding_cache(self.path, self.identity, config_sha256=CONFIG) as cache:
            actual = cache.encode("track", inputs, resumed, batch_size=2)
        resumed.assert_called_once_with([b"C"])
        self.assertEqual(list(actual), list(inputs))
        self.assertEqual(actual, {"a": (1, 0), "b": (2, 0), "c": (0, 3)})

    def test_namespace_changes_do_not_reuse_vectors(self):
        """Each identity field and encoder configuration can invalidate reuse."""
        inputs = {"same": b"same"}
        with open_embedding_cache(self.path, self.identity, config_sha256=CONFIG) as cache:
            cache.encode("query", inputs, Mock(return_value=[(1, 0)]), batch_size=1)
        cases = [
            (replace(self.identity, stage="stage2"), CONFIG),
            (replace(self.identity, dataset_version="data-v2"), CONFIG),
            (replace(self.identity, model_id="other-model"), CONFIG),
            (replace(self.identity, model_revision="r2"), CONFIG),
            (replace(self.identity, representation_id="numeric-v1"), CONFIG),
            (replace(self.identity, vector_dimension=3), CONFIG),
            (self.identity, "b" * 64),
        ]
        for identity, config in cases:
            with self.subTest(identity=identity, config=config):
                vector = (2,) * identity.vector_dimension
                encoder = Mock(return_value=[vector])
                with open_embedding_cache(self.path, identity, config_sha256=config) as cache:
                    self.assertEqual(cache.encode("query", inputs, encoder, batch_size=1),
                                     {"same": vector})
                encoder.assert_called_once_with([b"same"])

    def test_payload_and_modality_change_create_misses(self):
        """Same ID with a different payload or query role needs fresh encoding."""
        with open_embedding_cache(self.path, self.identity, config_sha256=CONFIG) as cache:
            original = Mock(return_value=[(1, 0)])
            updated = Mock(return_value=[(0, 2)])
            cache.encode("track", {"same": b"old"}, original, batch_size=1)
            self.assertEqual(cache.encode("track", {"same": b"new"}, updated, batch_size=1),
                             {"same": (0, 2)})
            self.assertEqual(cache.encode("query", {"same": b"old"}, updated, batch_size=1),
                             {"same": (0, 2)})
            original.assert_called_once_with([b"old"])
            self.assertEqual(updated.call_count, 2)

    def test_invalid_batch_does_not_persist_any_new_entry(self):
        """Count, dimensions and invalid numbers cause the entire batch to fail."""
        inputs = {"a": b"A", "b": b"B"}
        invalid_batches = [[(1, 0)], [(1, 0), (1,)], [(1, 0), (float("nan"), 1)]]
        with open_embedding_cache(self.path, self.identity, config_sha256=CONFIG) as cache:
            for vectors in invalid_batches:
                with self.subTest(vectors=vectors), self.assertRaises(ValueError):
                    cache.encode("track", inputs, Mock(return_value=vectors), batch_size=2)
            retry = Mock(return_value=[(1, 0), (0, 1)])
            self.assertEqual(cache.encode("track", inputs, retry, batch_size=2),
                             {"a": (1, 0), "b": (0, 1)})
            retry.assert_called_once_with([b"A", b"B"])

    def test_later_batch_reuses_first_committed_value(self):
        """A second connection can commit before the first finishes encoding."""
        inputs = {"a": b"A"}

        def encode_after_another_writer(batch):
            """Insert the entry through an independent connection before returning."""
            with open_embedding_cache(self.path, self.identity, config_sha256=CONFIG) as other:
                other.encode("track", inputs, Mock(return_value=[(1, 0)]), batch_size=1)
            return [(0, 1)]

        with open_embedding_cache(self.path, self.identity, config_sha256=CONFIG) as cache:
            actual = cache.encode("track", inputs, encode_after_another_writer, batch_size=1)
            self.assertEqual(actual, {"a": (1, 0)})
            encoder = Mock()
            self.assertEqual(cache.encode("track", inputs, encoder, batch_size=1), actual)
            encoder.assert_not_called()

    def test_missing_config_refused_before_opening_a_database(self):
        """Reject an incomplete encoder identity without creating an artifact."""
        with self.assertRaisesRegex(ValueError, "lowercase SHA-256"):
            with open_embedding_cache(self.path, self.identity, config_sha256=""):
                self.fail("opened a cache without a configuration identity")
        self.assertFalse(self.path.exists())
