"""Extract and match P1 assertions without selecting a contest answer (@req REQ-15)."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from decimal import Decimal
from itertools import pairwise
from math import atan2, cos, degrees, radians, sin
from statistics import median

from b01.tools.events import detect_events
from b01.tools.geometry import BoundaryPolicy
from b01.tools.kinematics import RegionClip, Span, TrackSeries, signed_angle
from p0_task1 import (AREA, CLOCK, NUMBER, area_ids, clock_offset, event_assertions, infer_window,
                       limit_assertions, region_views, split_options, summarize_options)

UNIT = (
    r"km\s*/\s*h|kph|千米(?:每|/)小时|公里(?:每|/)小时|"
    r"m\s*/\s*s|米(?:每|/)秒|米(?:每|/)分(?:钟)?|"
    r"千米|公里|km|米|m(?![a-z/])|°|度|小时|分钟|秒"
)
NUMERIC = re.compile(
    rf"(?<![\d.])(?P<a>{NUMBER})(?:\s*(?:至|到|[-–~～—])\s*约?\s*(?P<b>{NUMBER}))?"
    rf"\s*(?P<unit>{UNIT})", re.IGNORECASE,
)
RELATIVE_WINDOW = re.compile(rf"相对(?:时刻|时间)?\s*({NUMBER})(?:\s*(?:至|到|[-–])\s*({NUMBER}))?\s*秒")
APPROX = re.compile(r"约|左右|大致|大约|近似|附近|上下")
DIRECTIONS = {"北": 0, "东北": 45, "东": 90, "东南": 135, "南": 180, "西南": 225, "西": 270, "西北": 315}
DIRECTION = re.compile(r"(?:朝向|朝|向|沿)\s*正?(东北|东南|西南|西北|北|东|南|西)(?!偏)")
TURN = re.compile(r"逆时针|顺时针|右转|左转|右向|左向")
PHASES = {
    "停放": "ground", "静止": "ground", "滑行": "taxi", "滑跑": "taxi", "起飞": "takeoff", "离地": "takeoff",
    "航路爬升": "enroute_climb", "爬升": "height_up", "上升": "height_up", "航路巡航": "cruise",
    "巡航保持": "height_hold", "巡航": "cruise", "航路下降": "enroute_descent",
    "缓降": "height_down", "下降": "height_down", "进近": "approach", "着陆": "landing", "接地": "landing",
    "盘旋绕飞": "orbit", "盘旋机动": "orbit", "盘旋": "orbit", "跑道形机动": "racetrack",
    "跑道巡逻": "racetrack", "跑道形": "racetrack", "8字形机动": "figure_eight",
    "8字形": "figure_eight", "八字绕飞": "figure_eight", "八字形": "figure_eight",
    "平飞": "height_hold", "定高": "height_hold", "高度保持稳定": "height_hold",
    "高度保持": "height_hold", "高度稳定": "height_hold", "高度周期波动": "height_fluctuation",
    "高度上下波动": "height_fluctuation", "阶梯型上升": "height_stair_up",
    "阶梯型下降": "height_stair_down", "阶梯下降": "height_stair_down", "阶梯上升": "height_stair_up",
    "速度周期波动": "speed_fluctuation", "速度反复波动": "speed_fluctuation",
    "速度波动": "speed_fluctuation", "速度保持": "speed_hold", "速度稳定": "speed_hold", "定速": "speed_hold",
    "速度上升": "accelerate", "速度下降": "decelerate", "加速": "accelerate", "减速": "decelerate",
    "往返巡航": None, "平行往返扫掠": None, "直线飞行": None, "其他复杂机动": None,
    "阶梯型加速": None, "阶梯型减速": None,
}
PHASE = re.compile("|".join(sorted(PHASES, key=len, reverse=True)))
SEQUENCE = re.compile(r"随后|接着|最后|然后|之后|之前|直接转为|先于|早于|晚于|→|—|阶段\s*\d+")
TRANSITION = re.compile(r"随后|接着|最后|然后|进入下一|而后|之后转入")
EXCLUSIVE_AXES = (
    {"height_up", "height_down", "height_hold"}, {"accelerate", "decelerate", "speed_hold"},
    {"enroute_climb", "enroute_descent"}, {"orbit", "racetrack", "figure_eight"},
)


@dataclass(frozen=True)
class Anchor:
    first: int
    last: int
    span: Span


@dataclass(frozen=True)
class Assertion:
    kind: str
    claim: str
    status: str = "unknown"
    scope: Span | None = None
    actual: object = None
    detail: object = None


def _status(condition):
    return "supported" if condition else "contradicted"


def anchors_for(text, start, span):
    clocks = [(m, clock_offset(m, start, Decimal(str(span.end)))) for m in CLOCK.finditer(text)]
    anchors = []
    index = 0
    while index < len(clocks):
        match, time = clocks[index]
        index += 1
        if time is None:
            continue
        if index < len(clocks):
            second, end = clocks[index]
            between = text[match.end():second.start()]
            if end is not None and re.fullmatch(r"\s*(?:至|到|[-–—~～])\s*约?\s*", between):
                end = float(end)
                if end < float(time) and match[1] is None and second[1] is None:
                    end += 86400
                anchors.append(Anchor(match.start(), second.end(), Span(float(time), end)))
                index += 1
                continue
        anchors.append(Anchor(match.start(), match.end(), Span(float(time), float(time))))
    for match in RELATIVE_WINDOW.finditer(text):
        anchors.append(Anchor(match.start(), match.end(), Span(float(match[1]), float(match[2] or match[1]))))
    return sorted(anchors, key=lambda anchor: anchor.first)


def local_scope(text, match, anchors, default):
    previous = [a for a in anchors if a.last <= match.start()]
    if previous:
        anchor = previous[-1]
        bridge = text[anchor.last:match.start()]
        if not TRANSITION.search(bridge):
            return anchor.span
    for anchor in anchors:
        if match.end() <= anchor.first <= match.end() + 10:
            between = text[match.end():anchor.first]
            if re.fullmatch(r"\s*(?:发生|出现在|在|于|约|大约|附近|\s)*", between):
                return anchor.span
    if re.match(r"\s*(?:该段|这段|期间|其间|其中)", text) and not TRANSITION.search(text[:match.start()]):
        return default
    return None


def _read_unit(unit, prefix):
    unit = re.sub(r"\s+", "", unit.lower())
    if unit in {"千米", "公里", "km"}:
        return "distance", 1000
    if unit in {"°", "度"}:
        return "heading", 1
    if unit in {"小时", "分钟", "秒"}:
        return "duration", {"小时": 3600, "分钟": 60, "秒": 1}[unit]
    if unit in {"米", "m"}:
        distance = ("距离" in prefix or re.search(r"飞行|移动|位移|滑行|折返|行进", prefix)
                    and not re.search(r"高度|海拔|爬升|下降|平飞|降至|升至", prefix))
        return ("distance" if distance else "height"), 1
    if ("米/分" in unit or "米每分" in unit
            or re.search(r"(?:爬升|下降|上升|下沉|升降|垂直速)(?:速)?率", prefix)):
        return "height_rate", (1 / 60 if "分" in unit else 1)
    return "speed", (1 / 3.6 if any(x in unit for x in ("km/h", "kph", "每小时", "/小时")) else 1)


def _circular_heading(points):
    headings = [p.heading for p in points]
    if not headings or None in headings:
        return None
    x = sum(cos(radians(a)) for a in headings)
    y = sum(sin(radians(a)) for a in headings)
    return degrees(atan2(y, x)) % 360 if x * x + y * y >= len(headings) ** 2 / 4 else None


def _values_at(track, facts, kind, prefix, suffix, is_range):
    if kind == "duration":
        return [facts.span.seconds] if facts.span.seconds > 0 else None
    if kind == "distance":
        return [facts.distance] if facts.distance is not None else None
    if kind == "heading":
        heading = _circular_heading(track.window(facts.span))
        return [heading] if heading is not None else None
    if kind == "height_rate":
        return [facts.height_rate] if facts.height_rate is not None else None
    value_range = getattr(facts, f"{kind}_range")
    if value_range is None:
        return None
    if is_range:
        return list(value_range)
    if re.search(r"极大|最大|最高|峰值", prefix):
        return [value_range[1]]
    if re.search(r"极小|最小|最低|谷值", prefix):
        return [value_range[0]]
    if re.search(r"(?:由|从|以)\s*约?\s*$", prefix) and not re.search(r"至\s*约?\s*$", prefix):
        return [getattr(facts.first, kind)]
    if re.search(r"(?:升|降|增|减|达到|达|降落)?(?:到|至)\s*约?\s*$", prefix):
        return [getattr(facts.last, kind)]
    if facts.span.seconds == 0 or re.search(r"保持|稳定|均为|始终|平飞|巡航|平均", prefix + suffix):
        return [getattr(facts, f"{kind}_median")]
    return None


def compare_values(kind, numbers, actual, scale, approximate, tolerance, bound=None, rounding=0):
    alternatives = (("m/s", 1.0), ("km/h", 1 / 3.6)) if kind == "speed" else (("printed", scale),)
    checks = []
    for unit, conversion in alternatives:
        expected = sorted(value * conversion for value in numbers)
        if not actual or None in actual or len(expected) != len(actual):
            checks.append({"unit": unit, "normalized": expected, "abs_errors": None, "mean_abs_error": None})
            continue
        errors = [abs(signed_angle(x - y)) if kind == "heading" else abs(x - y)
                  for x, y in zip(expected, actual)]
        limit = [max(rounding * conversion, tolerance[kind]["abs"],
                     abs(x) * tolerance[kind]["rel"] if approximate else 0) for x in expected]
        if bound == "within_band":
            violations = [max(0.0, expected[0] - actual[0]), max(0.0, actual[1] - expected[1])]
            verdict = all(x <= margin for x, margin in zip(violations, limit))
            normalized_error = sum(violations) / len(violations)
        elif bound == "at_most":
            verdict = all(y <= x + margin for x, y, margin in zip(expected, actual, limit))
        elif bound == "at_least":
            verdict = all(y >= x - margin for x, y, margin in zip(expected, actual, limit))
        else:
            verdict = all(error <= margin for error, margin in zip(errors, limit))
        if bound != "within_band":
            normalized_error = sum(errors) / len(errors)
        checks.append({"unit": unit, "normalized": expected, "abs_errors": errors,
                       "mean_abs_error": sum(errors) / len(errors), "comparison_error": normalized_error,
                       "tolerances": limit, "satisfies": verdict})
    known = [check for check in checks if check["abs_errors"] is not None]
    selected = min(known, key=lambda item: (item["comparison_error"], item["mean_abs_error"],
                    item["unit"] != ("km/h" if scale != 1 else "m/s"))) if known else None
    return (_status(selected["satisfies"]) if selected else "unknown",
            {"alternatives": checks, "selected_interpretation": selected["unit"] if selected else None,
             "approximate": approximate, "comparison": bound or "close"})


def explicit_scope(text, match, local, inherited):
    if local is not None:
        return local
    if re.search(r"全(?:程|航迹|轨迹)|整段|从头至尾", text[:match.start()]):
        return inherited
    if re.search(r"(?:起始|起点|记录开始)(?:时|处)?", text[:match.start()]) and not TRANSITION.search(text[:match.start()]):
        return Span(inherited.start, inherited.start)
    if re.search(r"终点(?:处|时)?|末端(?:时|处)?", text[:match.start()]):
        return Span(inherited.end, inherited.end)
    return None


def numerical_assertions(text, track, anchors, previous, tolerance):
    results = []
    clock_tokens = [m.span() for m in CLOCK.finditer(text)] + [
        m.span() for m in RELATIVE_WINDOW.finditer(text)]
    for match in NUMERIC.finditer(text):
        if any(lo <= match.start() < hi or lo < match.end() <= hi for lo, hi in clock_tokens):
            continue
        prefix = text[max(0, match.start() - 28):match.start()]
        suffix = text[match.end():match.end() + 20]
        kind, scale = _read_unit(match["unit"], prefix)
        if kind == "duration" and re.search(r"第|后|前", prefix[-2:]) and not APPROX.search(prefix[-5:]):
            # Offsets from other events are recorded by sequence and event-window assertions.
            continue
        local = local_scope(text, match, anchors, previous)
        scope = explicit_scope(text, match, local, track.span)
        facts = track.facts(scope) if scope is not None else None
        tokens = [match["a"]] + ([match["b"]] if match["b"] else [])
        numbers = [float(x) for x in tokens]
        if kind == "height_rate" and re.search(r"下降|下沉", prefix):
            numbers = [-abs(x) for x in numbers]
        rounding = max(0.5 * 10 ** -len(x.partition(".")[2]) for x in tokens)
        approximate = bool(APPROX.search(prefix[-4:] + suffix[:4]))
        actual = _values_at(track, facts, kind, prefix, suffix, len(numbers) > 1) if facts else None
        bound = None
        if len(numbers) == 1 and kind in {"speed", "height"} and facts:
            if re.search(r"不高于|不超过|低于|至多|上限", prefix[-9:]) or suffix.startswith("以下"):
                bound = "at_most"
                limits = getattr(facts, f"{kind}_range")
                actual = [limits[1]] if limits else None
            elif re.search(r"不低于|不少于|高于|至少", prefix[-9:]) or suffix.startswith("以上"):
                bound = "at_least"
                limits = getattr(facts, f"{kind}_range")
                actual = [limits[0]] if limits else None
        elif len(numbers) == 2 and kind in {"speed", "height"} and (
                re.search(r"(?:处于|保持在|以|在|介于|落在)\s*约?\s*$", prefix)
                or re.match(r"(?:之间|之内|范围内|间)", suffix)):
            bound = "within_band"
        status, detail = compare_values(kind, numbers, actual, scale, approximate, tolerance, bound, rounding)
        results.append(Assertion(kind, match[0], status, scope, actual, detail))
    return results


def phase_assertion(phrase, label, scope, events, track):
    candidates = events.get(label, ())
    actual = [asdict(span) for span in candidates]
    if scope is None or not track.window(scope):
        return Assertion("phase", phrase, actual=actual, detail=label)
    if scope.seconds == 0:
        matches = any(span.start <= scope.start <= span.end for span in candidates)
    else:
        matches = any((shared := span.intersection(scope)) and shared.seconds >= scope.seconds / 2
                      for span in candidates)
    status = "supported" if matches else "unknown"
    for axis in EXCLUSIVE_AXES:
        if not matches and label in axis:
            conflicts = [span for other in axis - {label} for span in events.get(other, ())]
            if any(span.start <= scope.start and span.end >= scope.end for span in conflicts):
                status = "contradicted"
    return Assertion("phase", phrase, status, scope, actual, label)


def ordered_sequence(labels, events):
    previous_end = float("-inf")
    chosen = []
    for label in labels:
        candidates = [span for span in events.get(label, ()) if span.start >= previous_end - 1e-7]
        if not candidates:
            return None
        candidate = min(candidates, key=lambda e: e.end)
        chosen.append(candidate)
        previous_end = candidate.end
    return chosen


def _angular_evidence(text, track, anchors, previous, tolerance, events):
    results = []
    for match in DIRECTION.finditer(text):
        scope = local_scope(text, match, anchors, previous)
        facts = track.facts(scope) if scope is not None else None
        actual = facts.course if facts else None
        limit = 22.5 + tolerance["heading"]["abs"]
        status = _status(abs(signed_angle(DIRECTIONS[match[1]] - actual)) <= limit) if actual is not None else "unknown"
        results.append(Assertion("compass_direction", match[0], status, scope, actual, {"half_sector_deg": limit}))
    for match in TURN.finditer(text):
        scope = local_scope(text, match, anchors, previous)
        scope_method = "printed_time"
        if scope is None and re.search(r"盘旋|闭合|成环|绕飞", text):
            relevant = set()
            for label in ("orbit", "racetrack", "figure_eight"):
                relevant.update(events.get(label, ()))
            if previous is not None and TRANSITION.search(text[:match.start()]):
                relevant = {span for span in relevant if span.end > previous.end}
            if len(relevant) == 1:
                scope = next(iter(relevant))
                scope_method = "unique_detected_maneuver"
        facts = track.facts(scope) if scope is not None else None
        actual = facts.turn if facts else None
        expected = -1 if match[0] in {"逆时针", "左转", "左向"} else 1
        status = _status(expected * actual > 0) if actual is not None and abs(actual) >= max(12, tolerance["heading"]["abs"]) else "unknown"
        results.append(Assertion("turn_direction", match[0], status, scope, actual,
                                 {"expected_sign": expected, "scope_method": scope_method if scope else None}))
    return results


def _region_context(question, track):
    regions = {"区域" + r.identifier.lower().removeprefix("区域").strip(): RegionClip(r) for r in question.regions}
    return regions, {name: polygon.visits(track) for name, polygon in regions.items()}


def _region_events(old, question, track, polygons, visits, window, tolerance, covered):
    result = dict(old)
    kind = result["kind"]
    result["method"] = "p1_piecewise_linear"
    if kind == "instant_membership":
        t = float(old["time"])
        point = track.at(t)
        if point.xy is None:
            return result
        names = set(old["observed"]) | set(old["unresolved"])
        observed = sorted(name for name in names if polygons[name].contains(point.xy))
        exact_time = old.get("printed_time")
        adequate_time = exact_time is None or abs(float(exact_time) - t) <= 0.051
        result.update(status=_status(adequate_time and set(old["claim"]) == set(observed)),
                      observed=observed, unresolved=[], interpolated_xy=point.xy)
        return result
    name = old.get("region")
    # Intervals can settle negatives only if positions cover the requested window.
    if not covered:
        return result
    if kind == "sample_entry_order":
        selected = set(area_ids(split_options(question.instruction)[0])) or set(visits)
        observed = [(span.start, i, region) for i, (region, spans) in enumerate(visits.items()) if region in selected
                    for span in spans if window.start < span.start <= window.end
                    and polygons[region].crossing_bracket(track, span.start, True)]
        actual = [entry[2] for entry in sorted(observed)]
        return {**result, "status": _status(old["claim"] == actual), "observed": actual}
    if name not in visits:
        return result
    spans = visits[name]
    enter = [s.start for s in spans if window.start < s.start <= window.end
             and polygons[name].crossing_bracket(track, s.start, True)]
    leave = [s.end for s in spans if window.start < s.end <= window.end
             and polygons[name].crossing_bracket(track, s.end, False)]
    overlaps = [piece for s in spans if (piece := s.intersection(window))]
    if kind == "observed_visit":
        expected = old["claim"].startswith(("到访", "有"))
        actual = bool(overlaps)
    elif kind == "sample_dwell_bounds":
        expected = float(re.search(NUMBER, old["claim"])[0])
        actual = sum(s.seconds for s in overlaps)
        error = max(0.11, tolerance["duration"]["abs"] * max(1, len(overlaps)))
        return {**result, "status": _status(abs(expected - actual) <= error),
                "observed": actual, "interpolation_time_tolerance_s": error}
    elif kind == "sample_entry_count":
        expected, actual = int(re.search(r"\d+", old["claim"])[0]), len(enter)
    elif kind in {"sample_no_enter", "sample_no_leave"}:
        expected, actual = 0, len(enter if kind.endswith("enter") else leave)
    elif kind in {"sample_enter_time", "sample_leave_time"}:
        actual = enter if kind == "sample_enter_time" else leave
        claims = old["claimed_offsets"]
        if any(x is None for x in claims):
            return result
        expected = sorted(map(float, claims))
        tol = max(0.11, tolerance["duration"]["abs"])
        return {**result, "status": _status(len(expected) == len(actual)
                and all(abs(a - b) <= tol for a, b in zip(expected, actual))), "observed": actual,
                "interpolation_time_tolerance_s": tol}
    else:
        return result
    return {**result, "status": _status(expected == actual), "observed": actual}


def _rule_evidence(stem, clause, track, visits, events, areas):
    if len(areas) != 1:
        return []
    area = areas[0]
    visit_spans = visits.get(area, ())
    visit_match = re.search(r"第\s*(\d+)\s*次访问", clause)
    if visit_match:
        ordinal = int(visit_match[1])
        visit_spans = visit_spans[ordinal-1:ordinal] if ordinal > 0 else ()
    block = re.search(rf"区域\s*{area[-1]}\s*[:：]([^区]*)", stem, re.IGNORECASE)
    if block is None:
        return []
    speed = re.search(rf"速度不得超过\s*({NUMBER})", block[1])
    height = re.search(rf"高度须在\s*({NUMBER})\s*至\s*({NUMBER})", block[1])
    qualifier = re.search(r"(?:第([一二三四五六七八九]|\d+)个)?.{0,4}?"
                          r"(超速|速度违规|高度违规)(?:违规)?区间的?(起始|开始|结束)时刻", clause)
    if qualifier is None or not visit_spans:
        return []
    bands = []
    if qualifier[2] in {"超速", "速度违规"} and speed:
        bands.extend(track.band_intervals("speed", float(speed[1]) + 1e-7, None))
    if qualifier[2] == "高度违规" and height:
        bands.extend(track.band_intervals("height", None, float(height[1]) - 1e-7))
        bands.extend(track.band_intervals("height", float(height[2]) + 1e-7, None))
    inside = sorted(piece for band in bands for visit in visit_spans if (piece := band.intersection(visit)))
    if not inside:
        return []
    token = qualifier[1]
    ordinals = "一二三四五六七八九"
    ordinal = (ordinals.index(token) + 1 if token in ordinals else int(token)) if token else None
    if ordinal is not None:
        inside = inside[ordinal-1:ordinal] if ordinal > 0 else []
    textual_clock = re.search(rf"(?:起始|开始|结束)时刻为\s*({NUMBER})\s*秒", clause)
    times = [s.end if qualifier[3] == "结束" else s.start for s in inside]
    if textual_clock:
        t = float(textual_clock[1])
        times = [candidate for candidate in times if abs(candidate - t) <= 0.11]
    if len(times) != 1:
        return [Assertion("rule_boundary_phase", qualifier[0], actual=times)]
    names = [PHASES[m[0]] for m in PHASE.finditer(clause[qualifier.end():]) if PHASES[m[0]] is not None]
    point = Span(times[0], times[0])
    return [phase_assertion(clause, label, point, events, track) for label in names]


def analyze_question(question, tolerance):
    stem, options = split_options(question.instruction)
    track = TrackSeries.from_trajectory(question.trajectory)
    source_times = [p.offset_seconds for p in question.trajectory.sorted_observations]
    kind = question.kind
    if kind == "region":
        kind = "region_rule" if "[区域规则]" in stem else "region_event"
    requested = {PHASES[m[0]] for value in options.values() for m in PHASE.finditer(value)
                 if PHASES[m[0]] is not None}
    events = detect_events(track, requested) if requested else {}
    polygons, visits = _region_context(question, track) if question.regions else ({}, {})
    p0_views = region_views(question, BoundaryPolicy.UNRESOLVED) if question.regions else {}
    if kind == "region_event":
        lo, hi, _ = infer_window(stem, source_times)
        window = Span(float(lo), float(hi))
        path = track.window(window)
        covered = bool(path) and all(p.xy is not None for p in path) and all(
            b.t - a.t <= track.max_gap for a, b in pairwise(path))
    output = []
    for letter, option in options.items():
        records = []
        clauses = [x.strip() for x in re.split(r"[；;。\n]+", option) if x.strip()]
        if kind == "region_event":
            records += [_region_events(a, question, track, polygons, visits, window, tolerance, covered)
                        for a in event_assertions(question, stem, option, p0_views, source_times)]
        if kind == "region_rule":
            records += limit_assertions(stem, option, p0_views, question.trajectory.observations)
        previous = None
        for clause in clauses:
            if kind == "region_event":
                continue
            anchors = anchors_for(clause, question.trajectory.start_time, track.span)
            assertions = [Assertion("time_window" if anchor.span.seconds else "time_point",
                           clause[anchor.first:anchor.last],
                           _status(track.span.start - 0.1 <= anchor.span.start <= anchor.span.end <= track.span.end + 0.1),
                           anchor.span, asdict(track.span)) for anchor in anchors]
            assertions += numerical_assertions(clause, track, anchors, previous, tolerance)
            assertions += _angular_evidence(clause, track, anchors, previous, tolerance, events)
            named = [(m, PHASES[m[0]]) for m in PHASE.finditer(clause)]
            if kind == "region_rule":
                areas = list(dict.fromkeys(area_ids(clause)))
                local_events = events if not areas else {
                    label: [shared for span in spans for area in areas for visit in visits.get(area, ())
                            if (shared := span.intersection(visit))]
                    for label, spans in events.items()}
                assertions += _rule_evidence(stem, clause, track, visits, local_events, areas)
            else:
                local_events = events
            for match, label in named:
                scope = local_scope(clause, match, anchors, previous)
                record = phase_assertion(match[0], label, scope, local_events, track)
                if kind == "region_rule" and scope is None and local_events.get(label) and re.search(
                        r"包含|有过|经历|发生|出现", clause):
                    record = Assertion("region_phase_presence", match[0], "supported", actual=record.actual, detail=label)
                assertions.append(record)
            if kind == "region_rule" and len(named) == 2 and re.search(r"(?:时长|持续时间).{0,4}(?:长|短)于", clause):
                left, right = [sum(span.seconds for span in local_events.get(label, ())) for _, label in named]
                # Nonzero support is required for both durations. Degree modifiers remain unresolved.
                if left and right and "远" not in clause:
                    status = _status(left < right if "短于" in clause else left > right)
                else:
                    status = "unknown"
                assertions.append(Assertion("phase_duration_order", clause, status, actual=[left, right]))
            if len(named) >= 2 and SEQUENCE.search(clause):
                labels = [label for _, label in named]
                if re.search(r"位于.*之后|晚于", clause):
                    labels[:2] = reversed(labels[:2])
                schedule = ordered_sequence(labels, local_events)
                # Candidates indicate compatible order; an unobserved phase does not contradict it.
                assertions.append(Assertion("phase_sequence", clause, "supported" if schedule else "unknown",
                                            actual=[asdict(s) for s in schedule] if schedule else None, detail=labels))
            if anchors:
                previous = anchors[-1].span
            records += [asdict(a) for a in assertions] or [asdict(Assertion("unresolved_clause", clause))]
        if kind == "segment" and SEQUENCE.search(option):
            labels = [PHASES[m[0]] for m in PHASE.finditer(option)]
            if len(labels) >= 2:
                schedule = ordered_sequence(labels, events) if re.search(r"先|随后|→|阶段\s*\d+", option) else None
                records.append(asdict(Assertion("option_phase_sequence", option,
                    "supported" if schedule else "unknown",
                    actual=[asdict(s) for s in schedule] if schedule else None, detail=labels)))
        output.append({"option": letter, "assertions": records})
    summary = summarize_options(output)
    return {"sample_id": question.identifier, "kind": kind,
            "detected_events": {label: [asdict(span) for span in spans] for label, spans in events.items()},
            "options": output, **summary}
