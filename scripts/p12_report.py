"""Render the P12 audit and, when the measured yield warrants it, grade candidates."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from p1_retrieval import duration_floor
from p5_candidates import NAMES
from p5_retrieval import _save

CLASSES = {"strict": "严格", "near": "边界擦肩", "missing_evidence": "事件或证据缺失", "large_deficit": "大偏差"}
KINDS = {**NAMES, "track_duration": "航迹总时长", "utc": "UTC 窗口", "avoid_region": "避让区域",
         "direct": "直接转段", "after": "阶段先后", "coincide": "连续重叠", "contains": "完整包含",
         "band_on": "区间数值带", "boundary_offset": "区域边界偏移", "event_offset": "事件边界偏移"}
VARIANTS = {"duration_090": "时长下界 ×0.90", "direct_150": "直接转段上限 ×1.50",
            "overlap_080": "重叠下界 ×0.80"}


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def union_candidates(result, *, include_sample=False):
    """Retain the best observed original-graph witness for each query/track pair."""
    combined = {}
    for query, variants in result["added_by_query"].items():
        pool = combined[query] = {}
        candidates = [row for group in variants.values() for row in group]
        if include_sample:
            candidates.extend(row for row in result["nearest"].get(query, ()) if row["class"] == "near")
        for row in candidates:
            key = row["track_id"]
            order = (row["class"] != "near", *row["ranking_key"])
            if key not in pool or order < pool[key][0]:
                pool[key] = (order, row)
    return {query: {key: row for key, (_, row) in items.items()} for query, items in combined.items()}


def grade(result, pool):
    """Rank confirmed strict first, then only measured near misses."""
    output = {}
    for query, strict_ids in result["strict_ids"].items():
        strict = [{"track_id": track_id, "class": "strict"} for track_id in sorted(strict_ids)[:10]]
        near = sorted((row for row in pool[query].values() if row["class"] == "near"),
                      key=lambda row: (*row["ranking_key"][2:], row["track_id"]))
        output[query] = strict + near[:10 - len(strict)]
    return output


def _target_value(value):
    if isinstance(value, float):
        return f"{value:.2f}".rstrip("0").rstrip(".")
    if isinstance(value, list):
        return "[" + ", ".join(_target_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return ", ".join(f"{key}={_target_value(val)}" for key, val in value.items())
    if value is None:
        return "—"
    return str(value).replace("|", r"\|")


def _format_miss(row):
    name = KINDS.get(row["type"], row["type"])
    tag = f'{row["id"]} {name}'
    if row["missing"]:
        return f'{tag} {row["reason"]}'
    unit = row["unit"]
    return (f'{tag} 差 {_target_value(row["gap"])} {unit}（{100 * row["relative"]:.1f}%）'
            f'，观测 {_target_value(row["observed"])}，要求 {_target_value(row["required"])}')


def render(result, baseline, metrics):
    lines = ["# P12 近失和容差实验", "",
             "固定种子 20261203 从 P11 的 31 道零命中中抽 10 道。每道遍历全库，"
             "以同一条事件链上原约束满足数排出前五。并列先比较缺证据项数，再比较最大和累计相对差距。",
             "候选的全部失败项均有数值且相对差距至多 20% 才计为边界擦肩。"
             "最低量按下界归一，双边窗按窗口宽度归一，区域跨界比较整段采样夹逼。"
             "无事件、无连续区域或无跨界证据分开记录。大偏差表示已观测到区间但差距超过阈值。", "",
             "## 放宽复扫", "",
             "| 单因素 | 新增候选 | 其中边界擦肩 | <10 → ≥10 | 0 → 非零 |",
             "| --- | ---: | ---: | ---: | ---: |"]
    for name, values in result["variants"].items():
        lines.append(f'| {VARIANTS[name]} | {values["new_candidates"]} | {values["new_near"]} | '
                     f'{len(values["cross_10"])} | {len(values["zero_to_nonzero"])} |')
    lines.extend(["", "## 抽样汇总", "",
                  "| 查询 | 擦肩 | 缺失 | 大偏差 |", "| --- | ---: | ---: | ---: |"])
    for query, rows in result["nearest"].items():
        count = Counter(row["class"] for row in rows)
        lines.append(f'| {query} | {count["near"]} | {count["missing_evidence"]} | {count["large_deficit"]} |')
    missing = [row for items in result["nearest"].values() for row in items if row["class"] == "missing_evidence"]
    region_missing = sum(any(miss["id"].startswith("E") and miss["type"] == "region" and miss["missing"]
                             for miss in row["gaps"]) for row in missing)
    phase_missing = sum(any(miss["id"].startswith("E") and miss["type"] not in {"region", "band"} and miss["missing"]
                            for miss in row["gaps"]) for row in missing)
    lines.extend(["", f"{len(missing)} 条缺证据轨迹中，{region_missing} 条缺连续区域区间，"
                  f"{phase_missing} 条缺阶段区间。两类允许重叠。"])
    for query, rows in result["nearest"].items():
        graph = baseline[query]["graph"]
        total = (len(graph["events"]) + len(graph["relations"]) + len(graph.get("negative_regions", ()))
                 + bool(graph.get("start_utc")) + (bool(duration_floor(graph)) if graph["events"] else False))
        lines.extend(["", f"### {query}", "",
                      "| 轨迹 | 满足数 | 类型 | 逐条缺口 |", "| --- | ---: | --- | --- |"])
        for row in rows:
            gaps = " · ".join(_format_miss(item) for item in row["gaps"])
            lines.append(f'| {row["track_id"]} | {total - len(row["gaps"])}/{total} | '
                         f'{CLASSES[row["class"]]} | {gaps} |')
    lines.extend(["", "## 分级实验", "",
                  f'去重新增候选 {metrics["union_total"]} 条，其中擦肩 {metrics["union_near"]} 条。'
                  f'原本不足 10 条的查询只新增 {metrics["union_below10"]} 条，其中擦肩 {metrics["union_below10_near"]} 条。'
                  f'分级试验采用新增项过半的触发条件，运行状态为 {metrics["graded_status"]}。'
                  "严格组优先，擦肩组按最大与累计相对差距排序。抽样中通过擦肩定义的轨迹也参与本地对照。"
                  "缺口保留实际数量。", ""])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("diagnostics", type=Path)
    args = parser.parse_args()
    result = _read(args.diagnostics)
    baseline = _read(ROOT / "outputs/p11_20261203/retrieval_scan.json")["by_query"]
    pool = union_candidates(result)
    totals = Counter(row["class"] for items in pool.values() for row in items.values())
    sparse = Counter(row["class"] for query, items in pool.items() if len(result["strict_ids"][query]) < 10
                     for row in items.values())
    ranking = grade(result, union_candidates(result, include_sample=True)) if totals["near"] * 2 > totals.total() else None
    metrics = {"union_total": totals.total(), "union_near": totals["near"], "near_source": "三组放宽去重并集",
               "union_below10": sparse.total(), "union_below10_near": sparse["near"],
               "graded_status": "完成本地对照" if ranking is not None else "擦肩未过半",
               "cross_10": [query for query, rows in (ranking or {}).items()
                            if len(result["strict_ids"][query]) < 10 and len(rows) == 10],
               "queries_supplied": sum(any(row["class"] == "near" for row in rows)
                                       for rows in (ranking or {}).values()),
               "queries_at_10": sum(len(rows) == 10 for rows in (ranking or {}).values()),
               "near_selected": sum(row["class"] == "near" for rows in (ranking or {}).values() for row in rows)}
    output = args.diagnostics.parent
    _save(output / "graded_experiment.json", {"metrics": metrics, "by_query": ranking})
    (output / "near_miss_report.md").write_text(render(result, baseline, metrics), encoding="utf-8")
    print(json.dumps(metrics, ensure_ascii=False))


if __name__ == "__main__":
    main()
