"""Task one chat inference with durable per-question checkpoints (@req REQ-52)."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from random import Random
from tempfile import NamedTemporaryFile
from threading import Lock
from time import monotonic, sleep

from b01.data.readers import QUESTION_FILES, iter_questions, make_context
from b01.models.llm_client import ChatClient, LLMConfig, ModelRequestError, first_response_choice
from b01.submission.validator import SubmissionSampleSpec, load_submission, validate_submission
from b01.submission.writer import SubmissionProvenance, write_submission
from b01.tasks.task1_digest import ASSERTION_TARGET_TOKENS, TARGET_TOKENS, build_assertion_digest, build_digest, split_choices

MOCK_MODEL = "LOCAL_FIXED_MOCK_ONLY"
GLOBAL_FAILURES = frozenset({"authentication", "authorization", "endpoint_or_model", "tls", "config"})
_SOURCE_ROOT = Path(__file__).resolve().parents[1]


class Task1BatchError(RuntimeError):
    def __init__(self, report):
        self.report = report
        categories = Counter(failure["category"] for failure in report["failures"])
        super().__init__(f"task-one run has {sum(categories.values())} failed items ({dict(categories)}); "
                         "valid completed items were checkpointed")


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha(payload):
    return sha256(payload).hexdigest()


def _digest_file(path):
    digest = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def task1_input_manifest(root):
    """Bind only the two actual task-one source files."""
    entries = []
    for kind in ("segment", "region"):
        name = QUESTION_FILES[kind]
        path = root / name
        entries.append({"path": name, "bytes": path.stat().st_size, "sha256": _digest_file(path)})
    return entries


def load_phase_evidence(directory, task_manifest):
    """Read recomputable P2 evidence bound to both task-one question files."""
    run = json.loads((directory / "run_phase.json").read_text(encoding="utf-8"))
    sources = {item["path"]: item for item in run["source_manifest"]}
    if any(sources.get(item["path"]) != item for item in task_manifest):
        raise ValueError("phase evidence belongs to another task-one release")
    payload = (directory / "phase_assertions.jsonl").read_bytes()
    rows = {}
    for line in payload.splitlines():
        row = json.loads(line)
        sample = row["sample_id"]
        if sample in rows:
            raise ValueError("phase evidence contains a duplicate question")
        rows[sample] = row
    return rows, _sha(payload)


def _code_hash():
    files = ("tasks/task1.py", "tasks/task1_digest.py", "models/llm_client.py", "data/readers.py", "data/schemas.py",
             "tools/temporal.py", "tools/geometry.py", "tools/kinematics.py", "tools/events.py",
             "tools/event_timeline.py", "tools/event_coverage.py", "submission/validator.py", "submission/writer.py")
    return _sha(_json({name: _digest_file(_SOURCE_ROOT / name) for name in files}).encode("utf-8"))


def _write_atomic(path, content, *, mode=None):
    temporary = None
    try:
        with NamedTemporaryFile(mode="wb", prefix=".task1-", suffix=".tmp", dir=path.parent, delete=False) as fp:
            temporary = Path(fp.name)
            fp.write(content)
            fp.flush()
            os.fsync(fp.fileno())
        if mode is not None:
            temporary.chmod(mode)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _state(db, identity):
    db.execute("PRAGMA journal_mode=WAL")
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS identity (id INTEGER PRIMARY KEY CHECK (id=1), payload TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS completed (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        encoded = _json(identity)
        db.execute("INSERT OR IGNORE INTO identity(id,payload) VALUES (1,?)", (encoded,))
        actual, = db.execute("SELECT payload FROM identity WHERE id=1").fetchone()
        if actual != encoded:
            raise ValueError("checkpoint identity changed; choose another output directory")


class LocalMock:
    """A process-local fixed response with one injected rate-limit failure per invocation."""

    def __init__(self):
        self._guard = Lock()
        self._first = True

    def __call__(self, body):
        sleep(0.025)
        with self._guard:
            if self._first:
                self._first = False
                raise ModelRequestError("rate_limit", "injected local mock HTTP 429",
                                        retryable=True, status_code=429)
        content = _json({"choice": "A", "reason": "本地假模型固定答案，仅验证流程。"})
        return {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}


def option_order_for(sample_id):
    """Seed the display-to-original permutation independently for each sample."""
    seed = sha256(("b01-task1-option-order-v1\0" + sample_id).encode("utf-8")).digest()
    order = list("ABCD")
    Random(int.from_bytes(seed, "big")).shuffle(order)
    return tuple(order)


def _solve(client, question, evidence, shuffle_options=False):
    order = option_order_for(question.identifier) if shuffle_options else None
    digest = (build_digest(question) if evidence is None
              else build_assertion_digest(question, evidence, option_order=order))
    options = tuple(label for label, _ in digest.options)
    started = monotonic()
    try:
        result = asdict(client.complete(digest.text, options))
    except ModelRequestError as error:
        first = error.first_response
        choice = first_response_choice(first, options) if error.category == "invalid_response" else None
        if choice is None:
            raise
        result = {"choice": choice, "reason": None, "attempts": error.attempts,
                  "usage": asdict(error.usage) if error.usage else None, "format_error": error.diagnostic(),
                  "first_response": first}
    if order is not None:
        label_map = dict(zip(options, order, strict=True))
        result["model_choice"] = result["choice"]
        result["choice"] = label_map[result["model_choice"]]
        result["presented_to_original"] = label_map
    return {**result, "seconds": round(monotonic() - started, 4),
            "prompt_sha256": _sha(digest.text.encode("utf-8")),
            "estimated_input_tokens": digest.estimated_input_tokens, "over_target": digest.over_target,
            "omitted_fact_rows": digest.omitted_fact_rows, "omitted_events": digest.omitted_events}


def _execute(db, client, selected, evidence, shuffle_options):
    failed = []
    attempted = 0
    stop = False
    remaining = iter(selected)
    active = {}
    with ThreadPoolExecutor(max_workers=client.config.concurrency) as executor:
        while True:
            while not stop and len(active) < client.config.concurrency:
                question = next(remaining, None)
                if question is None:
                    break
                active[executor.submit(_solve, client, question, evidence.get(question.identifier),
                                       shuffle_options)] = question.identifier
                attempted += 1
            if not active:
                break
            done, _ = wait(active, return_when=FIRST_COMPLETED)
            for job in done:
                sample = active.pop(job)
                try:
                    success = job.result()
                except ModelRequestError as error:
                    failed.append({"sample_id": sample, **error.diagnostic(), "first_response": error.first_response})
                    stop |= error.category in GLOBAL_FAILURES
                except ValueError:
                    failed.append({"sample_id": sample, "category": "digest",
                                   "message": "task-one fact digest could not be built", "attempts": 0})
                else:
                    with db:
                        db.execute("INSERT OR IGNORE INTO completed(id,payload) VALUES (?,?)",
                                   (sample, _json(success)))
    return attempted, sorted(failed, key=lambda item: item["sample_id"])


def _results(db):
    return {sample: json.loads(payload) for sample, payload in db.execute("SELECT id,payload FROM completed")}


def _publish(output, records, specs, provenance, results, guarded):
    destination = output / ("MOCK_ONLY_DO_NOT_UPLOAD" if guarded else "task1")
    destination.mkdir(exist_ok=True)
    target = destination / "submission.jsonl"
    sidecar = destination / "submission.jsonl.manifest.json"
    serial = "".join(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
                     for row in validate_submission(records, specs)).encode("utf-8")
    expected_sha = _sha(serial)
    if target.exists() and target.read_bytes() != serial:
        raise ValueError("existing task-one result disagrees with the checkpoint")
    if sidecar.exists():
        found = json.loads(sidecar.read_text(encoding="utf-8"))
        if (found.get("submission_sha256") != expected_sha or found.get("provenance") != provenance.as_dict()
                or found.get("record_count") != len(specs)
                or found.get("sample_order") != [spec.sample_id for spec in specs]):
            raise ValueError("existing task-one submission manifest disagrees with the checkpoint")
    if not (target.exists() and sidecar.exists()):
        write_submission(target, records, specs, provenance, overwrite=target.exists() or sidecar.exists())
    if validate_submission(load_submission(target), specs) != tuple(records) or _digest_file(target) != expected_sha:
        raise ValueError("task-one result readback failed")
    details = destination / "decisions.jsonl"
    explanation = "".join(_json({"样本编号": spec.sample_id, **results[spec.sample_id]}) + "\n"
                          for spec in specs).encode("utf-8")
    if details.exists() and details.read_bytes() != explanation:
        raise ValueError("existing task-one decision details disagree with checkpoint")
    if not details.exists():
        _write_atomic(details, explanation)
    return {"submission": str(target), "submission_manifest": str(sidecar), "decisions": str(details),
            "submission_sha256": expected_sha, "decisions_sha256": _sha(explanation)}


def run(stage_root, output_dir, client=None, *, stage="stage2", mock=False, concurrency=4,
        timeout_s=30.0, max_attempts=3, max_new=None, phase_evidence=None, shuffle_options=None):
    """Resume a local run. A full successful run publishes a task-one-only artifact."""
    started = monotonic()
    stage_root, output = Path(stage_root).resolve(), Path(output_dir).resolve()
    if output.is_relative_to(stage_root) or stage_root.is_relative_to(output):
        raise ValueError("task-one input and checkpoint output must use disjoint directories")
    if max_new is not None and (type(max_new) is not int or max_new < 1):
        raise ValueError("max-new must be a positive integer")
    if shuffle_options is None:
        shuffle_options = phase_evidence is not None
    if shuffle_options and phase_evidence is None:
        raise ValueError("option shuffling requires per-option phase evidence")
    if client is None:
        settings = {"concurrency": concurrency, "timeout_s": float(timeout_s), "max_attempts": max_attempts}
        client = (ChatClient(LLMConfig(MOCK_MODEL, "http://mock.invalid/v1", backoff_s=0, **settings),
                             transport=LocalMock()) if mock else ChatClient(LLMConfig.from_env(**settings)))
    if (client.config.model == MOCK_MODEL) != mock:
        raise ValueError("local mock mode and model identity must agree")
    manifest = task1_input_manifest(stage_root)
    context = make_context(stage, manifest)
    questions = [q for kind in ("segment", "region") for q in iter_questions(stage_root, context, kind)]
    if not questions or len({q.identifier for q in questions}) != len(questions):
        raise ValueError("task-one input requires unique nonempty question coverage")
    if any(q.has_answer_field for q in questions):
        raise ValueError("task-one inference input contains an answer field")
    evidence = {}
    evidence_hash = None
    if phase_evidence is not None:
        evidence, evidence_hash = load_phase_evidence(Path(phase_evidence), manifest)
        if evidence.keys() != {q.identifier for q in questions}:
            raise ValueError("phase evidence must cover the task-one release exactly")
    specs = [SubmissionSampleSpec(q.identifier, "task1",
                                  allowed_options={letter for letter, _ in split_choices(q.instruction)[1]})
             for q in questions]
    if manifest != task1_input_manifest(stage_root):
        raise RuntimeError("task-one source changed while reading questions")
    config = client.config
    policy = {"mode": "mock" if mock else "live", "endpoint_sha256": _sha(config.endpoint.encode("utf-8")),
              "token_target": TARGET_TOKENS if evidence_hash is None else ASSERTION_TARGET_TOKENS,
              "phase_evidence_sha256": evidence_hash,
              "concurrency": config.concurrency, "timeout_s": float(config.timeout_s),
              "max_attempts": config.max_attempts, "backoff_s": float(config.backoff_s)}
    if shuffle_options:
        policy["option_order"] = "sample_sha256_shuffle_v1"
    identity = {"format": 1, "dataset": context.version, "stage": stage, "model": config.model,
                "config_sha256": _sha(_json(policy).encode("utf-8")), "code_sha256": _code_hash()}
    output.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(output / "task1_checkpoint.sqlite3", timeout=15)) as db:
        _state(db, identity)
        before = _results(db)
        if set(before) - {q.identifier for q in questions}:
            raise ValueError("checkpoint contains an unknown task-one question")
        todo = [q for q in questions if q.identifier not in before]
        attempted, errors = _execute(db, client, todo if max_new is None else todo[:max_new], evidence, shuffle_options)
        results = _results(db)
    if manifest != task1_input_manifest(stage_root):
        raise RuntimeError("task-one source changed during run; no result published")
    status = "failed" if errors else "complete" if len(results) == len(specs) else "partial"
    report = {"status": status, "identity": identity, "input_manifest": manifest,
              "policy": policy, "total_items": len(specs), "cached_before": len(before),
              "new_attempted": attempted, "completed": len(results),
              "pending": len(specs) - len(results), "failures": errors, "chat": client.stats(),
              "tokens_over_target": sum(item["over_target"] for item in results.values()),
              "elapsed_seconds": round(monotonic() - started, 2)}
    if status == "complete":
        records = [{"样本编号": spec.sample_id, "结果": results[spec.sample_id]["choice"]} for spec in specs]
        provenance = SubmissionProvenance(context.version, config.model, identity["config_sha256"],
                                          identity["code_sha256"])
        report.update(_publish(output, records, specs, provenance, results, mock))
    _write_atomic(output / "run_manifest.json", (_json(report) + "\n").encode("utf-8"))
    if errors:
        raise Task1BatchError(report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage-root", required=True, type=Path)
    parser.add_argument("--stage", choices=("stage1", "stage2"), default="stage2")
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--mock", action="store_true")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--max-new", type=int)
    parser.add_argument("--phase-evidence", type=Path, help="P2 output directory for per-option assertion prompts")
    parser.add_argument("--shuffle-options", action=argparse.BooleanOptionalAction, default=None,
                        help="shuffle display letters with phase evidence by default")
    args = parser.parse_args(argv)
    try:
        result = run(args.stage_root, args.output_dir, stage=args.stage, mock=args.mock,
                     concurrency=args.concurrency, timeout_s=args.timeout, max_attempts=args.attempts,
                     max_new=args.max_new, phase_evidence=args.phase_evidence, shuffle_options=args.shuffle_options)
    except Task1BatchError as error:
        print(_json(error.report), file=sys.stderr)
        raise SystemExit(1) from None
    except ModelRequestError as error:
        print(_json(error.diagnostic()), file=sys.stderr)
        raise SystemExit(1) from None
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, sqlite3.Error) as error:
        parser.exit(1, f"task-one error: {error}\n")
    print(_json(result))


if __name__ == "__main__":
    main()
