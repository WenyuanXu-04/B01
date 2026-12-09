"""Strict streaming readers. Raw files are only opened for reading."""
from __future__ import annotations

import csv
import hashlib
import json
from collections.abc import Iterator, Mapping
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from b01.tools.temporal import parse_utc, relative_seconds

from .schemas import (DatasetContext, Observation, Question, Region,
                      SourceLocation, TaskKind, Trajectory)

QUESTION_FILES: dict[TaskKind, str] = {
    "segment": "task1/01_segment_questions.jsonl",
    "region": "task1/02_region_questions.jsonl",
    "retrieval": "task2/01_retrieval_questions.jsonl",
}
TRACK_FILE = "task2/02_tracks.csv"
CSV_COLUMNS = ("航迹编号", "时间戳", "经度", "纬度", "高度", "速度")


class DataFormatError(ValueError):
    """Identify invalid input and its source location."""


def _object(value: Any, where: str) -> Mapping[str, Any]:
    """Require an object."""
    if not isinstance(value, dict):
        raise DataFormatError(f"{where}: expected object")
    return value


def _text(value: Any, where: str) -> str:
    """Require nonempty text without changing its content."""
    if not isinstance(value, str) or not value.strip():
        raise DataFormatError(f"{where}: expected nonempty string")
    return value


def _array(value: Any, where: str) -> list[Any]:
    """Require an array rather than silently coercing a scalar."""
    if not isinstance(value, list):
        raise DataFormatError(f"{where}: expected array")
    return value


def _number(value: Any, where: str, *, optional: bool = False,
            csv_text: bool = False) -> Decimal | None:
    """Parse finite exact numbers; only optional null/CSV blanks mean missing."""
    if value is None or (csv_text and isinstance(value, str) and not value.strip()):
        if optional:
            return None
        raise DataFormatError(f"{where}: missing required number")
    valid = isinstance(value, (int, Decimal)) and not isinstance(value, bool)
    if not valid and not (csv_text and isinstance(value, str)):
        raise DataFormatError(f"{where}: expected number")
    try:
        result = Decimal(value)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise DataFormatError(f"{where}: invalid number") from exc
    if not result.is_finite():
        raise DataFormatError(f"{where}: nonfinite number")
    return result


def _utc(value: Any, where: str) -> datetime:
    """Wrap the shared UTC parser with source-location diagnostics."""
    try:
        return parse_utc(_text(value, where))
    except (TypeError, ValueError) as exc:
        raise DataFormatError(f"{where}: {exc}") from exc


def _alias(obj: Mapping[str, Any], names: tuple[str, ...], where: str) -> tuple[Any, str]:
    """Accept aliases but reject conflicting values instead of choosing one."""
    present = [name for name in names if name in obj]
    if not present:
        raise DataFormatError(f"{where}: missing field ({'/'.join(names)})")
    value = obj[present[0]]
    if any(obj[name] != value for name in present[1:]):
        raise DataFormatError(f"{where}: conflicting aliases {present}")
    return value, present[0]


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate JSON keys rather than overwriting."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DataFormatError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    """Reject nonstandard NaN and Infinity JSON constants."""
    raise DataFormatError(f"nonstandard JSON constant: {value}")


def read_manifest(stage_root: Path, *, include_release_metadata: bool = True) -> list[dict[str, Any]]:
    """Hash task inputs and release notes; exclude generated artifacts."""
    names = [*QUESTION_FILES.values(), TRACK_FILE]
    if include_release_metadata:
        names += [name for name in ("README.md", "submission.jsonl", "traj_result.jsonl")
                  if (stage_root / name).is_file()]
    result = []
    for name in sorted(names):
        path = stage_root / name
        hasher = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                hasher.update(chunk)
        result.append({"path": name, "bytes": path.stat().st_size,
                       "sha256": hasher.hexdigest()})
    return result


def make_context(stage: str, manifest: list[dict[str, Any]]) -> DatasetContext:
    """Bind identifiers to content and an explicit published unit convention."""
    if stage not in {"stage1", "stage2"}:
        raise DataFormatError("unknown release: configure its unit policy first")
    canonical = json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return DatasetContext(stage, hashlib.sha256(canonical).hexdigest(), "m/s")


def _regions(values: Any, where: str) -> tuple[Region, ...]:
    """Normalize polygon aliases without assuming vertex or region counts."""
    result = []
    for index, value in enumerate(_array(values, where)):
        loc = f"{where}.region[{index}]"
        obj = _object(value, loc)
        coords, field = _alias(obj, ("坐标", "边界"), loc)
        vertices = []
        for n, vertex in enumerate(_array(coords, loc)):
            vertex = _array(vertex, f"{loc}.vertex[{n}]")
            if len(vertex) != 2:
                raise DataFormatError(f"{loc}: vertex needs longitude and latitude")
            vertices.append((_number(vertex[0], loc), _number(vertex[1], loc)))
        result.append(Region(_text(obj.get("区域编号"), loc),
                             _text(obj.get("类型"), loc), tuple(vertices), field))
    return tuple(result)


def _trajectory(value: Any, context: DatasetContext,
                source: SourceLocation) -> Trajectory:
    """Read embedded observations without imputation or sorting the source."""
    where = f"{source.path}:{source.line}.航迹数据"
    obj = _object(value, where)
    start_text = _text(obj.get("起始时间"), where)
    if obj.get("速度单位", context.speed_unit) != "m/s":
        raise DataFormatError(f"{where}: unsupported speed unit")
    points = []
    for index, value in enumerate(_array(obj.get("点位序列"), where), 1):
        loc = f"{where}.point[{index}]"
        pt = _object(value, loc)
        points.append(Observation(
            _number(pt.get("时间戳"), loc), _number(pt.get("经度"), loc),
            _number(pt.get("纬度"), loc),
            _number(pt.get("高度"), loc, optional=True),
            _number(pt.get("速度"), loc, optional=True),
            _number(pt.get("航向角"), loc, optional=True), index,
        ))
    return Trajectory(context, _text(obj.get("航迹编号"), where),
                      _utc(start_text, where), tuple(points), source, start_text,
                      "record" if "速度单位" in obj else "release_readme")


def iter_questions(stage_root: Path, context: DatasetContext,
                   kind: TaskKind) -> Iterator[Question]:
    """Yield strict task inputs with original file and JSONL line numbers."""
    path = stage_root / QUESTION_FILES[kind]
    with path.open(encoding="utf-8-sig") as stream:
        for line_number, line in enumerate(stream, 1):
            where = f"{path}:{line_number}"
            if not line.strip():
                raise DataFormatError(f"{where}: blank JSONL line")
            try:
                obj = _object(json.loads(line, parse_float=Decimal,
                    parse_constant=_reject_constant, object_pairs_hook=_unique_object), where)
                names = ("文本查询", "文本指令") if kind == "retrieval" else ("文本指令",)
                instruction, field = _alias(obj, names, where)
                top_k = obj.get("top_k") if kind == "retrieval" else None
                if kind == "retrieval" and (type(top_k) is not int or top_k <= 0):
                    raise DataFormatError(f"{where}: top_k must be positive integer")
                source = SourceLocation(str(path), line_number)
                yield Question(context, _text(obj.get("样本编号"), where), kind,
                    _text(instruction, where), field, _regions(obj.get("区域", []), where),
                    _trajectory(obj.get("航迹数据"), context, source)
                    if kind != "retrieval" else None,
                    top_k, source, any(k in obj for k in ("结果", "选项", "答案")))
            except (ValueError, TypeError, KeyError) as exc:
                raise DataFormatError(f"{where}: {exc}") from exc


def _csv_trajectory(identifier: str, rows: list, context: DatasetContext,
                    path: Path) -> Trajectory:
    """Anchor at earliest timestamp, retaining all CSV observations and row IDs."""
    start = min(row[0] for row in rows)
    points = []
    for timestamp, text, values, line in rows:
        seconds = relative_seconds(start, timestamp)
        points.append(Observation(seconds, *values, None, line, text))
    return Trajectory(context, identifier, start, tuple(points),
                      SourceLocation(str(path), rows[0][3]), start.isoformat(), "release_readme")


def iter_csv_tracks(stage_root: Path, context: DatasetContext) -> Iterator[Trajectory]:
    """Stream contiguous ID groups, rejecting reappearing IDs instead of splitting.

    Both releases meet this condition. Memory is bounded by the largest track
    and an ID set. Times within each group may be unordered. Noncontiguous ID
    groups need explicit regrouping; they are never silently treated as tracks.
    """
    path = stage_root / TRACK_FILE
    seen: set[str] = set()
    current: str | None = None
    rows = []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        header = reader.fieldnames or []
        if len(header) != len(set(header)) or not set(CSV_COLUMNS).issubset(header):
            raise DataFormatError(f"{path}: invalid or missing CSV columns")
        for row in reader:
            line = reader.line_num
            where = f"{path}:{line}"
            if None in row or any(value is None for value in row.values()):
                raise DataFormatError(f"{where}: CSV width differs from header")
            identifier = _text(row.get("航迹编号"), where)
            if identifier != current:
                if identifier in seen:
                    raise DataFormatError(f"{where}: noncontiguous trajectory ID; regroup explicitly")
                if current is not None:
                    yield _csv_trajectory(current, rows, context, path)
                seen.add(identifier)
                current, rows = identifier, []
            timestamp_text = _text(row.get("时间戳"), where)
            values = tuple(_number(row.get(name), f"{where}.{name}",
                optional=name in {"高度", "速度"}, csv_text=True)
                for name in ("经度", "纬度", "高度", "速度"))
            rows.append((_utc(timestamp_text, where), timestamp_text, values, line))
    if current is not None:
        yield _csv_trajectory(current, rows, context, path)
