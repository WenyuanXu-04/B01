"""P30: full-day scan of an adsb.lol globe_history day, measured against the competition domain.

Streams the published tar parts (.aa then .ab) as one logical stream, parses every
`traces/<last2hex>/trace_full_<hex>.json` member (gzip-compressed despite the .json suffix),
and reports:

  * how many tracks the day contains globally (scale of the corpus),
  * how many touch the region where the stage2 library lives (domain overlap),
  * sampling cadence, duration and field-availability distributions,
  * per-track rows for the overlapping tracks (written as JSONL for later experiments).

Nothing here modifies competition data or the frozen p26 deliverables.

Usage:
    python -B scripts/p30_scan_globe_day.py \
        --part data/external/globe_history/v2026.12.03-prod.aa \
        --part data/external/globe_history/v2026.12.03-prod.ab \
        --output outputs/p30_20261204/globe_history_day_20261203.json \
        --tracks-out outputs/p30_20261204/globe_history_day_20261203_box_tracks.jsonl
"""

from __future__ import annotations

import argparse
import gzip
import json
import statistics
import tarfile
import time
from collections import Counter
from pathlib import Path
from typing import Any, BinaryIO, Iterator

# Measured extent of the stage2 retrieval library (docs/data_audit.md).
TARGET_BBOX = {"lat_min": 24.75, "lat_max": 28.59, "lon_min": 118.06, "lon_max": 123.10}


class ConcatFile:
    """Minimal read-only concatenation of the split tar parts."""

    def __init__(self, paths: list[Path]) -> None:
        self._paths = paths
        self._index = 0
        self._fh: BinaryIO | None = None

    def _open_next(self) -> bool:
        if self._fh is not None:
            self._fh.close()
            self._fh = None
        if self._index >= len(self._paths):
            return False
        self._fh = self._paths[self._index].open("rb")
        self._index += 1
        return True

    def read(self, size: int = -1) -> bytes:
        while True:
            if self._fh is None:
                if not self._open_next():
                    return b""
            chunk = self._fh.read(size if size >= 0 else 8 << 20)
            if chunk:
                return chunk
            # Current part is exhausted: close it so the next iteration advances.
            self._fh.close()
            self._fh = None

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()


def _summarise(trace: list[Any], box: dict[str, float]) -> dict[str, Any] | None:
    """Single fast pass over the 14-element point arrays.

    Values are assumed numeric when present; a TypeError/IndexError skips the point.
    Gap statistics use at most the first 200 gaps to keep the scan CPU-bound on parsing.
    """
    lat_lo = box["lat_min"]
    lat_hi = box["lat_max"]
    lon_lo = box["lon_min"]
    lon_hi = box["lon_max"]
    n = 0
    t_first = 0.0
    t_last = 0.0
    la_min = 1e9
    la_max = -1e9
    lo_min = 1e9
    lo_max = -1e9
    inside = 0
    n_alt = n_ground = n_alt_missing = n_gs = n_track = n_vrate = 0
    prev = None
    gaps: list[float] = []
    for point in trace:
        try:
            t = point[0]
            lat = point[1]
            lon = point[2]
            if lat < la_min:
                la_min = lat
            if lat > la_max:
                la_max = lat
            if lon < lo_min:
                lo_min = lon
            if lon > lo_max:
                lo_max = lon
            alt = point[3]
            gs = point[4]
            trk = point[5]
        except (TypeError, IndexError):
            continue
        n += 1
        if n == 1:
            t_first = t
        elif t > prev and len(gaps) < 200:
            gaps.append(t - prev)
        t_last = t
        prev = t
        if lat_lo <= lat <= lat_hi and lon_lo <= lon <= lon_hi:
            inside += 1
        cls = alt.__class__
        if cls is float or cls is int:
            n_alt += 1
        elif alt == "ground":
            n_ground += 1
        else:
            n_alt_missing += 1
        cls = gs.__class__
        if cls is float or cls is int:
            n_gs += 1
        cls = trk.__class__
        if cls is float or cls is int:
            n_track += 1
        try:
            vrate = point[7]
        except IndexError:
            vrate = None
        cls = vrate.__class__
        if cls is float or cls is int:
            n_vrate += 1
    if n < 2:
        return None
    bbox = {
        "lat_min": round(la_min, 4),
        "lat_max": round(la_max, 4),
        "lon_min": round(lo_min, 4),
        "lon_max": round(lo_max, 4),
    }
    touches = (
        la_min <= lat_hi and la_max >= lat_lo and lo_min <= lon_hi and lo_max >= lon_lo
    )
    return {
        "n_points": n,
        "start_s": round(t_first, 3),
        "end_s": round(t_last, 3),
        "duration_s": round(t_last - t_first, 1),
        "median_gap_s": round(statistics.median(gaps), 2) if gaps else None,
        "bbox": bbox,
        "points_inside_box": inside,
        "inside_fraction": round(inside / n, 4),
        "touches_box": touches,
        "avail": {
            "alt": n_alt,
            "ground": n_ground,
            "alt_missing": n_alt_missing,
            "gs": n_gs,
            "track": n_track,
            "vrate": n_vrate,
            "points": n,
        },
    }


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return round(ordered[index], 2)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--part", action="append", required=True, help="tar part in order")
    parser.add_argument("--output", required=True)
    parser.add_argument("--tracks-out", default=None)
    parser.add_argument("--max-members", type=int, default=0, help="0 = no limit (debug use)")
    parser.add_argument("--stop-bytes", type=int, default=0, help="stop after this many input bytes")
    parser.add_argument("--lat-min", type=float, default=TARGET_BBOX["lat_min"])
    parser.add_argument("--lat-max", type=float, default=TARGET_BBOX["lat_max"])
    parser.add_argument("--lon-min", type=float, default=TARGET_BBOX["lon_min"])
    parser.add_argument("--lon-max", type=float, default=TARGET_BBOX["lon_max"])
    args = parser.parse_args()

    box = {"lat_min": args.lat_min, "lat_max": args.lat_max,
           "lon_min": args.lon_min, "lon_max": args.lon_max}
    paths = [Path(p) for p in args.part]
    for path in paths:
        if not path.exists():
            raise SystemExit(f"missing part: {path}")

    t0 = time.time()
    total = 0
    parsed = 0
    failed = 0
    box_tracks: list[dict[str, Any]] = []
    global_durations: list[float] = []
    global_points: list[int] = []
    global_gaps: list[float] = []
    icaos: set[str] = set()
    avail_total: Counter = Counter()
    dirs_seen: set[str] = set()
    other_members = 0

    concat = ConcatFile(paths)
    bytes_read = [0]
    try:
        with tarfile.open(fileobj=concat, mode="r|") as tar:  # type: ignore[arg-type]
            for member in tar:
                total += 1
                bytes_read[0] += member.size + 1024
                if args.stop_bytes and bytes_read[0] > args.stop_bytes:
                    break
                if total % 100000 == 0:
                    print(
                        f"[scan] members={total} tracks={parsed} box={len(box_tracks)} "
                        f"elapsed={time.time() - t0:.0f}s",
                        flush=True,
                    )
                if args.max_members and total > args.max_members:
                    break
                if not member.isfile():
                    continue
                name = member.name
                if not name.endswith(".json"):
                    other_members += 1
                    continue
                parts = name.split("/")
                if len(parts) >= 4 and parts[1] == "traces":
                    dirs_seen.add(parts[2])
                handle = tar.extractfile(member)
                if handle is None:
                    continue
                try:
                    raw = handle.read()
                except (tarfile.ReadError, EOFError, OSError):
                    break  # a truncated part ends inside this member
                if raw[:2] == b"\x1f\x8b":
                    try:
                        raw = gzip.decompress(raw)
                    except (OSError, EOFError):
                        failed += 1
                        continue
                try:
                    data = json.loads(raw)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    failed += 1
                    continue
                trace = data.get("trace")
                if not isinstance(trace, list):
                    continue
                summary = _summarise(trace, box)
                if summary is None:
                    continue
                parsed += 1
                icaos.add(str(data.get("icao")))
                global_durations.append(summary["duration_s"])
                global_points.append(summary["n_points"])
                if summary["median_gap_s"] is not None:
                    global_gaps.append(summary["median_gap_s"])
                for key, value in summary["avail"].items():
                    avail_total[key] += value
                if summary["touches_box"]:
                    summary.update(
                        {
                            "icao": data.get("icao"),
                            "registration": data.get("r"),
                            "type": data.get("t"),
                            "desc": data.get("desc"),
                        }
                    )
                    box_tracks.append(summary)
    finally:
        concat.close()

    elapsed = time.time() - t0
    box_inside = [t for t in box_tracks if t["points_inside_box"] > 0]
    payload: dict[str, Any] = {
        "evidence": "globe_history full-day scan vs competition domain",
        "parts": [str(p) for p in paths],
        "parts_bytes": [p.stat().st_size for p in paths],
        "scanned_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "elapsed_seconds": round(elapsed, 1),
        "members_total": total,
        "members_non_trace": other_members,
        "trace_dirs_seen": len(dirs_seen),
        "tracks_parsed_globally": parsed,
        "distinct_icao": len(icaos),
        "parse_failures": failed,
        "total_points": sum(global_points),
        "duration_seconds_percentiles": {
            "p10": _pct(global_durations, 0.10),
            "p50": _pct(global_durations, 0.50),
            "p90": _pct(global_durations, 0.90),
            "max": max(global_durations) if global_durations else None,
        },
        "points_per_track_percentiles": {
            "p10": _pct([float(v) for v in global_points], 0.10),
            "p50": _pct([float(v) for v in global_points], 0.50),
            "p90": _pct([float(v) for v in global_points], 0.90),
        },
        "median_gap_seconds_percentiles": {
            "p10": _pct(global_gaps, 0.10),
            "p50": _pct(global_gaps, 0.50),
            "p90": _pct(global_gaps, 0.90),
        },
        "field_counts": dict(avail_total),
        "target_bbox": box,
        "tracks_touching_box": len(box_tracks),
        "tracks_with_points_inside_box": len(box_inside),
        "tracks_mostly_inside_box": sum(1 for t in box_tracks if t["inside_fraction"] >= 0.8),
        "box_duration_seconds_percentiles": {
            "p10": _pct([t["duration_s"] for t in box_inside], 0.10),
            "p50": _pct([t["duration_s"] for t in box_inside], 0.50),
            "p90": _pct([t["duration_s"] for t in box_inside], 0.90),
        },
    }

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.tracks_out:
        tracks_path = Path(args.tracks_out)
        tracks_path.parent.mkdir(parents=True, exist_ok=True)
        with tracks_path.open("w", encoding="utf-8", newline="\n") as fh:
            for track in box_tracks:
                fh.write(json.dumps(track, ensure_ascii=False) + "\n")

    print(json.dumps({k: payload[k] for k in (
        "members_total", "tracks_parsed_globally", "distinct_icao",
        "tracks_touching_box", "tracks_with_points_inside_box",
        "tracks_mostly_inside_box", "elapsed_seconds")}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
