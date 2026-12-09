"""P31 label factory: dense ADS-B track -> competition-sparse window -> agreement test.

Purpose
-------
The training plan needs (sparse input, dense label) pairs. Before training anything we
must know whether the label survives the sparsification: if a label recomputed from a
competition-density view disagrees with the dense label, the model cannot learn it from
that input and the window/label definition must change.

This script does exactly that, on one archive day:

  1. stream the tar, keep track points inside the target box;
  2. split into legs (flags & 2) and long gaps;
  3. cut fixed-length windows and compute *dense* features/labels per window;
  4. resample the same window to the competition cadence (p50 9.5 s, dropout, long gaps);
  5. recompute the same features from the sparse view and report agreement.

Outputs a JSON report and a JSONL of windows (sparse point list + dense features + label),
which is the actual training corpus format.

Usage:
    python -B scripts/p31_label_factory.py \
        --part data/external/globe_history/v2026.12.03-prod.aa \
        --stop-bytes 500000000 \
        --output outputs/p31_20261207/label_factory_sample.json \
        --windows-out outputs/p31_20261207/label_windows_sample.jsonl
"""

from __future__ import annotations

import argparse
import gzip
import json
import random
import statistics
import tarfile
import time
from pathlib import Path
from typing import Any, BinaryIO

# Task-1 segment questions live here (46/100 fully inside), see p30_task1_geography.py.
DEFAULT_BOX = {"lat_min": 18.0, "lat_max": 22.0, "lon_min": 110.0, "lon_max": 116.0}

# Competition sparsity: segment questions p10/p50/p90 = 1.93 / 9.54 / 24.0 s.
SPARSE_TARGET_GAP = 9.5
SPARSE_DROPOUT = 0.05
LONG_GAP_PROB = 0.02
LONG_GAP_RANGE = (60.0, 300.0)

PHASES = ("ground", "climb", "level", "descent", "other")


class ConcatFile:
    def __init__(self, paths: list[Path]) -> None:
        self._paths = paths
        self._index = 0
        self._fh: BinaryIO | None = None

    def read(self, size: int = -1) -> bytes:
        while True:
            if self._fh is None:
                if self._index >= len(self._paths):
                    return b""
                self._fh = self._paths[self._index].open("rb")
                self._index += 1
            chunk = self._fh.read(size if size >= 0 else 8 << 20)
            if chunk:
                return chunk
            self._fh.close()
            self._fh = None

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()


def _parse_points(trace: list[Any]) -> list[dict[str, float]]:
    """14-element arrays -> dict points in SI-ish units (m, m/s, deg)."""
    out: list[dict[str, float]] = []
    for point in trace:
        try:
            t = float(point[0])
            lat = float(point[1])
            lon = float(point[2])
            alt_raw = point[3]
            gs_raw = point[4]
            trk_raw = point[5]
            flags = int(point[6]) if point[6] is not None else 0
        except (TypeError, ValueError, IndexError):
            continue
        if alt_raw == "ground":
            alt = 0.0
            on_ground = True
        elif isinstance(alt_raw, (int, float)):
            alt = float(alt_raw) * 0.3048
            on_ground = False
        else:
            alt = float("nan")
            on_ground = False
        gs = float(gs_raw) * 0.514444 if isinstance(gs_raw, (int, float)) else float("nan")
        trk = float(trk_raw) if isinstance(trk_raw, (int, float)) else float("nan")
        out.append(
            {"t": t, "lat": lat, "lon": lon, "alt": alt, "gs": gs, "trk": trk,
             "flags": flags, "ground": on_ground}
        )
    return out


def _split_legs(points: list[dict[str, float]], gap_limit: float = 300.0) -> list[list[dict[str, float]]]:
    legs: list[list[dict[str, float]]] = []
    current: list[dict[str, float]] = []
    prev_t = None
    for point in points:
        new_leg = bool(point["flags"] & 2)
        big_gap = prev_t is not None and point["t"] - prev_t > gap_limit
        if current and (new_leg or big_gap):
            legs.append(current)
            current = []
        current.append(point)
        prev_t = point["t"]
    if current:
        legs.append(current)
    return legs


def _phase_label(window: list[dict[str, float]]) -> list[str]:
    """Deterministic per-point phase from smoothed vertical rate."""
    labels: list[str] = []
    alt = [p["alt"] for p in window]
    gs = [p["gs"] for p in window]
    ts = [p["t"] for p in window]
    for i, point in enumerate(window):
        if point["ground"] or (alt[i] == alt[i] and alt[i] < 40.0):
            labels.append("ground")
            continue
        # local vertical rate over a +-20 s neighbourhood, robust to single outliers
        lo = max(0, i - 2)
        hi = min(len(window) - 1, i + 2)
        dt = ts[hi] - ts[lo]
        if dt > 0 and alt[lo] == alt[lo] and alt[hi] == alt[hi]:
            slope = (alt[hi] - alt[lo]) / dt
        else:
            slope = 0.0
        if slope > 2.0:
            labels.append("climb")
        elif slope < -2.0:
            labels.append("descent")
        elif any(g == g and g > 25.0 for g in gs[max(0, i - 1): i + 2]):
            labels.append("level")
        else:
            labels.append("other")
    return labels


def _compress(labels: list[str], min_run: int = 2) -> list[str]:
    seq: list[str] = []
    run_label = labels[0] if labels else "other"
    run_len = 0
    for label in labels:
        if label == run_label:
            run_len += 1
        else:
            if run_len >= min_run:
                seq.append(run_label)
            run_label = label
            run_len = 1
    if run_len >= min_run:
        seq.append(run_label)
    # collapse repeats introduced by short runs
    out: list[str] = []
    for label in seq:
        if not out or out[-1] != label:
            out.append(label)
    return out


def _turn_total(window: list[dict[str, float]]) -> float:
    total = 0.0
    prev = None
    for point in window:
        trk = point["trk"]
        if trk != trk:
            continue
        if prev is not None:
            delta = (trk - prev + 540.0) % 360.0 - 180.0
            total += abs(delta)
        prev = trk
    return total


def _closed_loop(window: list[dict[str, float]]) -> bool:
    lat0, lon0 = window[0]["lat"], window[0]["lon"]
    lat1, lon1 = window[-1]["lat"], window[-1]["lon"]
    dy = (lat1 - lat0) * 111_320.0
    dx = (lon1 - lon0) * 111_320.0 * 0.94
    return (dy * dy + dx * dx) ** 0.5 < 3_000.0 and _path_length(window) > 20_000.0


def _path_length(window: list[dict[str, float]]) -> float:
    total = 0.0
    for a, b in zip(window, window[1:]):
        dy = (b["lat"] - a["lat"]) * 111_320.0
        dx = (b["lon"] - a["lon"]) * 111_320.0 * 0.94
        total += (dy * dy + dx * dx) ** 0.5
    return total


def _features(window: list[dict[str, float]]) -> dict[str, Any]:
    alts = [p["alt"] for p in window if p["alt"] == p["alt"]]
    gss = [p["gs"] for p in window if p["gs"] == p["gs"]]
    labels = _phase_label(window)
    counts: dict[str, int] = {}
    for label in labels:
        counts[label] = counts.get(label, 0) + 1
    dominant = max(counts, key=counts.get) if counts else "other"
    return {
        "n_points": len(window),
        "duration_s": round(window[-1]["t"] - window[0]["t"], 1),
        "alt_min_m": round(min(alts), 1) if alts else None,
        "alt_max_m": round(max(alts), 1) if alts else None,
        "alt_change_m": round(alts[-1] - alts[0], 1) if len(alts) >= 2 else None,
        "gs_max_ms": round(max(gss), 1) if gss else None,
        "gs_mean_ms": round(statistics.fmean(gss), 1) if gss else None,
        "turn_total_deg": round(_turn_total(window), 1),
        "path_km": round(_path_length(window) / 1000.0, 2),
        "closed_loop": _closed_loop(window),
        "dominant_phase": dominant,
        "phase_sequence": _compress(labels),
        "phase_share": {k: round(v / max(1, len(labels)), 3) for k, v in sorted(counts.items())},
    }


def _sparsify(window: list[dict[str, float]], rng: random.Random) -> list[dict[str, float]]:
    """Keep points at competition cadence; return a new point list (same dicts)."""
    kept: list[dict[str, float]] = [window[0]]
    next_t = window[0]["t"] + rng.uniform(0.6, 1.4) * SPARSE_TARGET_GAP
    skip_until = None
    for point in window[1:]:
        if skip_until is not None and point["t"] < skip_until:
            continue
        skip_until = None
        if point["t"] < next_t:
            continue
        if rng.random() < LONG_GAP_PROB:
            skip_until = point["t"] + rng.uniform(*LONG_GAP_RANGE)
        if rng.random() < SPARSE_DROPOUT:
            continue
        kept.append(point)
        next_t = point["t"] + max(1.0, rng.gauss(SPARSE_TARGET_GAP, 6.0))
    if len(kept) < 2:
        kept.append(window[-1])
    return kept


def _agreement(dense: dict[str, Any], sparse: dict[str, Any]) -> dict[str, Any]:
    def rel(a, b):
        if a is None or b is None or a == 0:
            return None
        return abs(b - a) / abs(a)

    alt_change = rel(dense["alt_change_m"], sparse["alt_change_m"])
    gs = rel(dense["gs_mean_ms"], sparse["gs_mean_ms"])
    turn = rel(dense["turn_total_deg"], sparse["turn_total_deg"])
    return {
        "dominant_phase_match": dense["dominant_phase"] == sparse["dominant_phase"],
        "phase_sequence_match": dense["phase_sequence"] == sparse["phase_sequence"],
        "phase_sequence_jaccard": _jaccard(dense["phase_sequence"], sparse["phase_sequence"]),
        "alt_change_rel_err": None if alt_change is None else round(alt_change, 3),
        "gs_mean_rel_err": None if gs is None else round(gs, 3),
        "turn_rel_err": None if turn is None else round(turn, 3),
        "closed_loop_match": dense["closed_loop"] == sparse["closed_loop"],
        "sparse_n_points": sparse["n_points"],
    }


def _jaccard(a: list[str], b: list[str]) -> float:
    sa, sb = set(a), set(b)
    if not sa and not sb:
        return 1.0
    return len(sa & sb) / len(sa | sb)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--part", action="append", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--windows-out", default=None)
    parser.add_argument("--stop-bytes", type=int, default=0)
    parser.add_argument("--max-windows", type=int, default=2000, help="0 = unlimited")
    parser.add_argument("--window-s", type=float, default=600.0)
    parser.add_argument("--stride-s", type=float, default=300.0)
    parser.add_argument("--min-points", type=int, default=200)
    parser.add_argument("--min-sparse-points", type=int, default=8,
                        help="drop windows whose sparse view has fewer points")
    parser.add_argument("--seed", type=int, default=20261207)
    parser.add_argument("--lat-min", type=float, default=DEFAULT_BOX["lat_min"])
    parser.add_argument("--lat-max", type=float, default=DEFAULT_BOX["lat_max"])
    parser.add_argument("--lon-min", type=float, default=DEFAULT_BOX["lon_min"])
    parser.add_argument("--lon-max", type=float, default=DEFAULT_BOX["lon_max"])
    args = parser.parse_args()

    box = {"lat_min": args.lat_min, "lat_max": args.lat_max,
           "lon_min": args.lon_min, "lon_max": args.lon_max}
    rng = random.Random(args.seed)
    paths = [Path(p) for p in args.part]
    concat = ConcatFile(paths)

    t0 = time.time()
    tracks_seen = 0
    tracks_in_box = 0
    legs = 0
    windows = 0
    results: list[dict[str, Any]] = []
    windows_fh = None
    if args.windows_out:
        out_path = Path(args.windows_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        windows_fh = out_path.open("w", encoding="utf-8", newline="\n")

    bytes_read = 0
    try:
        with tarfile.open(fileobj=concat, mode="r|") as tar:  # type: ignore[arg-type]
            for member in tar:
                if args.stop_bytes and bytes_read > args.stop_bytes:
                    break
                bytes_read += member.size + 1024
                if not member.isfile() or not member.name.endswith(".json"):
                    continue
                handle = tar.extractfile(member)
                if handle is None:
                    continue
                try:
                    raw = handle.read()
                except (tarfile.ReadError, EOFError, OSError):
                    break
                if raw[:2] == b"\x1f\x8b":
                    try:
                        raw = gzip.decompress(raw)
                    except (OSError, EOFError):
                        continue
                try:
                    data = json.loads(raw)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                trace = data.get("trace")
                if not isinstance(trace, list):
                    continue
                tracks_seen += 1
                points = _parse_points(trace)
                in_box = [
                    p for p in points
                    if box["lat_min"] <= p["lat"] <= box["lat_max"]
                    and box["lon_min"] <= p["lon"] <= box["lon_max"]
                ]
                if len(in_box) < args.min_points:
                    continue
                tracks_in_box += 1
                for leg in _split_legs(in_box):
                    if leg[-1]["t"] - leg[0]["t"] < args.window_s:
                        continue
                    legs += 1
                    start = leg[0]["t"]
                    end = leg[-1]["t"]
                    pos = 0
                    win_start = start
                    while win_start + args.window_s <= end and (
                        not args.max_windows or windows < args.max_windows
                    ):
                        win_end = win_start + args.window_s
                        window = [p for p in leg if win_start <= p["t"] < win_end]
                        if len(window) >= 60:
                            dense = _features(window)
                            sparse_points = _sparsify(window, rng)
                            if len(sparse_points) < args.min_sparse_points:
                                win_start += args.stride_s
                                continue
                            sparse = _features(sparse_points)
                            agreement = _agreement(dense, sparse)
                            results.append(agreement)
                            windows += 1
                            if windows_fh is not None:
                                windows_fh.write(json.dumps({
                                    "icao": data.get("icao"),
                                    "type": data.get("t"),
                                    "start_s": round(window[0]["t"], 1),
                                    "duration_s": dense["duration_s"],
                                    "dense_label": dense,
                                    "sparse_view": [
                                        [round(p["t"], 2), round(p["lat"], 5), round(p["lon"], 5),
                                         round(p["alt"], 1), round(p["gs"], 1),
                                         None if p["trk"] != p["trk"] else round(p["trk"], 1)]
                                        for p in sparse_points
                                    ],
                                    "agreement": agreement,
                                }, ensure_ascii=False) + "\n")
                        pos += 1
                        win_start += args.stride_s
                    if args.max_windows and windows >= args.max_windows:
                        break
                if args.max_windows and windows >= args.max_windows:
                    break
    finally:
        concat.close()
        if windows_fh is not None:
            windows_fh.close()

    def rate(key: str) -> float | None:
        vals = [r[key] for r in results if r.get(key) is not None]
        return round(sum(1 for v in vals if v) / len(vals), 4) if vals else None

    def pct(key: str, q: float = 0.9) -> float | None:
        vals = sorted(r[key] for r in results if r.get(key) is not None)
        if not vals:
            return None
        idx = min(len(vals) - 1, max(0, int(q * (len(vals) - 1))))
        return round(vals[idx], 4)

    min_points = min((r["sparse_n_points"] for r in results), default=0)
    summary = {
        "evidence": "P31 label stability under competition-like sparsification",
        "parts": [str(p) for p in paths],
        "stop_bytes": args.stop_bytes,
        "box": box,
        "seed": args.seed,
        "elapsed_seconds": round(time.time() - t0, 1),
        "tracks_seen": tracks_seen,
        "tracks_with_points_in_box": tracks_in_box,
        "legs": legs,
        "windows": windows,
        "agreement": {
            "dominant_phase_match": rate("dominant_phase_match"),
            "phase_sequence_match": rate("phase_sequence_match"),
            "phase_sequence_jaccard_mean": (
                round(statistics.fmean(r["phase_sequence_jaccard"] for r in results), 4)
                if results else None
            ),
            "closed_loop_match": rate("closed_loop_match"),
            "alt_change_rel_err_p90": pct("alt_change_rel_err"),
            "gs_mean_rel_err_p90": pct("gs_mean_rel_err"),
            "turn_rel_err_p90": pct("turn_rel_err"),
        },
        "sparse_points_per_window_min": min_points,
        "min_sparse_points_filter": args.min_sparse_points,
        "window_s": args.window_s,
        "stride_s": args.stride_s,
        "gate": {
            "rule": "dominant_phase_match >= 0.80 -> label survives sparsification",
            "passed": (rate("dominant_phase_match") or 0) >= 0.80,
        },
    }

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
