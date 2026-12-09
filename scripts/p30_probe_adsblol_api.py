"""P30 external-data probe: api.adsb.lol live API surface and usability.

Read-only. Answers three questions with evidence:
  1. Which endpoints exist and what do they return (OpenAPI spec)?
  2. Does the live feed cover the region the competition library lives in?
  3. What does the free/keyless tier cost in requests, and is the API offline-capable
     for the B-board (it is not: the evaluation container is network-isolated).

The API is live-only, so this probe is about the schema/metadata it can give us and about
measuring current receiver coverage in the target box, never about training data volume.

Usage:
    python -B scripts/p30_probe_adsblol_api.py --output outputs/p30_20261204/adsblol_api_probe.json
"""

from __future__ import annotations

import argparse
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

BASE = "https://api.adsb.lol"
USER_AGENT = "b01-probe/1.0"

# Target region first (the stage2 library extent), then two reference regions for contrast:
# a dense European area and a dense US area. Radius in nautical miles, API max is 250.
REGIONS = {
    "competition_box_strait": {"lat": 26.6, "lon": 120.5, "dist_nm": 120},
    "reference_frankfurt": {"lat": 50.03, "lon": 8.57, "dist_nm": 120},
    "reference_new_york": {"lat": 40.64, "lon": -73.78, "dist_nm": 120},
}


def _get(url: str, timeout: int = 45) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = getattr(resp, "status", None)
            headers = dict(resp.headers)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        status = exc.code
        headers = dict(exc.headers or {})
    except Exception as exc:  # network/TLS failures are evidence too
        return {
            "url": url,
            "error": f"{type(exc).__name__}: {exc}",
            "elapsed_seconds": round(time.time() - t0, 3),
        }
    return {
        "url": url,
        "http_status": status,
        "elapsed_seconds": round(time.time() - t0, 3),
        "bytes": len(raw),
        "headers_of_interest": {
            k: v
            for k, v in headers.items()
            if k.lower() in {"ratelimit-limit", "ratelimit-remaining", "retry-after", "content-type"}
        },
        "body": raw,
    }


def _aircraft_summary(body: bytes) -> dict[str, Any]:
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {"parse_error": True}
    items = data.get("ac") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return {"unexpected_shape": sorted(data.keys()) if isinstance(data, dict) else type(data).__name__}
    keys: dict[str, int] = {}
    for item in items:
        for key in item:
            keys[key] = keys.get(key, 0) + 1
    lats = [item["lat"] for item in items if isinstance(item.get("lat"), (int, float))]
    lons = [item["lon"] for item in items if isinstance(item.get("lon"), (int, float))]
    return {
        "aircraft_count": len(items),
        "field_presence": dict(sorted(keys.items(), key=lambda kv: -kv[1])),
        "bbox": (
            {
                "lat_min": min(lats),
                "lat_max": max(lats),
                "lon_min": min(lons),
                "lon_max": max(lons),
            }
            if lats
            else None
        ),
        "sample_aircraft": items[0] if items else None,
        "now": data.get("now"),
        "messages": data.get("messages"),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    evidence: dict[str, Any] = {
        "evidence": "api.adsb.lol probe",
        "fetched_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "api_key_present_in_env": bool(os.environ.get("ADSBLOL_API_KEY")),
        "results": {},
    }

    spec = _get(f"{BASE}/api/openapi.json")
    if isinstance(spec.get("body"), bytes):
        try:
            spec["paths"] = sorted(json.loads(spec["body"].decode("utf-8")).get("paths", {}))
        except (UnicodeDecodeError, json.JSONDecodeError):
            spec["paths"] = None
        spec.pop("body", None)
    evidence["results"]["openapi"] = spec

    evidence["results"]["me"] = _summarize_me(_get(f"{BASE}/0/me"))

    for name, region in REGIONS.items():
        url = f"{BASE}/v2/point/{region['lat']}/{region['lon']}/{region['dist_nm']}"
        result = _get(url)
        body = result.pop("body", None)
        if body is not None:
            result["summary"] = _aircraft_summary(body)
        evidence["results"][name] = result

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")

    for name, result in evidence["results"].items():
        if name == "openapi":
            print(f"openapi: {result.get('http_status')} paths={len(result.get('paths') or [])}")
            continue
        if name == "me":
            print(f"me: {result}")
            continue
        summary = result.get("summary") or {}
        print(
            f"{name}: status={result.get('http_status')} "
            f"aircraft={summary.get('aircraft_count')} error={result.get('error')}"
        )
    return 0


def _summarize_me(result: dict[str, Any]) -> dict[str, Any]:
    body = result.pop("body", None)
    if body:
        try:
            data = json.loads(body.decode("utf-8"))
            result["keys"] = sorted(data.keys()) if isinstance(data, dict) else None
            # Global stats are what tell us whether the network reports coverage counts.
            result["global_stats_present"] = bool(
                isinstance(data, dict) and any("total" in k.lower() for k in data)
            )
        except (UnicodeDecodeError, json.JSONDecodeError):
            result["parse_error"] = True
    return result


if __name__ == "__main__":
    raise SystemExit(main())
