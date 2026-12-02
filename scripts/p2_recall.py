"""Export the regional survivors of five zero-hit queries for trace review (@req REQ-15)."""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from b01.data.readers import iter_csv_tracks, iter_questions, make_context, read_manifest
from b01.data.schemas import Region
from b01.tools.event_coverage import recover_events
from b01.tools.event_timeline import EventTimeline, STRONG_CONFIDENCE
from b01.tools.events import detect_events
from b01.tools.kinematics import RegionClip, Sample, Span, TrackSeries
from p0_audit import write_json
from p1_audit import CASE_FILE
from p1_retrieval import intersects_box, match_chain, prepare_cases

DEFAULT_QUERIES = ("000001", "000003", "000008", "000015", "000040")
P1_REPORT = ROOT / "outputs/p1_20261202/task2_summary.json"


def collect(input_dir, p1_report, requested_queries):
    if len(set(requested_queries)) != 5 or len(requested_queries) != 5:
        raise ValueError("choose five distinct query suffixes")
    baseline = json.loads(p1_report.read_text(encoding="utf-8"))["queries"]
    keys = {f"retrieval_{int(number):06d}" for number in requested_queries}
    if any(baseline[key]["all_constraints"] != 0 for key in keys):
        raise ValueError("recall dossier requires P1 zero-hit queries")
    manifest = read_manifest(input_dir)
    ctx = make_context("stage2", manifest)
    schemas = json.loads(CASE_FILE.read_text(encoding="utf-8"))
    questions = tuple(iter_questions(input_dir, ctx, "retrieval"))
    cases = [(case, regions, floor, start) for case, regions, floor, start in prepare_cases(questions, schemas)
             if case["sample_id"] in keys]
    if len(cases) != 5 or any(not regions for _, regions, _, _ in cases):
        raise ValueError("all requested cases must have spatial constraints in P1")

    output = {case["sample_id"]: {
        "schema": case, "region_polygons": {key: clip.vertices for key, clip in regions.items()},
        "regional_survivors": [],
    } for case, regions, _, _ in cases}
    total = 0
    for trajectory in iter_csv_tracks(input_dir, ctx):
        total += 1
        raw = trajectory.observations
        duration = max(p.offset_seconds for p in raw)
        viable = [(case, regions) for case, regions, span, start in cases
                  if duration >= span and (not start or start[0] <= trajectory.start_time <= start[1])]
        if not viable:
            continue
        xs, ys = zip(*[(p.longitude, p.latitude) for p in raw])
        box = min(xs), min(ys), max(xs), max(ys)
        viable = [(case, regions) for case, regions in viable
                  if all(intersects_box(box, clip.bounds) for clip in regions.values())]
        if not viable:
            continue
        series = TrackSeries.from_trajectory(trajectory)
        events = None
        for case, regions in viable:
            visits = {key: [asdict(s) for s in clip.visits(series)
                            if s.seconds >= case["events"][key][1]] for key, clip in regions.items()}
            if not all(visits.values()):
                continue
            if events is None:
                events = {label: [asdict(s) for s in spans] for label, spans in detect_events(series).items() if spans}
            output[case["sample_id"]]["regional_survivors"].append({
                "track_id": trajectory.identifier, "utc_start": trajectory.start_time.isoformat(),
                "track_span_s": asdict(series.span), "visits": visits, "p1_events": events,
                "trace": [[p.t, p.longitude, p.latitude, p.height, p.speed, p.heading] for p in series.samples],
            })
    if total != 15_000 or manifest != read_manifest(input_dir):
        raise RuntimeError("unexpected or changed stage2 library")
    for query, evidence in output.items():
        if len(evidence["regional_survivors"]) != baseline[query]["continuous_region"]:
            raise ValueError(f"{query}: tracked regional cohort differs from P1")
    return {"dataset": ctx.version, "tracks_scanned": total, "trace_fields": [
        "relative_s", "longitude_deg", "latitude_deg", "height_m", "speed_mps", "heading_deg"],
        "queries": output}


def _hits(spans, review, minimum_duration=0):
    return [span for span in spans if span.seconds >= minimum_duration
            and (part := span.intersection(review)) and part.seconds >= min(30, review.seconds / 2)]


def reviewed_recall(evidence, annotations, height_resolution):
    if evidence["queries"].keys() != annotations["queries"].keys():
        raise ValueError("manual review must cover the same five queries as the survivor export")
    totals = {}
    report = {}
    lines = ["# P2 零命中查询阶段时间轴", "", "时间均为相对分钟。P1 和 P2 列打印该题所需阶段的区间。", ""]
    for key, data in evidence["queries"].items():
        schema = data["schema"]
        records = data["regional_survivors"]
        reviews = annotations["queries"][key]
        if {r["track_id"] for r in records} != reviews.keys():
            raise ValueError(f"{key}: the review must cover every regional survivor")
        labels = {value[0]: value[1] for value in schema["events"].values() if value[0] not in {"region", "band"}}
        regions = {name: RegionClip(Region(name, "多边形",
                    tuple((Decimal(str(x)), Decimal(str(y))) for x, y in polygon), "边界"))
                   for name, polygon in data["region_polygons"].items()}
        query_result = []
        lines.extend((f"## {key}", ""))
        for row in records:
            review = reviews[row["track_id"]]
            if review.keys() != labels.keys():
                raise ValueError(f"{key} {row['track_id']}: missing a required phase review")
            track = TrackSeries(Sample(*point) for point in row["trace"])
            base = {phase: tuple(Span(**s) for s in spans) for phase, spans in row["p1_events"].items()}
            timeline = EventTimeline(track, base, recover_events(track, base, height_resolution))
            old_visits = {name: tuple(Span(**s) for s in visits) for name, visits in row["visits"].items()}
            phases = {}
            lines.extend((f"### {row['track_id']} · UTC {row['utc_start']}", "",
                          f"区域访问 {format_spans([s for spans in old_visits.values() for s in spans])}", "",
                          "| 阶段 | 人工复核 | P1 区间 | P2 补充区间 |", "| --- | --- | --- | --- |"))
            for label, minimum in labels.items():
                state, start, finish, note = review[label]
                if state not in {"present", "absent", "uncertain"}:
                    raise ValueError(f"unrecognized manual state {state}")
                counts = totals.setdefault(label, Counter())
                counts[state] += 1
                original = base.get(label, ())
                strong = [event for event in timeline.by_label[label] if event.confidence >= STRONG_CONFIDENCE]
                added = [event.span for event in strong if event.source == "coverage_recovery"]
                new = merge_for_comparison(original, added)
                observed = {"manual_state": state, "manual_note": note, "required_duration_s": minimum,
                            "p1_intervals": [asdict(s) for s in original],
                            "p2_events": [event.as_dict() for event in timeline.by_label[label]]}
                if state == "present":
                    reference = Span(start, finish)
                    if reference.seconds <= 0 or reference.start < track.span.start or reference.end > track.span.end:
                        raise ValueError(f"invalid manual time interval {key}/{row['track_id']}/{label}")
                    p1_hit, p2_hit = bool(_hits(original, reference)), bool(_hits(new, reference))
                    counts["p1_missed"] += not p1_hit
                    counts["p2_missed"] += not p2_hit
                    observed.update(manual_interval=asdict(reference), p1_detected=p1_hit, p2_detected=p2_hit)
                    note = f"{format_spans((reference,))}。{note}"
                    if reference.seconds >= minimum:
                        p1_qualifies = bool(_hits(original, reference, minimum))
                        p2_qualifies = bool(_hits(new, reference, minimum))
                        counts["duration_positives"] += 1
                        counts["p1_duration_missed"] += not p1_qualifies
                        counts["p2_duration_missed"] += not p2_qualifies
                        observed.update(p1_duration_detected=p1_qualifies, p2_duration_detected=p2_qualifies)
                phases[label] = observed
                lines.append(f"| {label} / {minimum:g}s | {state} · {note} | {format_spans(original)} | {format_spans(added)} |")
            possible = dict(old_visits)
            for name, (label, minimum, *_) in schema["events"].items():
                if label == "region":
                    continue
                original = base.get(label, ())
                additions = [e.span for e in timeline.by_label[label]
                             if e.source == "coverage_recovery" and e.confidence >= STRONG_CONFIDENCE]
                possible[name] = tuple(span for span in merge_for_comparison(original, additions)
                                       if span.seconds >= minimum)
            hit = match_chain(track, possible, schema["relations"], regions)
            lines.extend(("", f"P2 时长与关系链诊断 {'通过' if hit else '未通过'}。", ""))
            query_result.append({"track_id": row["track_id"], "visit_spans": row["visits"],
                                 "manual_phase_reviews": phases, "p2_chain_passes": hit})
        report[key] = {"survivors": len(query_result), "p2_chains": sum(row["p2_chain_passes"] for row in query_result),
                       "tracks": query_result}
    keys = ("present", "absent", "uncertain", "p1_missed", "p2_missed",
            "duration_positives", "p1_duration_missed", "p2_duration_missed")
    summary = {}
    for label, bucket in sorted(totals.items()):
        counts = {key: bucket[key] for key in keys}
        for name in ("p1", "p2"):
            counts[f"{name}_miss_rate"] = bucket[f"{name}_missed"] / bucket["present"] if bucket["present"] else None
            counts[f"{name}_duration_miss_rate"] = (bucket[f"{name}_duration_missed"] / bucket["duration_positives"]
                                                if bucket["duration_positives"] else None)
        summary[label] = counts
    return {"basis": annotations["method"], "dataset": evidence["dataset"], "event_recall": summary,
            "queries": report}, "\n".join(lines) + "\n"


def merge_for_comparison(original, supplements):
    # Use duplicate-free individual intervals. Only the coverage detector may join them.
    return tuple(sorted(set(original) | set(supplements)))


def format_spans(spans):
    return "、".join(f"{s.start/60:.1f}–{s.end/60:.1f}" for s in sorted(spans)) if spans else "—"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("export", "review"), default="export")
    parser.add_argument("--input-dir", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--p1-report", type=Path, default=P1_REPORT)
    parser.add_argument("--queries", nargs=5, default=DEFAULT_QUERIES)
    parser.add_argument("--manual-review", type=Path)
    parser.add_argument("--p1-calibration", type=Path, default=P1_REPORT.with_name("frozen_calibration.json"))
    args = parser.parse_args()
    if args.mode == "review":
        target = args.output_dir.resolve()
        evidence = json.loads((target / "recall_survivors.json").read_text(encoding="utf-8"))
        annotations = json.loads((args.manual_review or target / "recall_manual_review.json").read_text(encoding="utf-8"))
        frozen = json.loads(args.p1_calibration.read_text(encoding="utf-8"))
        if frozen["dataset"] != evidence["dataset"]:
            raise ValueError("calibration and reviewed evidence use different release identities")
        summary, timeline = reviewed_recall(evidence, annotations, frozen["tolerances"]["height"]["abs"])
        write_json(target / "recall_summary.json", summary)
        with (target / "recall_timeline.md").open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(timeline)
        print(json.dumps({"event_recall": summary["event_recall"],
                          "chains": {k: v["p2_chains"] for k, v in summary["queries"].items()}}))
        return
    if args.input_dir is None:
        parser.error("--input-dir is required for export")
    origin, target = args.input_dir.resolve(), args.output_dir.resolve()
    if origin.is_relative_to(target) or target.is_relative_to(origin):
        parser.error("input and output directories must be disjoint")
    target.mkdir(parents=True, exist_ok=True)
    evidence = collect(origin, args.p1_report, args.queries)
    write_json(target / "recall_survivors.json", evidence)
    print(json.dumps(Counter({key: len(x["regional_survivors"]) for key, x in evidence["queries"].items()})))


if __name__ == "__main__":
    main()
