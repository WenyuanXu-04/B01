"""Compare three daypart interpretations with frozen P14 event evidence (@req REQ-39)."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import monotonic

from p13_regions import ROOT, read
from b01.data.readers import iter_csv_tracks, iter_questions, make_context, read_manifest
from b01.tools.kinematics import TrackSeries
from b01.tools.region_intervals import EvidenceRegionClip, RegionPath
from p1_retrieval import intersects_box
from p5_candidates import Case, prepare
from p5_graphs import PERIOD_POLICIES, absolute_time_description, time_bounds
from p5_retrieval import _save
from p7_retrieval import _track_clock
from p13_rescan import _exact
from p14_detection import detect


WITNESS_QUERY = "retrieval_000080"
POLICY_NAMES = {"utc": "字面 UTC", "shanghai_day": "上海当日", "shanghai_overnight": "上海跨夜"}


@dataclass(frozen=True, slots=True)
class AuditCase:
    original: Case
    variants: dict[str, Case]
    required: frozenset[str]
    clips: dict[str, EvidenceRegionClip]
    time_kind: str
    phrase: str
    period: str | None


def prepare_audit(question, graph, geometry):
    current = prepare(question, graph)
    kind, phrase, period = absolute_time_description(question.instruction)
    variants = {}
    for policy in PERIOD_POLICIES:
        bounds, anchor = time_bounds(question.instruction, period_policy=policy)
        if anchor != graph.get("time_anchor") or (bool(bounds) != bool(current.bounds)):
            raise ValueError(f"time anchor or presence changed for {question.identifier}")
        variant = (prepare(question, {**graph, "start_utc": bounds})
                   if kind == "period" and policy != "utc" else current)
        variants[policy] = variant
    if kind == "period":
        literal = prepare(question, {**graph, "start_utc": time_bounds(question.instruction)[0]})
        if literal.bounds != current.bounds:
            raise ValueError(f"frozen UTC window differs for {question.identifier}")
    required = frozenset(current.events[node][2] for node in current.regions)
    zones = required | frozenset(graph.get("negative_regions", ()))
    clips = {}
    for region in question.regions:
        if region.identifier not in zones:
            continue
        vertices = current.clips[region.identifier].vertices
        if vertices not in geometry:
            geometry[vertices] = EvidenceRegionClip(region)
        clips[region.identifier] = geometry[vertices]
    return AuditCase(current, variants, required, clips, kind, phrase, period)


def _track_start_inside(start, case):
    return not case.bounds or case.bounds[0] <= start <= case.bounds[1]


def scan(trajectories, cases, resolution):
    track_ids = set()
    strict = {key: {policy: set() for policy in PERIOD_POLICIES} for key in cases}
    stage_one = {key: Counter(dict.fromkeys(PERIOD_POLICIES, 0)) for key in cases}
    witness_rows = []
    requested = {event[0] for spec in cases.values() for event in spec.original.events.values()}
    for trajectory in trajectories:
        ident = trajectory.identifier
        if ident in track_ids:
            raise ValueError(f"duplicate trajectory {ident}")
        track_ids.add(ident)
        track = TrackSeries.from_trajectory(trajectory)
        points = [p.xy for p in track.samples if p.xy is not None]
        box = None
        if points:
            xs, ys = zip(*points)
            box = min(xs), min(ys), max(xs), max(ys)
        path = events = None
        observations, bands, facts = {}, {}, {}
        for key, spec in cases.items():
            anchored = bool(spec.original.graph.get("time_anchor"))
            witness = key == WITNESS_QUERY
            start_modes = tuple(p for p, case in spec.variants.items()
                                if _track_start_inside(trajectory.start_time, case))
            if not (start_modes or anchored or witness):
                continue
            if any(box is None or not intersects_box(box, spec.clips[zone].bounds) for zone in spec.required):
                continue
            local = {}
            for zone, clip in spec.clips.items():
                if clip.vertices not in observations:
                    if path is None:
                        path = RegionPath(track, blocked_times=(p.t for p in track.samples if p.xy is None))
                    observations[clip.vertices] = clip.observe(path)
                local[zone] = observations[clip.vertices]
            if spec.time_kind != "none" and all(local[zone].contact for zone in spec.required):
                stage_one[key].update(start_modes)
            if track.span.seconds < spec.original.duration or any(not local[zone].visits for zone in spec.required):
                continue
            if any(local[zone].contact for zone in spec.original.graph.get("negative_regions", ())):
                continue
            if events is None:
                events = detect(track, resolution, requested)
            estimate = "观测时间范围" not in spec.original.question.instruction
            if anchored:
                matches = {}
                for policy, case in spec.variants.items():
                    if case.bounds not in matches:
                        clock = _track_clock(trajectory, events, case)
                        matches[case.bounds] = (clock == 0 and _exact(
                            trajectory, track, case, events, local, clock, bands, facts,
                            use_estimate=estimate) is not None)
                    if matches[case.bounds]:
                        strict[key][policy].add(ident)
                continue
            chain = _exact(trajectory, track, spec.original, events, local, 0, bands, facts, use_estimate=estimate)
            if chain is None:
                continue
            for mode in start_modes:
                strict[key][mode].add(ident)
            if witness:
                witness_rows.append({"track_id": ident, "start_utc": trajectory.start_time.isoformat(),
                                     "matched_windows": start_modes,
                                     "chain": {node: [span.start, span.end] for node, span in chain.items()}})
        if len(track_ids) % 1000 == 0:
            print(f"tracks scanned: {len(track_ids)}", flush=True)
    return track_ids, stage_one, strict, witness_rows


def _metrics(by_query, baseline):
    recovered = [key for key, hits in by_query.items() if not baseline[key] and hits]
    crossed = [key for key, hits in by_query.items() if len(baseline[key]) < 10 <= len(hits)]
    return {"strict_pairs": sum(map(len, by_query.values())), "zero_to_nonzero": recovered,
            "nonzero_to_zero": [key for key, hits in by_query.items() if baseline[key] and not hits],
            "cross_10": crossed,
            "drop_below_10": [key for key, hits in by_query.items() if len(baseline[key]) >= 10 > len(hits)],
            "distribution": {"zero": sum(not ids for ids in by_query.values()),
                             "one_to_nine": sum(0 < len(ids) < 10 for ids in by_query.values()),
                             "ten_or_more": sum(len(ids) >= 10 for ids in by_query.values())},
            "gained_pairs": sum(len(ids - baseline[key]) for key, ids in by_query.items()),
            "lost_pairs": sum(len(baseline[key] - ids) for key, ids in by_query.items())}


def results(cases, track_ids, stage_one, strict, witness_rows, baseline, dataset, elapsed):
    if any(strict[key]["utc"] != baseline[key] for key in cases):
        raise ValueError("literal UTC must reproduce every P14 strict track ID")
    for key, case in cases.items():
        if case.time_kind != "period" and any(ids != baseline[key] for ids in strict[key].values()):
            raise ValueError(f"an explicit or absent clock changed for {key}")
    if len(witness_rows) != 401 or stage_one[WITNESS_QUERY]["utc"] != 8:
        raise ValueError("080 witness or its original pool could not be reproduced")
    witness_counts = {p: len(strict[WITNESS_QUERY][p]) for p in PERIOD_POLICIES}
    # Choose the narrower local window when extending it adds no 080 witnesses.
    selected = max(PERIOD_POLICIES, key=witness_counts.__getitem__)
    if witness_counts[selected] == 0:
        raise ValueError("no tested interpretation gave 080 a strict hit")
    by_query = {}
    for key, spec in cases.items():
        row = {"time_kind": spec.time_kind, "time_phrase": spec.phrase, "period": spec.period,
               "instruction": spec.original.question.instruction, "time_anchor": spec.original.graph.get("time_anchor"),
               "required_regions": sorted(spec.required), "top_k": spec.original.question.top_k}
        row["policies"] = {p: {"utc": [d.astimezone(timezone.utc).isoformat() for d in spec.variants[p].bounds],
                               "start_candidates": stage_one[key][p] if spec.time_kind != "none" else None,
                               "strict_candidates": len(strict[key][p]),
                               "added": sorted(strict[key][p] - baseline[key]),
                               "lost": sorted(baseline[key] - strict[key][p])} for p in PERIOD_POLICIES}
        by_query[key] = row
    return {"dataset": dataset, "tracks": len(track_ids), "queries": len(cases), "elapsed_seconds": round(elapsed, 2),
            "selected_policy": selected, "time_kinds": Counter(spec.time_kind for spec in cases.values()),
            "policies": {p: _metrics({key: strict[key][p] for key in cases}, baseline) for p in PERIOD_POLICIES},
            "witness": {"query": WITNESS_QUERY, "non_time_strict": len(witness_rows), "counts": witness_counts,
                        "rows": sorted(witness_rows, key=lambda row: (row["start_utc"], row["track_id"]))},
            "by_query": by_query}


def write_tables(report, directory):
    def utc_window(row, policy):
        window = row["policies"][policy]["utc"]
        return " – ".join(t[:19].replace("T", " ") for t in window) if window else "—"

    def safe(text):
        return text.replace("|", "\\|").replace("\n", "<br>")

    kinds = {"none": "无绝对窗", "clock": "明确时分", "period": "自然时段", "date": "仅日期"}
    inventory = ["# P15 全部 100 道题的时间描述", "",
                 "窗口均为 UTC，端点含等号。原文列也保留事件时长和相对时序表述。",
                 "", "| 查询 | 类型 | 原时间短语 | 时间锚点 | 当前 UTC 窗 | 查询原文 |",
                 "|---|---|---|---|---|---|"]
    comparison = ["# P15 自然语言时段对照", "",
                  "候选列按航迹起始时间计数。有区题要求同时接触全部目标区域，无区题只检查时间。严格列再应用冻结的 P14 事件、区域和关系，031 的严格列仍锚定起飞时间。",
                  "上海当日的夜间为 18:00–24:00、深夜为 22:00–24:00，上海跨夜到次日 06:00。其余时段的两种上海解释相同。以下时间窗均已换算为 UTC。",
                  "", "| 查询 | 原时段 | 区域 | 字面 UTC 窗 | 上海当日 UTC 窗 | 上海跨夜 UTC 窗 | 候选 UTC/当日/跨夜 | 严格 UTC/当日/跨夜 |",
                  "|---|---|---|---|---|---|---:|---:|"]
    for key, row in report["by_query"].items():
        anchor = "起飞时间" if row["time_anchor"] == "takeoff" else "航迹起始" if row["time_kind"] != "none" else "—"
        inventory.append(f"| {key} | {kinds[row['time_kind']]} | {row['time_phrase'] or '—'} | {anchor} | "
                         f"{utc_window(row, 'utc')} | {safe(row['instruction'])} |")
        if row["time_kind"] == "period":
            candidates = " / ".join(str(row["policies"][p]["start_candidates"]) for p in PERIOD_POLICIES)
            strict_counts = " / ".join(str(row["policies"][p]["strict_candidates"]) for p in PERIOD_POLICIES)
            zones = "、".join(row["required_regions"]) or "无"
            windows = " | ".join(utc_window(row, p) for p in PERIOD_POLICIES)
            comparison.append(f"| {key} | {row['time_phrase']} | {zones} | {windows} | {candidates} | {strict_counts} |")

    witness = report["witness"]
    comparison += ["", "## 080 的时间分布", "",
                   f"全库 {witness['non_time_strict']} 条航迹符合区域和机动顺序。下表列出落在任一试验窗口内的子集。",
                   "", "| 航迹 | 起始 UTC | 上海 UTC+8 | 落入的解释 |", "|---|---|---|---|"]
    for row in witness["rows"]:
        if row["matched_windows"]:
            local = datetime.fromisoformat(row["start_utc"]).astimezone(timezone(timedelta(hours=8)))
            names = "、".join(POLICY_NAMES[p] for p in row["matched_windows"])
            comparison.append(f"| {row['track_id']} | {row['start_utc']} | {local.isoformat()} | {names} |")

    comparison += ["", "## 全库严格复扫", "",
                   f"按 080 的证据选择 **{POLICY_NAMES[report['selected_policy']]}**。",
                   "", "| 解释 | 严格配对 | 新增 | 丢失 | 0→非零 | 非零→0 | <10→≥10 | ≥10→<10 |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for p, row in report["policies"].items():
        comparison.append(f"| {POLICY_NAMES[p]} | {row['strict_pairs']} | {row['gained_pairs']} | {row['lost_pairs']} | "
                          f"{len(row['zero_to_nonzero'])} | {len(row['nonzero_to_zero'])} | {len(row['cross_10'])} | "
                          f"{len(row['drop_below_10'])} |")
    (directory / "time_inventory.md").write_text("\n".join(inventory) + "\n", encoding="utf-8")
    (directory / "period_comparison.md").write_text("\n".join(comparison) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    original = read(ROOT / "outputs/p11_20261203/retrieval_scan.json")
    p14 = read(ROOT / "outputs/p14_20261203/retrieval_scan_final.json")
    p12 = read(ROOT / "outputs/p12_20261203/diagnostics.json")
    p8 = ROOT / "outputs/p8_20261202/retrieval_scan"
    reference = read(p8 / "shortlists.json")
    resolution = read(p8 / "strict_report.json")["height_resolution_m"]
    context = make_context("stage2", read_manifest(args.input_dir))
    if not context.version == original["dataset"] == p14["dataset"] == p12["dataset"] == reference["dataset"]:
        raise ValueError("require the frozen stage2 release")
    baseline = {key: set(ids) for key, ids in p12["strict_ids"].items()}
    if any(len(ids) != p14["by_query"][key]["after"] or p14["by_query"][key]["lost"]
           or p14["by_query"][key]["added"] for key, ids in baseline.items()):
        raise ValueError("P14 strict IDs must match the archived P12 IDs")
    geometry = {}
    cases = {q.identifier: prepare_audit(q, original["by_query"][q.identifier]["graph"], geometry)
             for q in iter_questions(args.input_dir, context, "retrieval")}
    if cases.keys() != baseline.keys():
        raise ValueError("require all 100 frozen queries")
    start = monotonic()
    track_ids, stage_one, strict, witness_rows = scan(iter_csv_tracks(args.input_dir, context), cases, resolution)
    if track_ids != set(reference["track_ids"]):
        raise ValueError("did not scan the exact 15,000-track library")
    report = results(cases, track_ids, stage_one, strict, witness_rows, baseline, context.version, monotonic() - start)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    _save(args.output, report)
    write_tables(report, args.output.parent)
    print({key: report[key] for key in ("tracks", "queries", "time_kinds", "selected_policy", "policies")}, flush=True)
    print("080:", report["witness"]["counts"], flush=True)


if __name__ == "__main__":
    main()
