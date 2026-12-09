"""Analytic positive tracks for whole-query detector regression (@req REQ-49)."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
from bisect import bisect_right
from itertools import accumulate
from math import cos, pi, radians, sin
from pathlib import Path
from random import Random
from types import SimpleNamespace

from p13_regions import ROOT, read
from b01.data.readers import iter_questions, make_context, read_manifest
from b01.tools.continuous_events import merge_compatible_events
from b01.tools.kinematics import Sample, Span, TrackSeries
from b01.tools.region_intervals import CrossingWindows, EvidenceRegionClip, RegionPath
from p5_candidates import _events, prepare
from p5_retrieval import _save
from p7_retrieval import _choices, _track_clock, strict_chain
from p12_distances import nearest_chain


QUERIES = (5, 7, 8, 10, 11, 12, 15, 18, 19, 22)
VARIANTS = (0, 1, 2, 3, 101, 102, 103)
SHAPE_VARIANTS = (201, 202, 203)
METRES_PER_DEGREE = 111_195.0


def triangle(t, period):
    return 1 - 4 * abs(t % period / period - 0.5)


def circle(distance, length, side):
    radius = length / (2 * pi)
    angle = distance / radius
    return radius * sin(angle), side * radius * (1 - cos(angle))


def stadium(distance, length, side, straight_fraction):
    distance %= length
    straight = straight_fraction * length
    half_turn = length / 2 - straight
    radius = half_turn / pi
    if distance < straight:
        return distance, 0.0
    if distance < length / 2:
        angle = (distance - straight) / radius
        return straight + radius * sin(angle), side * radius * (1 - cos(angle))
    x, y = stadium(distance - length / 2, length, side, straight_fraction)
    return straight - x, side * 2 * radius - y


def plan(number, variant):
    """Durations and co-occurrences come from the query text, in seconds."""
    rng = Random(number * 10_000 + variant)
    stretch = rng.uniform(0.975, 1.045) if variant else 1.0
    scale = lambda seconds: round(stretch * seconds)
    speed = (46 if number == 19 else 44 if number in (12, 18) else 66 if number == 22 else 78)
    speed += rng.uniform(-2, 2) if variant else 0
    orientation = rng.uniform(-0.48, 0.48) if variant and number not in (11, 12) else 0
    side = -1 if variant % 2 else 1
    straight_fraction = rng.uniform(0.27, 0.30) if variant else 0.285
    leading = {5: scale(415), 12: 455, 19: scale(440)}.get(number, 0)
    duration = scale({5: 1140, 7: 1140, 8: 1420, 10: 1840, 11: 850,
                      12: 1100, 15: 1460, 18: 1480, 19: 820, 22: 900}[number])
    laps = 3 if number in (8, 15, 18) else 2
    last = leading + duration + (410 if number == 11 else 140 if number == 5 else 0)
    speed_switch = 6 * 220
    hold_switch = scale(510 if number == 7 else 700)
    height_period = 220 if number == 12 else 250
    amplitude = rng.uniform(120, 160) if variant else 140
    shape_stress = variant in SHAPE_VARIANTS

    def speed_at(t):
        if number == 12 and t < leading:
            approach_speed = 20 if shape_stress else 25
            return approach_speed + (speed - approach_speed) * max(0, t - (leading - 60)) / 60
        return speed + 17 * triangle(min(t, speed_switch), 220) if number == 10 else speed

    def height_at(t):
        if number == 15:
            return 420
        if number == 7:
            return 3600 + 1.25 * max(0, t - hold_switch)
        if number == 8:
            return 5300 - 1.1 * max(0, t - hold_switch)
        if number in (12, 18):
            return 4300 + amplitude * triangle(max(0, t - leading), height_period)
        return 4300

    start, end = leading, leading + duration
    shape = Span(start, end)
    events = {
        5: {"c": Span(0, start), "m": shape},
        7: {"m": shape, "s": Span(0, hold_switch), "u": Span(hold_switch, end)},
        8: {"m": shape, "s": Span(0, hold_switch), "d": Span(hold_switch, end)},
        10: {"m": shape, "v": Span(0, speed_switch), "s": Span(speed_switch, end)},
        11: {"m": shape, "s": Span(0, last)},
        12: {"m": shape, "h": shape},
        15: {"m": shape},
        18: {"m": shape, "h": shape},
        19: {"c": Span(0, start), "m": shape},
        22: {"v": Span(0, last)},
    }[number]
    distance = [0.0]
    for t in range(1, last + 1):
        distance.append(distance[-1] + (speed_at(t - 1) + speed_at(t)) / 2)
    travelled = distance[end] - distance[start]
    joint_fraction = (0.43, 0.55, 0.47)[variant % 3] if shape_stress else 0.5
    joint = distance[start + int(duration * joint_fraction)] - distance[start]
    weights = [1 + 0.12 * sin(2 * pi * i / laps + pi / 3) if shape_stress else 1 for i in range(laps)]
    lap_edges = tuple(accumulate((travelled * w / sum(weights) for w in weights), initial=0))

    def position(t):
        move = distance[t] - distance[start]
        if number == 22 or t < start:
            x, y = move, 0.0
        elif number == 11 and t > end:
            x, y = distance[t] - distance[end], 0.0
        elif number == 5 and t > end:
            x, y = distance[t] - distance[end], 0.0
        elif number in (7, 10):
            x, y = circle(move, joint, side) if move <= joint else circle(move - joint, travelled - joint, -side)
        else:
            lap_index = min(laps - 1, bisect_right(lap_edges, move) - 1)
            lap = lap_edges[lap_index + 1] - lap_edges[lap_index]
            phase = move - lap_edges[lap_index]
            if number in (8, 19):
                x, y = circle(phase, lap, side)
            else:
                straight = straight_fraction + (0.018 * (-1) ** lap_index if shape_stress else 0)
                # A direct cruise-to-racetrack transition needs a visible onset.
                shift = straight * lap if number == 5 else 0
                x, y = stadium(phase + shift, lap, side, straight)
                x -= shift
        return x * cos(orientation) - y * sin(orientation), x * sin(orientation) + y * cos(orientation)

    return last, speed, position, height_at, speed_at, events


def make_track(case, number, variant):
    last, speed, position, height, velocity, truth = plan(number, variant)
    region = next(iter(case.question.regions), None)
    vertices = [(float(x), float(y)) for x, y in region.vertices] if region else [(0, 0)]
    west, east = min(x for x, _ in vertices), max(x for x, _ in vertices)
    lon = (east + west) / 2
    lat = sum(y for _, y in vertices) / len(vertices)
    lon_scale = METRES_PER_DEGREE * cos(radians(lat))
    if number == 5:
        lon = west + 0.88 * (east - west)
    if number == 11:
        lon = east - (1080 - truth["m"].end) * speed / lon_scale
    if number == 12:
        lon = west - position(truth["m"].start - 360)[0] / lon_scale
    if number in (18, 19):
        lat -= (1 if variant % 2 == 0 else -1) * (0.016 if number == 18 else 0.048)
    rng = Random(14_123 + number * 10_000 + variant)
    stride = 5 if variant in SHAPE_VARIANTS[1:] else 1
    times = (range(last + 1) if stride == 1 else
             [0, *(t + rng.randint(-1, 1) for t in range(stride, last - 1, stride)), last])
    noise = 0 if variant == 0 else 1
    dropped = set()
    if noise:
        dropped.update(rng.sample(range(6, last - 5), last // 100))
        gap = last // 3 + variant % 23
        gap_size = (8 if variant in SHAPE_VARIANTS else 2) + variant % 3
        dropped.update(range(gap, gap + gap_size))
    samples = []
    for t in times:
        if t in dropped:
            continue
        x, y = position(t)
        x += noise * rng.uniform(-0.45, 0.45)
        y += noise * rng.uniform(-0.45, 0.45)
        h = height(t) + noise * rng.uniform(-0.42, 0.42)
        v = velocity(t) + noise * rng.uniform(-0.085, 0.085)
        samples.append(Sample(t, lon + x / lon_scale, lat + y / METRES_PER_DEGREE, h, v))
    return TrackSeries(samples), truth, len(set(times) & dropped), stride


def evaluate(case, number, variant, resolution, event_detector=None):
    track, truth, dropped, stride = make_track(case, number, variant)
    trajectory = SimpleNamespace(start_time=datetime(2025, 1, 1, tzinfo=timezone.utc))
    path = RegionPath(track)
    local = {region.identifier: EvidenceRegionClip(region).observe(path) for region in case.question.regions}
    visits = {zone: obs.visits for zone, obs in local.items()}
    visited = {zone: obs.contact for zone, obs in local.items()}
    clips = {key: CrossingWindows(local[case.events[key][2]],
                                  "观测时间范围" not in case.question.instruction) for key in case.regions}
    truth_choices = {key: (truth[key],) if key in truth else visits[spec[2]] for key, spec in case.events.items()}
    negatives = {key for key in case.graph.get("negative_regions", ()) if visited[key]}
    if track.span.seconds < case.duration:
        raise ValueError(f"{number}/{variant} has insufficient ground-truth duration")
    oracle = strict_chain(trajectory, track, case, truth_choices, clips, negatives, 0, {})
    if oracle is None:
        _, _, misses = nearest_chain(trajectory, track, case, truth_choices, visited, clips, {}, {})
        raise ValueError(f"{number}/{variant} is not a supported positive: {[miss.record() for miss in misses]}")
    requested = {spec[0] for spec in case.events.values()}
    if event_detector is None:
        events = merge_compatible_events(track, _events(track, resolution, requested), resolution)
    else:
        events = event_detector(track, resolution, requested)
    clock = _track_clock(trajectory, events, case)
    choices = _choices(track, case, events, visits, {})
    chain = strict_chain(trajectory, track, case, choices, clips, negatives, clock, {})
    missed = []
    closest = None
    if chain is None:
        _, closest, misses = nearest_chain(trajectory, track, case, choices, visited, clips, {}, {})
        missed = [miss.record() for miss in misses]
        if not missed:
            raise AssertionError("strict and nearest constraint evaluation disagree")

    def windows(mapping):
        return {node: [span.start, span.end] if span else None for node, span in mapping.items()}

    return {"variant": variant, "partition": ("shape" if variant in SHAPE_VARIANTS
                                             else "holdout" if variant >= 100 else "development"),
            "samples": len(track.samples), "nominal_step_s": stride, "dropped_samples": dropped,
            "truth": windows(oracle),
            "hit": chain is not None, "observed": windows(chain or closest), "failed_constraints": missed,
            "candidate_counts": {key: len(spans) for key, spans in choices.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--partition", choices=("development", "holdout", "shape", "all"), default="all")
    parser.add_argument("--detector", choices=("baseline", "cadence"), default="baseline")
    args = parser.parse_args()
    comparison = read(ROOT / "outputs/p11_20261203/retrieval_scan.json")
    resolution = read(ROOT / "outputs/p8_20261202/retrieval_scan/strict_report.json")["height_resolution_m"]
    context = make_context("stage2", read_manifest(args.input_dir))
    if context.version != comparison["dataset"]:
        raise ValueError("require the original stage2 queries")
    questions = {int(q.identifier.rsplit("_", 1)[1]): q for q in iter_questions(args.input_dir, context, "retrieval")}
    from p14_detection import detect

    detector = detect if args.detector == "cadence" else None
    report = {}
    for number in QUERIES:
        question = questions[number]
        case = prepare(question, comparison["by_query"][question.identifier]["graph"])
        variants = (SHAPE_VARIANTS if args.partition == "shape" else
                    [variant for variant in VARIANTS if args.partition == "all"
                     or (variant >= 100) == (args.partition == "holdout")])
        rows = [evaluate(case, number, variant, resolution, detector) for variant in variants]
        failures = Counter(f"{miss['id']}:{miss['type']}" for row in rows for miss in row["failed_constraints"])
        report[question.identifier] = {
            "instruction": question.instruction, "strict_hits": sum(row["hit"] for row in rows),
            "samples": len(rows), "failures": failures, "cases": rows,
        }
        print(number, report[question.identifier]["strict_hits"], len(rows), failures, flush=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    _save(args.output, {"dataset": context.version, "partition": args.partition,
                        "detector": args.detector, "by_query": report})


if __name__ == "__main__":
    main()
