"""Offline option centrality over text, typed values and printed clocks (@req REQ-15)."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from fractions import Fraction
from hashlib import sha256
from itertools import combinations
import json
from math import sqrt
from pathlib import Path
import re
from statistics import median
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from b01.data.readers import QUESTION_FILES
from b01.tasks.task1 import task1_input_manifest
from b01.tasks.task1_digest import split_choices
from p0_task1 import CLOCK
from p1_assertions import NUMERIC, RELATIVE_WINDOW, _read_unit
from p27_aspect_audit import max_labels, measure, read_jsonl, text_key

METHODS = ("text", "number", "time")
THRESHOLD = .35
REGION_HEADER = re.compile(r"区域\s*([a-z])\s*:")
ENTRY_COUNT = re.compile(r"(?:从区外(?:新)?进入|区外进入|进入次数(?:为|是)?)\s*(\d+)\s*次")
CLOCK_ROLE = re.compile(r"进入(?:时刻|时间)?|[入进]区|离开(?:时刻|时间)?|[离出]区")
TURN_ANGLE = re.compile(r"净转角|转角|转过|转向|顺时针|逆时针")
DWELL = re.compile(r"停留|活动总时长|累计时长|区内时长")


def text_scores(options):
    vectors = {}
    for label, option in options.items():
        value = re.sub(r"[\W_]+", "", text_key(option))
        vectors[label] = Counter(value[start:start + width]
                                 for width in (2, 3) for start in range(len(value) - width + 1))
    norms = {label: sqrt(sum(n * n for n in vector.values())) for label, vector in vectors.items()}
    similarities = {label: {} for label in options}
    for left, right in combinations(options, 2):
        overlap = sum(n * vectors[right][gram] for gram, n in vectors[left].items())
        norm = norms[left] * norms[right]
        score = overlap / norm if norm else float(text_key(options[left]) == text_key(options[right]))
        similarities[left][right] = similarities[right][left] = score
    return {label: round(sum(values.values()) / len(values), 12) for label, values in similarities.items()}, similarities


def region_blocks(text):
    matches = list(REGION_HEADER.finditer(text))
    if not matches:
        return [("", text)]
    starts = [match.start() for match in matches] + [len(text)]
    return [("", text[:starts[0]]), *((match[1], text[match.end():end])
            for match, end in zip(matches, starts[1:], strict=True))]


def context_prefix(text, position):
    return re.split(r"[，,。；;\n]", text[max(0, position - 48):position])[-1]


def printed_clock(match):
    day, hour, minute, second = match.groups()
    if (int(hour) > 23 or int(minute) > 59 or Fraction(second) >= 60
            or (day is not None and not 1 <= int(day) <= 31)):
        return None
    clock = Fraction(int(hour) * 3600 + int(minute) * 60) + Fraction(second)
    return ("clock_day", int(day) * 86400 + clock) if day else ("clock", clock)


def option_values(option):
    numeric, temporal = defaultdict(list), defaultdict(list)
    for region, block in region_blocks(text_key(option)):
        region = region or "*"
        clocks = list(CLOCK.finditer(block))
        relative = list(RELATIVE_WINDOW.finditer(block))
        masked = list(block)
        for match in [*clocks, *relative]:
            masked[match.start():match.end()] = " " * len(match[0])
        for match in clocks:
            if clock := printed_clock(match):
                kind, value = clock
                prefix = re.split(r"[，,。；;\n]", block[:match.start()])[-1]
                mentions = list(CLOCK_ROLE.finditer(prefix))
                hint = mentions[-1][0] if mentions else ""
                role = ("enter" if hint.startswith(("进", "入")) else "leave" if hint else "other")
                temporal[region, kind, role].append(value)
        for match in relative:
            temporal[region, "relative", "other"].extend(Fraction(value) for value in match.groups() if value is not None)
        for match in NUMERIC.finditer("".join(masked)):
            prefix = context_prefix(block, match.start())
            kind, scale = _read_unit(match["unit"], prefix)
            if kind == "heading" and TURN_ANGLE.search(prefix):
                kind = "turn_angle"
            if scale == 1 / 3.6:
                conversion = Fraction(5, 18)
            elif scale == 1 / 60:
                conversion = Fraction(1, 60)
            else:
                conversion = Fraction(scale)
            values = [Fraction(match[key]) * conversion for key in ("a", "b") if match[key] is not None]
            if kind == "duration":
                role = "dwell" if DWELL.search(prefix) else "other"
                temporal[region, kind, role].extend(values)
            else:
                numeric[region, kind].extend(values)
        for match in ENTRY_COUNT.finditer(block):
            numeric[region, "entries"].append(Fraction(match[1]))
    return numeric, temporal


def unwrap(values, period):
    """Cut a circular axis at its largest uncovered arc before comparing ranges."""
    items = sorted(set(value % period for value in values))
    next_items = [*items[1:], items[0] + period]
    _, start = max((b - a, b % period) for a, b in zip(items, next_items, strict=True))
    return [(value - start) % period for value in values]


def center_scores(columns):
    """Use comparable fields at the same printed position across all options."""
    labels = tuple(columns)
    common = set.intersection(*(set(columns[label]) for label in labels))
    totals = dict.fromkeys(labels, Fraction(0))
    used = Counter()
    for key in sorted(common):
        values = [columns[label][key] for label in labels]
        if len({len(option) for option in values}) != 1:
            continue
        for group in zip(*values, strict=True):
            group = list(group)
            kind = key[1]
            if kind == "clock":
                group = unwrap(group, 86400)
            elif kind == "heading":
                group = unwrap(group, 360)
            elif kind == "clock_day" and max(group) - min(group) > 15 * 86400:
                continue  # Avoid crossing a month when only day of month is printed.
            spread = max(group) - min(group)
            if not spread:
                continue
            used[kind] += 1
            for index, label in enumerate(labels):
                peers = group[:index] + group[index + 1:]
                totals[label] += 1 - abs(group[index] - median(peers)) / spread
    size = used.total()
    return {label: round(float(score / size), 12) if size else 0.0 for label, score in totals.items()}, dict(used)


def scores_for(options):
    number, time = {}, {}
    for label, text in options.items():
        number[label], time[label] = option_values(text)
    text_result, similarities = text_scores(options)
    number_result, number_fields = center_scores(number)
    time_result, time_fields = center_scores(time)
    return ({"text": text_result, "number": number_result, "time": time_result},
            {"number": number_fields, "time": time_fields}, similarities)


def summarize(group):
    result = {}
    for method in METHODS:
        active = [row for row in group if len(row["maxima"][method]) < 4]
        result[method] = {
            **measure(group, method), "informative_subset": measure(active, method),
            "by_partition": {
                "segment": measure([row for row in group if row["kind"] == "segment"], method),
                "region": measure([row for row in group if row["kind"] != "segment"], method),
            },
        }
    return result


def narrowed_ties(group):
    result = {}
    for method in METHODS:
        count = Counter()
        for row in group:
            eligible = row["zero_options"]
            leaders = max_labels({label: row["scores"][method][label] for label in eligible})
            count["narrowed"] += len(leaders) < len(eligible)
            count["unique"] += len(leaders) == 1
            count["would_differ_from_p26"] += len(leaders) == 1 and row["baseline"] not in leaders
        result[method] = dict(count)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--p27-dir", type=Path, default=ROOT / "outputs/p27_20261204")
    args = parser.parse_args()
    if args.output_dir.resolve().is_relative_to(args.input_dir.resolve()):
        raise ValueError("audit output must be outside the release input")
    refs_path = args.p27_dir / "questions.jsonl"
    metadata = json.loads((args.p27_dir / "summary.json").read_text(encoding="utf-8"))
    if task1_input_manifest(args.input_dir) != metadata["source"]:
        raise ValueError("input files do not match the frozen P27 cohort")
    refs = {row["sample_id"]: row for row in read_jsonl(refs_path)}
    rows = []
    for kind in ("segment", "region"):
        for item in read_jsonl(args.input_dir / QUESTION_FILES[kind]):
            sample = item["样本编号"]
            _, choices = split_choices(item["文本指令"])
            scores, compared, similarities = scores_for(dict(choices))
            row = {field: refs[sample][field] for field in
                   ("sample_id", "kind", "zero_options", "reference", "baseline", "p9_selected_tie")}
            rows.append({**row, "scores": scores, "compared_fields": compared, "text_similarities": similarities,
                         "maxima": {name: max_labels(values) for name, values in scores.items()}})
    unique = [row for row in rows if row["reference"]]
    agreement = [row for row in unique if row["reference"] == row["baseline"]]
    tied = [row for row in rows if row["p9_selected_tie"]]
    if (len(rows), len(unique), len(agreement), len(tied)) != (200, 71, 68, 105):
        raise ValueError("expected 200 questions and the archived 71, 68, 105 cohorts")

    metrics = summarize(agreement)
    complete = summarize(unique)
    passed = [method for method in METHODS if metrics[method]["expected_accuracy"] >= THRESHOLD]
    summary = {
        "p27_rows_sha256": sha256(refs_path.read_bytes()).hexdigest(), "threshold": THRESHOLD,
        "subset_68": metrics, "complete_71": complete, "passed": passed,
        "unlabeled_105_coverage": narrowed_ties(tied),
        "compared_fields": {method: dict(Counter(
            name for row in agreement for name in row["compared_fields"][method]))
            for method in ("number", "time")},
    }
    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (args.output_dir / "questions.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8"
    )
    print(json.dumps({"68": {method: round(metrics[method]["expected_accuracy"] * 100, 2) for method in METHODS},
                      "71": {method: round(complete[method]["expected_accuracy"] * 100, 2) for method in METHODS},
                      "passed": passed, "unlabeled_105_coverage": summary["unlabeled_105_coverage"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
