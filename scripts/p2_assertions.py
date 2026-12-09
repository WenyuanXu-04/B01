"""Bind P2 phase assertions to observed windows, anchors and ordered timelines (@req REQ-50)."""
from __future__ import annotations

import re
from dataclasses import asdict

from b01.tools.event_coverage import recover_events
from b01.tools.event_timeline import EventTimeline, STRONG_CONFIDENCE, fields_for, overlap_seconds
from b01.tools.events import detect_events
from b01.tools.kinematics import RegionClip, Span, TrackSeries, merge_spans
from p0_task1 import NUMBER, area_ids, split_options, summarize_options
from p1_assertions import PHASE, PHASES, anchors_for, local_scope

NO_TIME_ANCHOR = "no_time_anchor"
PHASE_NOT_DETECTED = "phase_not_detected"
LOW_CONFIDENCE = "low_confidence"
SAMPLE_GAP = "sample_gap"
REASONS = (NO_TIME_ANCHOR, PHASE_NOT_DETECTED, LOW_CONFIDENCE, SAMPLE_GAP)
REPLACED = {"phase", "phase_sequence", "option_phase_sequence", "region_phase_presence"}
STARTS = re.compile(r"随后|继而|接着|然后|之后|后(?:转入|进入)|转入|转为|进入|开始")
ORDER = re.compile(r"随后|继而|接着|然后|再(?:转入|经历|进入)?|最后|转入|转为|衔接|→|—|阶段\s*\d+[：:]|"
                   r"(?<!之)后(?=经历|进入|转入|发生)|先(?=经历|处于|进入)|之后(?=接入|转为|进入)|前一阶段|后一阶段")
NEGATION = re.compile(r"(?:尚未|未曾|没有|未|无|而非)(?:观察到|观测到|出现|发生|经历|发生过)?$")
EXCLUSIVE = {
    "ground": {"cruise", "enroute_climb", "enroute_descent", "approach"},
    "taxi": {"cruise", "enroute_climb", "enroute_descent", "approach"},
    "takeoff": {"ground", "cruise", "enroute_descent", "approach", "landing"},
    "cruise": {"ground", "taxi", "enroute_climb", "enroute_descent", "approach", "landing"},
    "enroute_climb": {"ground", "taxi", "cruise", "enroute_descent"},
    "enroute_descent": {"ground", "taxi", "cruise", "enroute_climb"},
    "approach": {"ground", "taxi", "enroute_climb"},
    "landing": {"takeoff", "cruise", "enroute_climb"},
    "height_hold": {"height_up", "height_down"},
    "height_up": {"height_hold", "height_down"},
    "height_down": {"height_hold", "height_up"},
    "accelerate": {"decelerate", "speed_hold"},
    "decelerate": {"accelerate", "speed_hold"},
    "speed_hold": {"accelerate", "decelerate"},
}


def encode(kind, claim, status, *, reason=None, label=None, scope=None, actual=None, mode=None, **details):
    record = {"kind": kind, "claim": claim, "status": status, "mode": mode, "label": label,
              "scope": asdict(scope) if scope is not None else None, "actual": actual}
    if status == "unknown":
        if reason not in REASONS:
            raise ValueError("unknown phase assertion requires a reason")
        record["unknown_reason"] = reason
    return {**record, **details}


def _strong(events):
    return [event for event in events if event.confidence >= STRONG_CONFIDENCE]


def _coverage_fraction(spans, target):
    if target.seconds == 0:
        return float(any(span.start <= target.start <= span.end for span in spans))
    return overlap_seconds(spans, target) / target.seconds


def check_phase(timeline, label, claim, scope=None, *, mode="presence", visits=None,
                tolerance_s=0, negative=False, exclusive=False):
    """Return evidence about one phase, keeping gaps and missing detections separate."""
    options = {"label": label, "scope": scope, "mode": mode, "negative": negative}
    if label is None:
        return encode("phase", claim, "unknown", reason=LOW_CONFIDENCE, **options)
    if visits == ():
        return encode("phase", claim, "unknown", reason=NO_TIME_ANCHOR, **options)
    candidates = timeline.candidates(label, visits)
    strong = _strong(candidates)
    fields = fields_for(label)
    conflicts = [event for other in EXCLUSIVE.get(label, ())
                 for event in _strong(timeline.candidates(other, visits))]

    if mode == "onset":
        target = Span(max(timeline.track.span.start, scope.start - tolerance_s),
                      min(timeline.track.span.end, scope.start + tolerance_s))
        if timeline.coverage(target, fields) < STRONG_CONFIDENCE:
            return encode("phase", claim, "unknown", reason=SAMPLE_GAP, **options)
        # Use the detector's original onset, never the later point where it entered a region.
        hits = [event for event in strong
                if abs(event.detector_span.start - scope.start) <= tolerance_s
                and event.onset_bracket is not None
                and (visits is None or any(v.start <= event.detector_span.start <= v.end for v in visits))]
        # An onset outside the tolerance may simply be a missed boundary.
        conflict = False
    elif mode == "window":
        if timeline.coverage(scope, fields) < STRONG_CONFIDENCE:
            return encode("phase", claim, "unknown", reason=SAMPLE_GAP, **options)
        fraction = 0.95 if exclusive else 0.7
        hits = [event for event in strong if _coverage_fraction((event.span,), scope) > 0]
        matching_fraction = _coverage_fraction([event.span for event in hits], scope)
        opposition = _coverage_fraction([event.span for event in conflicts], scope)
        if not negative and matching_fraction < fraction:
            hits = []
        conflict = opposition >= 0.8 and matching_fraction <= 0.05
    else:
        scopes = visits or (timeline.track.span,)
        covered = any(timeline.coverage(span, fields) >= STRONG_CONFIDENCE for span in scopes)
        if not covered and not strong:
            return encode("phase", claim, "unknown", reason=SAMPLE_GAP, **options)
        hits = strong
        # Whole-track absence is not inferred solely from an empty detector output.
        conflict = bool(scopes) and all(timeline.coverage(s, fields) >= STRONG_CONFIDENCE
            and _coverage_fraction([event.span for event in conflicts], s) >= 0.95 for s in scopes)
        if exclusive and not negative:
            hits = hits if all(_coverage_fraction([event.span for event in strong], s) >= 0.95
                               for s in scopes) else []
            conflict = any(_coverage_fraction([event.span for event in conflicts], s) >= 0.3 for s in scopes)
    if hits:
        return encode("phase", claim, "contradicted" if negative else "supported",
                      actual=[event.as_dict() for event in hits], **options)
    if conflict:
        return encode("phase", claim, "supported" if negative else "contradicted",
                      actual=[event.as_dict() for event in conflicts], **options)
    return encode("phase", claim, "unknown", reason=LOW_CONFIDENCE if candidates else PHASE_NOT_DETECTED,
                  actual=[event.as_dict() for event in candidates], **options)


def _sequence_groups(text, labels=PHASES, *, order=ORDER):
    named = [m for m in PHASE.finditer(text) if not NEGATION.search(text[:m.start()][-10:])]
    if len(named) < 2:
        return None
    if len(named) == 3 and "位于" in text and "之后" in text and "之前" in text:
        return [[labels[named[i][0]]] for i in (1, 0, 2)]
    if len(named) == 3 and "前一阶段" in text and "后一阶段" in text:
        return [[labels[named[i][0]]] for i in (1, 0, 2)]
    groups = [[labels[named[0][0]]]]
    for a, b in zip(named, named[1:]):
        between = text[a.end():b.start()]
        if order.search(between) or "后" in between and "先" in text[:a.start()+1]:
            groups.append([labels[b[0]]])
        else:
            groups[-1].append(labels[b[0]])
    return groups if len(groups) > 1 else None


def _parallel_windows(timeline, labels, visits):
    combination = None
    for label in dict.fromkeys(labels):
        found = [event.span for event in _strong(timeline.candidates(label, visits))]
        if combination is None:
            combination = found
        else:
            combination = [part for span in combination for other in found if (part := span.intersection(other))]
    return sorted(merge_spans(combination or ()))


def check_sequence(timeline, text, groups, visits=None):
    detail = {"mode": "sequence", "phase_groups": groups}
    if visits == ():
        return encode("phase_sequence", text, "unknown", reason=NO_TIME_ANCHOR, **detail)
    labels = [label for group in groups for label in group]
    if None in labels:
        return encode("phase_sequence", text, "unknown", reason=LOW_CONFIDENCE, **detail)
    scopes = visits or (timeline.track.span,)
    missing = [label for label in labels if not timeline.candidates(label, visits)]
    if missing:
        gap = any(all(timeline.coverage(s, fields_for(label)) < STRONG_CONFIDENCE for s in scopes)
                  for label in missing)
        return encode("phase_sequence", text, "unknown", reason=SAMPLE_GAP if gap else PHASE_NOT_DETECTED,
                      missing_phases=list(dict.fromkeys(missing)), **detail)
    windows = [_parallel_windows(timeline, group, visits) for group in groups]
    if not all(windows):
        return encode("phase_sequence", text, "unknown", reason=LOW_CONFIDENCE, **detail)
    end = float("-inf")
    chain = []
    for group in windows:
        viable = [span for span in group if span.start >= end - 1e-7]
        if not viable:
            # A whole-track ordering may involve further occurrences. A single bounded visit is different.
            decisive = (visits is not None and len(visits) == 1 and len(set(labels)) == len(labels)
                        and all(len(x) == 1 for x in windows)
                        and any(windows[i+1][0].end <= windows[i][0].start for i in range(len(windows) - 1))
                        and all(timeline.coverage(visits[0], fields_for(label)) >= 0.95 for label in labels))
            return encode("phase_sequence", text, "contradicted" if decisive else "unknown",
                          reason=LOW_CONFIDENCE, actual=[[asdict(s) for s in x] for x in windows], **detail)
        selected = min(viable, key=lambda span: span.end)
        chain.append(selected)
        end = selected.end
    return encode("phase_sequence", text, "supported", actual=[asdict(s) for s in chain], **detail)


def _scope_for_phase(text, match, anchors, previous):
    prior = [anchor for anchor in anchors if anchor.last <= match.start()]
    if prior:
        last = prior[-1]
        bridge = text[last.last:match.start()]
        if STARTS.search(bridge) and not re.search(r"区间|时间窗|在此期间", bridge):
            return "onset", Span(last.span.end, last.span.end)
    elif previous is not None and STARTS.search(text[:match.start()]):
        return "onset", Span(previous.end, previous.end)
    window = local_scope(text, match, anchors, previous)
    if window is not None:
        return "window", window
    return "presence", None


def _regions(question, track):
    return {"区域" + region.identifier.lower().removeprefix("区域").strip(): RegionClip(region).visits(track)
            for region in question.regions}


def _ordinal(text):
    m = re.search(r"第\s*([一二三四五六七八九]|\d+)\s*次访问", text)
    if m is None:
        return None
    digits = "一二三四五六七八九"
    return digits.index(m[1]) + 1 if m[1] in digits else int(m[1])


def _region_scope(clause, match, visits, stem_areas):
    preceding = area_ids(clause[:match.start()])
    areas = preceding[-1:] or area_ids(clause) or stem_areas
    if len(set(areas)) != 1:
        return ()
    available = visits.get(areas[0], ())
    ordinal = _ordinal(clause)
    return available[ordinal-1:ordinal] if ordinal is not None and ordinal > 0 else available


def _extremum_time(track, clause, visit_spans):
    claim = re.search(r"(?:最低|最高|最大|最小|极[大小])(?:的)?(?:速度|高度)|(?:高度|速度)(?:的)?(?:最低|最高|最大|最小)值", clause)
    if claim is None or not re.search(r"出现在|出现时刻处于|发生在", clause) or not visit_spans:
        return None
    field = "speed" if "速度" in claim[0] else "height"
    lower = bool(re.search(r"最低|最小|极小", claim[0]))
    if not all(track.facts(span) is not None and getattr(track.facts(span), f"{field}_range") is not None for span in visit_spans):
        return None
    points = [p for span in visit_spans for p in track.window(span) if getattr(p, field) is not None]
    if not points:
        return None
    value = (min if lower else max)(getattr(p, field) for p in points)
    times = {p.t for p in points if getattr(p, field) == value}
    return next(iter(times)) if len(times) == 1 else None


def _nonphase_reason(assertion, timeline):
    kind = assertion["kind"]
    span = assertion.get("scope")
    if kind == "rule_boundary_phase":
        return LOW_CONFIDENCE
    fields = ("speed",) if kind == "speed" else ("height",) if kind in {"height", "height_rate"} else (
        ("heading",) if kind == "heading" else ("xy",))
    windows = []
    raw = assertion.get("window")
    if span and set(span) >= {"start", "end"}:
        windows.append(Span(float(span["start"]), float(span["end"])))
    elif isinstance(raw, list) and len(raw) == 2:
        windows.append(Span(*map(float, raw)))
    elif kind in {"instant_membership", "observed_window_endpoint_inside"}:
        time = assertion.get("time", assertion.get("endpoint_offset"))
        if time is not None:
            windows.append(Span(float(time), float(time)))
    if windows and any(timeline.coverage(s, fields) < STRONG_CONFIDENCE for s in windows):
        return SAMPLE_GAP
    if kind in {"duration", "speed", "height", "height_rate", "heading", "distance", "turn_direction",
                "compass_direction", "unresolved_clause"} and not windows:
        return NO_TIME_ANCHOR
    return LOW_CONFIDENCE


def _phase_regions_and_boundaries(question, clause, match, visits, stem_areas, scope, mode, track):
    if question.kind != "region":
        return None, scope, mode
    region_spans = _region_scope(clause, match, visits, stem_areas)
    suffix = clause[match.end():match.end()+15]
    prefix = clause[max(0, match.start()-10):match.start()]
    if scope is None and len(region_spans) == 1:
        if re.search(r"^(?:阶段)?(?:进入|开始)", suffix) and re.search(r"以|从", prefix):
            time = region_spans[0].start + min(0.1, region_spans[0].seconds / 2)
            scope, mode = Span(time, time), "window"
        elif re.search(r"^(?:阶段)?(?:离开|结束)", suffix) and re.search(r"以|从", prefix):
            time = region_spans[0].end - min(0.1, region_spans[0].seconds / 2)
            scope, mode = Span(time, time), "window"
    if scope is None and (time := _extremum_time(track, clause, region_spans)) is not None:
        scope, mode = Span(time, time), "window"
    return region_spans, scope, mode


def evaluate(question, p1_row, tolerance, *, phase_policy=None):
    track = TrackSeries.from_trajectory(question.trajectory)
    base = detect_events(track)
    resolution = tolerance["height"]["abs"]
    additions = recover_events(track, base, resolution)
    labels, parse_sequence, verify_sequence = PHASES, _sequence_groups, check_sequence
    if phase_policy is not None:
        additions = phase_policy.observations(track, base, additions, resolution)
        labels = phase_policy.labels
        parse_sequence = phase_policy.parse_sequence
        verify_sequence = phase_policy.verify_sequence
    timeline = EventTimeline(track, base, additions)
    stem, options = split_options(question.instruction)
    visits = _regions(question, track) if p1_row["kind"] == "region_rule" else {}
    stem_areas = list(dict.fromkeys(area_ids(stem.partition("[题目内容]")[2] or stem)))
    out = []
    for old in p1_row["options"]:
        text = options[old["option"]]
        records = []
        # Keep the frozen P1 numeric and geometry outcomes. Reevaluate only the phase evidence.
        for original in old["assertions"]:
            kind = original["kind"]
            if kind in REPLACED:
                if kind == "phase" and original["scope"] and len(original["claim"]) > 10:
                    scope = Span(**original["scope"])
                    records.append(check_phase(timeline, original["detail"], original["claim"], scope,
                                               mode="window"))
                continue
            record = dict(original)
            if record["status"] == "unknown":
                record["unknown_reason"] = _nonphase_reason(record, timeline)
            records.append(record)
        if p1_row["kind"] != "region_event":
            previous = None
            clauses = [c.strip() for c in re.split(r"[；;。\n]+", text) if c.strip()]
            for clause in clauses:
                anchors = anchors_for(clause, question.trajectory.start_time, track.span)
                for match in PHASE.finditer(clause):
                    mode, scope = _scope_for_phase(clause, match, anchors, previous)
                    region_spans, scope, mode = _phase_regions_and_boundaries(
                        question, clause, match, visits, stem_areas, scope, mode, track)
                    prefix = clause[:match.start()].rstrip()
                    negative = bool(NEGATION.search(prefix[-10:]))
                    exclusive = bool(re.search(r"仅(?:经历|含有|包含)?|全程", prefix[-12:]))
                    records.append(check_phase(timeline, labels[match[0]], match[0], scope,
                        mode=mode, visits=region_spans, tolerance_s=tolerance["duration"]["abs"],
                        negative=negative, exclusive=exclusive))
                if groups := parse_sequence(clause):
                    refs = list(dict.fromkeys(area_ids(clause))) or stem_areas
                    local = None
                    if p1_row["kind"] == "region_rule":
                        local = visits.get(refs[0], ()) if len(refs) == 1 else ()
                        if (ordinal := _ordinal(clause)) is not None and ordinal > 0:
                            local = local[ordinal-1:ordinal]
                    records.append(verify_sequence(timeline, clause, groups, local))
                if anchors:
                    previous = anchors[-1].span
            if p1_row["kind"] == "segment" and len(clauses) > 1 and (groups := parse_sequence(text)):
                records.append(verify_sequence(timeline, text, groups))
        if not records:
            records.append(encode("unresolved_clause", text, "unknown", reason=NO_TIME_ANCHOR))
        out.append({"option": old["option"], "assertions": records})
    return {"sample_id": question.identifier, "kind": p1_row["kind"], "cohort": p1_row["cohort"],
            "timeline": timeline.as_dict(), "options": out, **summarize_options(out)}
