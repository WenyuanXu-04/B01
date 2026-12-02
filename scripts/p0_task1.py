"""Task 1 observation diagnostics for P0 (@req REQ-15)."""
from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from statistics import median

from b01.tools.geometry import BoundaryPolicy, region_observation_facts

NUMBER = r"-?\d+(?:\.\d+)?"
CLOCK = re.compile(r"(?:(\d{1,2})日)?(\d{1,2})时(\d{1,2})分(\d{1,2}(?:\.\d+)?)秒")
OPTION = re.compile(r"(?m)^[ \t]*([A-D])[.．、:：)]\s*")
AREA = re.compile(r"区域\s*([a-zA-Z])", re.IGNORECASE)
UNIT = r"km\s*/\s*h|千米每小时|千米\s*/\s*小时|公里每小时|公里\s*/\s*小时|m\s*/\s*s|米每秒|米\s*/\s*秒|米"
VALUE = re.compile(
    rf"(?<![\d.])(?P<a>{NUMBER})(?:\s*(?:至|到|[~～—])\s*约?\s*(?P<b>{NUMBER}))?"
    rf"\s*(?P<unit>{UNIT})", re.IGNORECASE
)
PHASE = re.compile(
    r"平行往返扫掠|闭合环形盘旋|盘旋绕飞|跑道(?:形机动|巡逻)|(?:八|8)字(?:形机动|绕飞)|"
    r"其他复杂机动|往返巡航|直线飞行|地面停放|滑跑|滑行|起飞|离地|航路巡航|巡航保持|巡航|"
    r"阶梯型(?:上升|下降|加速|减速)|航路爬升|航路下降|持续爬升|持续下降|平飞|爬升|下降|"
    r"进近|着陆|接地|(?:高度|速度)(?:保持稳定|保持|稳定|周期波动|上下波动)|定速|定高|加速|减速"
)
HEDGE = re.compile(r"约|左右|附近|短暂|持续|长时间|远长于|早期|后期|缓慢|缓降|较快|显著|快速|小幅|大幅")
SEQUENCE = re.compile(r"随后|之后|接着|继而|先于|早于|晚于|最后|→|—|阶段\s*\d+")
DIRECTION = re.compile(r"逆时针|顺时针|向(?:东北|东南|西北|西南|东|西|南|北)|右向|左向")


def split_options(instruction):
    """Require all four public choices and return their unmodified text."""
    matches = list(OPTION.finditer(instruction))
    if [match[1] for match in matches] != list("ABCD"):
        raise ValueError("expected four ordered choices")
    return instruction[:matches[0].start()].strip(), {
        match[1]: instruction[match.end():end].strip()
        for match, end in zip(matches, [m.start() for m in matches[1:]] + [len(instruction)])
    }


def clock_offset(match, start, span):
    """Map a printed UTC clock to a nearby day without rounding fractional seconds."""
    midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
    clock = Decimal(int(match[2]) * 3600 + int(match[3]) * 60) + Decimal(match[4])
    elapsed = Decimal((start - midnight).seconds) + Decimal(start.microsecond) / 1_000_000
    offsets = [Decimal(day * 86400) + clock - elapsed
               for day in range(-1, int(span // 86400) + 3)
               if match[1] is None or (midnight + timedelta(days=day)).day == int(match[1])]
    return min(offsets, key=lambda t: (max(-t, t - span, 0), abs(t))) if offsets else None


def statement(kind, claim, status="unknown", **evidence):
    """A verdict is at the assertion level only."""
    return {"kind": kind, "claim": claim, "status": status, **evidence}


def agrees(condition):
    return "supported" if condition else "contradicted"


def close_value(expected, observed, floor):
    return abs(expected - observed) <= max(floor, abs(expected) * 0.06)


def nearest(times, time):
    index = bisect_left(times, time)
    left, right = max(0, index - 1), min(len(times), index + 1)
    return min(range(left, right), key=lambda i: abs(times[i] - time))


def segment_assertions(question, clause, times, points, comparisons):
    track = question.trajectory
    clocks = [(m, clock_offset(m, track.start_time, times[-1])) for m in CLOCK.finditer(clause)]
    results = []
    for match, time in clocks:
        if time is not None:
            results.append(statement("clock_in_observation_span", match[0],
                agrees(times[0] - Decimal("0.1") <= time <= times[-1] + Decimal("0.1")),
                offset_seconds=time, observed_span=[times[0], times[-1]]))

    for match in VALUE.finditer(clause):
        unit = re.sub(r"\s+", "", match["unit"].lower())
        # "约10千米" and "约10公里" are distances, not altitude.
        if unit == "米" and match.start() and clause[match.start() - 1].isdigit():
            continue
        field = "altitude_m" if unit == "米" else "speed_mps"
        scale = 3.6 if unit.startswith(("km", "千", "公里")) else 1.0
        claimed = [float(match["a"])] + ([float(match["b"])] if match["b"] is not None else [])
        prior = [(m, t) for m, t in clocks if m.end() <= match.start() and t is not None]
        actual = []
        offsets = []
        statistic = "unanchored"
        if prior:
            anchor, time = prior[-1]
            bridge = clause[anchor.end():match.start()]
            is_window = (len(prior) >= 2 and
                re.fullmatch(r"\s*(?:至|到|[—～])\s*约?\s*", clause[prior[-2][0].end():anchor.start()]))
            # A range must describe this time window, rather than a later transition.
            if is_window and len(claimed) == 2 and not re.search(r"随后|之后|此前|起至|约\d", bridge):
                lo = prior[-2][1]
                selected = [getattr(p, field) for p in points[bisect_left(times, lo):bisect_right(times, time)]]
                values = [float(x) for x in selected if x is not None]
                if len(values) >= 2:
                    actual = [min(values), max(values)]
                    offsets, statistic = [lo, time], "window_min_max"
            elif len(claimed) == 1 and not re.search(r"随后|之后|期间|直至|以前|不少于|以上|低于|高于|超过|保持|持续|速度由|高度由|速度从|高度从", bridge):
                i = nearest(times, time)
                value = getattr(points[i], field)
                # A nearest observation is a proxy only within two seconds of the anchor.
                same_time = points[bisect_left(times, times[i]):bisect_right(times, times[i])]
                if (abs(times[i] - time) <= 2 and value is not None
                        and all(getattr(p, field) == value for p in same_time)):
                    actual, offsets, statistic = [float(value)], [time, times[i]], "anchored_point"

        status = "unknown"
        if actual:
            claimed = sorted(claimed)
            normalized = [x / scale for x in claimed]
            floor = 50 if field == "altitude_m" else 2
            status = agrees(all(close_value(a, b, floor) for a, b in zip(normalized, actual)))
            if field == "speed_mps":
                for index, (a, b) in enumerate(zip(claimed, actual)):
                    if a > 0 and b > 1:
                        key = (question.identifier, tuple(offsets), statistic, index, unit, a, b)
                        comparisons[key] = {
                            "sample_id": question.identifier, "offset_seconds": offsets,
                            "statistic": statistic, "printed_unit": unit, "printed_value": a,
                            "observed_mps": b, "ratio": a / b, "declares_kmh": scale == 3.6,
                        }
                # Mark suspected unit mismatches as unresolved in the primary diagnostic.
                if status == "contradicted" and scale == 1 and all(
                    b > 1 and abs(a / b - 3.6) <= 0.36 for a, b in zip(claimed, actual)
                ):
                    status = "unknown"
        results.append(statement(field, match[0], status, printed_values=claimed, printed_unit=unit,
                                  observed=actual, offset_seconds=offsets, statistic=statistic))
    return results


def region_views(question, policy):
    return {"区域" + r.identifier.lower().removeprefix("区域").strip():
            region_observation_facts(question.trajectory, r, window=None, boundary_policy=policy)
            for r in question.regions}


def area_ids(text):
    return ["区域" + match[1].lower() for match in AREA.finditer(text)]


def infer_window(stem, times):
    span = re.search(rf"相对时刻\s*({NUMBER})\s*(?:至|到)\s*({NUMBER})\s*秒", stem)
    if span:
        return Decimal(span[1]), Decimal(span[2]), False
    instant = re.search(rf"相对时刻\s*({NUMBER})\s*秒", stem)
    if instant:
        t = Decimal(instant[1])
        return t, t, True
    return times[0], times[-1], False


def sample_window(view, lo, hi):
    groups = [g for g in view.groups if lo <= g.offset_seconds <= hi]
    # Include possible crossings at the right edge, exclude the window start.
    changes = [c for c in view.state_changes if c.right_seconds > lo and c.left_seconds < hi]
    certain = [c for c in changes if c.left_seconds >= lo and c.right_seconds <= hi]
    unresolved = any(g.membership is None for g in groups)
    enter = [c for c in changes if c.direction == "outside_to_inside"]
    leave = [c for c in changes if c.direction == "inside_to_outside"]
    active = [g for g in groups if g.membership is True]
    low, high = Decimal(0), Decimal(0)
    for left, right in zip(view.groups, view.groups[1:]):
        seconds = min(hi, right.offset_seconds) - max(lo, left.offset_seconds)
        if seconds <= 0:
            continue
        states = (left.membership, right.membership)
        if states == (True, True):
            low += seconds
        if states != (False, False):
            high += seconds
    return {
        "active": active, "enter": enter, "leave": leave, "low": low, "high": high,
        "certain": certain, "unresolved": unresolved or not groups,
    }


def match_clock_list(offsets, brackets, certain_count):
    if any(t is None for t in offsets):
        return "unknown"
    if not certain_count <= len(offsets) <= len(brackets):
        return "contradicted"
    remaining = iter(brackets)
    margin = Decimal("0.11")
    for t in sorted(offsets):
        if not any(left - margin <= t <= right + margin for left, right in remaining):
            return "contradicted"
    return "supported" if len(offsets) == len(brackets) == certain_count else "unknown"


def event_assertions(question, stem, option, views, times):
    lo, hi, instant = infer_window(stem, times)
    if instant:
        selected = set(area_ids(stem)) or set(views)
        claimed = set(area_ids(option))
        if not claimed and "不在" not in option and "位于" not in option:
            return [statement("instant_membership", option)]
        observed = {}
        unknown = set()
        for name in selected:
            groups = [g for g in views[name].groups if abs(g.offset_seconds - lo) <= Decimal("0.051")]
            states = {g.membership for g in groups}
            if len(states) != 1 or None in states:
                unknown.add(name)
            else:
                observed[name] = next(iter(states))
        clock = CLOCK.search(option)
        claimed_time = clock_offset(clock, question.trajectory.start_time, times[-1]) if clock else None
        wrong_time = claimed_time is not None and abs(claimed_time - lo) > Decimal("0.051")
        contradicts = wrong_time or bool(claimed - selected) or any(
            (name in claimed) != state for name, state in observed.items())
        status = "contradicted" if contradicts else ("unknown" if unknown else "supported")
        return [statement("instant_membership", sorted(claimed), status, time=lo, observed=observed,
                          printed_time=claimed_time, unresolved=sorted(unknown))]

    observed = {name: sample_window(view, lo, hi) for name, view in views.items()}
    results = []
    for clause in re.split(r"[。；;\n]+", option):
        if not clause.strip():
            continue
        ids = area_ids(clause.partition("：")[0])
        if "顺序" in clause:
            found = re.search(r"(?:区域进入顺序(?:为|是|[:：])\s*|无进入顺序)(.*)", clause)
            if found:
                selected = set(area_ids(stem)) or set(views)
                sequence = area_ids(found[1])
                changes = [(c.right_seconds, i, name) for i, (name, sample) in enumerate(observed.items())
                           if name in selected for c in sample["enter"]]
                ordered = [name for _, _, name in sorted(changes)]
                stable = all(not observed[name]["unresolved"] and
                             all(c in observed[name]["certain"] for c in observed[name]["enter"])
                             for name in selected)
                status = agrees(sequence == ordered) if stable else "unknown"
                results.append(statement("sample_entry_order", sequence, status, observed=ordered,
                                         window=[lo, hi]))
                continue
        if not ids:
            ids = list(set(area_ids(stem)))
        if len(set(ids)) != 1 or ids[0] not in views:
            results.append(statement("region_clause", clause))
            continue
        name = ids[0]
        facts = observed[name]
        initial_count = len(results)
        duration = re.search(rf"(?:累计停留|活动总时长为)\s*({NUMBER})\s*秒", clause)
        if duration:
            value = Decimal(duration[1])
            status = "unknown" if facts["unresolved"] else agrees(
                facts["low"] - Decimal("0.11") <= value <= facts["high"] + Decimal("0.11"))
            results.append(statement("sample_dwell_bounds", duration[0], status, region=name,
                                    observed=[facts["low"], facts["high"]], window=[lo, hi]))
        visit = re.search(r"未到访该区域|无区域内活动|到访过该区域|有区域内活动", clause)
        if visit:
            supposed = visit[0].startswith(("到访", "有"))
            known = bool(facts["active"])
            status = agrees(supposed == known) if known or not facts["unresolved"] else "unknown"
            results.append(statement("observed_visit", visit[0], status, region=name, observed=known))
        count = re.search(r"(?:从区外进入|进入次数为)\s*(\d+)\s*次", clause)
        if count:
            low = sum(c in facts["certain"] for c in facts["enter"])
            high = len(facts["enter"])
            status = "unknown" if facts["unresolved"] else agrees(low <= int(count[1]) <= high)
            results.append(statement("sample_entry_count", count[0], status, region=name, observed=[low, high]))
        for part in re.split(r"[，,；;]", clause):
            events = list(CLOCK.finditer(part))
            direction = "leave" if "离开" in part else "enter"
            endpoint = re.search(r"范围(开始|结束)时.*(?:已|仍)在区内", part)
            if endpoint:
                target = lo if endpoint[1] == "开始" else hi
                states = {g.membership for g in views[name].groups
                          if abs(g.offset_seconds - target) <= Decimal("0.051")}
                status = agrees(True in states) if states in ({True}, {False}) else "unknown"
                results.append(statement("observed_window_endpoint_inside", part, status,
                                         region=name, endpoint_offset=target))
            if "未发生离开" in part or re.search(r"未发生新的进入|没有从区外进入", part):
                confirmed = sum(c in facts["certain"] for c in facts[direction])
                status = "contradicted" if confirmed else (
                    "unknown" if facts["unresolved"] or facts[direction] else "supported")
                results.append(statement(f"sample_no_{direction}", part, status, region=name))
            if events and re.search(r"进入|离开", part) and "仍在" not in part and "已在" not in part:
                offsets = [clock_offset(event, question.trajectory.start_time, times[-1]) for event in events]
                brackets = [(max(lo, c.left_seconds), min(hi, c.right_seconds)) for c in facts[direction]]
                certain_count = sum(c in facts["certain"] for c in facts[direction])
                status = "unknown" if facts["unresolved"] else match_clock_list(offsets, brackets, certain_count)
                results.append(statement(f"sample_{direction}_time", part, status, region=name,
                                         claimed_offsets=offsets, observed_brackets=brackets))
        if initial_count == len(results):
            results.append(statement("region_clause", clause, region=name))
    return results


def limit_assertions(stem, option, views, points):
    by_row = {p.source_row: p for p in points}
    observed = {}
    for name, view in views.items():
        inside = [by_row[e.source_row] for g in view.groups if g.membership is True for e in g.evidence]
        block = re.search(rf"区域\s*{name[-1]}\s*[:：]([^区]*)", stem, re.IGNORECASE)
        speed = re.search(rf"不得超过\s*({NUMBER})", block[1]) if block else None
        height = re.search(rf"高度须在\s*({NUMBER})\s*至\s*({NUMBER})", block[1]) if block else None
        speeds = [p for p in inside if p.speed_mps is not None]
        heights = [p for p in inside if p.altitude_m is not None]
        observed[name] = {
            "speed": [p.offset_seconds for p in speeds if speed and p.speed_mps > Decimal(speed[1])],
            "altitude": [p.offset_seconds for p in heights if height and not
                         Decimal(height[1]) <= p.altitude_m <= Decimal(height[2])],
            "speed_known": bool(speeds and speed), "altitude_known": bool(heights and height),
            "speed_complete": bool(speeds and speed) and len(speeds) == len(inside),
            "altitude_complete": bool(heights and height) and len(heights) == len(inside),
            "speed_values": [p.speed_mps for p in speeds], "altitude_values": [p.altitude_m for p in heights],
        }
    assertions = []
    for clause in re.split(r"[；;。]+", option):
        for part in re.split(r"[，,]", clause):
            regions = area_ids(part)
            if not regions:
                continue
            feature = "altitude" if "高度" in part else "speed"
            if len(regions) >= 2 and all(r in observed for r in regions[:2]):
                left, right = (observed[r] for r in regions[:2])
                extreme = re.search(r"(最大|最小|极大|极小)(?:速度|高度).{0,16}?(高于|低于|大于|小于|等于)", part)
                if extreme and left[f"{feature}_values"] and right[f"{feature}_values"]:
                    func = max if extreme[1] in {"最大", "极大"} else min
                    a, b = (func(x[f"{feature}_values"]) for x in (left, right))
                    comparison = {"高于": a > b, "低于": a < b, "大于": a > b, "小于": a < b, "等于": a == b}
                    assertions.append(statement("observed_cross_region_extreme", part,
                                                agrees(comparison[extreme[2]]), observed=[a, b]))
                order = re.search(r"(?:均|全部)(?:在时间上)?(早于|晚于)", part)
                if order and left[feature] and right[feature]:
                    correct = max(left[feature]) < min(right[feature]) if order[1] == "早于" else (
                              min(left[feature]) > max(right[feature]))
                    assertions.append(statement("observed_violation_order", part, agrees(correct)))
            if len(regions) == 1 and regions[0] in observed:
                sample = observed[regions[0]]
                maximum = re.search(r"全(?:轨迹|航迹)(速度|高度)(最大值|最小值)出现在", part)
                if maximum:
                    select = max if maximum[2] == "最大值" else min
                    field = "speed_mps" if maximum[1] == "速度" else "altitude_m"
                    full = [value for p in points if (value := getattr(p, field)) is not None]
                    local = sample[f"{feature}_values"]
                    if full and local:
                        a, b = select(full), select(local)
                        assertions.append(statement("observed_global_extreme_in_region", part,
                                                    agrees(a == b), observed=[a, b]))
                violation = re.search(r"(未触发|未发生|没有(?:发生)?|触发了|发生了|出现过)"
                                      r".{0,6}?(?:超速|高度违规|速度违规)", part)
                if violation and sample[f"{feature}_known"] and not PHASE.search(part):
                    expected = not violation[1].startswith(("未", "没有"))
                    actual = bool(sample[feature])
                    status = agrees(expected == actual) if actual or sample[f"{feature}_complete"] else "unknown"
                    assertions.append(statement("observed_rule_violation", part, status,
                                                region=regions[0], observations=len(sample[feature])))
    return assertions


def summarize_options(options):
    """Report uniqueness flags, never choose an official answer."""
    counts = [Counter(a["status"] for a in option["assertions"]) for option in options]
    bad = [count["contradicted"] for count in counts]
    known = [count["supported"] + count["contradicted"] for count in counts]
    return dict(
        zero_contradictions=bad.count(0),
        unique_zero=bad.count(0) == 1,
        unique_minimum=bad.count(min(bad)) == 1,
        all_options_checked=all(known),
        all_options_resolved=all(known) and not any(c["unknown"] for c in counts),
    )


def differing_positions(parts):
    if len({len(clauses) for clauses in parts}) != 1:
        return None
    return sum(len(set(column)) > 1 for column in zip(*parts))


def audit_question(question, comparisons, policy=BoundaryPolicy.UNRESOLVED):
    stem, options = split_options(question.instruction)
    points = question.trajectory.sorted_observations
    times = [p.offset_seconds for p in points]
    kind = question.kind
    if question.kind == "region":
        views = region_views(question, policy)
        kind = "region_rule" if "[区域规则]" in stem else "region_event"
    output = []
    for letter, text in options.items():
        clauses = [c.strip() for c in re.split(r"[；;。\n]+", text) if c.strip()]
        assertions = []
        if kind == "segment":
            for clause in clauses:
                assertions.extend(segment_assertions(question, clause, times, points, comparisons))
        elif kind == "region_rule":
            assertions.extend(limit_assertions(stem, text, views, points))
        else:
            assertions.extend(event_assertions(question, stem, text, views, times))
        for clause in clauses:
            semantic = {
                "phase_terms": PHASE.findall(clause), "hedges": HEDGE.findall(clause),
                "sequence_markers": SEQUENCE.findall(clause), "directions": DIRECTION.findall(clause),
            }
            if any(semantic.values()):
                assertions.append(statement("semantic_expression", clause, **semantic))
            elif kind == "region_rule" and not any(a["claim"] == clause for a in assertions):
                assertions.append(statement("rule_clause", clause))
        if not assertions:
            assertions = [statement("unparsed", text)]
        output.append({"option": letter, "clauses": clauses, "assertions": assertions,
                       "counts": dict(Counter(a["status"] for a in assertions))})
    semicolons = [[c.strip() for c in re.split(r"[；;]", text) if c.strip()] for text in options.values()]
    return {"sample_id": question.identifier, "kind": kind, "options": output,
            "different_clause_positions": differing_positions([o["clauses"] for o in output]),
            "different_semicolon_positions": differing_positions(semicolons),
            **summarize_options(output)}


def summarize_ratios(comparisons):
    result = {}
    for group, samples in {
        "all": comparisons,
        "printed_mps": [x for x in comparisons if not x["declares_kmh"]],
        "printed_kmh": [x for x in comparisons if x["declares_kmh"]],
        "anchored_point": [x for x in comparisons if x["statistic"] == "anchored_point"],
        "window_min_max": [x for x in comparisons if x["statistic"] == "window_min_max"],
    }.items():
        ratios = [x["ratio"] for x in samples]
        result[group] = {
            "count": len(ratios), "median": median(ratios) if ratios else None,
            "near_1": sum(abs(x - 1) <= 0.1 for x in ratios),
            "near_3_6": sum(abs(x - 3.6) <= 0.36 for x in ratios),
        }
    return result
