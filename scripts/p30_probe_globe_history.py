"""P30 external-data probe: adsblol/globe_history_<year> metadata, downloadability, real format.

Read-only script. Does not touch p26 delivery artifacts and does not write production code paths.
All conclusions are emitted as JSON evidence.

Usage (Python 3.12+, standard library only):

    python -B scripts/p30_probe_globe_history.py metadata \
        --output outputs/p30_20261204/globe_history_metadata.json
    python -B scripts/p30_probe_globe_history.py fetch-prefix --date 2026-12-03 \
        --bytes 268435456 --out data/external/globe_history/v2026.12.03-prod.prefix.bin \
        --output outputs/p30_20261204/globe_history_prefix.json
    python -B scripts/p30_probe_globe_history.py inspect \
        --file data/external/globe_history/v2026.12.03-prod.prefix.bin \
        --output outputs/p30_20261204/globe_history_inspect.json

Design constraints:
- One day is ~3.5 GB compressed and all of 2026 is ~2.2 TB, so a full mirror is not
  feasible. This script only takes reproducible slices and records exact byte counts,
  SHA-256, ETag and offsets so results can be re-checked.
- Whether the archive covers the airspace used by the competition library is the
  decisive question. Judgement uses a fixed target bounding box (default: the real
  extent of the stage2 track library) and never modifies competition data.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

REPO = "adsblol/globe_history_2026"
GITHUB_API = "https://api.github.com"
USER_AGENT = "b01-probe/1.0"

# Measured extent of the stage2 retrieval library (see docs/data_audit.md), used only as
# the reference region when asking whether external data overlaps the competition domain.
TARGET_BBOX = {"lat_min": 24.75, "lat_max": 28.59, "lon_min": 118.06, "lon_max": 123.10}


def _request(url: str, headers: dict[str, str] | None = None, timeout: int = 60) -> Any:
    hdrs = {"User-Agent": USER_AGENT}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, headers=hdrs)
    return urllib.request.urlopen(req, timeout=timeout)


def _json_get(url: str, timeout: int = 60) -> Any:
    with _request(url, {"Accept": "application/vnd.github+json"}, timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def cmd_metadata(args: argparse.Namespace) -> int:
    repo = _json_get(f"{GITHUB_API}/repos/{REPO}")
    releases = _json_get(f"{GITHUB_API}/repos/{REPO}/releases?per_page={args.releases}")

    summary_releases = []
    for rel in releases:
        assets = [
            {"name": a["name"], "size": a["size"], "download_url": a["browser_download_url"]}
            for a in rel["assets"]
        ]
        summary_releases.append(
            {
                "tag": rel["tag_name"],
                "published_at": rel["published_at"],
                "assets": assets,
                "total_bytes": sum(a["size"] for a in assets),
            }
        )

    payload = {
        "evidence": "globe_history_2026 metadata",
        "fetched_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "repo": {
            "full_name": repo["full_name"],
            "description": repo["description"],
            "created_at": repo["created_at"],
            "pushed_at": repo["pushed_at"],
            "size_kb": repo["size"],
            "license": repo["license"],
            "default_branch": repo["default_branch"],
            "html_url": repo["html_url"],
        },
        "releases": summary_releases,
    }
    _write_json(args.output, payload)
    print(json.dumps({"releases": len(summary_releases), "license": repo["license"]["spdx_id"]}, ensure_ascii=False))
    for rel in summary_releases[:3]:
        print(f"  {rel['tag']}  {rel['total_bytes'] / 1e9:.3f} GB  {rel['published_at']}")
    return 0


def _asset_url(date: str, pod: str = "prod", part: str = "aa", repo: str = REPO) -> str:
    # Release tags use dotted dates, e.g. v2026.12.03-planes-readsb-prod-0.
    tag_date = date.replace("-", ".")
    tag = f"v{tag_date}-planes-readsb-{pod}-0"
    return f"https://github.com/{repo}/releases/download/{tag}/{tag}.tar.{part}"


def _probe_asset(url: str) -> dict[str, Any]:
    """Take the real total length and ETag with a 1-byte Range request (no API quota)."""
    with _request(url, {"Range": "bytes=0-0"}, timeout=90) as resp:
        headers = resp.headers
        content_range = headers.get("Content-Range") or ""
        total = None
        if "/" in content_range:
            tail = content_range.rsplit("/", 1)[-1].strip()
            total = int(tail) if tail.isdigit() else None
        return {
            "http_status": getattr(resp, "status", None),
            "content_range": content_range,
            "asset_total_bytes": total,
            "etag": headers.get("ETag"),
            "last_modified": headers.get("Last-Modified"),
        }


def cmd_fetch_prefix(args: argparse.Namespace) -> int:
    url = _asset_url(args.date, args.pod, args.part, args.repo)
    probe = _probe_asset(url)
    size = probe["asset_total_bytes"]
    if size is None:
        raise SystemExit(f"cannot determine asset size for {url}: {probe}")
    start = args.offset
    if start >= size:
        raise SystemExit(f"offset {start} beyond asset size {size}")
    end = min(start + args.bytes - 1, size - 1)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    expected = end - start + 1

    t0 = time.time()
    attempts = 0
    status = None
    content_range = None
    while attempts < 4:
        attempts += 1
        have = out.stat().st_size if out.exists() else 0
        if have > expected:
            out.unlink()
            have = 0
        if have == expected:
            break
        request_start = start + have
        mode = "ab" if have else "wb"
        try:
            with _request(url, {"Range": f"bytes={request_start}-{end}"}, timeout=180) as resp:
                status = getattr(resp, "status", None)
                content_range = resp.headers.get("Content-Range")
                with out.open(mode) as fh:
                    while True:
                        chunk = resp.read(1 << 20)
                        if not chunk:
                            break
                        fh.write(chunk)
        except Exception as exc:  # record and retry the remainder
            print(f"[fetch] attempt {attempts} interrupted: {type(exc).__name__}: {exc}", flush=True)
        got = out.stat().st_size if out.exists() else 0
        print(f"[fetch] attempt {attempts}: {got:,}/{expected:,} bytes", flush=True)
    elapsed = time.time() - t0

    written = out.stat().st_size if out.exists() else 0
    digest = hashlib.sha256()
    with out.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)

    payload = {
        "evidence": "globe_history slice fetch",
        "fetched_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "asset_url": url,
        "repo": args.repo,
        "asset_total_bytes": size,
        "asset_etag": probe["etag"],
        "requested_range": f"bytes={start}-{min(end, size - 1)}",
        "http_status": status,
        "content_range": content_range,
        "bytes_written": written,
        "bytes_expected": expected,
        "complete": written == expected,
        "attempts": attempts,
        "sha256_of_downloaded_slice": digest.hexdigest(),
        "elapsed_seconds": round(elapsed, 2),
        "throughput_mib_per_s": round(written / elapsed / (1 << 20), 2) if elapsed else None,
        "local_file": str(out),
    }
    _write_json(args.output, payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if written > 0 else 1


def _iter_members(path: Path):
    """Parse a possibly truncated tar as a stream; stop cleanly at truncation."""
    with path.open("rb") as fh:
        try:
            with tarfile.open(fileobj=fh, mode="r|") as tar:
                for member in tar:
                    yield tar, member
        except (tarfile.ReadError, EOFError, OSError):
            return


def _parse_trace(raw: bytes) -> dict[str, Any]:
    """Parse one readsb trace JSON and summarise structure plus geometry."""
    data = json.loads(raw.decode("utf-8"))
    info: dict[str, Any] = {"top_level_keys": sorted(data.keys())}
    trace = data.get("trace")
    if isinstance(trace, list):
        info["n_points"] = len(trace)
        if trace:
            info["point_arity"] = len(trace[0]) if isinstance(trace[0], list) else None
            info["first_point"] = trace[0]
            info["last_point"] = trace[-1]
            lats: list[float] = []
            lons: list[float] = []
            for point in trace:
                if isinstance(point, list) and len(point) >= 3:
                    try:
                        lats.append(float(point[1]))
                        lons.append(float(point[2]))
                    except (TypeError, ValueError):
                        continue
            if lats:
                info["bbox"] = {
                    "lat_min": round(min(lats), 4),
                    "lat_max": round(max(lats), 4),
                    "lon_min": round(min(lons), 4),
                    "lon_max": round(max(lons), 4),
                }
    for key in ("icao", "r", "t", "dbFlags", "timestamp", "desc", "ownOp", "year"):
        if key in data:
            info[key] = data[key]
    return info


def _in_target(bbox: dict[str, float] | None) -> bool:
    if not bbox:
        return False
    return (
        bbox["lat_min"] <= TARGET_BBOX["lat_max"]
        and bbox["lat_max"] >= TARGET_BBOX["lat_min"]
        and bbox["lon_min"] <= TARGET_BBOX["lon_max"]
        and bbox["lon_max"] >= TARGET_BBOX["lon_min"]
    )


def cmd_inspect(args: argparse.Namespace) -> int:
    path = Path(args.file)
    members: list[dict[str, Any]] = []
    dir_counts: dict[str, int] = {}
    dir_bytes: dict[str, int] = {}
    samples: list[dict[str, Any]] = []
    trace_hits = 0
    trace_total = 0
    n_members = 0

    for tar, member in _iter_members(path):
        n_members += 1
        name = member.name
        parts = name.split("/")
        bucket = "/".join(parts[:3]) if len(parts) >= 3 else name
        dir_counts[bucket] = dir_counts.get(bucket, 0) + 1
        dir_bytes[bucket] = dir_bytes.get(bucket, 0) + member.size
        if len(members) < args.list_limit:
            members.append(
                {"name": name, "size": member.size, "type": "dir" if member.isdir() else "file"}
            )
        if len(samples) >= args.sample_traces or n_members > args.max_members:
            continue
        if not member.isfile() or member.size == 0:
            continue
        if not name.endswith((".json.gz", ".json")):
            continue
        handle = tar.extractfile(member)
        if handle is None:
            continue
        try:
            raw = handle.read()
        except (tarfile.ReadError, EOFError, OSError):
            break  # truncated slice ends inside this member
        # Files are named *.json but are gzip-compressed in the published archive.
        if raw[:2] == b"\x1f\x8b":
            try:
                raw = gzip.decompress(raw)
            except (OSError, EOFError):
                continue
        elif name.endswith(".gz"):
            try:
                raw = gzip.decompress(raw)
            except (OSError, EOFError):
                continue
        try:
            info = _parse_trace(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        trace_total += 1
        info["member"] = name
        info["member_bytes"] = member.size
        if _in_target(info.get("bbox")):
            trace_hits += 1
        if len(samples) < args.sample_traces:
            samples.append(info)

    payload = {
        "evidence": "globe_history slice inspection",
        "file": str(path),
        "file_bytes": path.stat().st_size,
        "sha256": _sha256(path),
        "members_seen": n_members,
        "first_members": members,
        "directory_buckets": [
            {"bucket": k, "files": dir_counts[k], "bytes": dir_bytes[k]}
            for k in sorted(dir_counts, key=lambda k: -dir_bytes[k])[:20]
        ],
        "sample_trace_count": len(samples),
        "samples": samples,
        "target_bbox_rule": TARGET_BBOX,
        "traces_examined_after_first_samples": trace_total,
        "traces_touching_target_bbox": trace_hits,
    }
    _write_json(args.output, payload)
    print(
        json.dumps(
            {
                "members_seen": n_members,
                "sample_trace_count": len(samples),
                "traces_examined": trace_total,
            },
            ensure_ascii=False,
        )
    )
    print("buckets:", payload["directory_buckets"][:8])
    if samples:
        print("first sample keys:", samples[0].get("top_level_keys"))
        print("first point:", samples[0].get("first_point"))
    return 0


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json(path: str | os.PathLike[str], payload: Any) -> None:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="adsb.lol globe_history_2026 probe")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_meta = sub.add_parser("metadata")
    p_meta.add_argument("--releases", type=int, default=5)
    p_meta.add_argument("--output", required=True)
    p_meta.set_defaults(func=cmd_metadata)

    p_fetch = sub.add_parser("fetch-prefix")
    p_fetch.add_argument("--date", required=True, help="e.g. 2026-12-03")
    p_fetch.add_argument("--repo", default=REPO, help="adsblol/globe_history_<year>")
    p_fetch.add_argument("--pod", default="prod", choices=["prod", "staging", "mlatonly"])
    p_fetch.add_argument("--part", default="aa", choices=["aa", "ab", "tar"])
    p_fetch.add_argument("--offset", type=int, default=0)
    p_fetch.add_argument("--bytes", type=int, default=64 << 20)
    p_fetch.add_argument("--out", required=True)
    p_fetch.add_argument("--output", required=True)
    p_fetch.set_defaults(func=cmd_fetch_prefix)

    p_insp = sub.add_parser("inspect")
    p_insp.add_argument("--file", required=True)
    p_insp.add_argument("--list-limit", type=int, default=40)
    p_insp.add_argument("--sample-traces", type=int, default=5)
    p_insp.add_argument("--max-members", type=int, default=200000)
    p_insp.add_argument("--output", required=True)
    p_insp.set_defaults(func=cmd_inspect)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
