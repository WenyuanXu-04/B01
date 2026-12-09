"""P30: where do the task-1 question tracks actually live?

The P30 domain assessment compared the external archive with the task-2 retrieval
library (93.3% inside the Taiwan Strait box). Task 1's question tracks are a different
population and must be measured separately, otherwise training data is sampled from the
wrong region.

Read-only over the stage2 release; writes JSON evidence only.

Usage:
    python -B scripts/p30_task1_geography.py --release "<stage2 解包根目录>" \
        --output outputs/p30_20261207/task1_geography.json
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

# Boxes measured from the stage2 release. "strait" is the task-2 library region.
BOXES = {
    "strait_task2_library": {"lat_min": 24.75, "lat_max": 28.59, "lon_min": 118.06, "lon_max": 123.10},
    "scs_north_hainan": {"lat_min": 18.0, "lat_max": 22.0, "lon_min": 110.0, "lon_max": 116.0},
    "scs_south_spratly": {"lat_min": 7.0, "lat_max": 12.0, "lon_min": 110.0, "lon_max": 117.0},
}

FILES = {
    "segment": ("task1", "01_segment_questions.jsonl"),
    "region": ("task1", "02_region_questions.jsonl"),
}


def _inside(box: dict[str, float], lat: float, lon: float) -> bool:
    return box["lat_min"] <= lat <= box["lat_max"] and box["lon_min"] <= lon <= box["lon_max"]


def profile(rows: list[dict[str, Any]]) -> dict[str, Any]:
    cells: Counter[str] = Counter()
    lat_min = lon_min = 1e9
    lat_max = lon_max = -1e9
    per_box = {name: {"fully": 0, "partly": 0, "none": 0} for name in BOXES}
    for row in rows:
        points = row["航迹数据"]["点位序列"]
        counts = {name: 0 for name in BOXES}
        for point in points:
            lat = float(point["纬度"])
            lon = float(point["经度"])
            lat_min = min(lat_min, lat)
            lat_max = max(lat_max, lat)
            lon_min = min(lon_min, lon)
            lon_max = max(lon_max, lon)
            for name, box in BOXES.items():
                if _inside(box, lat, lon):
                    counts[name] += 1
        for name, count in counts.items():
            if count == len(points):
                per_box[name]["fully"] += 1
            elif count:
                per_box[name]["partly"] += 1
            else:
                per_box[name]["none"] += 1
        mean_lat = sum(float(p["纬度"]) for p in points) / len(points)
        mean_lon = sum(float(p["经度"]) for p in points) / len(points)
        cells[f"{int(mean_lat)},{int(mean_lon)}"] += 1
    return {
        "questions": len(rows),
        "bbox": {
            "lat_min": round(lat_min, 3),
            "lat_max": round(lat_max, 3),
            "lon_min": round(lon_min, 3),
            "lon_max": round(lon_max, 3),
        },
        "box_membership": per_box,
        "top_one_degree_cells_by_mean_position": cells.most_common(15),
        "distinct_cells": len(cells),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    release = Path(args.release)
    payload: dict[str, Any] = {
        "evidence": "task-1 question track geography vs the task-2 library box",
        "release": str(release),
        "boxes": BOXES,
        "kinds": {},
    }
    for kind, (folder, filename) in FILES.items():
        path = release / folder / filename
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        payload["kinds"][kind] = profile(rows)

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    for kind, data in payload["kinds"].items():
        print(f"{kind}: n={data['questions']} bbox={data['bbox']}")
        for name, counts in data["box_membership"].items():
            print(f"   {name:<24} fully={counts['fully']:<4} partly={counts['partly']:<4} none={counts['none']}")
        print(f"   top cells: {data['top_one_degree_cells_by_mean_position'][:5]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
