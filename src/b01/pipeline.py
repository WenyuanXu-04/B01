"""Run both initial-round tasks from one mounted release (@req REQ-24, REQ-43)."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from queue import Empty, Queue
from threading import Event, Thread
from time import monotonic

from b01.data.readers import iter_csv_tracks, iter_questions, make_context, read_manifest
from b01.models.llm_client import ChatClient, GatewaySession, LLMConfig, ModelRequestError
from b01.submission.validator import SubmissionSampleSpec, load_submission, validate_submission
from b01.tasks.task1 import _solve, _write_atomic, option_order_for
from b01.tasks.task1_digest import split_choices
from p1_assertions import analyze_question
from p2_assertions import evaluate
from p5_candidates import prepare
from p5_graphs import compile_graph
from p5_retrieval import RankingChatClient, build_prompt
from p7_retrieval import scan

# Measurement tolerances from the P1 observation residuals, without sample metadata.
FACT_TOLERANCES = {
    "duration": {"abs": 16.45, "rel": 0.0},
    "speed": {"abs": 0.470634632, "rel": 0.034046421},
    "height": {"abs": 4.903304348, "rel": 0.032377268},
    "height_rate": {"abs": 0.557547377, "rel": 0.764213216},
    "heading": {"abs": 8.323178295, "rel": 0.0},
    "distance": {"abs": 0.480887664, "rel": 0.022191710},
}
GATEWAY_FAILURES = frozenset({"network", "timeout", "authentication", "authorization",
                             "endpoint_or_model", "tls", "upstream", "rate_limit"})
DEFAULT_BUDGET_SECONDS = 600.0
BUDGET_FALLBACK = "budget_exhausted"


def _facts_choice(sample, evidence):
    options = {item["option"]: Counter(a["status"] for a in item["assertions"])
               for item in evidence["options"]}
    return min(option_order_for(sample), key=lambda choice: (
        options[choice]["contradicted"], -options[choice]["supported"]))


def _task1_evidence(question):
    initial = analyze_question(question, FACT_TOLERANCES)
    initial["cohort"] = "evaluation"
    return evaluate(question, initial, FACT_TOLERANCES)


def _task1_row(question, client, offline, *, evidence=None):
    if evidence is None:
        evidence = _task1_evidence(question)
    reason = "gateway_unavailable" if client else "facts_only"
    usage, attempts = None, 0
    if client and not offline.is_set():
        try:
            result = _solve(client, question, evidence, shuffle_options=True)
            return result["choice"], "model", result["usage"], result["attempts"]
        except ModelRequestError as error:
            reason = error.category
            if reason == "request_rejected":
                raise
            usage, attempts = asdict(error.usage) if error.usage else None, error.attempts
            if reason in GATEWAY_FAILURES:
                offline.set()
    return _facts_choice(question.identifier, evidence), reason, usage, attempts


def _task2_row(case, candidates, client, offline):
    question = case.question
    if len(candidates) < question.top_k:
        raise ValueError(f"{question.identifier}: library cannot supply the required unique top_k")
    reason = "gateway_unavailable" if client else "facts_only"
    usage, attempts = None, 0
    if client and not offline.is_set():
        entry = {"graph": case.graph, "candidates": candidates}
        decision = client.rank(question, entry, build_prompt(question, entry, shortlist=True), shortlist=True)
        usage, attempts = decision["usage"], decision["attempts"]
        if decision["status"] == "model":
            return decision["ids"], "model", usage, attempts
        if decision["errors"] and all(error["category"] in GATEWAY_FAILURES for error in decision["errors"]):
            reason = decision["errors"][-1]["category"]
            offline.set()
        else:
            reason = "invalid_order"
    return [item["id"] for item in candidates[:question.top_k]], reason, usage, attempts


def _gateway_totals(rows, client):
    usage = Counter(dict.fromkeys(("prompt_tokens", "completion_tokens", "total_tokens"), 0))
    for _, _, tokens, _ in rows:
        if tokens:
            usage.update(tokens)
    return {"requests": client.stats()["requests"] if client else 0,
            "metered_rows": sum(bool(row[2]) for row in rows),
            "usage": dict(usage)}


def _model_rows(fallbacks, solve, cutoff, concurrency):
    """Apply model rows completed before the cutoff without waiting for hung I/O."""
    if monotonic() >= cutoff:
        return fallbacks
    pending, completed = Queue(), Queue()
    for index in range(len(fallbacks)):
        pending.put(index)

    def worker():
        while monotonic() < cutoff:
            try:
                index = pending.get_nowait()
            except Empty:
                return
            try:
                row, error = solve(index), None
            except Exception as failure:
                row, error = None, failure
            completed.put((monotonic(), index, row, error))

    for _ in range(min(concurrency, len(fallbacks))):
        Thread(target=worker, daemon=True).start()
    rows = fallbacks.copy()
    for _ in rows:
        try:
            finished, index, row, error = completed.get(timeout=max(0, cutoff - monotonic()))
        except Empty:
            break
        if finished <= cutoff:
            if error is not None:
                raise error
            rows[index] = row
    return rows


def _submission_payload(first, second, choices, rankings, specs):
    records = [{"样本编号": question.identifier, "结果": choice}
               for question, (choice, *_) in zip(first, choices, strict=True)]
    records.extend({"样本编号": question.identifier, "结果": [
        {"序号": rank, "航迹编号": track_id} for rank, track_id in enumerate(ranked, 1)]}
        for question, (ranked, *_) in zip(second, rankings, strict=True))
    validated = validate_submission(records, specs)
    return "".join(json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
                   for row in validated).encode("utf-8")


def run(input_dir: Path, output_dir: Path, *, use_model: bool = True,
        budget_seconds: float = DEFAULT_BUDGET_SECONDS):
    started = monotonic()
    if not isfinite(budget_seconds) or budget_seconds <= 0:
        raise ValueError("wall-clock budget must be a positive finite number of seconds")
    deadline = started + budget_seconds
    cutoff = deadline - min(5.0, budget_seconds * 0.1)
    if output_dir.resolve().is_relative_to(input_dir.resolve()) or input_dir.resolve().is_relative_to(output_dir.resolve()):
        raise ValueError("input and output must be separate mounts")
    manifest = read_manifest(input_dir, include_release_metadata=False)
    context = make_context("stage2", manifest)
    groups = {kind: list(iter_questions(input_dir, context, kind))
              for kind in ("segment", "region", "retrieval")}
    first = groups["segment"] + groups["region"]
    second = groups["retrieval"]
    questions = first + second
    if not first or not second or any(question.has_answer_field for question in questions):
        raise ValueError("evaluation input must contain both unlabeled tasks")
    if len({question.identifier for question in questions}) != len(questions):
        raise ValueError("evaluation questions must have unique IDs")
    config = None
    config_error = None
    if use_model:
        try:
            config = LLMConfig.from_env(timeout_s=12, max_attempts=2, concurrency=4)
        except ModelRequestError as error:
            config_error = error.category
    offline = Event()
    session = GatewaySession(cutoff)
    choice_client = ChatClient(config, session=session) if config else None
    rank_client = RankingChatClient(config, session=session) if config else None
    task1_facts_start = monotonic()
    evidence = [_task1_evidence(question) for question in first]
    fallback = BUDGET_FALLBACK if config else "facts_only"
    choices = [(_facts_choice(question.identifier, facts), fallback, None, 0)
               for question, facts in zip(first, evidence, strict=True)]
    scan_start = monotonic()
    cases = [prepare(question, compile_graph(question)) for question in second]
    candidates, _, ids = scan(iter_csv_tracks(input_dir, context), cases, FACT_TOLERANCES["height"]["abs"],
                               allow_fill=True)
    scan_end = monotonic()
    rankings = [([item["id"] for item in candidates[question.identifier][:question.top_k]], fallback, None, 0)
                for question in second]
    specs = [SubmissionSampleSpec(question.identifier, "task1",
                                  allowed_options={letter for letter, _ in split_choices(question.instruction)[1]})
             for question in first]
    specs.extend(SubmissionSampleSpec(question.identifier, "task2", top_k=question.top_k,
                 allowed_item_ids={item["id"] for item in candidates[question.identifier]}) for question in second)
    if manifest != read_manifest(input_dir, include_release_metadata=False):
        raise RuntimeError("evaluation input changed while preparing facts and candidates")
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / "submission.jsonl"
    # A complete, validated submission is already on disk before any network call.
    facts_payload = _submission_payload(first, second, choices, rankings, specs)
    _write_atomic(path, facts_payload, mode=0o644)
    choice_start = monotonic()
    if config:
        choices = _model_rows(choices, lambda i: _task1_row(first[i], choice_client, offline,
                               evidence=evidence[i]), cutoff, config.concurrency)
    rerank_start = monotonic()
    if config:
        rankings = _model_rows(rankings, lambda i: _task2_row(
            cases[i], candidates[second[i].identifier], rank_client, offline), cutoff, config.concurrency)
    rerank_end = monotonic()
    payload = _submission_payload(first, second, choices, rankings, specs)
    if payload != facts_payload:
        _write_atomic(path, payload, mode=0o644)
    validate_submission(load_submission(path), specs)
    task1_paths = Counter(row[1] for row in choices)
    task2_paths = Counter(row[1] for row in rankings)
    budget_fallbacks = {"task1": task1_paths[BUDGET_FALLBACK], "task2": task2_paths[BUDGET_FALLBACK]}
    return {"status": "validated", "rows": len(questions), "task1": len(first), "task2": len(second),
            "tracks": len(ids), "task2_predictions": sum(len(row[0]) for row in rankings),
            "task1_paths": dict(task1_paths), "task2_paths": dict(task2_paths),
            "task1_gateway": _gateway_totals(choices, choice_client),
            "task2_gateway": _gateway_totals(rankings, rank_client),
            "gateway_thinking": session.stats(),
            "wall_budget": {"limit_seconds": budget_seconds, "model_cutoff_seconds": cutoff - started,
                            "facts_ready_seconds": round(choice_start - started, 2),
                            "facts_ready_before_deadline": choice_start <= deadline,
                            "fallbacks": {**budget_fallbacks, "total": sum(budget_fallbacks.values())}},
            "stage_seconds": {"task1": round(scan_start - task1_facts_start + rerank_start - choice_start, 2),
                              "candidate_scan": round(scan_end - scan_start, 2),
                              "task2_rerank": round(rerank_end - rerank_start, 2)},
            "model": config.model if config else None, "model_config_error": config_error, "dataset": context.version,
            "submission": str(path), "submission_sha256": sha256(payload).hexdigest(),
            "elapsed_seconds": round(monotonic() - started, 2)}
