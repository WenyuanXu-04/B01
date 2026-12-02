"""Run task-two cosine retrieval using a verified release and offline vectors.

@req REQ-39
@req REQ-40
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path

from b01.data.readers import iter_csv_tracks, iter_questions, make_context, read_manifest
from b01.retrieval import IndexIdentity, VectorIndex, rank_query
from b01.submission import SubmissionProvenance, SubmissionSampleSpec, write_submission


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate JSON fields and duplicate vector IDs."""
    result: dict[str, object] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError(f"duplicate vector bundle key: {name!r}")
        result[name] = value
    return result


def _digest(data: bytes) -> str:
    """Identify an exact source or artifact snapshot."""
    return hashlib.sha256(data).hexdigest()


def _code_identity() -> str:
    """Hash the package Python sources, including uncommitted changes."""
    root = Path(__file__).resolve().parents[1]
    entries = {
        file.relative_to(root).as_posix(): _digest(file.read_bytes())
        for file in root.rglob("*.py")
    }
    return _digest(json.dumps(entries, sort_keys=True).encode("utf-8"))


def _check_coverage(kind: str, expected: set[str], actual: set[str]) -> None:
    """Report mismatches without logging full ID lists."""
    missing, extra = expected - actual, actual - expected
    if missing or extra:
        raise ValueError(
            f"{kind} vectors do not match the release: missing={len(missing)} "
            f"({sorted(missing)[:3]}), extra={len(extra)} ({sorted(extra)[:3]})"
        )


def run(
    stage_root: Path,
    stage: str,
    vector_path: Path,
    output_dir: Path,
    *,
    ignore_regions: bool = False,
) -> dict[str, object]:
    """Rank a release over precomputed vectors and write task-two-only JSONL."""
    stage_root = stage_root.resolve(strict=True)
    output_dir = output_dir.resolve()
    manifest = read_manifest(stage_root)
    protected = {stage_root, *((stage_root / item["path"]).resolve().parent
                                for item in manifest)}
    if any(output_dir.is_relative_to(directory) for directory in protected):
        raise ValueError("output directory must be outside the source release")
    if output_dir.exists():
        raise FileExistsError(f"output directory already exists: {output_dir}")
    context = make_context(stage, manifest)

    payload = vector_path.read_bytes()
    bundle = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique_object)
    if not isinstance(bundle, dict) or set(bundle) != {
        "schema_version", "identity", "tracks", "queries"
    } or type(bundle["schema_version"]) is not int or bundle["schema_version"] != 1:
        raise ValueError("expected vector bundle schema version 1")
    if any(not isinstance(bundle[key], dict) for key in ("identity", "tracks", "queries")):
        raise ValueError("vector bundle identity, tracks and queries must be objects")
    try:
        identity = IndexIdentity(**bundle["identity"])
    except TypeError as exc:
        raise ValueError("invalid vector bundle identity fields") from exc
    if (identity.stage, identity.dataset_version) != (context.stage, context.version):
        raise ValueError("vector bundle stage or dataset version does not match release")

    questions = tuple(iter_questions(stage_root, context, "retrieval"))
    question_ids = {question.identifier for question in questions}
    if not question_ids or len(question_ids) != len(questions):
        raise ValueError("release must contain retrieval questions with unique IDs")
    region_count = sum(bool(q.regions) for q in questions)
    if region_count and not ignore_regions:
        raise ValueError("region-aware ranking is unavailable; use --ignore-regions for an experiment")
    track_ids = frozenset(track.identifier for track in iter_csv_tracks(stage_root, context))
    _check_coverage("track", set(track_ids), bundle["tracks"].keys())
    _check_coverage("query", question_ids, bundle["queries"].keys())

    index = VectorIndex(identity, bundle["tracks"])
    specs, records = [], []
    for question in questions:
        spec = SubmissionSampleSpec(
            question.identifier, "task2", top_k=question.top_k, allowed_item_ids=track_ids
        )
        assert spec.top_k is not None
        result = rank_query(
            index, spec.sample_id, bundle["queries"][spec.sample_id], top_k=spec.top_k
        )
        specs.append(spec)
        records.append({"样本编号": spec.sample_id, "结果": result.to_submission_result()})

    if manifest != read_manifest(stage_root):
        raise ValueError("source release changed during retrieval")
    vector_digest = _digest(payload)
    configuration = {
        "policy": "cosine-all-candidates",
        "region_queries_ignored": region_count,
        "representation": identity.representation_id,
        "vector_bundle_sha256": vector_digest,
        "index_sha256": index.digest,
    }
    provenance = SubmissionProvenance(
        dataset_identity=f"{stage}:{context.version}",
        model_identity=f"{identity.model_id}@{identity.model_revision}",
        config_identity=_digest(json.dumps(configuration, sort_keys=True).encode("utf-8")),
        code_identity=_code_identity(),
    )
    output_dir.mkdir(parents=True, exist_ok=False)
    written = write_submission(output_dir / "submission.jsonl", records, specs, provenance)
    return {
        "status": "task2_experiment",
        "stage": stage,
        "dataset_version": context.version,
        "track_count": len(track_ids),
        "query_count": written.record_count,
        "configuration": configuration,
        "submission_path": str(written.path),
        "submission_sha256": written.sha256,
    }


def main(argv: list[str] | None = None) -> None:
    """Run the offline-vector experiment with actionable command errors."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--stage-root", type=Path, required=True)
    parser.add_argument("--stage", choices=("stage1", "stage2"), required=True)
    parser.add_argument("--vectors", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--ignore-regions", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = run(
            args.stage_root, args.stage, args.vectors, args.output_dir,
            ignore_regions=args.ignore_regions,
        )
    except (OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
