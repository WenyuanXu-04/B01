"""Blind raw-feature task-two judge on five zero-hit queries (@req REQ-39, REQ-49, REQ-51)."""
from __future__ import annotations

import argparse
from bisect import insort
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from math import ceil, isfinite
from pathlib import Path
from random import Random
from statistics import mean
from time import monotonic, sleep
import json

from p13_regions import ROOT, read
from b01.data.readers import iter_csv_tracks, iter_questions, make_context, read_manifest
from b01.models.llm_client import ChatClient, LLMConfig, ModelRequestError, _response_usage, _unique_fields
from b01.tools.kinematics import Span, TrackSeries, displacement
from b01.tools.region_intervals import EvidenceRegionClip, RegionPath
from p1_retrieval import intersects_box
from p5_graphs import DATE
from p5_submission import _save


# Floors are read from the wording, independently of graph labels or detected phases.
FLOORS = {5: 1200, 7: 900, 12: 900, 44: 0, 76: 0}
SEED = 20261203
CAP = 40
STATES = {"yes", "no", "unknown"}
SYSTEM = """你是航迹证据核验员。根据查询原文和观测摘要，逐项检查所有实质要求，如区域、时长、相对顺序、同时重合和绝对日期。绝对时刻是 UTC，区间是相对起点秒数。分段是等时统计块，不能自动视为一个机动，转角合计也不独自证明机动形状。
只返回 JSON 对象。字段 verdict 为 yes/no/unknown；checks 是数组，每项恰有 item、state、windows、note，state 同样三选一。windows 是所引用的相对秒范围列表，例如 [[120,180]]，复合关系可附最多三个范围；绝对 UTC 判断或无证据可以为空。item 简短写原约束，note 写关键数值、缺口或日期。逐条检查，不把各自在不同时段出现写成重叠。min/max 不能证明单调性，缺测不能当连续证据。不满足或无法确认都是正常答案，没有命中配额。任一明确不满足就 verdict=no，有无法确认且无明确反证就 unknown，所有关键约束同时得到支持才 yes。"""
REPAIR = "\n严格限制每项 windows 最多三个范围，通常最多一个。不要逐行重复统计块或罗列所有反例。每个 note 只写一句，最多30个汉字。"
CHECK_SCHEMA = {"type": "object", "additionalProperties": False,
                "required": ["item", "state", "windows", "note"], "properties": {
                    "item": {"type": "string"}, "state": {"enum": ["yes", "no", "unknown"]},
                    "note": {"type": "string"}, "windows": {"type": "array", "maxItems": 3, "items": {
                        "type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "number"}}}}}
BOUNDED_FORMAT = {"type": "json_schema", "json_schema": {"name": "track_checks", "strict": True, "schema": {
    "type": "object", "additionalProperties": False, "required": ["verdict", "checks"], "properties": {
        "verdict": {"enum": ["yes", "no", "unknown"]},
        "checks": {"type": "array", "minItems": 1, "maxItems": 8, "items": CHECK_SCHEMA}}}}}


def _rounded(value, digits=1):
    return round(value, digits) if value is not None else None


def _segment(track, window):
    facts = track.facts(window)
    chord = displacement(facts.first.xy, facts.last.xy)[0] if facts.first.xy and facts.last.xy else None
    straight = min(1, chord / facts.distance) if chord is not None and facts.distance else None

    def values(bounds, first, last):
        return [_rounded(x) for x in (*bounds, first, last)] if bounds is not None else None

    return [round(window.start, 2), round(window.end, 2),
            values(facts.height_range, facts.first.height, facts.last.height),
            values(facts.speed_range, facts.first.speed, facts.last.speed),
            [_rounded(v) for v in (facts.turn, facts.turn_left, facts.turn_right, facts.course)],
            _rounded(facts.distance / 1000 if facts.distance is not None else None, 2), _rounded(straight, 2)]


def feature_card(track, observation, trajectory):
    """Build fixed-clock aggregates and separate region observations without phase labels."""
    step = max(45, 15 * ceil(track.span.seconds / (45 * 15)))
    boundaries = [track.span.start]
    while boundaries[-1] + step < track.span.end:
        boundaries.append(boundaries[-1] + step)
    boundaries.append(track.span.end)
    region = []
    for span in observation.visits:
        events = [observation.crossing(time, entering) for time, entering in ((span.start, True), (span.end, False))]
        brackets = [[round(ev.bracket.start, 2), round(ev.bracket.end, 2)] if ev else None for ev in events]
        region.append([round(span.start, 2), round(span.end, 2), *brackets])
    return {"start_utc": trajectory.start_time.isoformat(), "bounds": [track.span.start, track.span.end],
            "slots": len(track.samples), "region": region,
            "segments": [_segment(track, Span(a, b)) for a, b in zip(boundaries, boundaries[1:])]}


def prepare(source):
    context = make_context("stage2", read_manifest(source))
    p15 = read(ROOT / "outputs/p15_20261203/time_audit.json")
    if context.version != p15["dataset"]:
        raise ValueError("expected the registered stage2 release")
    selected = {int(q.identifier[-3:]): q for q in iter_questions(source, context, "retrieval")
                if int(q.identifier[-3:]) in FLOORS}
    clips = {}
    for n, question in selected.items():
        if p15["by_query"][question.identifier]["policies"]["utc"]["strict_candidates"] != 0:
            raise ValueError("a selected query is not a zero-hit case")
        (region,) = question.regions
        clips[n] = EvidenceRegionClip(region)
    dates = {}
    for n, question in selected.items():
        if match := DATE.search(question.instruction):
            dates[n] = datetime(*(int(x) for x in match.groups()), tzinfo=timezone.utc)
    counts = Counter()
    random_pool = {n: [] for n in selected}
    date_pool = {n: [] for n in selected}
    for trajectory in iter_csv_tracks(source, context):
        if not trajectory.observations:
            continue
        xs, ys = zip(*[(float(p.longitude), float(p.latitude)) for p in trajectory.observations])
        box = min(xs), min(ys), max(xs), max(ys)
        interested = [n for n, clip in clips.items() if intersects_box(box, clip.bounds)]
        if not interested:
            continue
        track = TrackSeries.from_trajectory(trajectory)
        path = RegionPath(track, blocked_times=(p.t for p in track.samples if p.xy is None))
        for n in interested:
            if track.span.seconds < FLOORS[n]:
                continue
            observation = clips[n].observe(path)
            if observation.contact:
                counts[n] += 1
                ident = trajectory.identifier
                raw = (ident, observation, trajectory, track)
                insort(random_pool[n], (sha256(f"{SEED + n}:{ident}".encode()).digest(), ident, raw))
                del random_pool[n][CAP:]
                if n in dates:
                    day = dates[n]
                    gap = max(day - trajectory.start_time, trajectory.start_time - day - timedelta(days=1), timedelta())
                    insort(date_pool[n], (gap, ident, raw))
                    del date_pool[n][CAP // 2:]

    result = {"dataset": context.version, "sample_cap": CAP, "seed": SEED, "queries": {}}
    for n, question in selected.items():
        rng = Random(SEED + n)
        picked = [row[2] for row in date_pool[n]] if counts[n] > CAP else []
        used = {row[0] for row in picked}
        picked.extend([row[2] for row in random_pool[n] if row[1] not in used][:CAP - len(picked)])
        rng.shuffle(picked)
        result["queries"][question.identifier] = {
            "instruction": question.instruction, "floor_s": FLOORS[n], "pool_size": counts[n],
            "region": question.regions[0].identifier,
            "cards": {ident: feature_card(track, obs, trajectory) for ident, obs, trajectory, track in picked}}
        print(question.identifier, "eligible", counts[n], "sampled", len(picked), flush=True)
    return result


def prompt(instruction, zone, card):
    compact = lambda obj: json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    segments = "\n".join(compact(row) for row in card["segments"])
    return (f"查询原文：{instruction}\nUTC 起点 {card['start_utc']}，相对时域 {card['bounds']} 秒。\n"
            f"{zone} 连续停留 [入秒,出秒,入界采样秒范围,出界采样秒范围]：{compact(card['region'])}。"
            "入界范围为 null 时无已观测进入（可能起点已在区内），出界同理。\n"
            "分段 [始秒,终秒,[最低/最高/起始/结束高度m],[最低/最高/起始/结束速度m/s],"
            "[净转角/累计左转/累计右转/首尾方位度],路径km,直线度]；null 缺证据。顺时针净转为正。\n"
            + segments)


def decode(response):
    (choice,) = response["choices"]
    if choice.get("finish_reason") != "stop":
        raise ValueError("incomplete completion")
    record = json.loads(choice["message"]["content"], object_pairs_hook=_unique_fields)
    if set(record) != {"verdict", "checks"} or record["verdict"] not in STATES:
        raise ValueError("invalid verdict fields")
    checks = record["checks"]
    if not isinstance(checks, list) or not checks:
        raise ValueError("no checks")
    for check in checks:
        if (set(check) != {"item", "state", "windows", "note"} or check["state"] not in STATES
                or any(not isinstance(check[k], str) or not check[k].strip() for k in ("item", "note"))
                or not isinstance(check["windows"], list)):
            raise ValueError("invalid constraint fields")
        for window in check["windows"]:
            if (not isinstance(window, list) or len(window) != 2
                    or any(type(sec) not in (float, int) or not isfinite(sec) for sec in window)):
                raise ValueError("invalid time-window value")
    return record


def evaluate(client, query_id, track_id, question, card, *, repair=False, bounded=False):
    payload = {"model": client.config.model, "temperature": 0, "max_tokens": 1050 if repair else 850, "stream": False,
               "chat_template_kwargs": {"enable_thinking": False},
               "response_format": BOUNDED_FORMAT if bounded else {"type": "json_object"},
               "messages": [{"role": "system", "content": SYSTEM + (REPAIR if repair else "")},
                            {"role": "user", "content": prompt(question["instruction"], question["region"], card)}]}
    started = monotonic()
    usage = Counter()
    response = decision = None
    error = None
    for attempt in range(1, 3):
        try:
            response = client._post(payload)
            if measured := _response_usage(response):
                usage.update(asdict(measured))
            decision = decode(response)
            error = None
            break
        except ModelRequestError as exc:
            error = exc.diagnostic()
            if not exc.retryable:
                break
        except (KeyError, TypeError, ValueError) as exc:
            error = {"category": "invalid_response", "message": str(exc)}
        if attempt == 1:
            sleep(.25)
    flags = []
    if decision is not None:
        low, high = card["bounds"]
        statuses = {item["state"] for item in decision["checks"]}
        expected = "no" if "no" in statuses else "unknown" if "unknown" in statuses else "yes"
        if decision["verdict"] != expected:
            flags.append("verdict_does_not_follow_checks")
        for i, item in enumerate(decision["checks"], 1):
            if any(not low <= a <= b <= high + .015 for a, b in item["windows"]):
                flags.append(f"out_of_track_window:{i}")
    return {"query_id": query_id, "track_id": track_id, "decision": decision, "flags": flags,
            "error": error, "attempts": attempt, "seconds": round(monotonic() - started, 4),
            "usage": dict(usage), "response": response}


def run(config, cards, output, *, retry_errors=False, bounded=False):
    client = ChatClient(config)
    identity = sha256(json.dumps([SYSTEM, cards, config.model], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    initial_file = output / "responses.jsonl"
    suffix = "_bounded" if bounded else "_retried" if retry_errors else ""
    responses = output / f"responses{suffix}.jsonl"
    if responses.exists():
        raise FileExistsError(f"use a new run directory instead of overwriting {responses}")
    jobs = [(key, ident, query, card) for key, query in cards["queries"].items()
            for ident, card in query["cards"].items()]
    initial = {}
    if retry_errors or bounded:
        sources = (initial_file, output / "responses_retried.jsonl") if bounded else (initial_file,)
        for source in sources:
            with source.open(encoding="utf-8") as stream:
                for line in stream:
                    row = json.loads(line)
                    initial[row["query_id"], row["track_id"]] = row
        if read(output / "summary.json")["identity"] != identity or len(initial) != len(jobs):
            raise ValueError("retry requires the matching completed original run")
        jobs = [job for job in jobs if initial[job[:2]]["decision"] is None]
    # Round-robin style shuffle so one query does not occupy the whole early run.
    Random(SEED).shuffle(jobs)
    completed = [row for row in initial.values() if row["decision"] is not None]
    started = monotonic()
    with responses.open("x", encoding="utf-8") as stream, ThreadPoolExecutor(max_workers=config.concurrency) as pool:
        futures = [pool.submit(evaluate, client, *job, repair=retry_errors or bounded, bounded=bounded) for job in jobs]
        for index, future in enumerate(as_completed(futures), 1):
            row = future.result()
            if initial:
                prior = initial[row["query_id"], row["track_id"]]
                row["initial_error"] = prior["error"]
                row["seconds"] = round(row["seconds"] + prior["seconds"], 4)
                row["attempts"] += prior["attempts"]
                row["usage"] = dict(Counter(row["usage"]) + Counter(prior["usage"]))
            completed.append(row)
            stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
            stream.flush()
            if index % 10 == 0 or index == len(jobs):
                print(f"completed {index}/{len(jobs)}", flush=True)
    totals = {}
    for key, question in cards["queries"].items():
        rows = [row for row in completed if row["query_id"] == key]
        verdicts = Counter(row["decision"]["verdict"] if row["decision"] else "error" for row in rows)
        tokens = Counter()
        for row in rows:
            tokens.update(row["usage"])
        totals[key] = {"pool_size": question["pool_size"], "judged": len(rows), "verdicts": verdicts,
                       "flags": sum(bool(row["flags"]) for row in rows),
                       "avg_seconds": mean(row["seconds"] for row in rows), "total_tokens": tokens}
    summary = {"dataset": cards["dataset"], "identity": identity, "model": config.model, "concurrency": config.concurrency,
               "elapsed_seconds": round(monotonic() - started, 3), "format_recovery_cases": len(jobs) if initial else 0,
               "by_query": totals}
    _save(output / f"summary{suffix}.json", summary)
    print(json.dumps(summary, ensure_ascii=True), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--prepare-only", action="store_true")
    retries = parser.add_mutually_exclusive_group()
    retries.add_argument("--retry-errors", action="store_true")
    retries.add_argument("--bounded-retry", action="store_true")
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    input_file = args.output_dir / "cards.json"
    if input_file.exists():
        cards = read(input_file)
        if cards["dataset"] != make_context("stage2", read_manifest(args.input_dir)).version:
            raise ValueError("prepared cards belong to a different release")
    else:
        cards = prepare(args.input_dir)
        _save(input_file, cards)
    if not args.prepare_only:
        run(LLMConfig.from_env(concurrency=4, timeout_s=35), cards, args.output_dir,
            retry_errors=args.retry_errors, bounded=args.bounded_retry)


if __name__ == "__main__":
    main()
