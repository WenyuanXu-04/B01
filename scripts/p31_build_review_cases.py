"""Build the blinded-review candidate pack from the three local ADS-B days.

@req REQ-54 External review candidates keep source and observation evidence.
"""

from __future__ import annotations

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, deque
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import random
import sys
import tarfile
from time import perf_counter

import numpy as np

import p31_predicates as v1


OUTPUT = v1.ROOT / "outputs/p31_20261208/review_pack"
A_REPORT = v1.OUTPUT / "predicate_feasibility.json"
SEED = 20261208
QUOTAS = {"hold": 48, "fluct": 48, "boundary": 24}
SMALL_MIN = 12
MAX_PER_AIRCRAFT = 2
JUDGE_SECONDS = 180
CONTEXT_SECONDS = 60
CHECKPOINT_VERSION = "002b1-observed-180-v1"
WAVE_JUDGE_OFFSETS = (45, 75, 30, 90, 15, 105, 0, 120)


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def archive_identity(day):
    return [{"path": path.relative_to(v1.ROOT).as_posix(), "bytes": stat.st_size,
             "mtime_ns": stat.st_mtime_ns}
            for path in v1.archives_for(day) for stat in (path.stat(),)]


def aircraft_key(icao):
    return hashlib.sha256(f"b01/p31/review/{icao.lower()}".encode("ascii")).hexdigest()


def point_row(point, origin):
    return [round(point.t - origin, 6), point.lat, point.lon, point.alt,
            point.gs, point.trk, point.ground]


def waveform(signal, altitude):
    """Measure v1's smoothed range and sign changes, including near misses."""
    runs = signal.height_runs() if altitude else signal.speed_runs()
    values = signal.alt if altitude else signal.gs
    key = "altitude_deadband_mps" if altitude else "speed_deadband_mps2"
    deadband = v1.WAVE[key]
    radius = v1.WAVE["smoothing_s"] / 2
    for first, stop in runs:
        t, x = signal.t[first:stop], values[first:stop]
        if len(t) < 5:
            continue
        left = np.searchsorted(t, t - radius)
        right = np.searchsorted(t, t + radius, side="right")
        smooth = np.array([np.median(x[a:b]) for a, b in zip(left, right)])
        slopes = np.diff(smooth) / np.diff(t)
        strong = np.flatnonzero(abs(slopes) > deadband)
        signs = np.sign(slopes[strong])
        changes = strong[1:][signs[1:] != signs[:-1]]
        yield {"amplitude_m" if altitude else "amplitude_mps": float(np.ptp(smooth)),
               "sign_changes": len(changes), "interval": signal.interval(first, stop),
               "change_times_s": t[changes + 1].tolist()}


def wave_hit(signal, altitude):
    """Delegate the positive decision to the frozen v1 detector."""
    if altitude:
        return v1.detect_wave_channel(signal, signal.height_runs(), signal.alt, "altitude_m",
                                      v1.WAVE["min_altitude_range_m"],
                                      v1.WAVE["altitude_deadband_mps"])
    return v1.detect_wave_channel(signal, signal.speed_runs(), signal.gs, "ground_speed_mps",
                                  v1.WAVE["min_speed_range_mps"],
                                  v1.WAVE["speed_deadband_mps2"])


def hold_metrics(points, start, stop):
    """Measure the judging interval bracketed by its adjacent real observations."""
    times = [p.t for p in points]
    left, right = bisect_right(times, start) - 1, bisect_left(times, stop)
    if left < 0 or right == len(points):
        return None
    bracket = v1.Signals(points[left:right + 1])
    if list(bracket.height_runs()) != [(0, len(bracket.t))]:
        return None
    return {"max_deviation_m": float(max(abs(bracket.alt - np.median(bracket.alt)))),
            "mean_vertical_rate_mps": float((bracket.alt[-1] - bracket.alt[0]) /
                                            (bracket.t[-1] - bracket.t[0])),
            "interval": bracket.interval(0, len(bracket.t))}


def judge_bounds(start, offset=CONTEXT_SECONDS):
    return start + offset, start + offset + JUDGE_SECONDS


def classify(start, points, offset=CONTEXT_SECONDS, window_evidence=None):
    """Return eligible strata and auditor-only measurements for one A-v1 window."""
    judge_start, judge_end = judge_bounds(start, offset)
    times = [p.t for p in points]
    first = bisect_left(times, judge_start)
    last = bisect_left(times, judge_end)
    if last - first < 5:
        return (), None, "insufficient_judge_points"

    judge_points = points[first:last]
    judge = v1.Signals(judge_points)
    covered = max((judge.t[b - 1] - judge.t[a] for a, b in judge.height_runs()), default=0)
    if covered < JUDGE_SECONDS - v1.CONTINUITY_GAP:
        return (), None, "insufficient_contiguous_judge_altitude"

    if window_evidence is None:
        window = v1.Signals(points)
        window_evidence = (v1.detect_altitude_hold(window), wave_hit(window, altitude=True))
    hold, height_wave = window_evidence
    center_wave = wave_hit(judge, altitude=True)
    center_hold = hold_metrics(points, judge_start, judge_end)
    local_hold = bool(center_hold and
                      center_hold["max_deviation_m"] <= v1.HOLD["max_median_deviation_m"] and
                      abs(center_hold["mean_vertical_rate_mps"]) <=
                      v1.HOLD["max_abs_mean_vertical_rate_mps"])

    strata = []
    if hold is not None and local_hold and height_wave is None and center_wave is None:
        strata.append("hold")
    if height_wave is not None and center_wave is not None and hold is None and not local_hold:
        strata.append("fluct")

    height_metrics = list(waveform(judge, altitude=True))
    near = [m for m in height_metrics
            if m["sign_changes"] == v1.WAVE["min_sign_changes"] - 1
            and m["amplitude_m"] >= v1.WAVE["min_altitude_range_m"]]
    speed_wave = wave_hit(judge, altitude=False)
    reasons = []
    if center_hold and 25 <= center_hold["max_deviation_m"] <= 35:
        reasons.append("hold_max_deviation_25_to_35_m")
    if near and center_wave is None and height_wave is None:
        reasons.append("height_wave_one_sign_change_short")
    if speed_wave is not None and height_wave is None and center_wave is None and local_hold:
        reasons.append("speed_wave_with_stable_altitude")
    if reasons:
        strata.append("boundary")
    if not strata:
        reason = ("both_window_height_predicates" if hold and height_wave else
                  "window_positive_outside_judge" if hold or height_wave else
                  "no_target_or_near_threshold")
        return (), None, reason

    wave_metrics = (dict(amplitude_m=center_wave["peak_to_peak"],
                         sign_changes=center_wave["sign_changes"],
                         interval=center_wave["interval"],
                         change_times_s=center_wave["change_times_s"])
                    if center_wave is not None else
                    max(near or height_metrics,
                        key=lambda item: (item["sign_changes"], item["amplitude_m"]), default=None))
    return strata, {
        "alt_hold": local_hold,
        "alt_fluct": center_wave is not None,
        "max_dev_m": center_hold["max_deviation_m"] if center_hold else None,
        "sign_changes": wave_metrics["sign_changes"] if wave_metrics else None,
        "amplitude_m": wave_metrics["amplitude_m"] if wave_metrics else None,
        "gs_fluct": speed_wave is not None,
        "window_v1": {"alt_hold": hold is not None, "alt_fluct": height_wave is not None},
        "hold_evidence": center_hold,
        "height_wave_evidence": wave_metrics,
        "speed_wave_evidence": speed_wave,
        "boundary_reasons": reasons,
    }, None


def context_slice(fragment, times, start, offset):
    """Return the raw-index span containing both 60 s flanks of the judge."""
    judge_start, judge_end = judge_bounds(start, offset)
    context_start, context_end = judge_start - CONTEXT_SECONDS, judge_end + CONTEXT_SECONDS
    if context_start < times[0] or context_end > times[-1]:
        return None
    left, right = bisect_left(times, context_start), bisect_left(times, context_end)
    if left == right or times[left] >= judge_start or times[right - 1] < judge_end:
        return None
    return [fragment[left].raw_index, fragment[right - 1].raw_index]


def candidate_for(start, window, fragment, times):
    strata, auto, reason = classify(start, window)
    context = context_slice(fragment, times, start, CONTEXT_SECONDS)
    if "fluct" in strata and context is not None:
        return strata, auto, context, CONTEXT_SECONDS, None

    # A fixed center can cut a real height-wave event in half. Try predeclared
    # offsets only for windows already positive for that v1 height predicate.
    possible_wave = (auto["window_v1"]["alt_fluct"] and not auto["window_v1"]["alt_hold"]
                     if auto else reason in {"window_positive_outside_judge",
                                             "insufficient_contiguous_judge_altitude",
                                             "insufficient_judge_points"})
    if possible_wave:
        signal = v1.Signals(window)
        height_wave = wave_hit(signal, altitude=True)
        if height_wave is not None and v1.detect_altitude_hold(signal) is None:
            for offset in WAVE_JUDGE_OFFSETS:
                alternate_context = context_slice(fragment, times, start, offset)
                if alternate_context is None:
                    continue
                alt_strata, alt_auto, _ = classify(start, window, offset, (None, height_wave))
                if "fluct" in alt_strata:
                    return alt_strata, alt_auto, alternate_context, offset, None

    if not strata:
        return (), None, None, None, reason
    if context is None:
        return (), None, None, None, "insufficient_context_points"
    return strata, auto, context, CONTEXT_SECONDS, None


def scan(day, prefix_mib, expected):
    timer = perf_counter()
    limit = prefix_mib * 2**20
    diagnostics, discarded = Counter(), Counter()
    candidates = []
    with v1.DayTar(v1.archives_for(day)) as stream, tarfile.open(fileobj=stream, mode="r|") as archive:
        last_offset = -1
        for member in archive:
            if limit and archive.offset > limit:
                break
            last_offset = archive.offset
            if not member.isfile() or not Path(member.name).name.startswith("trace_full_"):
                continue
            diagnostics["traces_read"] += 1
            if not limit and diagnostics["traces_read"] % 16000 == 0:
                print(f"{day}: {diagnostics['traces_read']} traces, {perf_counter() - timer:.0f} s",
                      file=sys.stderr, flush=True)
            body = archive.extractfile(member).read()
            if len(body) != member.size:
                raise ValueError(f"truncated trace member at offset {member.offset_data}")
            payload = v1.uncompress(body)
            if not v1.BOX_CANDIDATE.search(payload) and not v1.EXPONENT.search(payload):
                continue
            record = json.loads(payload)
            trace = record["trace"]
            if not any(v1.numeric(row[1]) and v1.numeric(row[2]) and v1.inside(row[1], row[2])
                       for row in trace):
                continue
            points = v1.parse_points(trace)
            if not isinstance(record.get("icao"), str) or not v1.numeric(record.get("timestamp")):
                raise ValueError(f"missing trace identity or timestamp at offset {member.offset_data}")
            identity = aircraft_key(record["icao"])
            for leg in v1.raw_legs(points, diagnostics):
                origin = leg[0].t
                for fragment in v1.box_fragments(leg, diagnostics):
                    times = [p.t for p in fragment]
                    for start, window in v1.eligible(fragment, v1.WINDOW):
                        diagnostics["eligible_windows"] += 1
                        small = all(v1.inside(p.lat, p.lon, v1.SMALL) for p in window)
                        diagnostics["eligible_small_box"] += small
                        strata, auto, context, offset, reason = candidate_for(start, window, fragment, times)
                        if not strata:
                            discarded[reason] += 1
                            continue
                        candidates.append({
                            "day": day, "icao_hash": identity, "start": start, "origin": origin,
                            "small": small, "strata": strata, "auto": auto,
                            "context_indices": context, "judge_offset_s": offset,
                            "offset": member.offset_data, "size": member.size,
                            "first_index": window[0].raw_index, "last_index": window[-1].raw_index,
                        })
        if not limit:
            stream.verify_end(last_offset)
        parts = stream.input_manifest()
    if not limit:
        if diagnostics["eligible_windows"] != expected["eligible_windows"]["by_day"][day]:
            raise ValueError(f"{day}: regenerated eligible count disagrees with experiment A")
        fingerprints = {item["path"]: item["sha256"] for item in expected["inputs"]}
        if any(item["sha256"] != fingerprints.get(item["path"]) for item in parts):
            raise ValueError(f"{day}: archive digest disagrees with experiment A")
    return {"checkpoint_version": CHECKPOINT_VERSION, "day": day, "complete": not bool(limit),
            "criteria_version": v1.VERSION, "predicate_sha256": v1.source_hash(),
            "archive_identity": archive_identity(day), "parts": parts,
            "elapsed_seconds": round(perf_counter() - timer, 2), "peak_rss_mib": v1.peak_rss_mib(),
            "diagnostics": dict(diagnostics), "discarded": dict(discarded), "candidates": candidates}


@dataclass
class Edge:
    target: int
    reverse: int
    capacity: int
    cost: int


class Flow:
    """Find a deterministic minimum-cost assignment under aircraft and quota caps."""

    def __init__(self):
        self.nodes = {}
        self.graph = []

    def node(self, name):
        if name not in self.nodes:
            self.nodes[name] = len(self.graph)
            self.graph.append([])
        return self.nodes[name]

    def add(self, source, target, capacity, cost=0):
        a, b = self.node(source), self.node(target)
        edge = Edge(b, len(self.graph[b]), capacity, cost)
        self.graph[b].append(Edge(a, len(self.graph[a]), 0, -cost))
        self.graph[a].append(edge)
        return edge

    def assign(self, total):
        source, sink = self.nodes["source"], self.nodes["sink"]
        graph = self.graph
        sent = 0
        while sent < total:
            distances = [float("inf")] * len(graph)
            parents = [None] * len(graph)
            in_queue = [False] * len(graph)
            distances[source] = 0
            queue = deque([source])
            while queue:
                here = queue.popleft()
                in_queue[here] = False
                for edge in graph[here]:
                    distance = distances[here] + edge.cost
                    if edge.capacity <= 0 or distance >= distances[edge.target]:
                        continue
                    distances[edge.target] = distance
                    parents[edge.target] = (here, edge)
                    if not in_queue[edge.target]:
                        in_queue[edge.target] = True
                        queue.append(edge.target)
            if parents[sink] is None:
                break
            node = sink
            while node != source:
                node, edge = parents[node]
                edge.capacity -= 1
                graph[edge.target][edge.reverse].capacity += 1
            sent += 1
        return sent


def select(candidates, quotas, minimum_small, seed=SEED):
    """Meet class and aircraft quotas, then prioritize day balance and small-box coverage."""
    order = sorted(candidates, key=lambda c: (c["day"], c["start"], c["icao_hash"], c["offset"]))
    random.Random(seed).shuffle(order)
    size = sum(quotas.values())
    for day_penalty, box_bonus in ((size + 1, 1), (1, size + 1)):
        flow = Flow()
        for day in v1.DAYS:
            for category, quota in quotas.items():
                flow.add((category, day), category, quota // len(v1.DAYS))
                flow.add((category, day), category, quota, day_penalty)
        for category, quota in quotas.items():
            flow.add(category, "sink", quota)
        aircraft = set()
        edges = []
        for index, item in enumerate(order):
            identity = item["icao_hash"]
            plane = ("aircraft", identity)
            if identity not in aircraft:
                flow.add("source", plane, MAX_PER_AIRCRAFT)
                aircraft.add(identity)
            node = ("window", index)
            flow.add(plane, node, 1, -box_bonus if item["small"] else 0)
            for category in item["strata"]:
                if category in quotas:
                    edges.append((index, category,
                                  flow.add(node, (category, item["day"]), 1)))
        if not order:
            raise ValueError("no review candidates were found")
        if flow.assign(size) != size:
            raise ValueError("not enough distinct aircraft and candidates for the class quotas")
        chosen = [(order[i], category) for i, category, edge in edges if edge.capacity == 0]
        if sum(item["small"] for item, _ in chosen) >= minimum_small:
            random.Random(seed).shuffle(chosen)
            return chosen
    raise ValueError(f"only {sum(item['small'] for item, _ in chosen)} feasible small-box windows, "
                     f"required {minimum_small}")


def relative_evidence(auto, origin):
    """Put the hidden audit timestamps on the same clock as review points."""
    normalized = dict(auto)
    for key in ("hold_evidence", "height_wave_evidence", "speed_wave_evidence"):
        event = auto[key]
        if event:
            normalized[key] = dict(event)
            for field in ("interval", "change_times_s"):
                if field in event:
                    normalized[key][field] = [round(t - origin, 6) for t in event[field]]
    return normalized


def build_case(number, item, category, parts):
    record = v1.read_member(v1.archives_for(item["day"]), item["offset"], item["size"])
    if aircraft_key(record["icao"]) != item["icao_hash"]:
        raise ValueError("stored trace identity no longer matches")
    context_first, context_last = item["context_indices"]
    raw_first = min(context_first, item["first_index"])
    raw_last = max(context_last, item["last_index"])
    fresh = []
    for point in v1.parse_points(record["trace"][raw_first:raw_last + 1]):
        if not point.flags & 1 and (not fresh or point.t > fresh[-1].t):
            fresh.append(point)
    points = [p for p in fresh if item["first_index"] <= p.raw_index + raw_first <= item["last_index"]]
    context = [p for p in fresh if context_first <= p.raw_index + raw_first <= context_last]
    start, origin = item["start"], item["origin"]
    if (len(points) < v1.WINDOW["min_points"] or
            points[-1].t - points[0].t < v1.WINDOW["min_coverage_s"] or
            points[0].t < start or points[-1].t >= start + v1.WINDOW["window_s"] or
            not all(v1.inside(p.lat, p.lon) for p in points)):
        raise ValueError("replayed points do not satisfy the Experiment A window contract")
    categories, auto, _ = classify(start, points, item["judge_offset_s"])
    if category not in categories or auto != item["auto"]:
        raise ValueError("replayed candidate stratum or evidence differs from checkpoint")
    judge_start, judge_end = judge_bounds(start, item["judge_offset_s"])
    before = [point_row(p, origin) for p in context if p.t < judge_start]
    after = [point_row(p, origin) for p in context if p.t >= judge_end]
    if not before or not after:
        raise ValueError("replayed judgment interval has missing context")
    return {
        "case_id": f"B{number:03d}", "strata": category, "day": item["day"],
        "icao_hash": item["icao_hash"], "box": "small" if item["small"] else "wide_only",
        "window_start_s": round(start - origin, 6),
        "judge_start_s": round(judge_start - origin, 6),
        "judge_end_s": round(judge_end - origin, 6),
        "points": [point_row(p, origin) for p in points],
        "context_before_s": before, "context_after_s": after,
        "auto": relative_evidence(auto, origin), "seed": SEED, "criteria_version": v1.VERSION,
        "source_file": {"archive_parts": parts, "member_offset_bytes": item["offset"],
                        "member_bytes": item["size"], "trace_time_origin_utc":
                        v1.iso_utc(record["timestamp"] + origin)},
    }


def pool_counts(items):
    return {category: sum(category in c["strata"] for c in items) for category in QUOTAS}


def day_summary(data):
    return {"day": data["day"], "elapsed_seconds": data["elapsed_seconds"],
            "peak_rss_mib": data["peak_rss_mib"], "diagnostics": data["diagnostics"],
            "candidate_pool": pool_counts(data["candidates"]),
            "candidate_pool_small": pool_counts([c for c in data["candidates"] if c["small"]]),
            "unique_candidate_windows": len(data["candidates"]), "discarded": data["discarded"]}


def checkpoint(day, expected):
    path = OUTPUT / f"review_candidates_{day}.json"
    if path.exists():
        data = load_json(path)
        if (not data["complete"] or data["day"] != day or data["criteria_version"] != v1.VERSION
                or data["checkpoint_version"] != CHECKPOINT_VERSION
                or data["predicate_sha256"] != v1.source_hash()
                or data["archive_identity"] != archive_identity(day)
                or data["diagnostics"]["eligible_windows"] != expected["eligible_windows"]["by_day"][day]):
            raise ValueError(f"checkpoint is incompatible with the requested scan: {path}")
        print(f"Resumed {path.name}", flush=True)
    else:
        data = scan(day, 0, expected)
        v1.atomic_json(path, data)
        print(f"Wrote {path.name}", flush=True)
    print(json.dumps(day_summary(data), sort_keys=True), flush=True)
    return data


def publish(days):
    candidates = [candidate for day in days for candidate in day["candidates"]]
    chosen = select(candidates, QUOTAS, SMALL_MIN)
    parts = {day["day"]: day["parts"] for day in days}
    cases = [build_case(i, item, category, parts[item["day"]])
             for i, (item, category) in enumerate(chosen, 1)]
    cases_path = OUTPUT / "cases.json"
    v1.atomic_json(cases_path, cases)
    digest = hashlib.sha256(cases_path.read_bytes()).hexdigest()
    by_day = {category: {day: sum(r["strata"] == category and r["day"] == day for r in cases)
                         for day in v1.DAYS} for category in QUOTAS}
    by_box = {category: {box: sum(r["strata"] == category and r["box"] == box for r in cases)
                         for box in ("small", "wide_only")} for category in QUOTAS}
    discarded = Counter()
    for day in days:
        discarded.update(day["discarded"])
    discarded["eligible_candidate_not_selected"] = len(candidates) - len(cases)
    notes = [
        "Candidate pools can overlap by stratum. Each selected window has exactly one assigned stratum.",
        "The 180 s judgment interval defaults to center. A v1 height wave can use a predeclared offset when center misses it.",
        "Context arrays contain the nominal 60 s flanks, within the same continuous box fragment.",
        "Times are seconds from the original leg start. Point arrays are never resampled or interpolated.",
        "The height-hold judgment uses the nearest actual observations bracketing its bounds, without interpolation.",
        "auto is audit data. Consumers must hide auto, strata, and source fingerprint from blind reviewers.",
    ]
    stats = {"criteria_version": v1.VERSION, "seed": SEED, "cases": len(cases),
             "cases_bytes": cases_path.stat().st_size, "cases_sha256": digest,
             "target_by_class": QUOTAS, "by_class_day": by_day, "by_class_box": by_box,
             "small_box_total": sum(c["box"] == "small" for c in cases),
             "shifted_judge_cases": sum(item["judge_offset_s"] != CONTEXT_SECONDS for item, _ in chosen),
             "unique_aircraft": len({c["icao_hash"] for c in cases}),
             "max_windows_per_aircraft": max(Counter(c["icao_hash"] for c in cases).values()),
             "candidate_pool": pool_counts(candidates), "unique_candidate_windows": len(candidates),
             "by_day": {day["day"]: day_summary(day) for day in days},
             "discarded": dict(discarded), "notes": notes}
    v1.atomic_json(OUTPUT / "case_stats.json", stats)
    print(json.dumps(stats, sort_keys=True), flush=True)


def smoke(prefix_mib, expected):
    days = [scan(day, prefix_mib, expected) for day in v1.DAYS]
    for day in days:
        print(json.dumps(day_summary(day), sort_keys=True), flush=True)
    candidates = [c for day in days for c in day["candidates"]]
    chosen = select(candidates, {category: 1 for category in QUOTAS}, 0)
    for number, (item, category) in enumerate(chosen, 1):
        data = next(day for day in days if day["day"] == item["day"])
        case = build_case(number, item, category, data["parts"])
        assert abs(case["judge_end_s"] - case["judge_start_s"] - JUDGE_SECONDS) < 1e-6
        assert case["context_before_s"] and case["context_after_s"]
    print("Smoke passed: one replayable case from each stratum.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix-mib", type=int, default=0,
                        help="read this many MiB per day for a smoke check without writing outputs")
    args = parser.parse_args()
    if args.prefix_mib < 0:
        parser.error("--prefix-mib must be nonnegative")
    expected = load_json(A_REPORT)
    if expected["criteria_version"] != v1.VERSION or expected["implementation_sha256"] != v1.source_hash():
        raise ValueError("v1 predicates differ from the frozen Experiment A report")
    if args.prefix_mib:
        smoke(args.prefix_mib, expected)
    else:
        OUTPUT.mkdir(parents=True, exist_ok=True)
        publish([checkpoint(day, expected) for day in v1.DAYS])


if __name__ == "__main__":
    main()
