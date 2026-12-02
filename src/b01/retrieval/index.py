"""Small, dependency-free cosine index with explicit release/model identity.

This is a correctness baseline for task two.  It deliberately does not claim
full-scale performance or semantic quality.

@req REQ-37
@req REQ-38
"""
from __future__ import annotations

import hashlib
import json
import math
import struct
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from numbers import Real
from typing import TypeAlias

Vector: TypeAlias = Iterable[Real]


class RetrievalIndexError(ValueError):
    """Raised when an index or query would require silent repair."""


def _nonempty_string(name: str, value: object) -> str:
    if not isinstance(value, str) or not value:
        raise RetrievalIndexError(f"{name} must be a non-empty string")
    return value


@dataclass(frozen=True)
class IndexIdentity:
    """Names the exact data, model and representation used by an index."""

    stage: str
    dataset_version: str
    model_id: str
    model_revision: str
    representation_id: str
    vector_dimension: int

    def __post_init__(self) -> None:
        """Reject an identity that could collide through missing metadata."""
        for field in ("stage", "dataset_version", "model_id", "model_revision", "representation_id"):
            _nonempty_string(field, getattr(self, field))
        if (
            isinstance(self.vector_dimension, bool)
            or not isinstance(self.vector_dimension, int)
            or self.vector_dimension <= 0
        ):
            raise RetrievalIndexError("vector_dimension must be a positive integer")

    def as_dict(self) -> dict[str, str | int]:
        """Return a stable JSON-serializable identity."""
        return {
            "stage": self.stage,
            "dataset_version": self.dataset_version,
            "model_id": self.model_id,
            "model_revision": self.model_revision,
            "representation_id": self.representation_id,
            "vector_dimension": self.vector_dimension,
        }


@dataclass(frozen=True)
class SearchHit:
    """One internal ranked item; scores are not part of official output."""

    rank: int
    item_id: str
    score: float


def _checked_vector(vector: Vector, dimension: int, location: str) -> tuple[list[float], float]:
    """Convert finite, nonzero vector components without changing their scale."""
    if isinstance(vector, (str, bytes, Mapping)):
        raise RetrievalIndexError(f"{location} vector must be an ordered numeric iterable")
    try:
        components = tuple(vector)
    except TypeError as exc:
        raise RetrievalIndexError(
            f"{location} vector must be an ordered numeric iterable"
        ) from exc
    if len(components) != dimension:
        raise RetrievalIndexError(
            f"{location} vector has dimension {len(components)}; expected {dimension}"
        )
    values: list[float] = []
    for component in components:
        if isinstance(component, bool) or not isinstance(component, Real):
            raise RetrievalIndexError(f"{location} vector contains a non-real component")
        value = float(component)
        if not math.isfinite(value):
            raise RetrievalIndexError(f"{location} vector contains a non-finite component")
        values.append(value)
    squared_norm = math.fsum(value * value for value in values)
    if not math.isfinite(squared_norm) or squared_norm <= 0:
        raise RetrievalIndexError(f"{location} vector must have a finite non-zero norm")
    return values, math.sqrt(squared_norm)


def _normalize_vector(vector: Vector, dimension: int, location: str) -> tuple[float, ...]:
    """Normalize a validated vector for the cosine index."""
    values, norm = _checked_vector(vector, dimension, location)
    return tuple(value / norm for value in values)


class VectorIndex:
    """Immutable normalized vectors searched by deterministic cosine ranking."""

    def __init__(
        self,
        identity: IndexIdentity,
        embeddings: Mapping[str, Vector] | Iterable[tuple[str, Vector]],
    ) -> None:
        if not isinstance(identity, IndexIdentity):
            raise RetrievalIndexError("identity must be IndexIdentity")
        source = embeddings.items() if isinstance(embeddings, Mapping) else embeddings
        normalized: dict[str, tuple[float, ...]] = {}
        try:
            iterator = iter(source)
        except TypeError as exc:
            raise RetrievalIndexError("embeddings must contain (item_id, vector) pairs") from exc
        for entry in iterator:
            if not isinstance(entry, Sequence) or len(entry) != 2:
                raise RetrievalIndexError("every embedding entry must be an (item_id, vector) pair")
            item_id, vector = entry
            _nonempty_string("item_id", item_id)
            if item_id in normalized:
                raise RetrievalIndexError(f"duplicate item id: {item_id!r}")
            normalized[item_id] = _normalize_vector(
                vector, identity.vector_dimension, f"item {item_id!r}"
            )
        if not normalized:
            raise RetrievalIndexError("index must contain at least one embedding")
        self._identity = identity
        self._vectors = dict(sorted(normalized.items()))
        self._digest = self._content_digest()

    @property
    def identity(self) -> IndexIdentity:
        """Return the immutable release/model identity."""
        return self._identity

    @property
    def digest(self) -> str:
        """Return a content digest over identity, IDs and normalized vectors."""
        return self._digest

    @property
    def item_ids(self) -> tuple[str, ...]:
        """Return canonical item order used by this index."""
        return tuple(self._vectors)

    def __len__(self) -> int:
        return len(self._vectors)

    def _content_digest(self) -> str:
        digest = hashlib.sha256()
        identity = json.dumps(
            self.identity.as_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        digest.update(struct.pack("<I", len(identity)))
        digest.update(identity)
        for item_id, vector in self._vectors.items():
            encoded = item_id.encode("utf-8")
            digest.update(struct.pack("<I", len(encoded)))
            digest.update(encoded)
            digest.update(struct.pack(f"<{len(vector)}d", *vector))
        return digest.hexdigest()

    def search(
        self,
        query_vector: Vector,
        *,
        top_k: int,
        candidate_ids: Iterable[str] | None = None,
    ) -> tuple[SearchHit, ...]:
        """Return cosine Top-K with score-descending, ID-ascending order."""
        if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k <= 0:
            raise RetrievalIndexError("top_k must be a positive integer")
        query = _normalize_vector(query_vector, self.identity.vector_dimension, "query")
        if candidate_ids is None:
            selected = self.item_ids
        else:
            if isinstance(candidate_ids, (str, bytes, Mapping)):
                raise RetrievalIndexError("candidate_ids must be an iterable of item ids")
            selected = tuple(candidate_ids)
            if not selected:
                raise RetrievalIndexError("candidate_ids must not be empty")
            if any(not isinstance(item_id, str) or not item_id for item_id in selected):
                raise RetrievalIndexError("candidate_ids contains an invalid item id")
            if len(set(selected)) != len(selected):
                raise RetrievalIndexError("candidate_ids contains duplicate item ids")
            unknown = sorted(set(selected).difference(self._vectors))
            if unknown:
                raise RetrievalIndexError(f"candidate_ids contains unknown items: {unknown}")
        if top_k > len(selected):
            raise RetrievalIndexError(
                f"top_k {top_k} exceeds available candidates {len(selected)}"
            )
        scored: list[tuple[str, float]] = []
        for item_id in selected:
            score = math.fsum(a * b for a, b in zip(query, self._vectors[item_id], strict=True))
            score = max(-1.0, min(1.0, score))
            scored.append((item_id, score))
        scored.sort(key=lambda item: (-item[1], item[0]))
        return tuple(
            SearchHit(rank, item_id, score)
            for rank, (item_id, score) in enumerate(scored[:top_k], start=1)
        )
