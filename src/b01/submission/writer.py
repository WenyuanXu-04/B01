"""Atomic UTF-8 submission writer with a separate provenance manifest.

@req REQ-43
@req REQ-44
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .validator import SubmissionSampleSpec, SubmissionValidationError, validate_submission


@dataclass(frozen=True)
class SubmissionProvenance:
    """Non-secret identities required to reproduce a generated submission."""

    dataset_identity: str
    model_identity: str
    config_identity: str
    code_identity: str

    def __post_init__(self) -> None:
        """Require traceable identities without accepting accidental blanks."""
        for name, value in self.as_dict().items():
            if not isinstance(value, str) or not value.strip():
                raise SubmissionValidationError(f"{name} must be a non-empty string")

    def as_dict(self) -> dict[str, str]:
        """Return manifest-safe provenance fields."""
        return {
            "dataset_identity": self.dataset_identity,
            "model_identity": self.model_identity,
            "config_identity": self.config_identity,
            "code_identity": self.code_identity,
        }


@dataclass(frozen=True)
class SubmissionWriteResult:
    """Paths and digest for a completed local submission artifact pair."""

    path: Path
    manifest_path: Path
    sha256: str
    record_count: int


def _write_temporary(parent: Path, prefix: str, payload: bytes) -> Path:
    """Persist and fsync one same-filesystem temporary file."""
    handle = tempfile.NamedTemporaryFile(
        mode="wb", prefix=prefix, suffix=".tmp", dir=parent, delete=False
    )
    path = Path(handle.name)
    try:
        with handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def _reserve_backup_path(parent: Path, prefix: str) -> Path:
    """Return a unique nonexistent same-directory name for rollback."""
    descriptor, name = tempfile.mkstemp(prefix=prefix, suffix=".bak", dir=parent)
    os.close(descriptor)
    path = Path(name)
    path.unlink()
    return path


def write_submission(
    path: Path,
    records: Iterable[Mapping[str, Any]],
    specs: Sequence[SubmissionSampleSpec],
    provenance: SubmissionProvenance,
    *,
    overwrite: bool = False,
) -> SubmissionWriteResult:
    """Validate then write ``submission.jsonl`` and its local manifest.

    The manifest is deliberately separate from the official JSONL schema.  A
    failed validation creates neither artifact.  Each final file is installed
    with a same-filesystem atomic replacement.
    """
    if not isinstance(path, Path):
        path = Path(path)
    if path.name != "submission.jsonl":
        raise SubmissionValidationError("official output filename must be submission.jsonl")
    if not isinstance(provenance, SubmissionProvenance):
        raise SubmissionValidationError("provenance must be SubmissionProvenance")
    ordered = validate_submission(records, specs)
    payload = "".join(
        json.dumps(record, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
        for record in ordered
    ).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    task_by_id = {spec.sample_id: spec.task for spec in specs}
    task_counts = Counter(task_by_id[record["样本编号"]] for record in ordered)
    manifest = {
        "manifest_version": 1,
        "submission_file": path.name,
        "submission_sha256": digest,
        "record_count": len(ordered),
        "task_counts": dict(sorted(task_counts.items())),
        "sample_order": [record["样本编号"] for record in ordered],
        "provenance": provenance.as_dict(),
    }
    manifest_payload = (
        json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    ).encode("utf-8")

    path = path.resolve()
    manifest_path = path.with_name(path.name + ".manifest.json")
    if not overwrite and (path.exists() or manifest_path.exists()):
        raise FileExistsError("submission or provenance manifest already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    submission_temp = _write_temporary(path.parent, ".submission-", payload)
    manifest_temp = _write_temporary(path.parent, ".submission-manifest-", manifest_payload)
    backups: dict[Path, Path] = {}
    installed: set[Path] = set()
    try:
        if overwrite:
            for target in (manifest_path, path):
                if target.exists():
                    backup = _reserve_backup_path(path.parent, f".{target.name}-")
                    os.replace(target, backup)
                    backups[target] = backup
        os.replace(manifest_temp, manifest_path)
        installed.add(manifest_path)
        os.replace(submission_temp, path)
        installed.add(path)
    except BaseException:
        submission_temp.unlink(missing_ok=True)
        manifest_temp.unlink(missing_ok=True)
        for target in installed:
            target.unlink(missing_ok=True)
        for target, backup in backups.items():
            if backup.exists():
                os.replace(backup, target)
        raise
    for backup in backups.values():
        backup.unlink(missing_ok=True)
    return SubmissionWriteResult(path, manifest_path, digest, len(ordered))
