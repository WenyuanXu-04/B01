"""P31 experiment A: count frozen v1 predicates in external dense tracks.

@req REQ-54 External trajectory labels must retain their observation evidence.
This is a CPU-only corpus audit. It does not read competition tracks.
"""

from __future__ import annotations

import argparse
import bisect
import ctypes
from datetime import datetime, timezone
import gzip
import hashlib
import json
import math
from pathlib import Path
import random
import re
import sys
import tarfile
from collections import Counter
from dataclasses import dataclass
from time import perf_counter
from typing import NamedTuple

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
ARCHIVES = ROOT / "data/external/globe_history"
OUTPUT = ROOT / "outputs/p31_20261207"
VERSION = "v1-pre-registered-20261207T2345"
EVIDENCE = "P31 experiment A — 12-predicate feasibility on 3-day dense ADS-B archive"
DAYS = tuple(f"2026-12-0{n}" for n in (1, 2, 3))
BOX = dict(lat_min=15.0, lat_max=25.0, lon_min=105.0, lon_max=120.0)
SMALL = dict(lat_min=18.0, lat_max=22.0, lon_min=110.0, lon_max=116.0)
WINDOW = dict(window_s=300, stride_s=150, min_points=60, min_coverage_s=240)
LONG_WINDOW = dict(WINDOW, window_s=900, stride_s=450)
USABLE_RATE = 0.02
STOP_COUNT = 7
SEED = 20261207
FT_M = 0.3048
KT_MS = 0.514444
FPM_MS = FT_M / 60
LEG_GAP = 300
CONTINUITY_GAP = 30
METERS_PER_LAT_DEG = 111_320.0
ORBIT = dict(min_directional_turn_deg=270, min_direction_consistency=0.85,
             max_radius_cv=0.35, min_headings=6, max_gap_s=CONTINUITY_GAP)
ARC = dict(ORBIT, min_directional_turn_deg=90, excludes_orbit=True,
           sensitivity_min_closest_radius_km=2)
STAIR = dict(platform_count=3, min_platform_s=60, max_median_deviation_m=30,
             max_platform_abs_slope_mps=1, min_step_m=150, min_total_m=300,
             sensitivity_min_step_m=300, max_gap_s=CONTINUITY_GAP)
WAVE = dict(smoothing_s=15, min_sign_changes=3, min_altitude_range_m=50,
            min_speed_range_mps=15, altitude_deadband_mps=0.5,
            speed_deadband_mps2=0.05, max_gap_s=CONTINUITY_GAP)
RETURN = dict(endpoint_heading_s=30, min_headings_per_endpoint=3,
              heading_difference_gt_deg=135, endpoint_distance_lt_km=3,
              min_path_km=20, max_gap_s=CONTINUITY_GAP)
STEADY = dict(min_duration_s=180, max_speed_sd_mps=2, slope_reference_s=60,
              max_abs_change_mps=0.15, sensitivity_max_abs_change_mps=0.50,
              max_gap_s=CONTINUITY_GAP)
TREND = dict(max_duration_s=60, min_net_change_mps=8,
             min_direction_fraction=0.8, min_nonzero_differences=6,
             max_gap_s=CONTINUITY_GAP)
HOLD = dict(min_duration_s=180, max_median_deviation_m=30,
            max_abs_mean_vertical_rate_mps=0.5, max_gap_s=CONTINUITY_GAP)
DESCENT = dict(min_drop_m=300, max_mean_vertical_rate_mps=-1.5,
               terminal_speed_points=3, max_terminal_median_speed_mps=150,
               max_terminal_baro_altitude_m=3000, max_gap_s=CONTINUITY_GAP)
LAND = dict(max_each_gap_s=15, min_first_ground_speed_mps=20,
            consecutive_ground_points=2)
GROUND = dict(min_taxi_duration_s=60, taxi_mean_speed_min_mps=2,
              taxi_mean_speed_max_mps=15, min_parked_duration_s=120,
              parked_all_speed_lt_mps=2, max_gap_s=CONTINUITY_GAP)

PREDICATES = (
    ("orbit", "盘旋", ORBIT),
    ("fly_around", "绕飞", {"reason": "missing_query_reference", "proxy": "geometric_arc_proxy"}),
    ("staircase", "阶梯", STAIR),
    ("fluctuation", "波动", WAVE),
    ("out_and_back", "往返", RETURN),
    ("steady_speed", "匀速", STEADY),
    ("acceleration", "加速", dict(TREND, direction=1)),
    ("deceleration", "减速", dict(TREND, direction=-1)),
    ("altitude_hold", "保持", HOLD),
    ("approach", "进近", {"reason": "missing_runway_and_agl", "proxy": "low_altitude_descent_proxy"}),
    ("touchdown", "接地", LAND),
    ("taxi_or_parked", "滑行停放", GROUND),
)
PROXIES = (
    ("geometric_arc_proxy", "绕飞", ARC),
    ("low_altitude_descent_proxy", "进近", DESCENT),
)
NAMES = tuple(name for name, _, _ in PREDICATES + PROXIES)
UNKNOWN = {"fly_around", "approach"}
LONG_NAMES = {"orbit", "staircase", "out_and_back"}


def iso_utc(seconds=None):
    time = (datetime.now(timezone.utc) if seconds is None
            else datetime.fromtimestamp(seconds, timezone.utc))
    return time.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def peak_rss_mib():
    if sys.platform != "win32":
        import resource
        units = 1 if sys.platform == "darwin" else 1024
        return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * units / 2**20, 2)

    class MemoryCounters(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_uint32), ("page_faults", ctypes.c_uint32)] + [
            (name, ctypes.c_size_t) for name in (
                "peak_working_set", "working_set", "quota_peak_paged", "quota_paged",
                "quota_peak_nonpaged", "quota_nonpaged", "pagefile", "peak_pagefile"
            )
        ]

    counters = MemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    kernel = ctypes.windll.kernel32
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    psapi = ctypes.windll.psapi.GetProcessMemoryInfo
    psapi.argtypes = (ctypes.c_void_p, ctypes.POINTER(MemoryCounters), ctypes.c_uint32)
    if not psapi(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError()
    return round(counters.peak_working_set / 2**20, 2)


class DayTar:
    """Read one split tar and hash each physical input during its only full pass."""

    def __init__(self, paths):
        self.paths = paths
        self.sizes = [path.stat().st_size for path in paths]
        self.hashes = [hashlib.sha256() for _ in paths]
        self.part_bytes = [0] * len(paths)
        self.stream = None
        self.part = 0
        self.offset = 0

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        if self.stream is not None:
            self.stream.close()

    def read(self, size):
        chunks = []
        while size > 0 and self.part < len(self.paths):
            if self.stream is None:
                self.stream = self.paths[self.part].open("rb")
            chunk = self.stream.read(size)
            if not chunk:
                if self.part_bytes[self.part] != self.sizes[self.part]:
                    raise ValueError(f"input length changed: {self.paths[self.part]}")
                self.stream.close()
                self.stream = None
                self.part += 1
                continue
            self.part_bytes[self.part] += len(chunk)
            self.hashes[self.part].update(chunk)
            self.offset += len(chunk)
            chunks.append(chunk)
            size -= len(chunk)
        return b"".join(chunks)

    def verify_end(self, offset):
        # tarfile may stop on one zero header or on a damaged header. Verify the
        # complete trailer from the padded end of the final member independently.
        size = sum(self.sizes)
        if offset < 0 or offset % 512 or size - offset < 1024:
            raise ValueError(f"incomplete tar end at byte {offset}")
        with self.paths[-1].open("rb") as tail:
            part_start = size - self.sizes[-1]
            if offset < part_start:
                raise ValueError("tar ended before the final slice")
            tail.seek(offset - part_start)
            while chunk := tail.read(1024 * 1024):
                if chunk.strip(b"\0"):
                    raise ValueError(f"unexpected data after last tar member at byte {offset}")
        while self.read(1024 * 1024):
            pass
        if self.offset != size:
            raise ValueError("not all archive bytes were read")

    def input_manifest(self):
        return [dict(path=path.relative_to(ROOT).as_posix(), bytes=size,
                     sha256=digest.hexdigest() if consumed == size else None,
                     bytes_read=consumed)
                for path, size, digest, consumed in
                zip(self.paths, self.sizes, self.hashes, self.part_bytes)]


class Point(NamedTuple):
    raw_index: int
    t: float
    lat: float
    lon: float
    alt: float | None
    gs: float | None
    trk: float | None
    ground: int
    flags: int
    vertical_rate: float | None
    geom_alt: float | None
    geom_rate: float | None


def numeric(value):
    return type(value) in (int, float) and math.isfinite(value)


def scaled(value, factor):
    return float(value) * factor if numeric(value) else None


def parse_points(trace):
    points = []
    for index, row in enumerate(trace):
        if len(row) < 12 or not numeric(row[0]) or not numeric(row[1]) or not numeric(row[2]):
            raise ValueError(f"invalid time/coordinates or short trace entry at {index}")
        alt = scaled(row[3], FT_M)
        ground = 1 if row[3] == "ground" else 0 if alt is not None else -1
        points.append(Point(index, row[0], row[1], row[2], alt,
                            scaled(row[4], KT_MS), scaled(row[5], 1), ground,
                            row[6] or 0, scaled(row[7], FPM_MS),
                            scaled(row[10], FT_M), scaled(row[11], FPM_MS)))
    return points


def inside(lat, lon, box=BOX):
    return (box["lat_min"] <= lat <= box["lat_max"]
            and box["lon_min"] <= lon <= box["lon_max"])


def raw_legs(points, diagnostics):
    start = 0
    for i in range(1, len(points)):
        delta = points[i].t - points[i - 1].t
        if delta < 0:
            diagnostics["backwards_time_breaks"] += 1
        if points[i].flags & 2 or delta > LEG_GAP or delta < 0:
            yield points[start:i]
            start = i
    if points:
        yield points[start:]


def box_fragments(leg, diagnostics):
    fresh = []
    for point in leg:
        if not inside(point.lat, point.lon):
            if fresh:
                yield fresh
                fresh = []
            continue
        if point.flags & 1:
            continue
        if fresh and point.t == fresh[-1].t:
            diagnostics["duplicate_time_points_skipped"] += 1
            continue
        yield_gap = fresh and point.t - fresh[-1].t > LEG_GAP
        if yield_gap:
            # An entire span of stale locations does not provide continuous
            # coverage. New-leg flags were already applied to the raw records.
            yield fresh
            fresh = []
        fresh.append(point)
    if fresh:
        yield fresh


def eligible(fragment, settings):
    times = [point.t for point in fragment]
    start = times[0]
    size = settings["window_s"]
    while start + size <= times[-1]:
        first = bisect.bisect_left(times, start)
        stop = bisect.bisect_left(times, start + size, lo=first)
        if (stop - first >= settings["min_points"]
                and times[stop - 1] - times[first] >= settings["min_coverage_s"]):
            yield start, fragment[first:stop]
        start += settings["stride_s"]


@dataclass(frozen=True)
class Signals:
    points: list[Point]

    def __post_init__(self):
        for name, column, dtype in (
            ("t", Point.t, float),
            ("lat", Point.lat, float),
            ("lon", Point.lon, float),
            ("alt", Point.alt, float),
            ("gs", Point.gs, float),
            ("trk", Point.trk, float),
            ("ground", Point.ground, int),
            ("flags", Point.flags, int),
        ):
            object.__setattr__(self, name, np.array([column.__get__(p) for p in self.points], dtype=dtype))

    def runs(self, mask, sources=None):
        cuts = np.diff(self.t) > CONTINUITY_GAP
        if sources is not None:
            cuts |= sources[1:] != sources[:-1]
        idx = np.flatnonzero(mask)
        if len(idx):
            ends = np.flatnonzero((np.diff(idx) != 1) | cuts[idx[:-1]]) + 1
            for run in np.split(idx, ends):
                yield int(run[0]), int(run[-1]) + 1

    def air_heading_runs(self):
        return self.runs((self.ground == 0) & np.isfinite(self.trk))

    def height_runs(self, barometric_only=False):
        geom = (self.flags & 8) != 0
        defined = (self.ground == 0) & np.isfinite(self.alt)
        if barometric_only:
            defined &= ~geom
        return self.runs(defined, geom)

    def speed_runs(self):
        return self.runs(np.isfinite(self.gs))

    def ground_speed_runs(self):
        return self.runs((self.ground == 1) & np.isfinite(self.gs))

    def interval(self, first, stop):
        return [float(self.t[first]), float(self.t[stop - 1])]


def xy_metres(lat, lon):
    return np.column_stack(((lon - lon[0]) * METERS_PER_LAT_DEG * np.cos(np.radians(lat[0])),
                            (lat - lat[0]) * METERS_PER_LAT_DEG))


def turn_metrics(heading):
    delta = (np.diff(heading) + 180) % 360 - 180
    clockwise = np.maximum(delta, 0).sum()
    counterclockwise = -np.minimum(delta, 0).sum()
    dominant = max(clockwise, counterclockwise)
    return float(dominant), float(clockwise), float(counterclockwise)


def circle_metrics(xy):
    parameters, _, rank, _ = np.linalg.lstsq(
        np.column_stack((2 * xy, np.ones(len(xy)))), np.square(xy).sum(axis=1), rcond=None
    )
    if rank < 3:
        return None
    center = parameters[:2]
    radii = np.linalg.norm(xy - center, axis=1)
    mean_radius = radii.mean()
    if mean_radius == 0:
        return None
    return dict(radius_cv=float(radii.std() / mean_radius), mean_radius_m=float(mean_radius),
                closest_radius_m=float(radii.min()), center_xy_m=center.tolist())


def detect_turns(signal, orbit_only=False):
    hits = {}
    for first, stop in signal.air_heading_runs():
        count = stop - first
        if count < ORBIT["min_headings"]:
            continue
        turn, clockwise, counterclockwise = turn_metrics(signal.trk[first:stop])
        threshold = (ORBIT if orbit_only else ARC)["min_directional_turn_deg"]
        if turn < threshold:
            continue
        consistency = turn / (clockwise + counterclockwise)
        if consistency < ORBIT["min_direction_consistency"]:
            continue
        circle = circle_metrics(xy_metres(signal.lat[first:stop], signal.lon[first:stop]))
        if not circle or circle["radius_cv"] > ORBIT["max_radius_cv"]:
            continue
        info = dict(circle, interval=signal.interval(first, stop), heading_points=count,
                    directional_turn_deg=turn, clockwise_deg=clockwise,
                    counterclockwise_deg=counterclockwise, direction_consistency=consistency)
        if turn >= ORBIT["min_directional_turn_deg"]:
            return {"orbit": info}
        hits.setdefault("geometric_arc_proxy", info)
        if circle["closest_radius_m"] >= ARC["sensitivity_min_closest_radius_km"] * 1000:
            hits.setdefault("arc_radius_2_km", info)
    return hits


class Moments:
    """Linear fits and population SD on inclusive ranges using prefix sums."""

    def __init__(self, t, x):
        self.t = t - t[0]
        self.x = x - x[0]
        self.prefix = [np.r_[0.0, np.cumsum(value)] for value in
                       (self.t, self.x, self.t**2, self.x**2, self.t * self.x)]

    def fit(self, begin, ends):
        n = ends - begin + 1
        st, sx, st2, sx2, stx = [p[ends + 1] - p[begin] for p in self.prefix]
        denominator = st2 - st**2 / n
        slope = (stx - st * sx / n) / denominator
        variance = np.maximum(0, sx2 / n - (sx / n)**2)
        return slope, np.sqrt(variance)


class StableBands:
    """Exact interval medians with a prefix count for each observed altitude."""

    def __init__(self, altitude, radius):
        self.altitude = altitude
        self.radius = radius
        self.levels, indices = np.unique(altitude, return_inverse=True)
        counts = np.zeros((len(altitude) + 1, len(self.levels)), dtype=np.int32)
        counts[np.arange(1, len(altitude) + 1), indices] = 1
        self.counts = np.cumsum(counts, axis=0, dtype=np.int32)

    def bounds(self, begin, first_end):
        values = self.altitude[begin:]
        lows = np.minimum.accumulate(values)
        highs = np.maximum.accumulate(values)
        bad = np.flatnonzero(highs - lows > 2 * self.radius)
        stop = begin + int(bad[0]) if len(bad) else len(self.altitude)
        return np.arange(first_end, stop), lows, highs

    def medians(self, begin, ends):
        start_value = self.altitude[begin]
        left = np.searchsorted(self.levels, start_value - 2 * self.radius)
        right = np.searchsorted(self.levels, start_value + 2 * self.radius, side="right")
        counts = self.counts[ends + 1, left:right] - self.counts[begin, left:right]
        cumulative = np.cumsum(counts, axis=1)
        length = ends - begin + 1
        lo = np.argmax(cumulative >= ((length + 1) // 2)[:, None], axis=1)
        hi = np.argmax(cumulative >= (length // 2 + 1)[:, None], axis=1)
        return (self.levels[left + lo] + self.levels[left + hi]) / 2


def platforms(t, alt):
    minimum = STAIR["min_platform_s"]
    radius = STAIR["max_median_deviation_m"]
    first_ends = np.searchsorted(t, t + minimum)
    moments = Moments(t, alt)
    bands = StableBands(alt, radius)
    for begin, first_end in enumerate(first_ends):
        if first_end == len(t):
            break
        ends, lows, highs = bands.bounds(begin, first_end)
        if not len(ends):
            continue
        slopes, _ = moments.fit(begin, ends)
        selected = abs(slopes) <= STAIR["max_platform_abs_slope_mps"]
        ends, slopes = ends[selected], slopes[selected]
        if not len(ends):
            continue
        medians = bands.medians(begin, ends)
        valid = np.maximum(highs[ends - begin] - medians, medians - lows[ends - begin]) <= radius
        seen = set()
        for end, slope, median in zip(ends[valid], slopes[valid], medians[valid]):
            if median not in seen:
                seen.add(median)
                yield begin, int(end), float(median), float(slope)


def staircase_triplet(candidates, step):
    """Find a qualifying chronological triple without counting overlapping plateaus."""
    by_end = sorted(range(len(candidates)), key=lambda i: candidates[i][1])
    first_up = first_down = second_up = second_down = None
    predecessors = []
    cursor = 0
    for begin, _, height, _ in candidates:
        while cursor < len(by_end) and candidates[by_end[cursor]][1] < begin:
            index = by_end[cursor]
            middle = candidates[index]
            next_up, next_down = predecessors[index]
            if first_up is None or middle[2] < first_up[2]:
                first_up = middle
            if first_down is None or middle[2] > first_down[2]:
                first_down = middle
            if next_up is not None and (second_up is None or middle[2] < second_up[1][2]):
                second_up = (next_up, middle)
            if next_down is not None and (second_down is None or middle[2] > second_down[1][2]):
                second_down = (next_down, middle)
            cursor += 1

        current = candidates[len(predecessors)]
        if second_up is not None and height - second_up[1][2] >= step:
            if height - second_up[0][2] >= STAIR["min_total_m"]:
                return (*second_up, current)
        if second_down is not None and second_down[1][2] - height >= step:
            if second_down[0][2] - height >= STAIR["min_total_m"]:
                return (*second_down, current)

        predecessors.append((
            first_up if first_up is not None and height - first_up[2] >= step else None,
            first_down if first_down is not None and first_down[2] - height >= step else None,
        ))
    return None


def detect_staircase(signal):
    hits = {}
    for first, stop in signal.height_runs():
        t = signal.t[first:stop]
        alt = signal.alt[first:stop]
        if t[-1] - t[0] < STAIR["platform_count"] * STAIR["min_platform_s"]:
            continue
        if np.ptp(alt) < STAIR["min_total_m"]:
            continue
        candidates = list(platforms(t, alt))
        for key, threshold in (
            ("staircase", STAIR["min_step_m"]),
            ("staircase_step_300_m", STAIR["sensitivity_min_step_m"]),
        ):
            if key in hits or np.ptp(alt) < 2 * threshold:
                continue
            triple = staircase_triplet(candidates, threshold)
            if triple is None:
                continue
            steps = [right[2] - left[2] for left, right in zip(triple, triple[1:])]
            hits[key] = dict(
                altitude_source="geometric" if signal.flags[first] & 8 else "barometric",
                platforms=[
                    dict(interval=signal.interval(first + a, first + b + 1),
                         median_altitude_m=h, slope_mps=s) for a, b, h, s in triple
                ],
                step_changes_m=steps, total_change_m=sum(steps),
            )
    return hits


def detect_wave_channel(signal, runs, values, field, minimum, deadband):
    for first, stop in runs:
        t = signal.t[first:stop]
        x = values[first:stop]
        if len(t) < 5 or np.ptp(x) < minimum:
            continue
        radius = WAVE["smoothing_s"] / 2
        starts = np.searchsorted(t, t - radius)
        ends = np.searchsorted(t, t + radius, side="right")
        smoothed = np.array([np.median(x[a:b]) for a, b in zip(starts, ends)])
        amplitude = float(np.ptp(smoothed))
        if amplitude < minimum:
            continue
        slope = np.diff(smoothed) / np.diff(t)
        strong = np.flatnonzero(abs(slope) > deadband)
        signs = np.sign(slope[strong])
        flips = strong[1:][signs[1:] != signs[:-1]]
        if len(flips) >= WAVE["min_sign_changes"]:
            return dict(field=field, interval=signal.interval(first, stop),
                        peak_to_peak=amplitude, sign_changes=len(flips),
                        change_times_s=t[flips + 1].tolist())
    return None


def detect_fluctuation(signal):
    height = detect_wave_channel(signal, signal.height_runs(), signal.alt, "altitude_m",
                                 WAVE["min_altitude_range_m"], WAVE["altitude_deadband_mps"])
    speed = detect_wave_channel(signal, signal.speed_runs(), signal.gs, "ground_speed_mps",
                                WAVE["min_speed_range_mps"], WAVE["speed_deadband_mps2"])
    evidence = [hit for hit in (height, speed) if hit is not None]
    return {"channels": evidence} if evidence else None


def circular_mean(degrees):
    radians = np.radians(degrees)
    east = np.sin(radians).mean()
    north = np.cos(radians).mean()
    if np.hypot(east, north) <= np.finfo(float).eps:
        return None
    return float(np.degrees(np.arctan2(east, north)) % 360)


def detect_return(signal):
    t = signal.t
    available = (signal.ground == 0) & np.isfinite(signal.trk)
    begin = available & (t <= t[0] + RETURN["endpoint_heading_s"])
    end = available & (t >= t[-1] - RETURN["endpoint_heading_s"])
    n0, n1 = int(begin.sum()), int(end.sum())
    left = circular_mean(signal.trk[begin]) if n0 >= RETURN["min_headings_per_endpoint"] else None
    right = circular_mean(signal.trk[end]) if n1 >= RETURN["min_headings_per_endpoint"] else None
    if left is None or right is None or np.any(np.diff(t) > RETURN["max_gap_s"]):
        return None, True
    angle = abs((right - left + 180) % 360 - 180)
    if angle <= RETURN["heading_difference_gt_deg"]:
        return None, False
    xy = xy_metres(signal.lat, signal.lon)
    endpoint = float(np.linalg.norm(xy[-1])) / 1000
    if endpoint >= RETURN["endpoint_distance_lt_km"]:
        return None, False
    length = float(np.linalg.norm(np.diff(xy, axis=0), axis=1).sum()) / 1000
    if length < RETURN["min_path_km"]:
        return None, False
    return dict(endpoint_headings_deg=[left, right], endpoint_heading_counts=[n0, n1],
                heading_difference_deg=angle, endpoint_distance_km=endpoint, path_km=length), False


def detect_speed(signal):
    hits = {}
    for first, stop in signal.speed_runs():
        t, speed = signal.t[first:stop], signal.gs[first:stop]
        if t[-1] - t[0] >= STEADY["min_duration_s"]:
            moments = Moments(t, speed)
            for begin, end in enumerate(np.searchsorted(t, t + STEADY["min_duration_s"])):
                if end == len(t) or "steady_speed" in hits:
                    break
                ends = np.arange(end, len(t))
                slopes, sd = moments.fit(begin, ends)
                changes = abs(slopes) * STEADY["slope_reference_s"]
                for key, threshold in (
                    ("steady_speed", STEADY["max_abs_change_mps"]),
                    ("steady_0_50_mps", STEADY["sensitivity_max_abs_change_mps"]),
                ):
                    if key in hits:
                        continue
                    match = np.flatnonzero((sd <= STEADY["max_speed_sd_mps"]) & (changes <= threshold))
                    if len(match):
                        index = int(match[0])
                        hits[key] = dict(interval=signal.interval(first + begin, first + int(ends[index]) + 1),
                                         speed_sd_mps=float(sd[index]),
                                         absolute_change_per_60s_mps=float(changes[index]))
                if "steady_speed" in hits:
                    hits.setdefault("steady_0_50_mps", hits["steady_speed"])
        if len(t) <= TREND["min_nonzero_differences"] or np.ptp(speed) < TREND["min_net_change_mps"]:
            continue
        delta = np.diff(speed)
        nonzero = np.r_[0, np.cumsum(delta != 0)]
        for name, sign in (("acceleration", 1), ("deceleration", -1)):
            if name in hits:
                continue
            agrees = np.r_[0, np.cumsum(sign * delta > 0)]
            window_end = np.searchsorted(t, t + TREND["max_duration_s"], side="right")
            for begin, end in enumerate(window_end):
                ends = np.arange(begin + TREND["min_nonzero_differences"], end)
                counts = nonzero[ends] - nonzero[begin]
                correct = agrees[ends] - agrees[begin]
                change = sign * (speed[ends] - speed[begin])
                match = np.flatnonzero(
                    (counts >= TREND["min_nonzero_differences"])
                    & (correct >= TREND["min_direction_fraction"] * counts)
                    & (change >= TREND["min_net_change_mps"])
                )
                if len(match):
                    index = int(match[0])
                    hits[name] = dict(interval=signal.interval(first + begin, first + int(ends[index]) + 1),
                                      net_change_mps=sign * float(change[index]),
                                      nonzero_differences=int(counts[index]),
                                      directional_differences=int(correct[index]))
                    break
    return hits


def detect_altitude_hold(signal):
    for first, stop in signal.height_runs():
        t, h = signal.t[first:stop], signal.alt[first:stop]
        first_ends = np.searchsorted(t, t + HOLD["min_duration_s"])
        if first_ends[0] == len(t):
            continue
        radius = HOLD["max_median_deviation_m"]
        bands = StableBands(h, radius)
        for begin, end in enumerate(first_ends):
            if end == len(t):
                break
            ends, lows, highs = bands.bounds(begin, end)
            rates = (h[ends] - h[begin]) / (t[ends] - t[begin])
            selected = abs(rates) <= HOLD["max_abs_mean_vertical_rate_mps"]
            ends, rates = ends[selected], rates[selected]
            if not len(ends):
                continue
            medians = bands.medians(begin, ends)
            spans = np.maximum(highs[ends - begin] - medians, medians - lows[ends - begin])
            matches = np.flatnonzero(spans <= radius)
            if len(matches):
                index = int(matches[0])
                return dict(interval=signal.interval(first + begin, first + int(ends[index]) + 1),
                            altitude_source="geometric" if signal.flags[first] & 8 else "barometric",
                            median_altitude_m=float(medians[index]), max_deviation_m=float(spans[index]),
                            mean_vertical_rate_mps=float(rates[index]))
    return None


def detect_descent_proxy(signal):
    for first, stop in signal.height_runs(barometric_only=True):
        terminal_size = DESCENT["terminal_speed_points"]
        if stop - first < terminal_size:
            continue
        drop = signal.alt[first] - signal.alt[stop - 1]
        if drop < DESCENT["min_drop_m"]:
            continue
        rate = -drop / (signal.t[stop - 1] - signal.t[first])
        tail = signal.gs[stop - terminal_size:stop]
        if not np.isfinite(tail).all():
            continue
        speed = float(np.median(tail))
        altitude = float(signal.alt[stop - 1])
        if (rate <= DESCENT["max_mean_vertical_rate_mps"]
                and speed <= DESCENT["max_terminal_median_speed_mps"]
                and altitude <= DESCENT["max_terminal_baro_altitude_m"]):
            return dict(interval=signal.interval(first, stop), altitude_drop_m=float(drop),
                        mean_vertical_rate_mps=float(rate), terminal_speed_mps=tail.tolist(),
                        terminal_speed_median_mps=speed, terminal_baro_altitude_m=altitude)
    return None


def detect_landing(signal):
    t, g, s = signal.t, signal.ground, signal.gs
    gaps = np.diff(t)
    match = np.flatnonzero(
        (g[:-2] == 0) & (g[1:-1] == 1) & (g[2:] == 1)
        & (gaps[:-1] <= LAND["max_each_gap_s"]) & (gaps[1:] <= LAND["max_each_gap_s"])
        & (s[1:-1] >= LAND["min_first_ground_speed_mps"])
    )
    if len(match):
        a = int(match[0])
        return dict(conversion_interval_s=t[a:a + 2].tolist(),
                    confirming_ground_time_s=float(t[a + 2]),
                    first_ground_speed_mps=float(s[a + 1]),
                    gaps_s=gaps[a:a + 2].tolist())
    return None


def detect_ground_motion(signal):
    hits = {}
    for first, stop in signal.ground_speed_runs():
        t, speed = signal.t[first:stop], signal.gs[first:stop]
        if "taxi" not in hits and t[-1] - t[0] >= GROUND["min_taxi_duration_s"]:
            sums = np.r_[0.0, np.cumsum(speed)]
            for begin, end in enumerate(np.searchsorted(t, t + GROUND["min_taxi_duration_s"])):
                if end == len(t):
                    break
                ends = np.arange(end, len(t))
                mean = (sums[ends + 1] - sums[begin]) / (ends - begin + 1)
                match = np.flatnonzero((mean >= GROUND["taxi_mean_speed_min_mps"])
                                      & (mean <= GROUND["taxi_mean_speed_max_mps"]))
                if len(match):
                    index = int(match[0])
                    hits["taxi"] = dict(
                        interval=signal.interval(first + begin, first + int(ends[index]) + 1),
                        point_mean_speed_mps=float(mean[index]))
                    break

        if "parked" not in hits and t[-1] - t[0] >= GROUND["min_parked_duration_s"]:
            limits = np.r_[-1, np.flatnonzero(speed >= GROUND["parked_all_speed_lt_mps"]), len(t)]
            for before, after in zip(limits, limits[1:]):
                begin = int(before + 1)
                if begin < after and t[after - 1] - t[begin] >= GROUND["min_parked_duration_s"]:
                    hits["parked"] = dict(interval=signal.interval(first + begin, first + after),
                                          max_speed_mps=float(speed[begin:after].max()))
                    break
    return hits


def detect(points, long=False):
    signal = Signals(points)
    found = detect_turns(signal, orbit_only=long)
    found.update(detect_staircase(signal))
    returning, unknown = detect_return(signal)
    if returning is not None:
        found["out_and_back"] = returning
    if long:
        return found, unknown

    found.update(detect_speed(signal))
    for name, evidence in (
        ("fluctuation", detect_fluctuation(signal)),
        ("altitude_hold", detect_altitude_hold(signal)),
        ("low_altitude_descent_proxy", detect_descent_proxy(signal)),
        ("touchdown", detect_landing(signal)),
        ("taxi_or_parked", detect_ground_motion(signal)),
    ):
        if evidence:
            found[name] = evidence
    return found, unknown


def archives_for(day):
    return tuple(ARCHIVES / f"v{day.replace('-', '.')}-prod.{part}" for part in ("aa", "ab"))


def day_path(day):
    return OUTPUT / f"predicate_day_{day}.json"


def source_hash():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def atomic_json(path, value):
    from tempfile import NamedTemporaryFile

    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=path.parent,
                                prefix=path.stem + ".", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False, separators=(",", ":"), allow_nan=False, sort_keys=True)
            stream.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


# Byte-level necessary condition for an in-box JSON point. Adjacent integer bins
# include floating-point rounding at a box edge. Scientific notation uses the
# slow path, and every candidate is checked against the exact numeric box.
JSON_NUMBER = rb"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?"
BOX_CANDIDATE = re.compile(
    rb"\[\s*" + JSON_NUMBER + rb"\s*,\s*(?:1[4-9]|2[0-6])(?:\.\d+)?\s*,"
    rb"\s*(?:10[4-9]|11[0-9]|12[01])(?:\.\d+)?\s*,"
)
EXPONENT = re.compile(rb"\d[eE][+-]?\d")


def uncompress(raw):
    return gzip.decompress(raw) if raw.startswith(b"\x1f\x8b") else raw


def decode_trace(raw):
    return json.loads(uncompress(raw))


def summarize_field_availability(trace, points, totals):
    for row, point in zip(trace, points):
        if not inside(point.lat, point.lon):
            continue
        totals["points_in_wide_box"] += 1
        totals["point_in_small_box"] += inside(point.lat, point.lon, SMALL)
        totals["stale"] += bool(point.flags & 1)
        totals["new_leg_flag"] += bool(point.flags & 2)
        totals["ground"] += point.ground == 1
        totals["air_numeric"] += point.ground == 0
        totals["ground_state_unknown"] += point.ground == -1
        totals["ground_with_speed"] += point.ground == 1 and point.gs is not None
        totals["speed"] += point.gs is not None
        totals["heading_or_track"] += point.trk is not None
        totals["vertical_rate_trace7"] += point.vertical_rate is not None
        totals["trace7_rate_flagged_geometric"] += point.vertical_rate is not None and bool(point.flags & 4)
        totals["geometric_altitude_trace10"] += point.geom_alt is not None
        totals["geometric_rate_trace11"] += point.geom_rate is not None
        totals["trace3_altitude_flagged_geometric"] += point.alt is not None and bool(point.flags & 8)
        details = row[8] or {}
        totals["nested_ground_key"] += "ground" in details
        totals["nested_baro_ground"] += details.get("alt_baro") == "ground"


def scan_day(day, prefix_mib):
    timer = perf_counter()
    clip = prefix_mib * 2**20
    paths = archives_for(day)
    with DayTar(paths) as stream, tarfile.open(fileobj=stream, mode="r|") as archive:
        stats, diagnostics, sensitivity, small, legs, long_hits = (Counter() for _ in range(6))
        positives = {name: [] for name in NAMES}
        turn_maxima = []
        end_offset = -1
        for member in archive:
            if clip and archive.offset > clip:
                break
            end_offset = archive.offset
            if not member.isfile() or not Path(member.name).name.startswith("trace_full_"):
                continue
            raw = archive.extractfile(member).read()
            if len(raw) != member.size:
                raise ValueError(f"truncated member: {member.name}")
            diagnostics["traces_read"] += 1
            if not clip and diagnostics["traces_read"] % 16000 == 0:
                print(f"{day}: {diagnostics['traces_read']} traces, {perf_counter() - timer:.0f} s",
                      file=sys.stderr, flush=True)
            payload = uncompress(raw)
            if not BOX_CANDIDATE.search(payload) and not EXPONENT.search(payload):
                continue
            record = json.loads(payload)
            trace = record["trace"]
            if not any(15 <= row[1] <= 25 and 105 <= row[2] <= 120
                       for row in trace if isinstance(row[1], (int, float)) and isinstance(row[2], (int, float))):
                continue
            points = parse_points(trace)
            identity = record.get("icao")
            if not isinstance(identity, str) or not identity or not numeric(record.get("timestamp")):
                raise ValueError(f"missing icao/timestamp: {member.name}")
            summarize_field_availability(trace, points, stats)
            for leg in raw_legs(points, diagnostics):
                leg_hits = set()
                maximum = None
                for fragment in box_fragments(leg, diagnostics):
                    if len(fragment) >= ORBIT["min_headings"]:
                        signal = Signals(fragment)
                        for first, stop in signal.air_heading_runs():
                            if stop - first >= ORBIT["min_headings"]:
                                turn = turn_metrics(signal.trk[first:stop])[0]
                                maximum = turn if maximum is None else max(maximum, turn)
                    for start, window in eligible(fragment, WINDOW):
                        diagnostics["eligible"] += 1
                        in_small = all(inside(point.lat, point.lon, SMALL) for point in window)
                        diagnostics["eligible_small"] += in_small
                        found, unknown = detect(window)
                        diagnostics["out_and_back_unknown"] += unknown
                        for name in found.keys() & positives.keys():
                            locator = [start, identity, member.offset_data, member.size,
                                       window[0].raw_index, window[-1].raw_index]
                            positives[name].append(locator)
                            small[name] += in_small
                            leg_hits.add(name)
                        for name in ("arc_radius_2_km", "staircase_step_300_m", "steady_0_50_mps"):
                            sensitivity[name] += name in found
                        for name in found.get("taxi_or_parked", {}):
                            sensitivity[name] += 1
                    for _, window in eligible(fragment, LONG_WINDOW):
                        diagnostics["eligible_long"] += 1
                        long_found, _ = detect(window, long=True)
                        for name in long_found.keys() & LONG_NAMES:
                            long_hits[name] += 1
                        sensitivity["staircase_900s_step_300_m"] += "staircase_step_300_m" in long_found
                if maximum is not None:
                    turn_maxima.append(maximum)
                legs.update(leg_hits)

        if not clip:
            stream.verify_end(end_offset)
        manifest = stream.input_manifest()
        for item, path in zip(manifest, paths):
            item["mtime_ns"] = path.stat().st_mtime_ns
    data = dict(
        evidence=EVIDENCE, day=day, criteria_version=VERSION, implementation_sha256=source_hash(),
        generated_at_utc=iso_utc(), complete=not bool(clip), prefix_mib=prefix_mib,
        runtime_seconds=round(perf_counter() - timer, 2), peak_rss_mib=peak_rss_mib(),
        inputs=manifest, diagnostics=dict(diagnostics), field_availability=dict(stats),
        eligible_windows=diagnostics["eligible"], eligible_windows_in_small_box=diagnostics["eligible_small"],
        positive_window_ids=positives, positive_windows={name: len(ids) for name, ids in positives.items()},
        positive_windows_small_box=dict(small), leg_level_legs=dict(legs),
        sensitivity_counts=dict(sensitivity), long_window_positive_windows=dict(long_hits),
        maximum_turn_degrees_by_leg=turn_maxima,
    )
    return data


def read_member(paths, offset, size):
    first_size = paths[0].stat().st_size
    if offset >= first_size:
        with paths[1].open("rb") as stream:
            stream.seek(offset - first_size)
            raw = stream.read(size)
    else:
        with paths[0].open("rb") as stream:
            stream.seek(offset)
            raw = stream.read(min(size, first_size - offset))
        if len(raw) < size:
            with paths[1].open("rb") as stream:
                raw += stream.read(size - len(raw))
    if len(raw) != size:
        raise ValueError(f"truncated evidence member at {offset}")
    return decode_trace(raw)


def sample_for(name, identifier):
    day, start, identity, offset, size, low, high = identifier
    record = read_member(archives_for(day), offset, size)
    if record.get("icao") != identity:
        raise ValueError(f"sample member identity changed at {day}:{offset}")
    parsed = parse_points(record["trace"][low:high + 1])
    points = []
    for point in parsed:
        if not point.flags & 1 and (not points or points[-1].t < point.t):
            points.append(point)
    if (len(points) < WINDOW["min_points"] or points[-1].t - points[0].t < WINDOW["min_coverage_s"]
            or any(not inside(point.lat, point.lon) for point in points)
            or points[0].t < start or points[-1].t >= start + WINDOW["window_s"]):
        raise ValueError(f"invalid regenerated window at {day}:{start}")
    found, _ = detect(points)
    if name not in found:
        raise ValueError(f"could not reproduce positive {name} at {day}:{start}")
    why = {
        "orbit": "连续空中观测满足同向累计转角、一致度和拟合半径条件。",
        "geometric_arc_proxy": "连续空中观测满足拟合圆弧代理条件。",
        "staircase": "出现三个连续覆盖的平台及两次同向高度变化。",
        "fluctuation": "平滑信号的幅度和死区化斜率变号次数均达门槛。",
        "out_and_back": "首尾空中航迹角反向，且端点距离及航程均达门槛。",
        "steady_speed": "有效区间的地速标准差与拟合斜率均达门槛。",
        "acceleration": "60 秒内地速净增和同向非零差值均达门槛。",
        "deceleration": "60 秒内地速净降和同向非零差值均达门槛。",
        "altitude_hold": "同源高度的持续时间、高度带及平均垂直率均达门槛。",
        "low_altitude_descent_proxy": "连续空中下降的幅度、速率和末端观测均达代理门槛。",
        "touchdown": "短间隔内由明确空中转为连续两点明确地面，首个地面点速度达门槛。",
        "taxi_or_parked": "连续明确地面观测满足滑行或停放条件。",
    }
    epoch = record["timestamp"]
    return dict(
        date=day, icao=identity, start_s=start, start_utc=iso_utc(epoch + start), timestamp=epoch,
        points=[[p.t, p.lat, p.lon, p.alt, p.gs, p.trk, p.ground] for p in points],
        point_auxiliary=[[p.flags, p.vertical_rate, p.geom_alt, p.geom_rate] for p in points],
        point_auxiliary_fields=["flags", "trace7_vertical_rate_mps", "trace10_geom_alt_m", "trace11_geom_rate_mps"],
        intermediates=found[name], why=why[name],
    )


def per_day(days, getter):
    return {item["day"]: getter(item) for item in days}


def distribution(values):
    if not values:
        return dict(legs=0, p50=None, p90=None, p95=None, maximum=None, at_least_270=0)
    median, p90, p95, highest = np.quantile(values, (0.5, 0.9, 0.95, 1))
    return dict(legs=len(values), p50=float(median), p90=float(p90), p95=float(p95),
                maximum=float(highest),
                at_least_270=sum(turn >= ORBIT["min_directional_turn_deg"] for turn in values))


def minimum_usable_count(total):
    return (total + 49) // 50


def merged_report():
    timer = perf_counter()
    implementation = source_hash()
    days = []
    for day in DAYS:
        data = json.loads(day_path(day).read_text(encoding="utf-8"))
        if (data["day"] != day or not data["complete"] or data["criteria_version"] != VERSION
                or data["implementation_sha256"] != implementation):
            raise ValueError(f"{day}: missing full v1 run from this script version")
        for item, path in zip(data["inputs"], archives_for(day), strict=True):
            status = path.stat()
            if (item["path"] != path.relative_to(ROOT).as_posix() or item["bytes"] != status.st_size
                    or item["mtime_ns"] != status.st_mtime_ns or item["bytes_read"] != status.st_size
                    or not item["sha256"]):
                raise ValueError(f"{day}: input identity changed: {path.name}")
        days.append(data)
    per_wide = per_day(days, lambda item: item["eligible_windows"])
    per_small = per_day(days, lambda item: item["eligible_windows_in_small_box"])
    total = sum(per_wide.values())
    if total == 0:
        raise ValueError("No eligible dense windows")

    notes = [
        "预审抽样只覆盖每天前 192 MiB；本条为全量运行。",
        "每个历日的 .aa 与 .ab 是同一 tar 的物理分卷；按日独立读完并验证 tar 尾部。",
        "小盒为所有有效点均落在小盒内的合格宽盒窗口子集，使用同一锚点。",
        "300 s 与 900 s 均要求整名义窗位于同一裁盒片段，且最少 60 点、首尾覆盖 ≥240 s；窗口右端开区间。",
        "持续类子段在 >30 s 观测缺口或所需字段缺失时断开，接地使用各 ≤15 s 的 v1 条件。",
        "速度类使用有地速的连续观测，标准差和均速按有效点计算；15 s 中值平滑采用以观测时刻为中心的时间邻域。",
        "同源高度使用 trace[3] 与 flags & 8；进近代理限气压高度，末三点为该连续子段末三个有效位置观测。",
        "绕飞和进近缺语义参照，仅附报代理；往返缺有效首尾航迹角或跨 >30 s 缺口的窗口单列为未知。",
        "合格窗与各谓词正例按窗计数；同一原始航段的多个裁盒片段命中只计一次航段。",
    ]

    def sensitivity_count(field):
        per = per_day(days, lambda item: item["sensitivity_counts"].get(field, 0))
        return dict(positive_windows=sum(per.values()), by_day=per)

    def entry(name, label, criteria, number=None):
        per = per_day(days, lambda item: item["positive_windows"][name])
        per_box = per_day(days, lambda item: item["positive_windows_small_box"].get(name, 0))
        ids = sorted((item["day"], *ref) for item in days for ref in item["positive_window_ids"][name])
        count = sum(per.values())
        if len(ids) != count or len(set(ids)) != count:
            raise ValueError(f"inconsistent or duplicated window IDs: {name}")
        samples = [sample_for(name, ref) for ref in random.Random(SEED).sample(ids, min(5, count))]
        if count < 5:
            reason = "主谓词缺少可验证参照" if name in UNKNOWN else "全量仅此数量的正例"
            notes.append(f"{label}（{name}）提供 {count} 个正例样本，{reason}。")
        per_leg = per_day(days, lambda item: item["leg_level_legs"].get(name, 0))
        result = dict(name=name, criteria=criteria, positive_windows=count, rate=count / total,
                      by_day=per, by_box=dict(wide=count, small=sum(per_box.values())),
                      by_day_small_box=per_box, unique_aircraft=len({ref[2] for ref in ids}),
                      dates_with_positive=sum(n > 0 for n in per.values()),
                      leg_level_legs=sum(per_leg.values()), leg_level_by_day=per_leg,
                      sensitivity={}, samples=samples)
        if number is None:
            result["for"] = label
        else:
            result.update(id=number, label_zh=label,
                          main_status="unknown" if name in UNKNOWN else "measurable",
                          usable=None if name in UNKNOWN else count >= minimum_usable_count(total))

        if name in LONG_NAMES:
            positives = per_day(days, lambda item: item["long_window_positive_windows"].get(name, 0))
            windows = per_day(days, lambda item: item["diagnostics"].get("eligible_long", 0))
            result["sensitivity"]["window_900s_stride_450s"] = dict(
                positive_windows=sum(positives.values()), by_day=positives,
                eligible_windows=sum(windows.values()), eligible_by_day=windows, window=LONG_WINDOW)
        if name == "orbit":
            maxi = [turn for item in days for turn in item["maximum_turn_degrees_by_leg"]]
            result["sensitivity"]["maximum_turn_per_leg_deg"] = dict(
                distribution(maxi), by_day=per_day(
                    days, lambda item: distribution(item["maximum_turn_degrees_by_leg"])))
        if name == "geometric_arc_proxy":
            result["sensitivity"]["closest_radius_at_least_2_km"] = sensitivity_count("arc_radius_2_km")
        if name == "staircase":
            result["sensitivity"]["each_step_at_least_300_m"] = sensitivity_count("staircase_step_300_m")
            result["sensitivity"]["window_900s_stride_450s"]["each_step_at_least_300_m"] = (
                sensitivity_count("staircase_900s_step_300_m"))
        if name == "out_and_back":
            unknowns = per_day(days, lambda item: item["diagnostics"].get("out_and_back_unknown", 0))
            result["unknown_windows"] = sum(unknowns.values())
            result["unknown_windows_by_day"] = unknowns
        if name == "steady_speed":
            result["sensitivity"]["slope_max_change_0_50_mps"] = sensitivity_count("steady_0_50_mps")
        if name == "taxi_or_parked":
            result["sensitivity"]["taxi"] = sensitivity_count("taxi")
            result["sensitivity"]["parked"] = sensitivity_count("parked")
        return result

    pred = [entry(name, label, criteria, number)
            for number, (name, label, criteria) in enumerate(PREDICATES, 1)]
    proxies = [entry(*proxy) for proxy in PROXIES]
    count_measured = sum(row["main_status"] == "measurable" for row in pred)
    count_unusable = sum(row["usable"] is False for row in pred)
    runtime = per_day(days, lambda item: item["runtime_seconds"])
    memory = per_day(days, lambda item: item["peak_rss_mib"])
    for day, elapsed in runtime.items():
        if elapsed > 1200:
            notes.append(f"{day} 单日超过 20 分钟，实际 {elapsed:.2f} 秒。")
    fields = Counter()
    for item in days:
        fields.update(item["field_availability"])
    npoints = fields["points_in_wide_box"]
    field_rates = ({name: count / npoints for name, count in fields.items()}
                   if npoints else {})
    merge_s = round(perf_counter() - timer, 2)
    peak = peak_rss_mib()
    return dict(
        evidence=EVIDENCE, criteria_version=VERSION, implementation_sha256=implementation,
        generated_at_utc=iso_utc(), runtime_seconds=round(sum(runtime.values()) + merge_s, 2),
        runtime_seconds_by_day=runtime, merge_runtime_seconds=merge_s, peak_rss_mib_by_day=memory,
        peak_rss_mib=max(peak, *memory.values()), merge_peak_rss_mib=peak,
        inputs=[ref for day in days for ref in day["inputs"]],
        box=BOX, small_box=SMALL, window=WINDOW,
        eligible_windows=dict(
            total=total, by_day=per_wide, in_small_box=dict(total=sum(per_small.values()), by_day=per_small)),
        usability=dict(min_rate=USABLE_RATE, minimum_positive_windows=minimum_usable_count(total)),
        field_availability=dict(counts=dict(fields), rates_per_wide_point=field_rates,
                                by_day=per_day(days, lambda item: item["field_availability"])),
        predicates=pred, proxies=proxies,
        stop_condition=dict(measurable_count=count_measured, unusable_count=count_unusable,
                            threshold=STOP_COUNT, triggered=count_unusable >= STOP_COUNT),
        notes=notes,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--day", type=int, choices=(1, 2, 3))
    action.add_argument("--merge", action="store_true")
    parser.add_argument("--prefix-mib", type=int, default=0,
                        help="read a bounded prefix for smoke checks and print counts without writing")
    args = parser.parse_args()
    if args.prefix_mib < 0 or (args.merge and args.prefix_mib):
        parser.error("--prefix-mib requires --day and a nonnegative value")

    if args.merge:
        result = merged_report()
        output = OUTPUT / "predicate_feasibility.json"
        atomic_json(output, result)
        print(json.dumps(dict(output=str(output), eligible_windows=result["eligible_windows"]["total"],
                              stop_condition=result["stop_condition"], runtime_seconds=result["runtime_seconds"],
                              peak_rss_mib=result["peak_rss_mib"]), ensure_ascii=True))
        return 0

    day = DAYS[args.day - 1]
    result = scan_day(day, args.prefix_mib)
    if not args.prefix_mib:
        atomic_json(day_path(day), result)
    print(json.dumps({key: result[key] for key in (
        "day", "complete", "runtime_seconds", "peak_rss_mib", "eligible_windows",
        "eligible_windows_in_small_box", "field_availability", "positive_windows",
        "leg_level_legs", "sensitivity_counts", "long_window_positive_windows",
    )}, ensure_ascii=True, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
