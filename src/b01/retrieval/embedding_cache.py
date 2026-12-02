"""Persistent and resumable embedding batches for task two.

@req REQ-01
@req REQ-02
@req REQ-38
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import struct
from typing import Literal

from .index import IndexIdentity, Vector, _checked_vector

EmbeddingKind = Literal["track", "query"]
Encoder = Callable[[list[bytes]], Iterable[Vector]]

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS embedding_v1 (
    namespace TEXT NOT NULL,
    kind TEXT NOT NULL,
    item_id TEXT NOT NULL,
    input_sha256 TEXT NOT NULL,
    vector BLOB NOT NULL,
    PRIMARY KEY (namespace, kind, item_id, input_sha256)
)
"""
_SELECT = """
SELECT vector FROM embedding_v1
WHERE namespace = ? AND kind = ? AND item_id = ? AND input_sha256 = ?
"""
_INSERT = """
INSERT INTO embedding_v1 (namespace, kind, item_id, input_sha256, vector)
VALUES (?, ?, ?, ?, ?)
ON CONFLICT (namespace, kind, item_id, input_sha256) DO NOTHING
"""


class EmbeddingCache:
    """Cache for one encoder configuration, opened by open_embedding_cache."""

    def __init__(
        self, connection: sqlite3.Connection, namespace: str, dimension: int
    ) -> None:
        """Keep the connection and the identity of one vector space."""
        self._connection = connection
        self._namespace = namespace
        self._format = struct.Struct(f"<{dimension}d")
        self._dimension = dimension

    def _read(self, kind: EmbeddingKind, item_id: str, digest: str) -> tuple[float, ...] | None:
        """Read one cached vector, rejecting an invalid stored value."""
        row = self._connection.execute(
            _SELECT, (self._namespace, kind, item_id, digest)
        ).fetchone()
        if row is None:
            return None
        blob = row[0]
        if not isinstance(blob, bytes) or len(blob) != self._format.size:
            raise ValueError(f"invalid cached embedding for {item_id!r}")
        vector = self._format.unpack(blob)
        _checked_vector(vector, self._dimension, f"cached embedding for {item_id!r}")
        return vector

    def encode(
        self,
        kind: EmbeddingKind,
        inputs: Mapping[str, bytes],
        encoder: Encoder,
        *,
        batch_size: int,
    ) -> dict[str, tuple[float, ...]]:
        """Reuse validated vectors and encode misses in atomic batches.

        Input bytes must identify exactly what the encoder consumes. The encoder
        returns one vector for each supplied payload in the same order.
        """
        if kind not in ("track", "query"):
            raise ValueError("embedding kind must be track or query")
        if type(batch_size) is not int or batch_size <= 0:
            raise ValueError("batch_size must be a positive integer")
        if not isinstance(inputs, Mapping) or not callable(encoder):
            raise ValueError("inputs must be a mapping and encoder must be callable")

        found: dict[str, tuple[float, ...]] = {}
        missing: list[tuple[str, str, bytes]] = []
        for item_id, payload in inputs.items():
            if not isinstance(item_id, str) or not item_id.strip():
                raise ValueError("embedding item ID must be a nonempty string")
            if not isinstance(payload, bytes) or not payload:
                raise ValueError(f"embedding input for {item_id!r} must be nonempty bytes")
            digest = hashlib.sha256(payload).hexdigest()
            cached = self._read(kind, item_id, digest)
            if cached is None:
                missing.append((item_id, digest, payload))
            else:
                found[item_id] = cached

        for start in range(0, len(missing), batch_size):
            batch = missing[start:start + batch_size]
            vectors = list(encoder([payload for _, _, payload in batch]))
            if len(vectors) != len(batch):
                raise ValueError("encoder returned the wrong number of vectors")

            rows = []
            for (item_id, digest, _), vector in zip(batch, vectors, strict=True):
                values, _ = _checked_vector(
                    vector, self._dimension, f"encoded embedding for {item_id!r}"
                )
                rows.append((self._namespace, kind, item_id, digest, self._format.pack(*values)))

            with self._connection:
                self._connection.executemany(_INSERT, rows)
                for item_id, digest, _ in batch:
                    stored = self._read(kind, item_id, digest)
                    if stored is None:
                        raise RuntimeError(f"embedding did not persist for {item_id!r}")
                    found[item_id] = stored

        return {item_id: found[item_id] for item_id in inputs}


@contextmanager
def open_embedding_cache(
    path: Path, identity: IndexIdentity, *, config_sha256: str
) -> Iterator[EmbeddingCache]:
    """Open a cache in a caller-owned scratch or run directory."""
    if not isinstance(identity, IndexIdentity):
        raise ValueError("embedding cache requires an IndexIdentity")
    if any(not label.strip() for label in (
        identity.stage, identity.dataset_version, identity.model_id,
        identity.model_revision, identity.representation_id,
    )):
        raise ValueError("embedding identity must have nonempty labels")
    if not isinstance(config_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", config_sha256):
        raise ValueError("config_sha256 must be a lowercase SHA-256 digest")
    namespace = json.dumps(
        {"identity": identity.as_dict(), "config_sha256": config_sha256},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(_CREATE_TABLE)
        yield EmbeddingCache(connection, namespace, identity.vector_dimension)
