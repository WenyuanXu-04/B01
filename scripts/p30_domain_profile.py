"""P30: profile the competition data domain so external corpora can be matched to it.

Reads (read-only) the stage2 release: task2 library CSV plus task1/task2 question JSONL,
and reports the statistics that decide whether an external ADS-B corpus is representative:
spatial extent, calendar extent, track duration, sampling cadence, altitude/speed ranges,
and the share of ground-level or low-altitude tracks.

Usage:
    python -B scripts/p30_domain_profile.py \
        --release "E:/网信杯/数据集/B01赛题初赛数据集-stage2-A榜打榜使用/B01-初赛A榜打榜数据-发布版" \
        --output outputs/p30_20261204/competition_domain_profile.json
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Region occupied by the first block of library tracks and by most of the region questions.
STRAIT = {"lat_min": 24.75, "lat_max": 28.59, "lon_min": 118.06, "lon_max": 123.10}


def _percentiles(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"p10": None, "p50": None, "p90": None, "min": None, "max": None}
    ordered = sorted(values)

    def pick(q: float) -> float:
        return round(ordered[min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))], 3)

    return {
        "p10": pick(0.10),
        "p50": pick(0.50),
        "p90": pick(0.90),
        "min": round(ordered[0], 3),
        "max": round(ordered[-1], 3),
    }


def profile_library(csv_path: Path) -> dict[str, Any]:
    tracks: dict[str, list[tuple[datetime, float, float, float, float]]] = {}
    with csv_path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        columns = reader.fieldnames
        for row in reader:
            track_id = row["航迹编号"]
            stamp = datetime.fromisoformat(row["时间戳"].replace("Z", "+00:00"))
            alt = float(row["高度"]) if row["高度"] else None
            speed = float(row["速度"]) if row["速度"] else None
            tracks.setdefault(track_id, []).append(
                (stamp, float(row["经度"]), float(row["纬度"]), alt, speed)
            )

    durations: list[float] = []
    points: list[float] = []
    gaps: list[float] = []
    track_alt_min: list[float] = []
    track_alt_max: list[float] = []
    track_speed_med: list[float] = []
    lat_min = lon_min = float("inf")
    lat_max = lon_max = float("-inf")
    starts: list[datetime] = []
    ground_tracks = 0
    missing_alt = 0
    missing_speed = 0
    hour_counter: Counter[int] = Counter()
    grid_counter: Counter[str] = Counter()
    tracks_fully_inside_strait = 0
    tracks_touching_strait = 0
    track_spans_km: list[float] = []

    for points_list in tracks.values():
        points_list.sort(key=lambda item: item[0])
        points.append(len(points_list))
        stamps = [item[0] for item in points_list]
        durations.append((stamps[-1] - stamps[0]).total_seconds())
        gaps.extend((b - a).total_seconds() for a, b in zip(stamps, stamps[1:]) if b > a)
        starts.append(stamps[0])
        hour_counter[stamps[0].hour] += 1
        alts = [item[3] for item in points_list if item[3] is not None]
        speeds = [item[4] for item in points_list if item[4] is not None]
        missing_alt += sum(1 for item in points_list if item[3] is None)
        missing_speed += sum(1 for item in points_list if item[4] is None)
        if alts:
            track_alt_min.append(min(alts))
            track_alt_max.append(max(alts))
            if min(alts) <= 1.0:
                ground_tracks += 1
        if speeds:
            track_speed_med.append(statistics.median(speeds))
        for _, lon, lat, _, _ in points_list:
            lat_min = min(lat_min, lat)
            lat_max = max(lat_max, lat)
            lon_min = min(lon_min, lon)
            lon_max = max(lon_max, lon)

        # Geography: which 1-degree cell does this track sit in, and how does it relate
        # to the region where the hard task-2 questions live?
        lats = [item[2] for item in points_list]
        lons = [item[1] for item in points_list]
        grid_counter[f"{int(sum(lats) / len(lats))},{int(sum(lons) / len(lons))}"] += 1
        inside = sum(
            1
            for _, lon, lat, _, _ in points_list
            if STRAIT["lat_min"] <= lat <= STRAIT["lat_max"]
            and STRAIT["lon_min"] <= lon <= STRAIT["lon_max"]
        )
        if inside == len(points_list):
            tracks_fully_inside_strait += 1
        elif inside:
            tracks_touching_strait += 1
        lat_span_km = (max(lats) - min(lats)) * 111.32
        lon_span_km = (max(lons) - min(lons)) * 111.32 * 0.85
        track_spans_km.append(max(lat_span_km, lon_span_km))

    dates = [s.astimezone(timezone.utc) for s in starts]
    return {
        "csv": str(csv_path),
        "columns": columns,
        "tracks": len(tracks),
        "points": int(sum(points)),
        "distinct_start_dates": len({d.date() for d in dates}),
        "first_start_utc": min(dates).isoformat(),
        "last_start_utc": max(dates).isoformat(),
        "bbox": {
            "lat_min": round(lat_min, 4),
            "lat_max": round(lat_max, 4),
            "lon_min": round(lon_min, 4),
            "lon_max": round(lon_max, 4),
        },
        "duration_seconds": _percentiles(durations),
        "points_per_track": _percentiles(points),
        "sampling_gap_seconds": _percentiles(gaps),
        "per_track_min_altitude_m": _percentiles(track_alt_min),
        "per_track_max_altitude_m": _percentiles(track_alt_max),
        "per_track_median_speed_mps": _percentiles(track_speed_med),
        "per_track_geographic_span_km": _percentiles(track_spans_km),
        "tracks_reaching_ground": ground_tracks,
        "missing_altitude_points": missing_alt,
        "missing_speed_points": missing_speed,
        "start_hour_histogram_utc": dict(sorted(hour_counter.items())),
        "geography": {
            "note": "counts are per track, bucketed by 1-degree centroid cell",
            "top_cells": dict(grid_counter.most_common(25)),
            "distinct_cells": len(grid_counter),
            "tracks_fully_inside_strait_box": tracks_fully_inside_strait,
            "tracks_partly_inside_strait_box": tracks_touching_strait,
            "strait_box": STRAIT,
        },
    }


def profile_questions(path: Path, kind: str) -> dict[str, Any]:
    samples = 0
    track_points: list[float] = []
    durations: list[float] = []
    gaps: list[float] = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            samples += 1
            if kind == "task1":
                track = row.get("航迹数据") or {}
                series = track.get("点位序列") or []
                times = [float(p["时间戳"]) for p in series if "时间戳" in p]
            else:
                series = row.get("航迹数据") or []
                times = []
                for point in series:
                    try:
                        times.append(
                            datetime.fromisoformat(str(point["时间戳"]).replace("Z", "+00:00")).timestamp()
                        )
                    except Exception:
                        continue
                times = [t - times[0] for t in times] if times else []
            track_points.append(len(series))
            if len(times) >= 2:
                durations.append(times[-1] - times[0])
                gaps.extend(b - a for a, b in zip(times, times[1:]) if b > a)
    return {
        "file": str(path),
        "samples": samples,
        "points_per_track": _percentiles(track_points),
        "duration_seconds": _percentiles(durations),
        "sampling_gap_seconds": _percentiles(gaps),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", required=True, help="stage2 release root")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    release = Path(args.release)
    payload: dict[str, Any] = {"evidence": "competition data domain profile", "release": str(release)}
    payload["task2_library"] = profile_library(release / "task2" / "02_tracks.csv")
    payload["task1_segment_questions"] = profile_questions(
        release / "task1" / "01_segment_questions.jsonl", "task1"
    )
    payload["task1_region_questions"] = profile_questions(
        release / "task1" / "02_region_questions.jsonl", "task1"
    )
    payload["task2_questions"] = profile_questions(
        release / "task2" / "01_retrieval_questions.jsonl", "task2"
    )

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lib = payload["task2_library"]
    print(json.dumps({k: lib[k] for k in (
        "tracks", "points", "bbox", "duration_seconds", "sampling_gap_seconds",
        "first_start_utc", "last_start_utc")}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
