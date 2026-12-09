"""Prepare P5 retrieval candidates and run one listwise model ranking per query (@req REQ-39)."""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from statistics import mean
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from b01.data.readers import iter_csv_tracks, iter_questions, make_context, read_manifest
from b01.models.llm_client import ChatClient, LLMConfig, ModelRequestError, _response_usage, _unique_fields
from b01.submission import SubmissionProvenance, SubmissionSampleSpec, write_submission
from b01.submission.validator import load_submission, validate_submission
from b01.tasks.task1 import _write_atomic
from p5_candidates import NAMES, TIERS, prepare, scan
from p5_graphs import bind_explicit_relations, compile_graph

SYSTEM = (
    "你负责航迹检索排序。按查询和证据把最符合条件的航迹排在前面。"
    "优先考虑区域、关键阶段和时序。仍须把明显不匹配的候选排到末尾，所有候选都要入列。"
    "只回 JSON 对象，ids 是重排后的候选数字编号数组，保留每个数字恰好一次。"
    "reason 写一句话，点名靠前候选满足的关键条件。"
)
SHORTLIST_SYSTEM = (
    "按查询和观测证据从候选列表中选择最相关的 top_k 项并排序，留意满足、部分满足和不满足。"
    "分数是检索证据，不同约束按查询语义衡量。只回 JSON，对象的 ids 为不重复的候选整数编号数组，"
    "数量必须等于 top_k。reason 用一句话点名关键观测。"
)
RELATION_NAMES = {"direct": "直接相接", "after": "晚于", "contains": "包含", "coincide": "持续重叠",
                  "band_on": "区间数值约束", "boundary_offset": "区域边界相对时刻", "event_offset": "事件边界相对时刻"}
CODE_FILES = (
    "scripts/p5_retrieval.py", "scripts/p5_candidates.py", "scripts/p5_graphs.py", "scripts/p1_retrieval.py",
    "src/b01/data/readers.py", "src/b01/data/schemas.py", "src/b01/models/llm_client.py",
    "src/b01/tools/events.py", "src/b01/tools/event_coverage.py", "src/b01/tools/kinematics.py",
    "src/b01/tools/geometry.py", "src/b01/tools/temporal.py",
    "src/b01/submission/validator.py", "src/b01/submission/writer.py",
)


def _hash(data):
    return sha256(data).hexdigest()


def _save(path, data):
    _write_atomic(path, (json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8"))


def _code_hash():
    return _hash(json.dumps({path: _hash((ROOT / path).read_bytes()) for path in CODE_FILES},
                            sort_keys=True).encode("utf-8"))


def prepare_candidates(source, output, p1):
    started = monotonic()
    manifest = read_manifest(source)
    context = make_context("stage2", manifest)
    questions = tuple(iter_questions(source, context, "retrieval"))
    if len(questions) != 100 or len({q.identifier for q in questions}) != 100 or any(q.has_answer_field for q in questions):
        raise ValueError("expected 100 unique unlabeled retrieval questions")
    audited = {}
    resolution = 5.0
    baseline_hash = None
    if p1 is not None:
        run = json.loads((p1 / "run_retrieval.json").read_text(encoding="utf-8"))
        frozen = json.loads((p1 / "frozen_calibration.json").read_text(encoding="utf-8"))
        if run["dataset"] != context.version or frozen["dataset"] != context.version or (
                run["rules_sha256"] != frozen["rules_sha256"]):
            raise ValueError("P1 graphs and calibration must match the release")
        payload = (p1 / "task2_summary.json").read_bytes()
        audited = {key: value["schema"] for key, value in json.loads(payload)["queries"].items()}
        baseline_hash = _hash(payload)
        resolution = frozen["tolerances"]["height"]["abs"]
    cases = [prepare(q, bind_explicit_relations(q, audited[q.identifier]) if q.identifier in audited
                     else compile_graph(q)) for q in questions]
    graph_path = output / "graphs.json"
    output.mkdir(parents=True, exist_ok=True)
    if (output / "candidates.json").exists():
        raise FileExistsError("candidate output already exists")
    _save(graph_path, [case.graph for case in cases])
    selected, ids = scan(iter_csv_tracks(source, context), cases, resolution)
    if len(ids) != 15000 or manifest != read_manifest(source):
        raise ValueError("unexpected library size or changed input during candidate scan")
    bundle = {"dataset": context.version, "manifest": manifest, "track_ids": sorted(ids),
              "p1_baseline_sha256": baseline_hash, "audited_graphs": len(audited),
              "graph_count": len(cases), "candidate_code_sha256": _code_hash(),
              "scan_seconds": round(monotonic() - started, 4), "queries": selected}
    _save(output / "candidates.json", bundle)
    print(json.dumps({key: bundle[key] for key in ("dataset", "graph_count", "audited_graphs", "scan_seconds")}),
          flush=True)


def _span_text(span):
    return f"{span[0]}–{span[1]}({span[2]})"


def _necessary_numbers(candidates):
    if any(item.get("relaxation") for item in candidates):
        return [index for index, item in enumerate(candidates, 1) if not item.get("relaxation")]
    return []


def build_prompt(question, entry, *, shortlist=False):
    graph = entry["graph"]
    events = []
    for key, (label, minimum, *args) in graph["events"].items():
        name = args[0] if label == "region" else NAMES[label]
        if label == "band":
            field, low, high = args
            name += f" {field} {low}–{high}"
        events.append(f"E{key} {name}" + (f"≥{minimum}秒" if minimum else ""))
    relations = [f"R{i} {RELATION_NAMES[relation[0]]} {json.dumps(relation[1:], ensure_ascii=False)}"
                 for i, relation in enumerate(graph["relations"], 1)]
    notes = [*graph.get("notes", ())]
    if bounds := graph.get("start_utc"):
        notes.append(f"UTC约束 {graph.get('time_anchor') or '航迹起始'}: {'至'.join(bounds)}")
    if excluded := graph.get("negative_regions"):
        notes.append("避开 " + "、".join(excluded))
    instructions = (f"top_k={question.top_k}，从 {len(entry['candidates'])} 条候选选出最相关的 top_k 项。" if shortlist
                    else f"top_k={question.top_k}，数组需覆盖下列所有候选。")
    rows = [f"查询：{question.instruction}", instructions,
            "事件与关系：" + "；".join(events + relations + notes),
            "起止为相对秒，括号内为时长，区域重叠也以秒计。"]
    for number, item in enumerate(entry["candidates"], 1):
        level = f"分={item['soft_score']:.3f}" if shortlist else f"档{TIERS.index(item['tier'])}"
        rows.append(f"候选{number} {item['start']} 总段{_span_text(item['track_span'])} {level}")
        if shortlist and (relaxation := item.get("relaxation")):
            missing = "、".join(relaxation["missing_region_contact"])
            reasons = [f"缺区域接触 {missing}"] if missing else []
            if relaxation["below_duration_floor"]:
                reasons.append(f"时长低于 {relaxation['duration_floor_s']} 秒")
            rows.append("补齐候选：" + "，".join(reasons))
        rows.append("满足 " + (",".join(item["satisfied"]) or "无") +
                    (" | 部分 " + (",".join(item["partial"]) or "无") if shortlist else "") +
                    " | 未满足/未证实 " + (",".join(item["unmet"]) or "无"))
        timeline = []
        for event in item["timeline"]:
            overlap = ",".join(f"{name[-1]}:{value}" for name, value in event["overlap_s"].items() if value > 0)
            timeline.append(f"{event['event']} {event['label']} {_span_text(event['span'])}" +
                            (f" 重叠{overlap}" if overlap else ""))
        rows.append("链 " + ("；".join(timeline) or "缺少匹配阶段"))
        if item["region_visits"]:
            rows.append("区域 " + "；".join(
                f"{name[-1]}:{visit['count']}次/{visit['seconds']}秒" +
                (f" 最长{_span_text(visit['longest'])}" if visit["longest"] else "")
                for name, visit in sorted(item["region_visits"].items())))
        if item["other_phases"]:
            rows.append("另见 " + "；".join(f"{name}{_span_text(span)}"
                                           for name, *span in item["other_phases"][:2]))
    if shortlist:
        if necessary := _necessary_numbers(entry["candidates"]):
            rows.append(f"必须保留满足必要门槛的编号 {necessary}，剩余名额从补齐候选中选择。")
        rows.append(f"从 1 到 {len(entry['candidates'])} 中选出并排序恰好 {question.top_k} 个不同编号。")
    else:
        rows.append(f"请重排这个完整数组中的数字（允许改顺序）：{list(range(1, question.top_k + 1))}。")
    return "\n".join(rows)


def parse_order(response, candidate_numbers, top_k, *, stripped_thinking=False):
    items = response["choices"]
    accepted_finishes = ("stop", "length") if stripped_thinking else ("stop",)
    if not isinstance(items, list) or len(items) != 1 or items[0].get("finish_reason") not in accepted_finishes:
        raise ValueError("expected one complete ranked response")
    message = items[0]["message"]
    if message.get("reasoning_content") or message.get("reasoning"):
        raise ValueError("unexpected reasoning trace")
    result = json.loads(message["content"], object_pairs_hook=_unique_fields)
    if not isinstance(result, dict) or set(result) != {"ids", "reason"}:
        raise ValueError("expected ids and reason fields")
    ids, reason = result["ids"], result["reason"]
    if not isinstance(ids, list) or len(ids) != top_k or any(type(item) is not int for item in ids):
        raise ValueError("ranked list must have exactly top_k integer candidate numbers")
    if len(set(ids)) != top_k or set(ids) - candidate_numbers:
        raise ValueError("ranked list has duplicate or non-candidate IDs")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("missing ranking reason")
    return ids, reason.strip()


class RankingChatClient(ChatClient):
    """Reuse the compatible HTTP transport, scheduled by the four-worker ranking pool."""

    def rank(self, query, entry, prompt, *, shortlist=False):
        start = monotonic()
        order = [row["id"] for row in entry["candidates"]]
        if len(set(order)) != len(order) or len(order) < query.top_k or (not shortlist and len(order) != query.top_k):
            raise ValueError("candidate generation must provide enough unique tracks for top_k")
        allowed = set(range(1, len(order) + 1))
        necessary = _necessary_numbers(entry["candidates"]) if shortlist else []
        if len(necessary) > query.top_k or any(index > query.top_k for index in necessary):
            raise ValueError("necessary candidates must precede completion candidates")
        errors, used = [], Counter()
        system = SHORTLIST_SYSTEM if shortlist else SYSTEM
        requests = 0
        body = {"model": self.config.model, "stream": False, "temperature": 0, "max_tokens": 420,
                "chat_template_kwargs": {"enable_thinking": False},
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
        for attempt in (1, 2):
            instruction = system if attempt == 1 else (
                system + f" 上次格式校验失败。ids 必须包含 {query.top_k} 个不同整数，编号范围 1 到 {len(order)}。")
            if attempt > 1 and necessary:
                instruction += f" 必须包含全部这些编号：{necessary}。"
            body["messages"][0]["content"] = instruction
            try:
                response, sent, thinking = self._request(body, retry=attempt > 1)
                requests += sent
                if usage := _response_usage(response):
                    used.update({"prompt_tokens": usage.prompt_tokens, "completion_tokens": usage.completion_tokens,
                                 "total_tokens": usage.total_tokens})
                numbers, reason = parse_order(response, allowed, query.top_k, stripped_thinking=thinking)
                if not set(necessary).issubset(numbers):
                    raise ValueError("ranked list omitted a necessary candidate")
            except ModelRequestError as error:
                requests += error.attempts
                if error.category in ("request_rejected", "budget_exhausted"):
                    error.attempts = requests
                    raise
                errors.append(error.diagnostic())
                if attempt == 1:
                    self._backoff(max(error.retry_after, self.config.backoff_s))
            except (KeyError, TypeError, ValueError, AttributeError) as error:
                errors.append({"category": "invalid_order", "message": str(error)})
            else:
                return {"ids": [order[number - 1] for number in numbers], "candidate_numbers": numbers,
                        "reason": reason, "status": "model", "attempts": requests,
                        "errors": errors, "seconds": round(monotonic() - start, 4), "usage": dict(used)}
        return {"ids": order[:query.top_k], "candidate_numbers": list(range(1, query.top_k + 1)),
                "reason": None, "status": "fallback", "attempts": requests,
                "errors": errors, "seconds": round(monotonic() - start, 4), "usage": dict(used)}


def rank_candidates(source, candidate_file, output, reuse=None):
    manifest = read_manifest(source)
    context = make_context("stage2", manifest)
    payload = candidate_file.read_bytes()
    bundle = json.loads(payload)
    questions = tuple(iter_questions(source, context, "retrieval"))
    if manifest != bundle["manifest"] or context.version != bundle["dataset"]:
        raise ValueError("candidate bundle belongs to another release")
    if {q.identifier for q in questions} != bundle["queries"].keys():
        raise ValueError("candidate bundle must cover the complete retrieval query set")
    track_ids = frozenset(bundle["track_ids"])
    if len(track_ids) != 15000 or len(bundle["track_ids"]) != len(track_ids):
        raise ValueError("candidate bundle contains an invalid library index")
    for q in questions:
        ids = [item["id"] for item in bundle["queries"][q.identifier]["candidates"]]
        if len(ids) != q.top_k or len(set(ids)) != q.top_k or set(ids) - track_ids:
            raise ValueError(f"candidate bundle violates coverage for {q.identifier}")
    config = LLMConfig.from_env(concurrency=4, max_attempts=2)
    client = RankingChatClient(config)
    prompts = {q.identifier: build_prompt(q, bundle["queries"][q.identifier]) for q in questions}
    config_sha = _hash(json.dumps({"candidate_sha256": _hash(payload), "model": config.model,
                                  "concurrency": config.concurrency, "attempts": config.max_attempts,
                                  "endpoint_sha256": _hash(config.endpoint.encode("utf-8"))}, sort_keys=True).encode())
    cached = {}
    if reuse is not None:
        prior_manifest = json.loads((reuse / "submission.jsonl.manifest.json").read_text(encoding="utf-8"))
        prior_prompts = json.loads((reuse / "prompts.json").read_text(encoding="utf-8"))
        prior_records = load_submission(reuse / "submission.jsonl")
        if (prior_manifest["provenance"]["config_identity"] != config_sha or prior_prompts != prompts
                or prior_manifest["submission_sha256"] != _hash((reuse / "submission.jsonl").read_bytes())):
            raise ValueError("prior ranking has a different endpoint, candidate bundle, or prompt")
        prior_orders = {row["样本编号"]: [item["航迹编号"] for item in row["结果"]] for row in prior_records}
        with (reuse / "decisions.jsonl").open(encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                sample = row["sample_id"]
                if row["status"] != "model":
                    continue
                ids = [item["id"] for item in bundle["queries"][sample]["candidates"]]
                if (sample in cached or row["ids"] != prior_orders[sample] or
                        len(row["ids"]) != len(ids) or set(row["ids"]) != set(ids) or not row["reason"].strip()):
                    raise ValueError("prior model ranking fails candidate or output verification")
                cached[sample] = row
    output.mkdir(parents=True)
    _save(output / "prompts.json", prompts)

    def rank(question):
        if question.identifier in cached:
            return cached[question.identifier]
        item = bundle["queries"][question.identifier]
        result = client.rank(question, item, prompts[question.identifier])
        return {"sample_id": question.identifier, "tier": item["candidates"][-1]["tier"], **result}

    results = []
    started = monotonic()
    with ThreadPoolExecutor(max_workers=config.concurrency) as workers:
        with (output / "decisions.jsonl").open("x", encoding="utf-8", newline="\n") as stream:
            for result in workers.map(rank, questions):
                results.append(result)
                stream.write(json.dumps(result, ensure_ascii=False, allow_nan=False) + "\n")
                stream.flush()
                if len(results) % 20 == 0:
                    print(f"queries ranked: {len(results)}", flush=True)

    if manifest != read_manifest(source):
        raise ValueError("source data changed while ranking")
    specs = [SubmissionSampleSpec(q.identifier, "task2", top_k=q.top_k, allowed_item_ids=track_ids) for q in questions]
    records = [{"样本编号": row["sample_id"],
                "结果": [{"序号": i, "航迹编号": track} for i, track in enumerate(row["ids"], 1)]} for row in results]
    artifact = write_submission(output / "submission.jsonl", records, specs,
                                SubmissionProvenance(context.version, config.model, config_sha, _code_hash()))
    validate_submission(load_submission(artifact.path), specs)
    levels = Counter(row["tier"] for row in results)
    report = {"model": config.model, "dataset": context.version, "candidate_sha256": _hash(payload),
              "candidate_code_sha256": bundle["candidate_code_sha256"], "candidate_scan_seconds": bundle["scan_seconds"],
              "queries": len(results), "tracks": len(track_ids),
              "last_tier_queries": {name: levels[name] for name in TIERS},
              "used_tier_queries": {name: sum(any(item["tier"] == name for item in entry["candidates"])
                                             for entry in bundle["queries"].values()) for name in TIERS},
              "model_failed_queries": sum(row["status"] == "fallback" for row in results),
              "model_fallback_ids": [row["sample_id"] for row in results if row["status"] == "fallback"],
              "first_pass_failures": sum(row["attempts"] > 1 for row in results),
              "requests": sum(row["attempts"] for row in results),
              "mean_seconds": round(mean(row["seconds"] for row in results), 4),
              "reused_model_queries": len(cached),
              "new_requests": sum(row["attempts"] for row in results if row["sample_id"] not in cached),
              "wall_seconds": round(monotonic() - started, 4),
              "submission_sha256": artifact.sha256}
    _save(output / "run_manifest.json", report)
    print(json.dumps(report), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    prepare_parser = sub.add_parser("prepare")
    prepare_parser.add_argument("--p1-output", type=Path)
    rank_parser = sub.add_parser("rank")
    rank_parser.add_argument("--candidate-file", type=Path, required=True)
    rank_parser.add_argument("--reuse-ranking", type=Path)
    for command in (prepare_parser, rank_parser):
        command.add_argument("--input-dir", type=Path, required=True)
        command.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    source, output = args.input_dir.resolve(), args.output_dir.resolve()
    if output.is_relative_to(source) or source.is_relative_to(output):
        parser.error("input and output directories must be disjoint")
    if args.mode == "prepare":
        prepare_candidates(source, output, args.p1_output)
    else:
        rank_candidates(source, args.candidate_file, output, args.reuse_ranking)


if __name__ == "__main__":
    main()
