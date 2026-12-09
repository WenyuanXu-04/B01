"""Replay three independent semantic counterfactuals on the 31 zero-hit queries (@req REQ-39)."""
from __future__ import annotations

import argparse
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
from time import monotonic

from p13_regions import ROOT, read
from b01.data.readers import iter_csv_tracks, iter_questions, make_context, read_manifest
from b01.tools.kinematics import TrackSeries, merge_spans
from b01.tools.region_intervals import CrossingWindows, EvidenceRegionClip, RegionPath
from p1_retrieval import check_relation, common_span, intersects_box
from p5_candidates import _window_distance, prepare
from p5_retrieval import _save
from p7_retrieval import _choices, _track_clock, strict_chain
from p14_detection import detect


MODES = ("cumulative", "next_after", "overlap")
TITLES = {"cumulative": "累计时长", "next_after": "下一事件只限顺序", "overlap": "包含改为有门槛的重叠"}


def overlap_variant(case, *, require_inner_minimum=False):
    # A duration requirement on a node is separate from a stated overlap floor.
    shared = {frozenset(rule[1]): rule[2] for _, rule in case.relations if rule[0] == "coincide"}
    rules = [(ids, ["coincide", rule[1:], shared.get(frozenset(ids),
                                                    case.events[rule[2]][1] if require_inner_minimum else 0)]
              if rule[0] == "contains" else rule) for ids, rule in case.relations]
    return replace(case, relations=rules)


def alternatives(case):
    variants = {}
    if any(spec[1] > 0 for spec in case.events.values()):
        floor = max(case.graph.get("min_span", 0), max(spec[1] for spec in case.events.values()))
        variants["cumulative"] = replace(case, events={k: [spec[0], 0, *spec[2:]]
                                                       for k, spec in case.events.items()}, duration=floor)
    if any(rule[0] == "direct" for _, rule in case.relations):
        variants["next_after"] = case
    if any(rule[0] == "contains" for _, rule in case.relations):
        variants["overlap"] = overlap_variant(case)
    return variants


def cumulative_evidence(case, choices):
    result = {}
    for key, (_, minimum, *_) in case.events.items():
        if minimum <= 0:
            continue
        spans = merge_spans(choices[key])
        total = sum(span.seconds for span in spans)
        if total < minimum:
            return None
        result[key] = {"minimum_s": minimum, "union_s": total,
                       "parts": [[span.start, span.end] for span in spans]}
    return result


def next_after_check(choices):
    @lru_cache(maxsize=None)
    def first_episode(key, earliest):
        spans = sorted(span for span in choices[key] if span.start >= earliest)
        if not spans:
            return frozenset()
        selected = []
        end = spans[0].end
        for span in spans:
            if span.start > end:
                break
            selected.append(span)
            end = max(end, span.end)
        return frozenset(selected)

    def check(rule, chain, track, clips, facts):
        if rule[0] != "direct":
            return check_relation(rule, chain, track, clips, facts)
        _, before, after, _ = rule
        return chain[after] in first_episode(after, chain[before].end)

    return check


def ordered_check(rule, chain, track, clips, facts):
    if rule[0] == "direct":
        return chain[rule[2]].start >= chain[rule[1]].end
    return check_relation(rule, chain, track, clips, facts)


def changed_evidence(mode, original, variant, track, chain, clips, facts, accumulated):
    changes = []
    if mode == "cumulative":
        for key, data in accumulated.items():
            if chain[key].seconds < data["minimum_s"]:
                changes.append({"node": key, "event": original.events[key][0],
                                "chosen_span_s": chain[key].seconds, **data})
        if track.span.seconds < original.duration:
            changes.append({"track_span_s": track.span.seconds, "original_track_floor_s": original.duration})
        return changes
    for index, ((_, rule), (_, alternative)) in enumerate(zip(original.relations, variant.relations, strict=True), 1):
        if not check_relation(rule, chain, track, clips, facts):
            if rule[0] == "direct" and mode == "next_after":
                gap = chain[rule[2]].start - chain[rule[1]].end
                changes.append({"rule": index, "original": rule, "observed_gap_s": gap})
            elif rule[0] == "contains" and mode == "overlap":
                window = common_span([chain[key] for key in rule[1:]])
                changes.append({"rule": index, "original": rule, "minimum_s": alternative[2],
                                "observed_overlap_s": window.seconds})
            else:
                raise ValueError("a non-targeted relation failed")
    return changes


def scan(trajectories, cases, requested, resolution):
    region_clips, geometries, review = {}, {}, {}
    for key, case in cases.items():
        variants = alternatives(case)
        required = {case.events[node][2] for node in case.regions}
        negative = set(case.graph.get("negative_regions", ()))
        region_clips[key] = {}
        for region in case.question.regions:
            if region.identifier in required | negative:
                vertices = case.clips[region.identifier].vertices
                if vertices not in geometries:
                    geometries[vertices] = EvidenceRegionClip(region)
                region_clips[key][region.identifier] = geometries[vertices]
        floor = min([case.duration, *(variant.duration for variant in variants.values())])
        review[key] = (case, variants, required, negative, floor)

    hits = {key: {mode: [] for mode in MODES} for key in cases}
    order_upper = {key: set() for key in cases}
    overlap_inner = {key: set() for key in cases}
    inner_variants = {key: overlap_variant(case, require_inner_minimum=True)
                      for key, (case, variants, *_) in review.items() if "overlap" in variants}
    tracks = set()
    for trajectory in trajectories:
        ident = trajectory.identifier
        if ident in tracks:
            raise ValueError(f"duplicate library ID {ident}")
        tracks.add(ident)
        possible = {key: v for key, v in review.items() if v[0].graph.get("time_anchor") or
                    _window_distance(trajectory.start_time, v[0].bounds) == 0}
        track = TrackSeries.from_trajectory(trajectory)
        xy = [p.xy for p in track.samples if p.xy is not None]
        box = None
        if xy:
            xs, ys = zip(*xy)
            box = min(xs), min(ys), max(xs), max(ys)
        path = events = None
        observations, bands, facts = {}, {}, {}
        for key, (case, variants, required, negative, floor) in possible.items():
            if track.span.seconds < floor:
                continue
            if any(box is None or not intersects_box(box, region_clips[key][zone].bounds) for zone in required):
                continue
            local = {}
            for zone, clip in region_clips[key].items():
                if clip.vertices not in observations:
                    if path is None:
                        path = RegionPath(track, blocked_times=(p.t for p in track.samples if p.xy is None))
                    observations[clip.vertices] = clip.observe(path)
                local[zone] = observations[clip.vertices]
            if any(not local[zone].visits for zone in required) or any(local[zone].contact for zone in negative):
                continue
            if events is None:
                events = detect(track, resolution, requested)
            clock = _track_clock(trajectory, events, case)
            if clock > 0:
                continue
            choices = _choices(track, case, events, {zone: obs.visits for zone, obs in local.items()}, bands)
            if any(not spans for spans in choices.values()):
                continue
            estimate = "观测时间范围" not in case.question.instruction
            clips = {node: CrossingWindows(local[case.events[node][2]], estimate) for node in case.regions}
            if track.span.seconds >= case.duration and strict_chain(
                    trajectory, track, case, choices, clips, set(), clock, facts) is not None:
                raise ValueError(f"strict baseline unexpectedly found {key}/{ident}")
            for mode, variant in variants.items():
                if track.span.seconds < variant.duration:
                    continue
                accumulated = None
                if mode == "cumulative":
                    accumulated = cumulative_evidence(case, choices)
                    if accumulated is None:
                        continue
                checker = next_after_check(choices) if mode == "next_after" else check_relation
                chain = strict_chain(trajectory, track, variant, choices, clips, set(), clock, facts,
                                     relation_check=checker)
                if mode == "next_after" and (chain is not None or strict_chain(
                        trajectory, track, variant, choices, clips, set(), clock, facts,
                        relation_check=ordered_check) is not None):
                    order_upper[key].add(ident)
                if chain is None:
                    continue
                if mode == "overlap" and strict_chain(trajectory, track, inner_variants[key], choices,
                                                       clips, set(), clock, facts) is not None:
                    overlap_inner[key].add(ident)
                changed = changed_evidence(mode, case, variant, track, chain, clips, facts, accumulated)
                if not changed:
                    raise ValueError(f"mode match without a changed predicate: {mode}/{key}/{ident}")
                hits[key][mode].append({"track_id": ident, "chain": {k: [s.start, s.end] for k, s in chain.items()},
                                        "changes": changed})
        if len(tracks) % 1000 == 0:
            print(f"tracks scanned: {len(tracks)}", flush=True)
    return tracks, hits, order_upper, overlap_inner


def summarize(hits):
    sets = {key: {name: {item["track_id"] for item in values} for name, values in groups.items()}
            for key, groups in hits.items()}
    totals = {}
    for mode in MODES:
        counts = {key: len(groups[mode]) for key, groups in sets.items()}
        totals[mode] = {"restored": [key for key, n in counts.items() if n],
                        "cross_10": [key for key, n in counts.items() if n >= 10],
                        "new_pairs": sum(counts.values()),
                        "exclusive_pairs": sum(len(groups[mode] - set.union(
                            set(), *(items for name, items in groups.items() if name != mode))) for groups in sets.values())}
    union = {key: set.union(set(), *groups.values()) for key, groups in sets.items()}
    return totals, {"restored": [key for key, ids in union.items() if ids],
                    "cross_10": [key for key, ids in union.items() if len(ids) >= 10],
                    "new_pairs": sum(map(len, union.values()))}


def render(report):
    lines = ["# P18 三种语义重解释复扫", "",
             "原始口径在同一轮复扫复现 31 道零命中。三列每次只改一种解释。独占配对指另外两种解释单独使用时均未命中。并集按查询和航迹编号去重。", "",
             "| 解释 | 0→非零 | 从不足 10 到至少 10 | 新增命中配对 | 独占配对 |", "|---|---:|---:|---:|---:|"]
    for mode, stats in report["modes"].items():
        lines.append(f"| {TITLES[mode]} | {len(stats['restored'])} | {len(stats['cross_10'])} | "
                     f"{stats['new_pairs']} | {stats['exclusive_pairs']} |")
    union = report["union"]
    lines += [f"| 三组并集 | {len(union['restored'])} | {len(union['cross_10'])} | {union['new_pairs']} | — |",
              "", "| 查询 | 累计时长 | 下一事件 | 包含改重叠 |", "|---|---:|---:|---:|"]
    for key, row in report["by_query"].items():
        lines.append(f"| {key} | " + " | ".join(str(len(row[mode])) for mode in MODES) + " |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    p11 = read(ROOT / "outputs/p11_20261203/retrieval_scan.json")
    p15 = read(ROOT / "outputs/p15_20261203/time_audit.json")
    p8 = ROOT / "outputs/p8_20261202/retrieval_scan"
    reference = read(p8 / "shortlists.json")
    resolution = read(p8 / "strict_report.json")["height_resolution_m"]
    context = make_context("stage2", read_manifest(args.input_dir))
    if not context.version == p11["dataset"] == p15["dataset"] == reference["dataset"]:
        raise ValueError("expected the same frozen library and query graph")
    originals = p11["by_query"]
    zero = {key for key, row in p15["by_query"].items() if not row["policies"]["utc"]["strict_candidates"]}
    if len(zero) != 31 or zero != {key for key, row in originals.items() if not row["after"]}:
        raise ValueError("expected the same 31 zero-hit queries")
    cases = {q.identifier: prepare(q, originals[q.identifier]["graph"])
             for q in iter_questions(args.input_dir, context, "retrieval") if q.identifier in zero}
    if set(cases) != zero:
        raise ValueError("incomplete query coverage")
    requested = {event[0] for row in originals.values() for event in row["graph"]["events"].values()}
    start = monotonic()
    tracks, hits, upper, overlap_inner = scan(iter_csv_tracks(args.input_dir, context), cases, requested, resolution)
    if tracks != set(reference["track_ids"]):
        raise ValueError("did not cover the frozen 15,000-track library")
    modes, union = summarize(hits)
    result = {"dataset": context.version, "tracks": len(tracks), "queries": len(cases),
              "elapsed_seconds": round(monotonic() - start, 2), "modes": modes, "union": union,
              "order_only_upper_bound": {k: sorted(ids) for k, ids in upper.items() if ids},
              "overlap_with_inner_floor": {k: sorted(ids) for k, ids in overlap_inner.items() if ids},
              "by_query": hits}
    args.output_dir.mkdir(parents=True, exist_ok=True)
    _save(args.output_dir / "semantics_scan.json", result)
    (args.output_dir / "semantics_report.md").write_text(render(result), encoding="utf-8")
    print({k: result[k] for k in ("tracks", "queries", "elapsed_seconds", "modes", "union")}, flush=True)


if __name__ == "__main__":
    main()
