"""Traceable task-two query ranking built on the minimal vector index.

@req REQ-37
@req REQ-38
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from .index import IndexIdentity, SearchHit, Vector, VectorIndex, _nonempty_string


@dataclass(frozen=True)
class RetrievalResult:
    """Internal ranking evidence plus a lossless official-output projection."""

    query_id: str
    index_identity: IndexIdentity
    index_digest: str
    candidate_policy: str
    hits: tuple[SearchHit, ...]

    def to_submission_result(self) -> list[dict[str, int | str]]:
        """Drop internal scores and return the official task-two array shape."""
        return [{"序号": hit.rank, "航迹编号": hit.item_id} for hit in self.hits]

    def as_evidence(self) -> dict[str, object]:
        """Return traceable internal evidence, not a formal submission record."""
        return {
            "query_id": self.query_id,
            "index_identity": self.index_identity.as_dict(),
            "index_digest": self.index_digest,
            "candidate_policy": self.candidate_policy,
            "hits": [
                {"rank": hit.rank, "item_id": hit.item_id, "cosine_score": hit.score}
                for hit in self.hits
            ],
            "limitation": "unlabelled cosine ranking; not an official metric or semantic proof",
        }


def rank_query(
    index: VectorIndex,
    query_id: str,
    query_vector: Vector,
    *,
    top_k: int,
    candidate_ids: Iterable[str] | None = None,
) -> RetrievalResult:
    """Rank one query while retaining index and candidate-policy identity."""
    if not isinstance(index, VectorIndex):
        raise TypeError("index must be VectorIndex")
    _nonempty_string("query_id", query_id)
    hits = index.search(query_vector, top_k=top_k, candidate_ids=candidate_ids)
    return RetrievalResult(
        query_id=query_id,
        index_identity=index.identity,
        index_digest=index.digest,
        candidate_policy="all" if candidate_ids is None else "explicit",
        hits=hits,
    )
