"""Audit P8 top ten and emit a validated strict-first variant (@req REQ-39, REQ-43)."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import log2
from pathlib import Path
from statistics import mean

from p13_regions import ROOT, read
from b01.data.readers import iter_csv_tracks, iter_questions, make_context, read_manifest
from b01.submission import SubmissionProvenance, SubmissionSampleSpec, write_submission
from b01.submission.validator import load_submission, validate_submission
from b01.tasks.task1_digest import split_choices
from b01.tools.kinematics import TrackSeries
from b01.tools.region_intervals import CrossingWindows, EvidenceRegionClip, RegionPath
from p1_retrieval import common_span, intersects_box
from p5_candidates import prepare
from p5_submission import _save, _sha
from p7_retrieval import _choices, _track_clock, strict_chain
from p12_distances import classification, nearest_chain
from p12_report import union_candidates
from p14_detection import detect


EVALUATION_K = 10


def _scaled(clearance, scale):
    value = max(0.0, clearance) / max(1.0, scale)
    return value / (1 + value)


def _window_margin(first, last, low, high):
    margins = [gap for gap in (first - low if low is not None else None,
                               high - last if high is not None else None) if gap is not None]
    if not margins:
        return None
    scale = high - low if low is not None and high is not None else max(abs(low or 0), abs(high or 0))
    return _scaled(min(margins), scale)


def _band_margin(track, span, facts, field, low, high):
    if span not in facts:
        facts[span] = track.facts(span)
    limits = getattr(facts[span], field + "_range", None)
    return _window_margin(*limits, low, high) if limits is not None else None


def _relation_margin(rule, chain, track, clips, facts):
    op, *args = rule
    if op == "direct":
        gap = chain[args[1]].start - chain[args[0]].end
        return _window_margin(gap, gap, 0, args[2])
    if op == "after":
        return _scaled(chain[args[0]].start - chain[args[1]].end, 60)
    if op == "contains":
        outer, inner = (chain[node] for node in args)
        return _scaled(min(inner.start - outer.start, outer.end - inner.end), max(60, inner.seconds))
    if op in ("coincide", "band_on"):
        window = common_span([chain[node] for node in args[0]])
        if op == "coincide":
            return _scaled(window.seconds - args[1], max(60, args[1]))
        return _band_margin(track, window, facts, *args[1:])
    if op == "boundary_offset":
        direction, node, anchors, low, high = args
        entering = direction == "enter"
        at = chain[node].start if entering else chain[node].end
        bracket = clips[node].crossing_bracket(track, at, entering)
        origin = max(chain[key].start for key in anchors)
        return _window_margin(bracket.start - origin, bracket.end - origin, low, high)
    if op == "event_offset":
        a, left, b, right, low, high = args
        gap = getattr(chain[left], a) - getattr(chain[right], b)
        return _window_margin(gap, gap, low, high)
    raise ValueError(f"unknown relation {op}")


def strict_margins(trajectory, track, case, chain, clips, facts):
    margins = {}
    if case.bounds:
        anchor = case.graph.get("time_anchor")
        t = 0.0 if anchor is None else min(span.start for key, span in chain.items() if case.events[key][0] == anchor)
        earliest, latest = [(bound - trajectory.start_time).total_seconds() for bound in case.bounds]
        margins["UTC"] = _window_margin(t, t, earliest, latest)
    for key, (label, minimum, *args) in case.events.items():
        span = chain[key]
        margins["E" + key] = _scaled(span.seconds - minimum, max(60, minimum))
        if label == "band":
            margins["B" + key] = _band_margin(track, span, facts, *args)
    for index, (_, rule) in enumerate(case.relations, 1):
        margins[f"R{index}"] = _relation_margin(rule, chain, track, clips, facts)
    values = [value for value in margins.values() if value is not None]
    return {"minimum": min(values, default=0.0), "mean": mean(values) if values else 0.0, "checks": margins}


def collect(trajectories, cases, strict_ids, review_ids, resolution):
    work = defaultdict(list)
    clip_maps, geometry = {}, {}
    requested = {spec[0] for case in cases.values() for spec in case.events.values()}
    for key, case in cases.items():
        zones = {case.events[node][2] for node in case.regions} | set(case.graph.get("negative_regions", ()))
        clip_maps[key] = {}
        for region in case.question.regions:
            if region.identifier in zones:
                vertices = case.clips[region.identifier].vertices
                if vertices not in geometry:
                    geometry[vertices] = EvidenceRegionClip(region)
                clip_maps[key][region.identifier] = geometry[vertices]
        for ident in strict_ids[key] | review_ids[key]:
            work[ident].append(key)

    margins = {key: {} for key in cases}
    near = {key: {} for key in cases}
    tracks = set()
    for trajectory in trajectories:
        ident = trajectory.identifier
        if ident in tracks:
            raise ValueError(f"duplicate trajectory {ident}")
        tracks.add(ident)
        if len(tracks) % 3000 == 0:
            print(f"library records verified: {len(tracks)}", flush=True)
        if ident not in work:
            continue
        track = TrackSeries.from_trajectory(trajectory)
        xy = [p.xy for p in track.samples if p.xy is not None]
        box = None
        if xy:
            xs, ys = zip(*xy)
            box = min(xs), min(ys), max(xs), max(ys)
        path = None
        events = detect(track, resolution, requested)
        observations, facts, band = {}, {}, {}
        for key in work[ident]:
            case = cases[key]
            visits, contact, clips = {}, {}, {}
            for zone, clip in clip_maps[key].items():
                if clip.vertices not in observations:
                    if box is None or not intersects_box(box, clip.bounds):
                        observations[clip.vertices] = None
                    else:
                        if path is None:
                            path = RegionPath(track, blocked_times=(p.t for p in track.samples if p.xy is None))
                        observations[clip.vertices] = clip.observe(path)
                obs = observations[clip.vertices]
                visits[zone] = obs.visits if obs is not None else ()
                contact[zone] = bool(obs is not None and obs.contact)
            for node in case.regions:
                obs = observations[clip_maps[key][case.events[node][2]].vertices]
                if obs is not None:
                    clips[node] = CrossingWindows(obs, "观测时间范围" not in case.question.instruction)
            choices = _choices(track, case, events, visits, band)
            if ident in strict_ids[key]:
                clock = _track_clock(trajectory, events, case)
                forbidden = {zone for zone in case.graph.get("negative_regions", ()) if contact[zone]}
                chain = strict_chain(trajectory, track, case, choices, clips, forbidden, clock, facts)
                if chain is None or track.span.seconds < case.duration:
                    raise ValueError(f"could not reproduce strict provenance: {key}/{ident}")
                margins[key][ident] = strict_margins(trajectory, track, case, chain, clips, facts)
            elif all(choices[node] for node in case.regions):
                score, _, misses = nearest_chain(trajectory, track, case, choices, contact, clips, facts, {})
                if classification(misses) == "strict":
                    raise ValueError(f"strict hit missing from frozen IDs: {key}/{ident}")
                if classification(misses) == "near":
                    near[key][ident] = {"key": score, "gaps": [miss.record() for miss in misses]}
    return tracks, margins, near


def rerank(previous, exact, margin, near):
    positions = {ident: index for index, ident in enumerate(previous, 1)}
    top_k = len(previous)

    def margin_order(ident):
        value = margin[ident]
        return -value["minimum"], -value["mean"], positions.get(ident, top_k + 1), ident

    retained = [ident for ident in previous if ident in exact]
    available = min(top_k, len(exact)) - len(retained)
    added = sorted(exact - set(retained), key=margin_order)[:available]
    strict_group = sorted(retained + added, key=margin_order)
    near_order = sorted(near, key=lambda ident: (*near[ident]["key"][2:], near[ident]["key"][0],
                                                positions.get(ident, top_k + 1), ident))
    remaining = top_k - len(strict_group)
    near_group = near_order[:remaining]
    seen = set(strict_group + near_group)
    fallback = [ident for ident in previous if ident not in seen][:remaining - len(near_group)]
    return strict_group, near_group, fallback


def strict_positions(ranking, strict):
    return {ident: rank for rank, ident in enumerate(ranking, 1) if ident in strict}


def _binary_ndcg(positions, count):
    cap = min(count, EVALUATION_K)
    if not cap:
        return None
    ideal = sum(1 / log2(rank + 1) for rank in range(1, cap + 1))
    return sum(1 / log2(rank + 1) for rank in positions.values() if rank <= EVALUATION_K) / ideal


def build_audit(old_rankings, strict_ids, margins, near):
    written, rows = {}, {}
    for key, old in old_rankings.items():
        strict = strict_ids[key]
        if margins[key].keys() != strict:
            raise ValueError(f"missing margin for a frozen strict hit: {key}")
        exact, graded, fallback = rerank(old, strict, margins[key], near[key])
        new = exact + graded + fallback
        old_positions = strict_positions(old, strict)
        new_positions = strict_positions(new, strict)
        before = sum(rank <= EVALUATION_K for rank in old_positions.values())
        after = sum(rank <= EVALUATION_K for rank in new_positions.values())
        if len(new) != len(old) or len(set(new)) != len(new) or after != min(len(strict), EVALUATION_K, len(old)):
            raise ValueError(f"invalid strict-first ranking: {key}")
        if any(sum(r <= k for r in new_positions.values()) < sum(r <= k for r in old_positions.values())
               for k in range(1, min(EVALUATION_K, len(old)) + 1)):
            raise ValueError(f"strict prefix regressed: {key}")
        denominator = min(len(strict), len(old))
        rows[key] = {"top_k": len(old), "strict_total": len(strict), "denominator": denominator,
                     "before_top10": before, "after_top10": after, "before_ranks": old_positions,
                     "after_ranks": new_positions,
                     "before_proxy": before / denominator if denominator else None,
                     "after_proxy": after / denominator if denominator else None,
                     "before_binary_ndcg": _binary_ndcg(old_positions, len(strict)),
                     "after_binary_ndcg": _binary_ndcg(new_positions, len(strict)),
                     "added_top10_strict": {ident: pos for ident, pos in new_positions.items()
                                            if pos <= EVALUATION_K < old_positions.get(ident, len(old) + 1)},
                     "strict_margins": {ident: margins[key][ident] for ident in exact},
                     "graded_near": {ident: near[key][ident] for ident in graded},
                     "fallback": fallback, "ranked_ids": new, "changed": new != old}
        written[key] = {"样本编号": key, "结果": [{"序号": i, "航迹编号": ident}
                                                for i, ident in enumerate(new, 1)]}
    return written, rows


def summarize(rows):
    positive = [row for row in rows if row["denominator"]]
    cap = sum(row["denominator"] for row in rows)
    before, after = [sum(row[field] for row in rows) for field in ("before_top10", "after_top10")]
    return {"queries": len(rows), "before": before, "after": after, "denominator": cap,
            "before_proxy": before / cap if cap else None, "after_proxy": after / cap if cap else None,
            "improved_queries": sum(row["before_top10"] < row["after_top10"] for row in rows),
            "changed_queries": sum(row["changed"] for row in rows),
            "macro_before": mean(row["before_proxy"] for row in positive) if positive else None,
            "macro_after": mean(row["after_proxy"] for row in positive) if positive else None,
            "binary_ndcg_before": mean(row["before_binary_ndcg"] for row in positive) if positive else None,
            "binary_ndcg_after": mean(row["after_binary_ndcg"] for row in positive) if positive else None,
            "graded_near": sum(len(row["graded_near"]) for row in rows)}


def render(rows, totals):
    def ranks(positions):
        return "、".join(f"{pos}. {ident}" for ident, pos in positions.items() if pos <= EVALUATION_K) or "—"

    lines = ["# P16 严格命中前十审计", "",
             "分母按逐题 min(全库严格命中数, top_k) 求和。零命中题的逐题比例不定义。严格命中使用 P14 与 P15 字面 UTC 逐编号复核的本地证据。", "",
             "| 分组 | 题数 | P8 前十严格命中 | P16 前十严格命中 | 分母 | 改善题数 |",
             "|---|---:|---:|---:|---:|---:|"]
    for title, key in (("全量", "all"), ("1–9 条严格候选", "sparse"), ("至少 10 条严格候选", "dense"), ("零命中", "zero")):
        s = totals[key]
        lines.append(f"| {title} | {s['queries']} | {s['before']} | {s['after']} | {s['denominator']} | {s['improved_queries']} |")
    lines += ["", "| 查询 | 全库严格数 | top_k | 分母 | P8 前十严格命中及名次 | P16 前十严格命中及名次 |",
              "|---|---:|---:|---:|---|---|"]
    for key, row in rows.items():
        lines.append(f"| {key} | {row['strict_total']} | {row['top_k']} | {row['denominator']} | "
                     f"{ranks(row['before_ranks'])} | {ranks(row['after_ranks'])} |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    p8 = ROOT / "outputs/p8_20261202"
    previous_file = p8 / "combined_soft/submission.jsonl"
    previous_manifest = read(previous_file.with_name("submission.jsonl.manifest.json"))
    task1_file = ROOT / "outputs/p6_20261202/task1_permuted/task1/submission.jsonl"
    candidate_file = p8 / "retrieval_scan/shortlists.json"
    p12_file = ROOT / "outputs/p12_20261203/diagnostics.json"
    p12 = read(p12_file)
    p15 = read(ROOT / "outputs/p15_20261203/time_audit.json")
    p11 = read(ROOT / "outputs/p11_20261203/retrieval_scan.json")
    reference = read(candidate_file)
    manifest = read_manifest(args.input_dir)
    context = make_context("stage2", manifest)
    if not (manifest == reference["manifest"] and
            context.version == reference["dataset"] == p11["dataset"] == p12["dataset"] == p15["dataset"]
            == previous_manifest["provenance"]["dataset_identity"] and
            _sha(previous_file) == previous_manifest["submission_sha256"]):
        raise ValueError("release, P8 submission or evidence identity differs")
    strict_ids = {key: set(ids) for key, ids in p12["strict_ids"].items()}
    for key, ids in strict_ids.items():
        audited = p15["by_query"][key]["policies"]["utc"]
        if audited["added"] or audited["lost"] or audited["strict_candidates"] != len(ids):
            raise ValueError(f"P15 UTC did not preserve strict evidence for {key}")

    track_ids = set(reference["track_ids"])
    specs1 = [SubmissionSampleSpec(q.identifier, "task1", allowed_options={c for c, _ in split_choices(q.instruction)[1]})
              for kind in ("segment", "region") for q in iter_questions(args.input_dir, context, kind)]
    cases = {q.identifier: prepare(q, p11["by_query"][q.identifier]["graph"])
             for q in iter_questions(args.input_dir, context, "retrieval")}
    specs2 = [SubmissionSampleSpec(key, "task2", top_k=case.question.top_k, allowed_item_ids=track_ids)
              for key, case in cases.items()]
    specs = [*specs1, *specs2]
    previous = validate_submission(load_submission(previous_file), specs)
    task1 = validate_submission(load_submission(task1_file), specs1)
    if previous[:len(task1)] != task1 or len(task1) != 200 or len(cases) != 100 or cases.keys() != strict_ids.keys():
        raise ValueError("P8 must contain the original 200 permuted task-one choices and 100 retrieval queries")
    ranked = {row["样本编号"]: [hit["航迹编号"] for hit in row["结果"]] for row in previous[len(task1):]}
    archived = union_candidates(p12, include_sample=True)
    review_ids = {}
    for key, old in ranked.items():
        candidates = {item["id"] for item in reference["queries"][key]["candidates"]}
        candidates.update(ident for ident, row in archived[key].items() if row["class"] == "near")
        review_ids[key] = (candidates | set(old)) - strict_ids[key] if len(strict_ids[key]) < len(old) else set()

    resolution = read(p8 / "retrieval_scan/strict_report.json")["height_resolution_m"]
    scanned, margins, near = collect(iter_csv_tracks(args.input_dir, context), cases, strict_ids, review_ids, resolution)
    if scanned != track_ids or len(scanned) != 15000:
        raise ValueError("library ID set changed")
    new, rows = build_audit(ranked, strict_ids, margins, near)
    totals = {"all": summarize(list(rows.values())),
              "sparse": summarize([row for row in rows.values() if 0 < row["strict_total"] < 10]),
              "dense": summarize([row for row in rows.values() if row["strict_total"] >= 10]),
              "zero": summarize([row for row in rows.values() if not row["strict_total"]])}
    report = {"dataset": context.version, "p8_sha256": _sha(previous_file), "strict_evidence_sha256": _sha(p12_file),
              "totals": totals, "by_query": rows, "submission": None}
    if totals["all"]["after"] > totals["all"]["before"]:
        code_identity = sha256((_sha(Path(__file__)) + _sha(ROOT / "scripts/p14_detection.py")).encode()).hexdigest()
        config_identity = sha256((_sha(previous_file) + _sha(p12_file) + _sha(candidate_file)).encode()).hexdigest()
        provenance = SubmissionProvenance(context.version, previous_manifest["provenance"]["model_identity"],
                                          config_identity, code_identity)
        combined = args.output_dir / "combined_strictfirst" / "submission.jsonl"
        records = (*task1, *(new[key] for key in cases))
        written = write_submission(combined, records, specs, provenance)
        if validate_submission(load_submission(written.path), specs) != records or written.record_count != 300:
            raise ValueError("combined submission failed readback")
        report["submission"] = {"path": str(written.path), "sha256": written.sha256,
                                "rows": written.record_count, "task1": len(task1), "task2": len(new),
                                "track_rows": sum(len(row["结果"]) for row in new.values()),
                                "top_k": dict(sorted(Counter(len(r) for r in ranked.values()).items()))}
    args.output_dir.mkdir(parents=True, exist_ok=True)
    _save(args.output_dir / "retrieval_audit.json", report)
    (args.output_dir / "retrieval_audit.md").write_text(render(rows, totals), encoding="utf-8")
    print(json.dumps({"totals": totals, "submission": report["submission"]}, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()
