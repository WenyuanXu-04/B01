"""Export nearest tracks and a single raw-observation audit from the P7 scan."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from p7_retrieval import _read
from p5_retrieval import _save
from b01.data.readers import iter_csv_tracks, make_context, read_manifest
from b01.tasks.task1 import _write_atomic
from b01.tools.continuous_events import merge_compatible_events
from b01.tools.events import PHASE_NAMES
from b01.tools.kinematics import TrackSeries
from p5_candidates import _events


def closest_rows(strict, bundle):
    rows = {}
    for sample, outcome in strict["queries"].items():
        candidates = bundle["queries"][sample]["candidates"]
        nearest = candidates[0] if candidates else None
        missing = next((candidate for candidate in candidates if not candidate["strict"]), None)
        rows[sample] = {
            "strict_count": outcome["p7_strict"], "top_k": outcome["top_k"],
            "necessary_pool": outcome.get("necessary_pool", 0),
            "nearest": nearest,
            "nearest_additional_track": missing,
            "nearest_additional_deficits": [item for item in missing["constraints"] if item["value"] < 1]
                                           if missing else [],
        }
    return rows


def closest_table(rows):
    lines = ["# P7 逐题最接近航迹", "",
             "严格候选数采用合并阶段。最接近为软分最高的航迹。临界缺口使用最接近的未严格命中航迹。",
             "", "| 题号 | 严格数 / top_k | 最接近 | 最接近的未严格命中 | 约束差距 |",
             "| --- | ---: | --- | --- | --- |"]
    for sample, row in rows.items():
        nearest, extra = row["nearest"], row["nearest_additional_track"]
        if extra:
            checks = "；".join(
                f"`{item['id']}` {item['status']} `{json.dumps(item['observed'], ensure_ascii=False)}`"
                for item in row["nearest_additional_deficits"])
            checks = checks.replace("|", "\\|") or "必要区域仅有孤立观测"
        elif not nearest:
            checks = "无必要候选"
        elif row["strict_count"] < row["top_k"]:
            checks = "必要候选数不足"
        else:
            checks = "已达到 top_k"
        lines.append(f"| `{sample}` | {row['strict_count']}/{row['top_k']} | "
                     f"{nearest['id'] if nearest else '—'} | {extra['id'] if extra else '—'} | {checks} |")
    return "\n".join(lines) + "\n"


def manual_witness(source, context, graph, selected, height_resolution):
    target = selected["id"]
    trajectory = next((track for track in iter_csv_tracks(source, context) if track.identifier == target), None)
    if trajectory is None:
        raise ValueError("nearest track missing from source library")
    track = TrackSeries.from_trajectory(trajectory)
    requested = {event[0] for event in graph["events"].values()}
    initial = _events(track, height_resolution, requested)
    merged = merge_compatible_events(track, initial, height_resolution)

    def timeline(events):
        return sorted([{"type": PHASE_NAMES.get(label, label), "start_s": span.start,
                        "end_s": span.end, "duration_s": span.seconds}
                       for label, spans in events.items() for span in spans],
                      key=lambda row: (row["start_s"], row["end_s"], row["type"]))

    return {"graph": graph, "nearest_track": selected, "track_start_utc": trajectory.start_time.isoformat(),
            "max_contiguous_sample_gap_s": track.max_gap,
            "largest_observed_sample_gap_s": max((b - a for a, b in zip(track.times, track.times[1:])), default=0),
            "p5_timeline": timeline(initial), "p7_timeline": timeline(merged),
            "observations": [{"t_s": p.t, "height_m": p.height, "speed_mps": p.speed,
                              "heading_deg": p.heading, "longitude": p.longitude, "latitude": p.latitude}
                             for p in track.samples]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--scan-dir", type=Path, required=True)
    parser.add_argument("--sample")
    parser.add_argument("--track", help="use a specific track from the selected query's shortlist")
    args = parser.parse_args()
    if args.track and not args.sample:
        parser.error("--track requires --sample")
    strict, bundle = (_read(args.scan_dir / name) for name in ("strict_report.json", "shortlists.json"))
    manifest = read_manifest(args.input_dir)
    context = make_context("stage2", manifest)
    if manifest != bundle["manifest"] or context.version != strict["dataset"]:
        raise ValueError("scan and manual audit must use the same release")
    rows = closest_rows(strict, bundle)
    _save(args.scan_dir / "closest_per_query.json", rows)
    _write_atomic(args.scan_dir / "closest_per_query.md", closest_table(rows).encode("utf-8"))
    if args.sample:
        row = rows[args.sample]
        if args.track:
            selected = next((candidate for candidate in bundle["queries"][args.sample]["candidates"]
                             if candidate["id"] == args.track), None)
        else:
            selected = row["nearest_additional_track"] or row["nearest"]
        if selected is None:
            raise ValueError("selected query has no track satisfying the necessary conditions")
        graph = bundle["queries"][args.sample]["graph"]
        witness = manual_witness(args.input_dir, context, graph, selected, strict["height_resolution_m"])
        _save(args.scan_dir / f"manual_{args.sample}.json", witness)
        print(json.dumps({"query": args.sample, "id": selected["id"], "constraints": selected["constraints"],
                          "p5_phases": len(witness["p5_timeline"]), "p7_phases": len(witness["p7_timeline"]),
                          "points": len(witness["observations"])}))
    else:
        print(json.dumps({"queries": len(rows)}))


if __name__ == "__main__":
    main()
