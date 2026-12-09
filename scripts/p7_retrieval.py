"""Evaluate combined events and rerank graded shortlists."""
from __future__ import annotations

import argparse
import json
from bisect import bisect_left
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from statistics import mean
from time import monotonic

from p5_retrieval import RankingChatClient, build_prompt, _save
from b01.data.readers import iter_csv_tracks, iter_questions, make_context, read_manifest
from b01.models.llm_client import LLMConfig
from b01.submission import SubmissionProvenance, SubmissionSampleSpec, write_submission
from b01.submission.validator import load_submission, validate_submission
from b01.tools.continuous_events import merge_compatible_events
from b01.tools.kinematics import Span, TrackSeries
from p1_retrieval import check_relation, intersects_box
from p5_candidates import _chain, _events, _evidence, _window_distance, prepare
from p7_scoring import score_chain, static_checks, upper_bound

SHORTLIST = 20
SOURCE_TYPES = ("strict", "soft", "fill")
CODE_FILES = ("scripts/p7_retrieval.py", "scripts/p7_scoring.py", "scripts/p5_candidates.py",
              "scripts/p1_retrieval.py", "scripts/p5_retrieval.py", "src/b01/tools/continuous_events.py",
              "src/b01/tools/events.py", "src/b01/tools/event_coverage.py", "src/b01/tools/kinematics.py",
              "src/b01/tools/geometry.py", "src/b01/data/readers.py", "src/b01/models/llm_client.py")
ROOT = Path(__file__).resolve().parents[1]


def _hash(path):
    return sha256(path.read_bytes()).hexdigest()


def _code_hash():
    return sha256(json.dumps({path: _hash(ROOT / path) for path in CODE_FILES}, sort_keys=True).encode()).hexdigest()


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _track_clock(trajectory, events, case):
    anchor = case.graph.get("time_anchor")
    if anchor:
        return min((_window_distance(trajectory.start_time + timedelta(seconds=s.start), case.bounds)
                    for s in events.get(anchor, ())), default=float("inf"))
    return _window_distance(trajectory.start_time, case.bounds)


def _choices(track, case, events, visits, band_cache):
    choices = {}
    for key, (label, _, *args) in case.events.items():
        if label == "region":
            choices[key] = visits[args[0]]
        elif label == "band":
            band = tuple(args)
            if band not in band_cache:
                band_cache[band] = tuple(sorted(track.band_intervals(*band), key=lambda s: (-s.seconds, s.start)))
            choices[key] = band_cache[band]
        else:
            choices[key] = events.get(label, ())
    return choices


def strict_chain(trajectory, track, case, choices, clips, negative, distance, facts, *, relation_check=check_relation):
    if distance > 0 or negative:
        return None
    anchor = case.graph.get("time_anchor")
    eligible = {}
    for key, spans in choices.items():
        label, minimum, *_ = case.events[key]
        eligible[key] = tuple(span for span in spans if span.seconds >= minimum
                              and (label != "region" or span.seconds > 0)
                              and (label != anchor or not _window_distance(
                                  trajectory.start_time + timedelta(seconds=span.start), case.bounds)))
    return _chain(track, eligible, case.relations, clips, facts, relation_check=relation_check)


def observed_visits(track, clip, box):
    if box is None or not intersects_box(box, clip.bounds):
        return ()
    visits = clip.visits(track)
    if visits:
        return visits
    # An isolated interior sample proves contact but has zero verified duration.
    single = next((point for point in track.samples if point.xy is not None and clip.contains(point.xy)), None)
    return (Span(single.t, single.t),) if single else ()


def scan(trajectories, cases, resolution, *, allow_fill=False, strict_only=False):
    capacity = max(SHORTLIST, max((case.question.top_k for case in cases), default=0))
    pools = {case.question.identifier: [] for case in cases}
    relaxed = {case.question.identifier: [] for case in cases}
    counts = {case.question.identifier: Counter() for case in cases}
    ids = set()
    requested = {spec[0] for case in cases for spec in case.events.values()}
    for trajectory in trajectories:
        if trajectory.identifier in ids:
            raise ValueError("duplicate track identifier")
        ids.add(trajectory.identifier)
        track = TrackSeries.from_trajectory(trajectory)
        coordinates = [p.xy for p in track.samples if p.xy is not None]
        if coordinates:
            xs, ys = zip(*coordinates)
            box = min(xs), min(ys), max(xs), max(ys)
        else:
            box = None
        band_cache, facts, zone_cache = {}, {}, {}
        merged = None
        for case in cases:
            sample = case.question.identifier
            tally = counts[sample]
            normal = pools[sample]
            fill = relaxed[sample]
            can_fill = allow_fill and len(normal) < case.question.top_k
            short = track.span.seconds < case.duration
            if short:
                tally["below_track_duration"] += 1
                if not can_fill or (len(fill) == capacity and fill[-1][0][0] == 1):
                    continue
            required_regions = {case.events[key][2] for key in case.regions}
            observed = {}
            for region in sorted(required_regions | set(case.graph.get("negative_regions", ()))):
                clip = case.clips[region]
                if clip.vertices not in zone_cache:
                    zone_cache[clip.vertices] = observed_visits(track, clip, box)
                observed[region] = zone_cache[clip.vertices]
            missing_regions = [name for name in sorted(required_regions) if not observed[name]]
            if missing_regions and not short:
                tally["no_required_region_contact"] += 1
            level = 2 if short else 1 if missing_regions else 0
            if level and not can_fill:
                continue
            if level == 0:
                tally["necessary_pool"] += 1
            pool = fill if level else normal
            if len(pool) == capacity and level > pool[-1][0][0]:
                continue
            if merged is None:
                merged = merge_compatible_events(track, _events(track, resolution, requested), resolution)
            clips = {key: case.clips[case.events[key][2]] for key in case.regions}
            choices = _choices(track, case, merged, observed, band_cache)
            distance = _track_clock(trajectory, merged, case)
            negative = {name for name in case.graph.get("negative_regions", ()) if observed[name]}
            exact = (strict_chain(trajectory, track, case, choices, clips, negative, distance, facts)
                     if level == 0 else None)
            if exact is not None:
                tally["strict"] += 1
            if strict_only:
                if exact is not None and len(normal) < 5:
                    normal.append(((0,), {"id": trajectory.identifier,
                                          "chain": {key: [span.start, span.end] for key, span in exact.items()}}))
                continue
            fixed = static_checks(case, distance, negative)
            bound = 1.0 if exact is not None else upper_bound(case, choices, fixed)
            if (len(pool) == capacity and level == pool[-1][0][0]
                    and bound + 1e-8 < -pool[-1][0][1]):
                continue
            score, chain, checks = score_chain(track, case, choices, clips, facts, band_cache, fixed,
                                              exact=exact, start_utc=trajectory.start_time)
            order = (level, -score, exact is None, trajectory.identifier)
            position = bisect_left(pool, order, key=lambda item: item[0])
            if position >= capacity:
                continue
            evidence = _evidence(trajectory, track, case, merged, chain, observed,
                                 (0 if exact is not None else 4,),
                                 {check["id"]: check["value"] == 1 for check in checks})
            evidence["unmet"] = [check["id"] for check in checks if check["value"] == 0]
            evidence["partial"] = [check["id"] for check in checks if 0 < check["value"] < 1]
            evidence.update(soft_score=round(score, 8), strict=exact is not None, constraints=checks)
            if allow_fill:
                evidence["candidate_source"] = "fill" if level else "strict" if exact is not None else "soft"
                if level:
                    evidence["relaxation"] = {
                        "duration_floor_s": case.duration,
                        "below_duration_floor": short,
                        "missing_region_contact": missing_regions,
                    }
                    if short:
                        evidence["unmet"].append("总时长下界")
            pool.insert(position, (order, evidence))
            del pool[capacity:]
        if len(ids) % 1000 == 0:
            print(f"tracks scanned: {len(ids)}", flush=True)
    result = {}
    for case in cases:
        sample = case.question.identifier
        normal = pools[sample]
        candidates = [item for _, item in normal]
        if allow_fill and len(normal) < case.question.top_k:
            candidates.extend(item for _, item in relaxed[sample][:(capacity - len(normal))])
        result[sample] = candidates
    return result, counts, ids


def prepare_shortlists(source, p5_candidates, calibration, output, *, all_queries=False):
    manifest = read_manifest(source)
    context = make_context("stage2", manifest)
    p5 = _read(p5_candidates)
    frozen = _read(calibration)
    if p5["manifest"] != manifest or p5["dataset"] != context.version or frozen["dataset"] != context.version:
        raise ValueError("baseline and calibration must match the exact source release")
    questions = {q.identifier: q for q in iter_questions(source, context, "retrieval")}
    if len(questions) != 100 or questions.keys() != p5["queries"].keys():
        raise ValueError("P5 graphs must cover exactly the 100 release queries")
    chosen = list(questions) if all_queries else [
        sample for sample, entry in p5["queries"].items() if entry["candidates"][-1]["tier"] == "coverage_fill"]
    if not all_queries and len(chosen) != 61:
        raise ValueError("expected exactly the 61 frozen P5 coverage-fill queries")
    cases = [prepare(questions[sample], p5["queries"][sample]["graph"]) for sample in chosen]
    output.mkdir(parents=True)
    started = monotonic()
    resolution = frozen["tolerances"]["height"]["abs"]
    pools, counts, ids = scan(iter_csv_tracks(source, context), cases, resolution, allow_fill=all_queries)
    if ids != set(p5["track_ids"]) or len(ids) != 15000 or manifest != read_manifest(source):
        raise ValueError("P7 scan did not cover the same library and inputs")
    coverage, entries = {}, {}
    for case in cases:
        sample = case.question.identifier
        top = pools[sample][0] if pools[sample] else None
        matches = counts[sample]["strict"]
        coverage[sample] = {"p5_strict": p5["queries"][sample]["tier_counts"].get("strict", 0),
                            "p7_strict": matches, "top_k": case.question.top_k,
                            "reaches_top_k": matches >= case.question.top_k,
                            **dict(counts[sample]), "closest": top}
        entries[sample] = {"graph": case.graph, "candidates": pools[sample]}
        if all_queries:
            entries[sample]["necessary_pool"] = counts[sample]["necessary_pool"]
    summary = {"dataset": context.version, "tracks": len(ids), "queries": coverage,
               "strict_top_k_queries": sum(row["reaches_top_k"] for row in coverage.values()),
               "p5_strict_total": sum(row["p5_strict"] for row in coverage.values()),
               "p7_strict_total": sum(row["p7_strict"] for row in coverage.values()),
               "pools_with_20": sum(len(pools[sample]) == 20 for sample in pools),
               "pools_below_top_k": [sample for sample in chosen if len(pools[sample]) < questions[sample].top_k],
               "pools_needing_fill": {sample: {"necessary": counts[sample]["necessary_pool"],
                                               "top_k": questions[sample].top_k,
                                               "fills": sum(item.get("candidate_source") == "fill"
                                                            for item in pools[sample])}
                                      for sample in chosen if counts[sample]["necessary_pool"] < questions[sample].top_k},
               "scan_seconds": round(monotonic() - started, 4), "source_p5_sha256": _hash(p5_candidates),
               "code_sha256": _code_hash(), "height_resolution_m": resolution}
    _save(output / "strict_report.json", summary)
    _save(output / "shortlists.json", {"manifest": manifest, "dataset": context.version, "track_ids": sorted(ids),
                                      "queries": entries, "strict_top_k_queries": summary["strict_top_k_queries"],
                                      "code_sha256": summary["code_sha256"], "full_release": all_queries})
    print(json.dumps({key: value for key, value in summary.items() if key != "queries"}), flush=True)


def rank_shortlists(source, shortlist_path, output, reuse=None):
    bundle = _read(shortlist_path)
    manifest = read_manifest(source)
    context = make_context("stage2", manifest)
    if bundle["manifest"] != manifest or bundle["dataset"] != context.version:
        raise ValueError("shortlists belong to a different release")
    queries = {q.identifier: q for q in iter_questions(source, context, "retrieval")}
    ids = set(bundle["track_ids"])
    full_release = bundle.get("full_release", False)
    expected_queries = 100 if full_release else 61
    if (len(ids) != 15000 or len(bundle["queries"]) != expected_queries
            or not bundle["queries"].keys() <= queries.keys()):
        raise ValueError("incomplete shortlist evidence")
    if not full_release and bundle["strict_top_k_queries"] == len(bundle["queries"]):
        raise ValueError("all 61 queries already reach strict top_k")
    ordered = [q for q in queries.values() if q.identifier in bundle["queries"]]
    skipped, work = [], []
    for q in ordered:
        entry = bundle["queries"][q.identifier]
        tracks = [candidate["id"] for candidate in entry["candidates"]]
        if len(tracks) < q.top_k:
            skipped.append({"sample_id": q.identifier, "necessary_pool": len(tracks), "top_k": q.top_k})
            continue
        if len(tracks) > SHORTLIST or len(tracks) != len(set(tracks)) or set(tracks) - ids:
            raise ValueError("shortlist failed membership or count checks")
        if full_release and any(candidate.get("candidate_source") not in SOURCE_TYPES for candidate in entry["candidates"]):
            raise ValueError(f"candidate source missing for {q.identifier}")
        work.append((q, entry, build_prompt(q, entry, shortlist=True)))
    if full_release and skipped:
        raise ValueError(f"relaxed shortlists still incomplete: {skipped}")
    if not work:
        raise ValueError("no necessary pool reaches top_k")
    config = LLMConfig.from_env(concurrency=4, max_attempts=2)
    client = RankingChatClient(config)
    source_hash = _hash(shortlist_path)

    def fingerprint(shortlist_hash):
        return sha256(json.dumps([shortlist_hash, config.model, config.endpoint, config.concurrency]).encode()).hexdigest()

    cached = {}
    if reuse is not None:
        previous = _read(reuse / "run_manifest.json")
        sidecar = _read(reuse / "submission.jsonl.manifest.json")
        if (previous["dataset"] != context.version or sidecar["provenance"]["config_identity"] != fingerprint(
                previous["shortlist_sha256"]) or _hash(reuse / "submission.jsonl") != previous["sha256"]):
            raise ValueError("previous rankings have a different release, model endpoint, or result hash")
        prior_prompts = _read(reuse / "prompts.json")
        prior_orders = {row["样本编号"]: [item["航迹编号"] for item in row["结果"]]
                        for row in load_submission(reuse / "submission.jsonl")}
        prior_decisions = {row["sample_id"]: row for line in
                           (reuse / "decisions.jsonl").read_text(encoding="utf-8").splitlines()
                           if (row := json.loads(line))["status"] == "model"}
        for q, entry, prompt in work:
            sample = q.identifier
            old = prior_decisions.get(sample)
            if old is None or prior_prompts.get(sample) != prompt:
                continue
            ids = [candidate["id"] for candidate in entry["candidates"]]
            numbers = old["candidate_numbers"]
            if (len(numbers) == len(set(numbers)) == q.top_k
                    and all(type(n) is int and 1 <= n <= len(ids) for n in numbers)
                    and old["ids"] == prior_orders[sample] == [ids[n - 1] for n in numbers]):
                cached[sample] = old
    output.mkdir(parents=True)
    _save(output / "prompts.json", {q.identifier: prompt for q, _, prompt in work})

    def rerank(item):
        q, entry, prompt = item
        if q.identifier in cached:
            return cached[q.identifier]
        outcome = client.rank(q, entry, prompt, shortlist=True)
        return {"sample_id": q.identifier, "candidate_count": len(entry["candidates"]), **outcome}

    results = []
    started = monotonic()
    with ThreadPoolExecutor(max_workers=config.concurrency) as workers:
        with (output / "decisions.jsonl").open("x", encoding="utf-8", newline="\n") as stream:
            for result in workers.map(rerank, work):
                results.append(result)
                stream.write(json.dumps(result, ensure_ascii=False, allow_nan=False) + "\n")
                stream.flush()
                if len(results) % 10 == 0:
                    print(f"queries ranked: {len(results)}", flush=True)
    if manifest != read_manifest(source):
        raise ValueError("release changed during P7 rank")
    records = [{"样本编号": row["sample_id"],
                "结果": [{"序号": i, "航迹编号": track} for i, track in enumerate(row["ids"], 1)]} for row in results]
    specs = [SubmissionSampleSpec(q.identifier, "task2", top_k=q.top_k, allowed_item_ids={
        item["id"] for item in entry["candidates"]}) for q, entry, _ in work]
    written = write_submission(output / "submission.jsonl", records, specs,
                               SubmissionProvenance(context.version, config.model, fingerprint(source_hash), _code_hash()))
    if validate_submission(load_submission(written.path), specs) != tuple(records):
        raise ValueError("rank readback did not match model decisions")
    report = {"dataset": context.version, "model": config.model, "shortlist_sha256": source_hash,
              "candidate_sha256": source_hash, "candidate_mode": "graded_shortlist",
              "queries": len(ordered), "ranked_queries": len(results), "skipped_necessary_pool": skipped,
              "model_queries": sum(row["status"] == "model" for row in results),
              "fallback_queries": sum(row["status"] == "fallback" for row in results),
              "reused_model_queries": len(cached),
              "new_requests": sum(row["attempts"] for row in results if row["sample_id"] not in cached),
              "mean_seconds": round(mean(row["seconds"] for row in results), 4),
              "wall_seconds": round(monotonic() - started, 4), "sha256": written.sha256,
              "submission_sha256": written.sha256}
    if full_release:
        source_rows, categories, selected_counts, shortlist_counts = {}, Counter(), Counter(), Counter()
        for row in results:
            sample = row["sample_id"]
            entry = bundle["queries"][sample]
            sources = {item["id"]: item["candidate_source"] for item in entry["candidates"]}
            short = Counter(sources.values())
            selected = Counter(sources[track] for track in row["ids"])
            category = max(selected, key=SOURCE_TYPES.index)
            categories[category] += 1
            selected_counts.update(selected)
            shortlist_counts.update(short)
            fills = {item["id"]: item["relaxation"] for item in entry["candidates"]
                     if item["candidate_source"] == "fill"}
            source_rows[sample] = {
                "category": category, "necessary_pool": entry["necessary_pool"],
                "shortlist_counts": {kind: short[kind] for kind in SOURCE_TYPES},
                "selected_counts": {kind: selected[kind] for kind in SOURCE_TYPES},
                "selected_tracks": [{"id": track, "source": sources[track]} for track in row["ids"]],
                "fill_candidates": fills, "model_status": row["status"],
            }
        report.update(source_queries={kind: categories[kind] for kind in SOURCE_TYPES},
                      selected_source_counts={kind: selected_counts[kind] for kind in SOURCE_TYPES},
                      shortlist_source_counts={kind: shortlist_counts[kind] for kind in SOURCE_TYPES},
                      fallback_ids=[row["sample_id"] for row in results if row["status"] == "fallback"])
        _save(output / "candidate_sources.json", source_rows)
    _save(output / "run_manifest.json", report)
    print(json.dumps(report), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    prepare_parser, rank_parser = sub.add_parser("prepare"), sub.add_parser("rank")
    prepare_parser.add_argument("--p5-candidates", type=Path, required=True)
    prepare_parser.add_argument("--calibration", type=Path, required=True)
    prepare_parser.add_argument("--all-queries", action="store_true", help="scan all 100 queries and allow recorded completion")
    rank_parser.add_argument("--shortlists", type=Path, required=True)
    rank_parser.add_argument("--reuse-rank", type=Path)
    for command in (prepare_parser, rank_parser):
        command.add_argument("--input-dir", type=Path, required=True)
        command.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    source, output = args.input_dir.resolve(), args.output_dir.resolve()
    if source.is_relative_to(output) or output.is_relative_to(source):
        parser.error("output directory must be disjoint from the release")
    if args.mode == "prepare":
        prepare_shortlists(source, args.p5_candidates, args.calibration, output, all_queries=args.all_queries)
    else:
        rank_shortlists(source, args.shortlists, output, args.reuse_rank)


if __name__ == "__main__":
    main()
