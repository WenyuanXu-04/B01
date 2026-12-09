"""Compare three CPU-only task-one heuristics against frozen local evidence (@req REQ-15)."""
from __future__ import annotations

import argparse
from collections import Counter
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import random
import re
import sys
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from b01.data.readers import QUESTION_FILES
from b01.tasks.task1 import load_phase_evidence, task1_input_manifest
from b01.tasks.task1_digest import split_choices

SEED = 20261204
ASPECTS = {
    "height": "高度变化", "speed": "速度变化", "trajectory": "整体轨迹",
    "sequence": "阶段顺序", "region": "区域关系", "other": "其他",
}
CUES = {name: re.compile(pattern, re.I) for name, pattern in {
    "height": r"高度|海拔|垂直|爬升|下降|抬升|降高|降低高度|升降|升高|稳高|保高",
    "speed": r"速度|速率|加速|减速|变速|提速|降速|匀速|稳速|km\s*/\s*h|m\s*/\s*s|公里每小时",
    "motion": r"平面|轨迹|航迹形态|轨迹形态|直线|[左右]转|转弯|盘旋|绕飞|跑道形|(?:8|八|∞)字形|折返|折线|弯曲",
    "direction": r"航向|方位|方向|净转角|转过|转角|(?:东北|东南|西北|西南|向[东西南北]|[东西南北]向)|(?:逆|顺)时针|\d\s*°",
    "distance": r"距离|航程|里程|\d\s*(?:km|公里|千米)(?!\s*(?:/h|每小时))",
    "phase": r"阶段|分段|起飞|滑行|地面|航路|巡航|平飞|进近|着陆|降落|爬升|下降|盘旋|跑道形|加速|减速",
    "order": r"先后|顺序|次序|时序|排列|序列|随后|接着|继而|依次|紧接|然后|再度|之后|之前|早于|晚于|先[^\s，,；;。]{1,18}后|转(?:入|为|向)|→",
    "region": r"区域|空域|多边形|区[内外]|[入进出离]区|到访|停留",
    "region_visit": r"到访|访问|区域[内外]活动|穿过|经过",
    "region_enter": r"进入(?!顺序|次数)|入区|进区",
    "region_leave": r"离开|离区|出区",
    "region_dwell": r"停留|活动总时长|访问持续|累计时长|区内时长",
    "region_count": r"进入次数|从区外(?:新)?进入\s*\d+\s*次|区外进入\s*\d+\s*次|到访次数",
    "region_order": r"进入顺序|到访顺序|访问顺序|区域顺序",
    "region_membership": r"位置关系|位于|所在区域|属于|处于区域",
    "region_rule": r"规则|违规|超速|限速|速度上限|高度带",
}.items()}
REGION_FIELDS = {
    "region_visit", "region_enter", "region_leave", "region_dwell",
    "region_count", "region_order", "region_membership", "region_rule",
}
TRAJECTORY_CUES = {"motion", "direction", "distance", "phase"}
PHASE_CUES = TRAJECTORY_CUES | {"height", "speed"}
JOINT = re.compile(r"联合(?:机动|状态)|三个维度|同时.{0,25}(?:平面|航迹|速度|高度)")


def text_key(text):
    return unicodedata.normalize("NFKC", text).lower()


def cue_profile(text):
    # Repetitions within one clause count once per cue type.
    clauses = re.split(r"[，,。；;！!？?\n]+", text_key(text))
    return Counter(name for clause in clauses for name, pattern in CUES.items() if pattern.search(clause))


def classify_stem(stem):
    question = text_key(stem).split("[题目内容]", 1)[-1].split("题干相对时刻从航迹起点计算", 1)[0]
    profile = cue_profile(question)
    if profile["region"]:
        return "region", tuple(sorted(REGION_FIELDS & profile.keys()))
    height, speed = bool(profile["height"]), bool(profile["speed"])
    combined = bool(JOINT.search(question)) or height and speed
    if height and not combined:
        return "height", ()
    if speed and not combined:
        return "speed", ()
    if profile["order"] or combined and profile["phase"]:
        return "sequence", ()
    if profile.keys() & TRAJECTORY_CUES or combined:
        return "trajectory", ()
    return "other", ()


def aspect_score(aspect, fields, profile):
    if aspect == "other":
        return Fraction(0)
    if aspect == "region":
        required = [{"region"}, *({field} for field in fields)]
        relevant = {"region", "order"} | (set(fields) if fields else REGION_FIELDS | PHASE_CUES)
    elif aspect == "sequence":
        required = [{"order"}, PHASE_CUES]
        relevant = {"order"} | PHASE_CUES
    elif aspect == "trajectory":
        required = [TRAJECTORY_CUES]
        relevant = TRAJECTORY_CUES
    else:
        required = [{aspect}]
        relevant = {aspect}
    coverage = Fraction(sum(bool(group & profile.keys()) for group in required), len(required))
    focus = Fraction(sum(profile[key] for key in relevant), profile.total() or 1)
    return (2 * coverage + focus) / 3


def max_labels(scores):
    best = max(scores.values())
    return [label for label, value in scores.items() if value == best]


def measure(rows, metric):
    if not rows:
        return {"questions": 0}
    groups = [(row, row["maxima"][metric]) for row in rows]
    expected = sum(Fraction(1, len(leaders)) for row, leaders in groups if row["reference"] in leaders)
    wins = [(row, leaders) for row, leaders in groups if len(leaders) == 1]
    return {
        "questions": len(rows), "maxima_counts": dict(sorted(Counter(len(leaders) for _, leaders in groups).items())),
        "unique_winners": len(wins), "unique_hits": sum(row["reference"] in leaders for row, leaders in wins),
        "expected_hits": float(expected), "expected_accuracy": float(expected / len(rows)),
        "seeded_hits": sum(
            row["reference"] == min(leaders, key=lambda label: sha256(f"{SEED}:{row['sample_id']}:{label}".encode()).digest())
            for row, leaders in groups),
    }


def tied_coverage(rows, metric):
    narrowed, unique, changes = 0, 0, 0
    for row in rows:
        candidates = row["zero_options"]
        leaders = max_labels({label: row["scores"][metric][label] for label in candidates})
        narrowed += len(leaders) < len(candidates)
        unique += len(leaders) == 1
        changes += len(leaders) == 1 and row["baseline"] not in leaders
    return {"narrowed": narrowed, "unique_winners": unique, "would_differ_from_p26": changes}


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--manual-labels", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--phase-dir", type=Path, default=ROOT / "outputs/p2_20261202")
    parser.add_argument("--p9", type=Path, default=ROOT / "outputs/p9_20261203/task1_ties.json")
    parser.add_argument("--baseline", type=Path, default=ROOT / "outputs/p26_20261204/model_submission.jsonl")
    args = parser.parse_args()
    if args.output_dir.resolve().is_relative_to(args.input_dir.resolve()):
        raise ValueError("audit outputs must be outside the release input")

    manifest = task1_input_manifest(args.input_dir)
    phase, phase_hash = load_phase_evidence(args.phase_dir, manifest)
    baseline = {row["样本编号"]: row["结果"] for row in read_jsonl(args.baseline) if isinstance(row["结果"], str)}
    p9_tied = {row["sample_id"]: row["zero_options"] for row in
               json.loads(args.p9.read_text(encoding="utf-8"))["rows"] if row["selected_from_tie"]}
    rows, reviewed_ids, rng = [], [], random.Random(SEED)
    for kind in ("segment", "region"):
        release_rows = read_jsonl(args.input_dir / QUESTION_FILES[kind])
        reviewed_ids.extend(row["样本编号"] for row in rng.sample(release_rows, 10))
        for item in release_rows:
            sample = item["样本编号"]
            stem, choices = split_choices(item["文本指令"])
            aspect, fields = classify_stem(stem)
            assertions = {o["option"]: o["assertions"] for o in phase[sample]["options"]}
            zero = [label for label, _ in choices if not any(a["status"] == "contradicted" for a in assertions[label])]
            if len(zero) != phase[sample]["zero_contradictions"] or (sample in p9_tied and zero != p9_tied[sample]):
                raise ValueError(f"incompatible frozen evidence for {sample}")
            option_scores = {"aspect": {}, "longest": {}, "support": {}}
            profiles = {}
            for label, text in choices:
                profile = cue_profile(text)
                profiles[label] = dict(profile)
                option_scores["aspect"][label] = aspect_score(aspect, fields, profile)
                option_scores["longest"][label] = len(re.sub(r"\s+", "", text_key(text)))
                option_scores["support"][label] = sum(a["status"] == "supported" for a in assertions[label])
            maxima = {name: max_labels(values) for name, values in option_scores.items()}
            option_scores["aspect"] = {label: float(score) for label, score in option_scores["aspect"].items()}
            rows.append({"sample_id": sample, "kind": phase[sample]["kind"], "stem": stem, "aspect": aspect,
                         "region_fields": fields, "profiles": profiles, "scores": option_scores,
                         "maxima": maxima, "zero_options": zero, "reference": zero[0] if len(zero) == 1 else None,
                         "baseline": baseline[sample], "p9_selected_tie": sample in p9_tied})

    indexed = {row["sample_id"]: row for row in rows}
    if len(rows) != 200 or indexed.keys() != phase.keys() or indexed.keys() != baseline.keys():
        raise ValueError("expected complete and unique task-one coverage")
    labels = json.loads(args.manual_labels.read_text(encoding="utf-8"))
    if labels["sample_seed"] != SEED or sorted(row["sample_id"] for row in labels["labels"]) != sorted(reviewed_ids):
        raise ValueError("manual labels must cover exactly the fixed 20-question sample")
    audit = [{**label, "classifier": indexed[label["sample_id"]]["aspect"],
              "stem": indexed[label["sample_id"]]["stem"]} for label in labels["labels"]]
    unique = [row for row in rows if row["reference"] is not None]
    agreed = [row for row in unique if row["reference"] == row["baseline"]]
    tied = [row for row in rows if row["p9_selected_tie"]]
    metrics = ("aspect", "longest", "support")
    if (len(unique), len(agreed), len(tied)) != (71, 68, 105):
        raise ValueError("expected the archived P2/P9/P26 cohorts")
    results = {}
    for name, group in (("all_unique_71", unique), ("baseline_agrees_68", agreed)):
        results[name] = {
            "by_aspect": {key: sum(row["aspect"] == key for row in group) for key in ASPECTS},
            "metrics": {metric: measure(group, metric) for metric in metrics},
            "by_partition": {
                kind: {metric: measure([row for row in group if (row["kind"] == "segment") == (kind == "segment")],
                                       metric) for metric in metrics}
                for kind in ("segment", "region")
            },
        }
    threshold_passed = all(result["metrics"]["aspect"]["expected_accuracy"] >= .40 for result in results.values())
    summary = {
        "source": manifest, "phase_sha256": phase_hash, "baseline_sha256": sha256(args.baseline.read_bytes()).hexdigest(),
        "seed": SEED, "aspects": ASPECTS, "counts": {key: sum(row["aspect"] == key for row in rows) for key in ASPECTS},
        "manual": {"questions": len(audit), "matches": sum(row["aspect"] == row["classifier"] for row in audit),
                   "rows": audit},
        "validation": results, "three_excluded_from_68": [row["sample_id"] for row in unique if row not in agreed],
        "p9_ties": {
            "questions": len(tied), "by_size": dict(sorted(Counter(len(row["zero_options"]) for row in tied).items())),
            "by_aspect": {key: sum(row["aspect"] == key for row in tied) for key in ASPECTS},
            "by_kind": dict(Counter(row["kind"] for row in tied)),
            "unlabeled_coverage": {metric: tied_coverage(tied, metric) for metric in metrics},
        },
        "aspect_passes_threshold": threshold_passed,
    }
    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    with (args.output_dir / "questions.jsonl").open("w", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(json.dumps({"counts": summary["counts"], "manual_matches": summary["manual"]["matches"],
                      "validation": {name: result["metrics"] for name, result in results.items()},
                      "p9_ties": summary["p9_ties"], "aspect_passes_threshold": threshold_passed}, ensure_ascii=False))


if __name__ == "__main__":
    main()
