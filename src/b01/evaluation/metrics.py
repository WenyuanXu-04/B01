"""Traceable local metrics for task-one accuracy and task-two retrieval.

The competition PDF names Accuracy, Recall@10 and nDCG@10 but does not
define every retrieval convention.  These functions therefore expose the
ambiguous choices in :class:`MetricReport` instead of labelling a bare float
as an official score.

@req REQ-41
@req REQ-42
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from numbers import Real
from typing import Literal

GainScheme = Literal["linear", "exp2"]
EmptyTargetPolicy = Literal["error", "zero"]


class MetricInputError(ValueError):
    """Raised when metric inputs cannot be scored without guessing policy."""


@dataclass(frozen=True)
class MetricReport:
    """A metric value together with the definition needed to reproduce it."""

    name: str
    value: float
    per_query: dict[str, float]
    k: int | None = None
    average: str = "macro"
    gain: GainScheme | None = None
    empty_target: EmptyTargetPolicy | None = None

    def as_dict(self) -> dict[str, object]:
        """Return a JSON-serializable report without dropping conventions."""
        return {
            "name": self.name,
            "value": self.value,
            "per_query": dict(self.per_query),
            "k": self.k,
            "average": self.average,
            "gain": self.gain,
            "empty_target": self.empty_target,
        }


def _require_nonempty_mapping(name: str, value: Mapping[str, object]) -> None:
    if not isinstance(value, Mapping) or not value:
        raise MetricInputError(f"{name} must be a non-empty mapping")
    invalid = [identifier for identifier in value if not isinstance(identifier, str) or not identifier]
    if invalid:
        raise MetricInputError(f"{name} contains an invalid query identifier")


def _require_same_queries(
    truth: Mapping[str, object], predictions: Mapping[str, object]
) -> tuple[str, ...]:
    """Return a deterministic query order after enforcing exact coverage."""
    _require_nonempty_mapping("truth", truth)
    _require_nonempty_mapping("predictions", predictions)
    missing = sorted(set(truth).difference(predictions))
    extra = sorted(set(predictions).difference(truth))
    if missing or extra:
        raise MetricInputError(f"query identifiers differ: missing={missing}, extra={extra}")
    return tuple(sorted(truth))


def _require_k(k: int) -> None:
    if isinstance(k, bool) or not isinstance(k, int) or k <= 0:
        raise MetricInputError("k must be a positive integer")


def accuracy(
    truth: Mapping[str, str], predictions: Mapping[str, str]
) -> MetricReport:
    """Compute macro exact-match accuracy for labelled task-one samples."""
    query_ids = _require_same_queries(truth, predictions)
    per_query: dict[str, float] = {}
    for query_id in query_ids:
        expected, predicted = truth[query_id], predictions[query_id]
        if not isinstance(expected, str) or not expected:
            raise MetricInputError(f"truth label for {query_id!r} must be a non-empty string")
        if not isinstance(predicted, str) or not predicted:
            raise MetricInputError(
                f"prediction label for {query_id!r} must be a non-empty string"
            )
        per_query[query_id] = float(expected == predicted)
    return MetricReport(
        name="accuracy",
        value=math.fsum(per_query.values()) / len(per_query),
        per_query=per_query,
    )


def _validated_retrieval_inputs(
    truth: Mapping[str, Mapping[str, Real]],
    predictions: Mapping[str, Sequence[str]],
    k: int,
) -> tuple[tuple[str, ...], dict[str, dict[str, float]], dict[str, tuple[str, ...]]]:
    """Validate retrieval labels and rankings without silently deduplicating."""
    _require_k(k)
    query_ids = _require_same_queries(truth, predictions)
    normalized_truth: dict[str, dict[str, float]] = {}
    normalized_predictions: dict[str, tuple[str, ...]] = {}
    for query_id in query_ids:
        relevance = truth[query_id]
        if not isinstance(relevance, Mapping):
            raise MetricInputError(f"truth relevance for {query_id!r} must be a mapping")
        normalized_relevance: dict[str, float] = {}
        for item_id, grade in relevance.items():
            if not isinstance(item_id, str) or not item_id:
                raise MetricInputError(f"truth for {query_id!r} contains an invalid item id")
            if isinstance(grade, bool) or not isinstance(grade, Real):
                raise MetricInputError(
                    f"relevance for {query_id!r}/{item_id!r} must be a real number"
                )
            score = float(grade)
            if not math.isfinite(score) or score < 0:
                raise MetricInputError(
                    f"relevance for {query_id!r}/{item_id!r} must be finite and non-negative"
                )
            normalized_relevance[item_id] = score

        ranking = predictions[query_id]
        if isinstance(ranking, (str, bytes)) or not isinstance(ranking, Sequence):
            raise MetricInputError(f"prediction for {query_id!r} must be an ordered sequence")
        normalized_ranking = tuple(ranking)
        if any(not isinstance(item_id, str) or not item_id for item_id in normalized_ranking):
            raise MetricInputError(f"prediction for {query_id!r} contains an invalid item id")
        if len(set(normalized_ranking)) != len(normalized_ranking):
            raise MetricInputError(f"prediction for {query_id!r} contains duplicate item ids")
        normalized_truth[query_id] = normalized_relevance
        normalized_predictions[query_id] = normalized_ranking
    return query_ids, normalized_truth, normalized_predictions


def _empty_target_value(query_id: str, policy: EmptyTargetPolicy) -> float:
    if policy == "zero":
        return 0.0
    if policy != "error":
        raise MetricInputError("empty_target must be 'error' or 'zero'")
    raise MetricInputError(f"truth for {query_id!r} has no positively relevant items")


def _require_empty_target_policy(policy: EmptyTargetPolicy) -> None:
    if policy not in ("error", "zero"):
        raise MetricInputError("empty_target must be 'error' or 'zero'")


def recall_at_k(
    truth: Mapping[str, Mapping[str, Real]],
    predictions: Mapping[str, Sequence[str]],
    *,
    k: int = 10,
    empty_target: EmptyTargetPolicy = "error",
) -> MetricReport:
    """Compute macro set recall at ``k`` using items with relevance above zero."""
    _require_empty_target_policy(empty_target)
    query_ids, relevance, rankings = _validated_retrieval_inputs(truth, predictions, k)
    per_query: dict[str, float] = {}
    for query_id in query_ids:
        relevant = {item_id for item_id, grade in relevance[query_id].items() if grade > 0}
        if not relevant:
            per_query[query_id] = _empty_target_value(query_id, empty_target)
            continue
        retrieved = set(rankings[query_id][:k])
        per_query[query_id] = len(relevant.intersection(retrieved)) / len(relevant)
    return MetricReport(
        name="recall_at_k",
        value=math.fsum(per_query.values()) / len(per_query),
        per_query=per_query,
        k=k,
        empty_target=empty_target,
    )


def _gain(grade: float, scheme: GainScheme) -> float:
    if scheme == "linear":
        return grade
    if scheme == "exp2":
        return math.pow(2.0, grade) - 1.0
    raise MetricInputError("gain must be 'linear' or 'exp2'")


def _dcg(grades: Sequence[float], scheme: GainScheme) -> float:
    return math.fsum(_gain(grade, scheme) / math.log2(rank + 2) for rank, grade in enumerate(grades))


def ndcg_at_k(
    truth: Mapping[str, Mapping[str, Real]],
    predictions: Mapping[str, Sequence[str]],
    *,
    k: int = 10,
    gain: GainScheme = "exp2",
    empty_target: EmptyTargetPolicy = "error",
) -> MetricReport:
    """Compute macro nDCG at ``k`` with an explicit gain convention."""
    if gain not in ("linear", "exp2"):
        raise MetricInputError("gain must be 'linear' or 'exp2'")
    _require_empty_target_policy(empty_target)
    query_ids, relevance, rankings = _validated_retrieval_inputs(truth, predictions, k)
    per_query: dict[str, float] = {}
    for query_id in query_ids:
        ideal_grades = sorted(
            (grade for grade in relevance[query_id].values() if grade > 0), reverse=True
        )[:k]
        if not ideal_grades:
            per_query[query_id] = _empty_target_value(query_id, empty_target)
            continue
        predicted_grades = [
            relevance[query_id].get(item_id, 0.0) for item_id in rankings[query_id][:k]
        ]
        ideal = _dcg(ideal_grades, gain)
        per_query[query_id] = _dcg(predicted_grades, gain) / ideal
    return MetricReport(
        name="ndcg_at_k",
        value=math.fsum(per_query.values()) / len(per_query),
        per_query=per_query,
        k=k,
        gain=gain,
        empty_target=empty_target,
    )
