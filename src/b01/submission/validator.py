"""Validate official submission shapes without creating semantic answers.

@req REQ-43
@req REQ-44
"""
from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

TaskName = Literal["task1", "task2", "task3"]
TOP_LEVEL_KEYS = frozenset(("样本编号", "结果"))
TASK2_ITEM_KEYS = frozenset(("序号", "航迹编号"))
TASK3_RESULT_KEYS = frozenset(("相关文本编号", "研判结论", "研判依据"))


class SubmissionValidationError(ValueError):
    """Raised when a result cannot be serialized as a valid submission."""


def _valid_identifier(value: object) -> bool:
    return isinstance(value, str) and bool(value)


def _normalize_identifier_set(
    name: str, values: frozenset[str] | set[str] | None
) -> frozenset[str] | None:
    if values is None:
        return None
    if not isinstance(values, (set, frozenset)):
        raise SubmissionValidationError(f"{name} must be a set of non-empty strings")
    normalized = frozenset(values)
    if not normalized or any(not _valid_identifier(value) for value in normalized):
        raise SubmissionValidationError(f"{name} must contain non-empty strings")
    return normalized


@dataclass(frozen=True)
class SubmissionSampleSpec:
    """Per-sample constraints derived from an immutable release input."""

    sample_id: str
    task: TaskName
    top_k: int | None = None
    allowed_options: frozenset[str] | set[str] | None = None
    allowed_item_ids: frozenset[str] | set[str] | None = None

    def __post_init__(self) -> None:
        """Reject incomplete specs before predictions can be validated."""
        if not _valid_identifier(self.sample_id):
            raise SubmissionValidationError("sample_id must be a non-empty string")
        if self.task not in ("task1", "task2", "task3"):
            raise SubmissionValidationError(f"unsupported task: {self.task!r}")
        options = _normalize_identifier_set("allowed_options", self.allowed_options)
        items = _normalize_identifier_set("allowed_item_ids", self.allowed_item_ids)
        object.__setattr__(self, "allowed_options", options)
        object.__setattr__(self, "allowed_item_ids", items)
        if self.task == "task2":
            if isinstance(self.top_k, bool) or not isinstance(self.top_k, int) or self.top_k <= 0:
                raise SubmissionValidationError("task2 top_k must be a positive integer")
        elif self.top_k is not None:
            raise SubmissionValidationError("top_k is only valid for task2")
        if self.task != "task1" and options is not None:
            raise SubmissionValidationError("allowed_options is only valid for task1")
        if self.task == "task1" and items is not None:
            raise SubmissionValidationError("allowed_item_ids is not valid for task1")


def _require_exact_keys(
    value: Mapping[str, Any], expected: frozenset[str], location: str
) -> None:
    actual = frozenset(value)
    if actual != expected:
        missing = sorted(expected.difference(actual))
        extra = sorted(actual.difference(expected))
        raise SubmissionValidationError(
            f"{location} has wrong keys: missing={missing}, extra={extra}"
        )


def _validate_task1(result: object, spec: SubmissionSampleSpec) -> None:
    if not _valid_identifier(result):
        raise SubmissionValidationError(f"task1 result for {spec.sample_id!r} must be a string")
    if spec.allowed_options is not None and result not in spec.allowed_options:
        raise SubmissionValidationError(
            f"task1 result for {spec.sample_id!r} is not an allowed option"
        )


def _validate_task2(result: object, spec: SubmissionSampleSpec) -> None:
    if not isinstance(result, list):
        raise SubmissionValidationError(f"task2 result for {spec.sample_id!r} must be an array")
    if len(result) != spec.top_k:
        raise SubmissionValidationError(
            f"task2 result for {spec.sample_id!r} must contain exactly {spec.top_k} items"
        )
    seen: set[str] = set()
    for expected_rank, item in enumerate(result, start=1):
        if not isinstance(item, Mapping):
            raise SubmissionValidationError(
                f"task2 item {expected_rank} for {spec.sample_id!r} must be an object"
            )
        _require_exact_keys(item, TASK2_ITEM_KEYS, f"task2 item {expected_rank}")
        rank, track_id = item["序号"], item["航迹编号"]
        if isinstance(rank, bool) or not isinstance(rank, int) or rank != expected_rank:
            raise SubmissionValidationError(
                f"task2 ranks for {spec.sample_id!r} must be consecutive from 1"
            )
        if not _valid_identifier(track_id):
            raise SubmissionValidationError(
                f"task2 item {expected_rank} for {spec.sample_id!r} has invalid track id"
            )
        if track_id in seen:
            raise SubmissionValidationError(
                f"task2 result for {spec.sample_id!r} contains duplicate track ids"
            )
        if spec.allowed_item_ids is not None and track_id not in spec.allowed_item_ids:
            raise SubmissionValidationError(
                f"task2 result for {spec.sample_id!r} contains an unknown track id"
            )
        seen.add(track_id)


def _validate_task3(result: object, spec: SubmissionSampleSpec) -> None:
    if not isinstance(result, Mapping):
        raise SubmissionValidationError(f"task3 result for {spec.sample_id!r} must be an object")
    _require_exact_keys(result, TASK3_RESULT_KEYS, f"task3 result for {spec.sample_id!r}")
    related = result["相关文本编号"]
    if not isinstance(related, list):
        raise SubmissionValidationError("task3 related text ids must be an array")
    if any(not _valid_identifier(item_id) for item_id in related):
        raise SubmissionValidationError("task3 related text ids must be non-empty strings")
    if len(set(related)) != len(related):
        raise SubmissionValidationError("task3 related text ids must be unique")
    if spec.allowed_item_ids is not None and not set(related).issubset(spec.allowed_item_ids):
        raise SubmissionValidationError("task3 result contains an unknown text id")
    for field in ("研判结论", "研判依据"):
        if not _valid_identifier(result[field]):
            raise SubmissionValidationError(f"task3 field {field!r} must be a non-empty string")


def validate_record(record: Mapping[str, Any], spec: SubmissionSampleSpec) -> None:
    """Validate one record against its release-derived sample specification."""
    if not isinstance(record, Mapping):
        raise SubmissionValidationError("submission record must be an object")
    _require_exact_keys(record, TOP_LEVEL_KEYS, "submission record")
    if record["样本编号"] != spec.sample_id:
        raise SubmissionValidationError(
            f"record id {record['样本编号']!r} does not match spec {spec.sample_id!r}"
        )
    if spec.task == "task1":
        _validate_task1(record["结果"], spec)
    elif spec.task == "task2":
        _validate_task2(record["结果"], spec)
    else:
        _validate_task3(record["结果"], spec)


def validate_submission(
    records: Iterable[Mapping[str, Any]], specs: Sequence[SubmissionSampleSpec]
) -> tuple[dict[str, Any], ...]:
    """Validate exact sample coverage and return records in spec order."""
    if isinstance(records, (str, bytes, Mapping)):
        raise SubmissionValidationError("records must be an iterable of objects")
    if isinstance(specs, (str, bytes)) or not isinstance(specs, Sequence) or not specs:
        raise SubmissionValidationError("specs must be a non-empty ordered sequence")
    spec_by_id: dict[str, SubmissionSampleSpec] = {}
    for spec in specs:
        if not isinstance(spec, SubmissionSampleSpec):
            raise SubmissionValidationError("every spec must be SubmissionSampleSpec")
        if spec.sample_id in spec_by_id:
            raise SubmissionValidationError(f"duplicate sample spec: {spec.sample_id!r}")
        spec_by_id[spec.sample_id] = spec

    record_by_id: dict[str, dict[str, Any]] = {}
    for record in records:
        if not isinstance(record, Mapping):
            raise SubmissionValidationError("submission record must be an object")
        sample_id = record.get("样本编号")
        if not _valid_identifier(sample_id):
            raise SubmissionValidationError("every record needs a non-empty 样本编号")
        if sample_id in record_by_id:
            raise SubmissionValidationError(f"duplicate submission sample: {sample_id!r}")
        spec = spec_by_id.get(sample_id)
        if spec is None:
            raise SubmissionValidationError(f"unexpected submission sample: {sample_id!r}")
        validate_record(record, spec)
        record_by_id[sample_id] = dict(record)

    missing = [spec.sample_id for spec in specs if spec.sample_id not in record_by_id]
    if missing:
        raise SubmissionValidationError(f"missing submission samples: {missing}")
    return tuple(record_by_id[spec.sample_id] for spec in specs)


def _object_without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise SubmissionValidationError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def _reject_nonstandard_number(value: str) -> None:
    raise SubmissionValidationError(f"non-standard JSON number: {value}")


def load_submission(path: Path) -> list[dict[str, Any]]:
    """Load strict UTF-8 JSONL, rejecting blanks, duplicate keys and NaN."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        raise SubmissionValidationError(f"cannot read submission: {exc}") from exc
    if not lines:
        raise SubmissionValidationError("submission file is empty")
    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            raise SubmissionValidationError(f"blank JSONL line at {line_number}")
        try:
            value = json.loads(
                line,
                object_pairs_hook=_object_without_duplicate_keys,
                parse_constant=_reject_nonstandard_number,
            )
        except (json.JSONDecodeError, SubmissionValidationError) as exc:
            raise SubmissionValidationError(f"invalid JSONL line {line_number}: {exc}") from exc
        if not isinstance(value, dict):
            raise SubmissionValidationError(f"JSONL line {line_number} must be an object")
        records.append(value)
    return records
