"""Local evaluation primitives with explicit, reproducible conventions."""

from .metrics import MetricInputError, MetricReport, accuracy, ndcg_at_k, recall_at_k

__all__ = ["MetricInputError", "MetricReport", "accuracy", "recall_at_k", "ndcg_at_k"]
