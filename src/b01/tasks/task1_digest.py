"""Pure task-one prompt digest from the release instruction and observations (@req REQ-52)."""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, replace
from datetime import timedelta
from itertools import pairwise
from math import ceil

from b01.models.llm_client import SYSTEM_PROMPT
from b01.tools.event_coverage import recover_events
from b01.tools.event_timeline import EventTimeline, STRONG_CONFIDENCE
from b01.tools.events import detect_events
from b01.tools.geometry import BoundaryPolicy, region_observation_facts
from b01.tools.kinematics import RegionClip, Span, TrackSeries

TARGET_TOKENS = 1200
HEIGHT_RESOLUTION_M = 5.0
NUMBER = r"-?\d+(?:\.\d+)?"
CHOICE_MARKER = re.compile(r"(?m)^[ \t]*([A-D])[.．、:：)]\s*")
CLOCK = re.compile(r"(?:(\d{1,2})日)?(\d{1,2})时(\d{1,2})分(\d{1,2}(?:\.\d+)?)秒")
RELATIVE = re.compile(rf"相对(?:时刻|时间)?\s*({NUMBER})(?:\s*(?:至|到|[-–])\s*({NUMBER}))?\s*秒")
REGION_NAME = re.compile(r"区域\s*([a-zA-Z])", re.IGNORECASE)
TOKEN_PART = re.compile(r"[0-9]+|[A-Za-z]+|[^\s]")
PHASE_SHORT = {
    "ground": "停放", "taxi": "滑行", "takeoff": "起飞", "enroute_climb": "航路爬升", "cruise": "巡航",
    "enroute_descent": "航路下降", "approach": "进近", "landing": "着陆", "orbit": "盘旋",
    "racetrack": "跑道形", "figure_eight": "8字形", "height_hold": "高度保持", "height_up": "高度上升",
    "height_down": "高度下降", "height_stair_up": "阶梯上升", "height_stair_down": "阶梯下降",
    "height_fluctuation": "高度波动", "speed_hold": "稳速", "accelerate": "加速",
    "decelerate": "减速", "speed_fluctuation": "速度波动",
}
ASSERTION_TARGET_TOKENS = 7000
ASSERTION_STATUS = {"supported": "支持", "contradicted": "矛盾", "unknown": "未知"}
UNKNOWN_REASON = {
    "no_time_anchor": "无时间锚点", "phase_not_detected": "未检出该阶段",
    "low_confidence": "证据置信度低", "sample_gap": "采样缺口",
}
ASSERTION_UNITS = {
    "height": "m", "speed": "m/s", "distance": "m", "height_rate": "m/s",
    "duration": "秒", "heading": "°", "compass_direction": "°", "turn_direction": "°",
    "sample_dwell_bounds": "秒", "sample_enter_time": "秒", "sample_leave_time": "秒",
}


@dataclass(frozen=True, slots=True)
class Task1Digest:
    stem: str
    options: tuple[tuple[str, str], ...]
    observations: tuple[str, ...]
    timeline: tuple[str, ...]
    text: str
    estimated_input_tokens: int
    target_tokens: int
    omitted_fact_rows: int
    omitted_events: int

    @property
    def over_target(self):
        return self.estimated_input_tokens > self.target_tokens


def split_choices(instruction):
    rows = list(CHOICE_MARKER.finditer(instruction))
    if [m[1] for m in rows] != list("ABCD"):
        raise ValueError("task-one input must contain four explicit A–D options")
    bounds = [m.start() for m in rows[1:]] + [len(instruction)]
    options = tuple((m[1], instruction[m.end():end].strip()) for m, end in zip(rows, bounds))
    if any(not choice for _, choice in options) or not instruction[:rows[0].start()].strip():
        raise ValueError("task-one question and options must be nonempty")
    return instruction[:rows[0].start()].strip(), options


def estimate_tokens(text):
    """A model-neutral proxy. Endpoint usage is needed for actual Qwen token counts."""
    count = 0
    for token in TOKEN_PART.findall(text):
        if token.isascii() and token.isalpha():
            count += ceil(len(token) / 4)
        elif token.isascii() and token.isdigit():
            count += ceil(len(token) / 3)
        else:
            count += 1
    return count


def _num(value, digits=1):
    if value is None:
        return "?"
    return f"{value:.{digits}f}".rstrip("0").rstrip(".") if digits else str(round(value))


def _range(values, digits=1):
    return "/".join(_num(v, digits) for v in values) if values else "?"


def _span(span):
    return f"{_num(span.start)}–{_num(span.end)}"


def _areas(text):
    return {match[1].lower() for match in REGION_NAME.finditer(text)}


def _clock(match, start, window):
    midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
    tod = int(match[2]) * 3600 + int(match[3]) * 60 + float(match[4])
    start_offset = (start - midnight).total_seconds()
    choices = [day * 86400 + tod - start_offset for day in range(-1, int(window.end // 86400) + 3)
               if match[1] is None or (midnight + timedelta(days=day)).day == int(match[1])]
    return min(choices, key=lambda t: (max(window.start - t, t - window.end, 0), abs(t))) if choices else None


def _anchors(stem, options, start, span):
    # Union is canonical and independent of the order or letter assigned to each option.
    windows = set()
    for line in (stem, *(text for _, text in options)):
        clocks = [(m, _clock(m, start, span)) for m in CLOCK.finditer(line)]
        for _, t in clocks:
            if t is not None and span.start <= t <= span.end:
                windows.add(Span(t, t))
        for (left, lo), (right, hi) in pairwise(clocks):
            if (lo is not None and hi is not None and span.start <= lo < hi <= span.end
                    and re.fullmatch(r"\s*(?:至|到|[–—~-])\s*约?\s*", line[left.end():right.start()])):
                windows.add(Span(lo, hi))
    # Explicit intervals are usually more informative than repeated endpoints.
    return sorted(windows, key=lambda s: (s.seconds == 0, s.start, s.end))


def _window_fact(track, span):
    fact = track.facts(span)
    if fact is None:
        return None
    timing = _span(span) if span.seconds else _num(span.start)
    if not span.seconds:
        sample = fact.first
        if sample.height is None and sample.speed is None and sample.heading is None:
            return None
        return f"{timing}:高{_num(sample.height,0)} 速{_num(sample.speed)} 航向{_num(sample.heading,0)}"
    # Sample extrema remain useful when a gap makes the continuous window unsupported.
    pts = track.window(span)
    measured = {field: [getattr(p, field) for p in pts if getattr(p, field) is not None]
                for field in ("height", "speed")}
    ranges = []
    for field, label, digits in (("height", "高", 0), ("speed", "速", 1)):
        continuous = getattr(fact, f"{field}_range")
        sampled = measured[field]
        extrema = continuous or ((min(sampled), max(sampled)) if sampled else None)
        ranges.append(f"{'观' if extrema and continuous is None else ''}{label}{_range(extrema, digits)}")
    speed_ends = (fact.first.speed, fact.last.speed)
    change = (f" 速始末{_range(speed_ends)}" if None not in speed_ends
              and abs(speed_ends[0] - speed_ends[1]) >= 3 else "")
    return (f"{timing}:{' '.join(ranges)}{change} "
            f"距{_num(fact.distance / 1000 if fact.distance is not None else None,2)}km "
            f"方向{_num(fact.course,0)} 转{_num(fact.turn,0)} 升降率{_num(fact.height_rate,2)}")


def _visit_extrema(track, visits):
    cells = [p for visit in visits for p in track.window(visit)]
    info = []
    for name, label, digits in (("speed", "速", 1), ("height", "高", 0)):
        values = [(getattr(p, name), p.t) for p in cells if getattr(p, name) is not None]
        if not values:
            continue
        a, b = min(t[0] for t in values), max(t[0] for t in values)
        extrema = []
        for value in (a, b):
            times = sorted({t for v, t in values if v == value})
            at = _num(times[0]) if len(times) == 1 else f"{_num(times[0])}…{_num(times[-1])}"
            extrema.append(f"{_num(value,digits)}@{at}")
        info.append(f"观{label}{'/'.join(extrema)}")
    return " ".join(info)


def _regional_facts(question, stem, track):
    active_names = _areas(stem.partition("[题目内容]")[2] or stem)
    given = RELATIVE.search(stem)
    scope = track.span if given is None else Span(float(given[1]), float(given[2] or given[1]))
    core = f"区域核验窗{_span(scope)}。"
    key_facts, details, focus = [], [], []
    order = []
    for index, region in enumerate(question.regions):
        name = region.identifier.lower().removeprefix("区域").strip()
        if active_names and name not in active_names:
            continue
        clip = RegionClip(region)
        if scope.seconds == 0:
            point = track.at(scope.start)
            state = "缺测" if point.xy is None else ("内" if clip.contains(point.xy) else "外/边界")
            core += f"{name}={state}；"
            focus.append(scope)
            continue
        visits = clip.visits(track)
        enters = [v.start for v in visits if scope.start < v.start <= scope.end
                  and clip.crossing_bracket(track, v.start, True)]
        exits = [v.end for v in visits if scope.start < v.end <= scope.end
                 and clip.crossing_bracket(track, v.end, False)]
        order.extend((t, index, name) for t in enters)
        inside = [part for v in visits if (part := v.intersection(scope))]
        section = track.window(scope)
        incomplete = (not section or any(p.xy is None for p in section)
                      or any(b.t - a.t > track.max_gap for a, b in pairwise(section)))
        core += f"{name}:进{len(enters)}离{len(exits)}停{_num(sum(v.seconds for v in inside))}" + (
            "(有缺口)" if incomplete else "") + "；"
        if inside:
            focus.extend(inside)
            key_facts.append(f"{name} 进 " + ",".join(_num(t) for t in enters)
                             + " 离 " + ",".join(_num(t) for t in exits))
            details.append(f"{name} 停留段 " + ",".join(_span(v) for v in inside))

        rules = re.search(rf"区域\s*{re.escape(name)}\s*[:：]([^区\[]*)", stem, re.IGNORECASE)
        if rules:
            if observed := _visit_extrema(track, inside):
                key_facts.append(f"{name} {observed}")
            speed = re.search(rf"速度不得超过\s*({NUMBER})", rules[1])
            height = re.search(rf"高度须在\s*({NUMBER})\s*至\s*({NUMBER})", rules[1])
            thresholds = []
            if speed:
                thresholds.append(("超速", "speed", float(speed[1]) + 1e-7, None))
            if height:
                thresholds.extend((("低高", "height", None, float(height[1]) - 1e-7),
                                   ("超高", "height", float(height[2]) + 1e-7, None)))
            for label, field, low, high in thresholds:
                portions = [part for span in track.band_intervals(field, low, high)
                            for visit in inside if (part := span.intersection(visit))]
                if portions:
                    key_facts.append(f"{name}{label} " + ",".join(_span(v) for v in portions))
            for visit in inside:
                detail = _window_fact(track, visit)
                if detail:
                    details.append(f"{name} {detail}")
    if order:
        key_facts.insert(0, "进入顺序 " + "→".join(name for _, _, name in sorted(order)))
    return core, key_facts + details, focus or [scope]


def _timeline_items(track, stem, focus):
    base = detect_events(track)
    timeline = EventTimeline(track, base, recover_events(track, base, HEIGHT_RESOLUTION_M))
    rows = []
    altitude_only = bool(re.search(r"高度层|垂直方向|高度变化", stem))
    speed_only = bool(re.search(r"速度层|速度变化|速度调节", stem))
    for label, events in timeline.by_label.items():
        strong = [e for e in events if e.confidence >= STRONG_CONFIDENCE]
        selected = strong or list(events)
        retained = []
        for event in sorted(selected, key=lambda e: (-e.span.seconds, e.span.start)):
            if any(old.span.start <= event.span.start and event.span.end <= old.span.end for old in retained):
                continue
            retained.append(event)
        priority = (0 if (altitude_only and label.startswith("height_")) or
                    (speed_only and label in {"speed_hold", "accelerate", "decelerate", "speed_fluctuation"})
                    else 1 if label in {"takeoff", "landing", "cruise", "enroute_climb", "enroute_descent",
                                       "approach", "orbit", "racetrack", "figure_eight", "taxi", "ground"} else 2)
        for index, event in enumerate(retained):
            text = f"{_span(event.span)} {PHASE_SHORT[label]}{'高' if event.confidence >= STRONG_CONFIDENCE else '低'}"
            if label in {"orbit", "racetrack", "figure_eight"}:
                fact = track.facts(event.span)
                if fact is not None and fact.turn is not None:
                    text += f" 转{_num(fact.turn,0)}"
            relevant = any(event.span.intersection(s) or s.seconds == 0 and
                           event.span.start <= s.start <= event.span.end for s in focus)
            rows.append((priority, index, event.span.start, event.span.end, text, relevant))
    return sorted(rows, key=lambda item: (bool(focus) and not item[5], *item[:5]))


def _render(stem, options, header, facts, events):
    return "\n".join((stem, header, *facts, "阶段: " + ("；".join(events) if events else "无可用候选"),
                      *(f"{letter}. {text}" for letter, text in options)))


def build_digest(question, *, max_tokens=TARGET_TOKENS):
    """Build the same digest for the same question without using prior answer or audit outputs."""
    if question.kind not in {"segment", "region"} or question.trajectory is None or max_tokens <= 0:
        raise ValueError("a task-one question and positive prompt budget are required")
    stem, options = split_choices(question.instruction)
    track = TrackSeries.from_trajectory(question.trajectory)
    heights = [p.height for p in track.samples if p.height is not None]
    speeds = [p.speed for p in track.samples if p.speed is not None]
    gap = max((b.t - a.t for a, b in pairwise(track.samples)), default=0)
    whole = f"时长{_num(track.span.seconds)}；观测高{_range((min(heights),max(heights)) if heights else None,0)}"
    whole += f" 速{_range((min(speeds),max(speeds)) if speeds else None)}；最大采样间隔{_num(gap)}。"
    header = ("事实(起始UTC " + question.trajectory.start_time.isoformat() +
              "；相对秒,高m,速m/s,角°；正转=顺时针；?为未知；区间由相邻观测估计)")
    facts = [whole]
    extras = []
    focus = []
    if question.kind == "region":
        regions, extras, focus = _regional_facts(question, stem, track)
        facts.insert(0, regions)
    anchors = _anchors(stem, options, question.trajectory.start_time, track.span)
    if not anchors and track.span.seconds > 0:
        anchors = [Span(track.span.start + track.span.seconds * i / 4,
                        track.span.start + track.span.seconds * (i+1) / 4) for i in range(4)]
    extras += [value for span in anchors if (value := _window_fact(track, span))]
    events = _timeline_items(track, stem, focus)
    accepted = events[:1]

    def render():
        labels = [x[4] for x in sorted(accepted, key=lambda item: (item[2], item[3], item[4]))]
        text = _render(stem, options, header, facts, labels)
        return text, estimate_tokens(SYSTEM_PROMPT) + estimate_tokens(text) + 10, tuple(labels)

    initial_tokens = render()[1]
    # When the mandatory prompt exceeds the budget, retain some relevant facts alongside every option.
    working_budget = max_tokens if initial_tokens <= max_tokens else initial_tokens + min(350, max_tokens // 4)

    def append_if_fits(destination, value):
        destination.append(value)
        if render()[1] > working_budget:
            destination.pop()
            return False
        return True

    omitted_facts = omitted_events = 0
    for index in range(max(len(extras), len(events) - 1)):
        if index < len(extras) and not append_if_fits(facts, extras[index]):
            omitted_facts += 1
        if index + 1 < len(events) and not append_if_fits(accepted, events[index+1]):
            omitted_events += 1
    text, count, labels = render()
    return Task1Digest(stem, options, tuple(facts), labels, text, count, max_tokens, omitted_facts, omitted_events)


def _assertion_value(value, scope=None):
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        return _num(value, 3)
    if isinstance(value, dict):
        if {"start", "end"} <= value.keys():
            start, end = (_num(value[key], 3) for key in ("start", "end"))
            return start if start == end else f"{start}–{end}"
        if "phase" in value and "span" in value:
            return f"{value['phase']} {_assertion_value(value['span'])}"
        return "，".join(f"{key}={_assertion_value(cell)}" for key, cell in value.items()) or "空"
    if isinstance(value, (list, tuple)):
        if value and all(isinstance(cell, dict) and "phase" in cell for cell in value):
            if scope:
                window = Span(**scope)
                relevant = [cell for cell in value if Span(**cell["span"]).intersection(window)
                            or cell["span"]["start"] <= window.start <= cell["span"]["end"]]
                value = relevant or value
            # Compact repetitive phase candidates. Keep every assertion and its status.
            spans = "、".join(_assertion_value(cell) for cell in value[:3])
            return f"{spans}（共{len(value)}段）" if len(value) > 3 else spans
        return "[" + "、".join(_assertion_value(cell) for cell in value) + "]"
    return str(value) if value is not None else "未取得"


def _region_assertion_observations(question, stem):
    """Expose raw crossing brackets and computed violation windows for older P2 rows."""
    track = TrackSeries.from_trajectory(question.trajectory)
    given = RELATIVE.search(stem)
    window = track.span if given is None else Span(float(given[1]), float(given[2] or given[1]))
    _, rows, _ = _regional_facts(question, stem, track)
    violations = [row for row in rows if re.match(r"^[A-Za-z](?:超速|低高|超高) ", row)]
    crossings = {}
    for region in question.regions:
        name = "区域" + region.identifier.lower().removeprefix("区域").strip()
        facts = region_observation_facts(question.trajectory, region, window=None,
                                         boundary_policy=BoundaryPolicy.UNRESOLVED)
        for kind, direction in (("sample_no_enter", "outside_to_inside"), ("sample_no_leave", "inside_to_outside")):
            crossings[name, kind] = [[str(c.left_seconds), str(c.right_seconds)]
                                     for c in facts.state_changes if c.direction == direction
                                     and window.start <= c.left_seconds <= c.right_seconds <= window.end]
    return window, violations, crossings


def _assertion_line(number, fact, region_context, *, compact=False):
    kind, status = fact["kind"], fact["status"]
    scope = fact.get("scope")
    window, violations, crossings = region_context
    claim = _assertion_value(fact["claim"])
    if kind == "instant_membership":
        claim = "所在区域 " + claim
    elif kind == "sample_entry_order":
        claim = "进入顺序 " + claim
    if compact:
        claim = {"sample_entry_order": "选项的进入顺序", "sample_enter_time": "选项的进入时刻",
                 "sample_leave_time": "选项的离开时刻"}.get(kind, claim)
    value = fact.get("actual")
    if value is None:
        value = fact.get("observed")
    if value is not None:
        unit = ASSERTION_UNITS.get(kind, "")
        evidence = f"观测={_assertion_value(value, scope)}{unit}"
    elif fact.get("observed_brackets") is not None:
        evidence = f"采样跨界区间={_assertion_value(fact['observed_brackets'])}秒"
    elif kind in {"sample_no_enter", "sample_no_leave"} and fact.get("region") and status != "unknown":
        brackets = crossings.get((fact["region"], kind))
        evidence = f"采样跨界区间={_assertion_value(brackets)}秒" if brackets is not None else "观测未导出"
    elif kind == "observed_violation_order" and violations:
        evidence = "计算违规窗=" + "；".join(violations)
    else:
        evidence = "观测未取得" if status == "unknown" else "观测值未导出"
    if reason := fact.get("unknown_reason"):
        evidence += f"（{UNKNOWN_REASON[reason]}）"
    time = scope or fact.get("window") or fact.get("time") or fact.get("endpoint_offset")
    if compact and fact.get("window") is not None and window is not None:
        if list(map(float, fact["window"])) == [window.start, window.end]:
            time = None
    if time is None and window is not None and not compact:
        time = _span(window)
    region = fact.get("region", "")
    scope_text = f"{region} {('t=' + _assertion_value(time)) if time is not None else ''}".strip()
    return f"{number}【{ASSERTION_STATUS[status]}】{claim} | {scope_text + ' | ' if scope_text else ''}{evidence}"


def build_assertion_digest(question, evidence, *, option_order=None):
    """Align frozen verifier evidence with the verbatim options. The model still chooses."""
    common = build_digest(question)
    if evidence["sample_id"] != question.identifier:
        raise ValueError("task-one assertion evidence belongs to another question")
    options = {item["option"]: item["assertions"] for item in evidence["options"]}
    if len(evidence["options"]) != len(common.options) or options.keys() != dict(common.options).keys():
        raise ValueError("task-one assertion evidence must cover all four options")
    labels = tuple(label for label, _ in common.options)
    original = labels if option_order is None else tuple(option_order)
    if len(original) != len(labels) or set(original) != set(labels):
        raise ValueError("option order must be a permutation of the original labels")
    original_options = dict(common.options)
    label_map = dict(zip(labels, original, strict=True))
    common = replace(common, options=tuple((label, original_options[source]) for label, source in label_map.items()))
    evidence_by_label = {label: options[source] for label, source in label_map.items()}
    region_context = (_region_assertion_observations(question, common.stem)
                      if question.regions else (None, [], {}))
    def render(compact, deduplicate=False):
        lines = [common.stem, "逐项断言核验（t为相对秒，单位见各行；所有选项均可选）"]
        if compact:
            lines.append("简写断言的具体时刻、顺序见本选项原文；未单列t的区域断言沿用题干窗口。")
        for label, text in common.options:
            lines.append(f"{label}. {text}")
            lines.extend(_assertion_line(f"{label}{index}", fact, region_context, compact=compact)
                         for index, fact in enumerate(evidence_by_label[label], 1))
        if deduplicate:
            fields = [line.rsplit(" | ", 1)[-1] for line in lines
                      if re.match(r"^[A-D]\d+【", line) and " | " in line]
            shared = {field: f"V{index}" for index, (field, count) in enumerate(Counter(fields).items(), 1)
                      if len(field) >= 20 and count >= 2}
            for index, line in enumerate(lines):
                if re.match(r"^[A-D]\d+【", line) and " | " in line:
                    claim, value = line.rsplit(" | ", 1)
                    if value in shared:
                        lines[index] = f"{claim} | {shared[value]}"
            lines.extend(("共用观测值（V编号对应计算值）", *(f"{alias}={field}" for field, alias in shared.items())))
        lines.extend(("公共观测（起始UTC " + question.trajectory.start_time.isoformat() +
                      "；相对秒；高m；速m/s；角°；正转为顺时针；高和速范围按最小/最大列出）",
                      *common.observations, "阶段候选: " + ("；".join(common.timeline) or "无可用候选")))
        lines.append("上表各项矛盾条数：" + " ".join(
            f"{label}={sum(fact['status'] == 'contradicted' for fact in evidence_by_label[label])}"
            for label, _ in common.options))
        digest = "\n".join(lines)
        return replace(common, text=digest, estimated_input_tokens=estimate_tokens(SYSTEM_PROMPT) + estimate_tokens(digest) + 10,
                       target_tokens=ASSERTION_TARGET_TOKENS)

    digest = render(compact=False)
    if digest.over_target:
        digest = render(compact=True)
        if digest.over_target:
            digest = render(compact=True, deduplicate=True)
    return digest
