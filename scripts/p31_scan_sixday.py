"""Scan and merge whole segments from six local split ADS-B archives.

@req REQ-57 Preserve raw segment boundaries and resumable daily evidence.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import pairwise, product
import json
import math
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import NamedTemporaryFile, TemporaryFile
from time import perf_counter

import numpy as np

import p31_predicates as v1


DAYS = tuple(f"2026-12-{day:02d}" for day in range(1, 7))
OUTPUT = v1.ROOT / "outputs/p31_20261208/sixday"
SCHEMA = "p31-sixday-1"
EARTH_KM = 6371.0088
GAP = v1.CONTINUITY_GAP
WIDE, SMALL = v1.BOX, v1.SMALL
WINDOWS = {"300s": v1.WINDOW, "600s": dict(v1.WINDOW, window_s=600, stride_s=300, min_coverage_s=480)}
RETURN_RULES = {
    "primary": (3, 20, 135),
    "closure_2km": (2, 20, 135), "closure_5km": (5, 20, 135),
    "path_15km": (3, 15, 135), "path_30km": (3, 30, 135),
    "angle_120deg": (3, 20, 120), "angle_150deg": (3, 20, 150),
}
CLUSTER_KM = 5.0
HEADER_SUFFIX = b',"legs":[\n'


def implementations():
    return {source.name: sha256(source.read_bytes()).hexdigest()
            for source in (Path(__file__), Path(v1.__file__))}


def parts_for(archive_dir, day):
    stamp = day.replace('-', '.')
    patterns = (f'v{stamp}-planes-readsb-prod-0.tar', f'v{stamp}-prod')
    candidates = [tuple(archive_dir / f'{prefix}.{part}' for part in ('aa', 'ab')) for prefix in patterns]
    available = [paths for paths in candidates if all(path.is_file() for path in paths)]
    if len(available) != 1:
        raise ValueError(f'{day}: expected one complete split archive in {archive_dir}, found {len(available)}')
    return available[0]


def input_identity(paths):
    result = []
    for path in paths:
        stat = path.stat()
        sidecar = path.with_name(path.name + '.sha256')
        expected = None
        if sidecar.is_file():
            words = sidecar.read_text(encoding='ascii').split()
            if not words or len(words[0]) != 64 or any(c not in '0123456789abcdef' for c in words[0].lower()):
                raise ValueError(f'Invalid SHA-256 sidecar: {sidecar}')
            expected = words[0].lower()
        result.append(dict(name=path.name, bytes=stat.st_size, mtime_ns=stat.st_mtime_ns, expected_sha256=expected))
    return result


class PrefixReader:
    def __init__(self, stream, limit):
        self.stream = stream
        self.limit = limit

    def read(self, size):
        return self.stream.read(min(size, max(0, self.limit - self.stream.offset)))


def unit_xyz(lat, lon):
    lat, lon = np.radians(lat), np.radians(lon)
    return np.column_stack((np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)))


def arc_km(chord):
    return 2 * EARTH_KM * np.arcsin(np.minimum(1.0, chord / 2))


def fresh_points(leg, diagnostics):
    fresh = []
    for point in leg:
        if point.flags & 1:
            diagnostics['stale_points'] += 1
        elif fresh and point.t == fresh[-1].t:
            diagnostics['duplicate_time_points'] += 1
        else:
            fresh.append(point)
    return fresh


def sample_runs(times, mask, sources=None):
    indices = np.flatnonzero(mask)
    if not len(indices):
        return
    breaks = (np.diff(indices) != 1) | (np.diff(times[indices]) > GAP)
    if sources is not None:
        breaks |= sources[indices[1:]] != sources[indices[:-1]]
    edges = np.flatnonzero(breaks)
    for first, last in zip(np.r_[0, edges + 1], np.r_[edges, len(indices) - 1]):
        yield int(indices[first]), int(indices[last]) + 1


def height_platforms(times, heights, ground, sources):
    """Greedy non-overlapping height bands, with a midpoint reference and fitted rate."""
    platforms, steps = [], []
    for left, right in sample_runs(times, (ground == 0) & np.isfinite(heights), sources):
        if times[right - 1] - times[left] < 60:
            continue
        previous = None
        lo = hi = heights[left]
        start = left
        for index in range(left + 1, right + 1):
            if index < right:
                candidate = heights[index]
                next_lo, next_hi = min(lo, candidate), max(hi, candidate)
                if next_hi - next_lo <= 60:
                    lo, hi = next_lo, next_hi
                    continue
            t0, t1 = times[start], times[index - 1]
            if t1 - t0 >= 60:
                time = times[start:index] - t0
                centered = time - time.mean()
                values = heights[start:index]
                rate = float(np.dot(values - values[0], centered) / np.dot(centered, centered))
                if abs(rate) <= 1:
                    platform = dict(start_s=float(t0), end_s=float(t1), reference_m=float((lo + hi) / 2),
                                    median_m=float(np.median(values)), vertical_rate_mps=rate,
                                    altitude_source='geometric' if sources[start] else 'barometric')
                    if previous is not None and platform['median_m'] != previous['median_m']:
                        steps.append(dict(start_s=previous['end_s'], end_s=platform['start_s'],
                                          delta_m=platform['median_m'] - previous['median_m']))
                    platforms.append(platform)
                    previous = platform
            if index < right:
                start, lo, hi = index, heights[index], heights[index]
    return platforms, steps


def small_windows(points, small_mask, diagnostics):
    counts = Counter()
    for first, stop in sample_runs_for_box(points, small_mask):
        fragment = points[first:stop]
        diagnostics['small_box_fragments'] += 1
        if len(fragment) >= 60 and fragment[-1].t - fragment[0].t >= 300:
            for label, settings in WINDOWS.items():
                counts[label] += sum(1 for _ in v1.eligible(fragment, settings))
    return counts


def sample_runs_for_box(points, small_mask):
    indices = np.flatnonzero(small_mask)
    if len(indices) == 0:
        return
    first = last = int(indices[0])
    for pos in indices[1:].tolist():
        if pos != last + 1 or points[pos].t - points[last].t > v1.LEG_GAP:
            yield first, last + 1
            first = pos
        last = pos
    yield first, last + 1


def in_box(lat, lon, box):
    return ((lat >= box['lat_min']) & (lat <= box['lat_max'])
            & (lon >= box['lon_min']) & (lon <= box['lon_max']))


def endpoint_headings(times, heading, airborne):
    valid = airborne & np.isfinite(heading)
    seconds = v1.RETURN['endpoint_heading_s']
    left = heading[valid & (times <= times[0] + seconds)]
    right = heading[valid & (times >= times[-1] - seconds)]
    minimum = v1.RETURN['min_headings_per_endpoint']
    heads = [v1.circular_mean(values) if len(values) >= minimum else None for values in (left, right)]
    angle = abs((heads[1] - heads[0] + 180) % 360 - 180) if None not in heads else None
    return heads, [len(left), len(right)], angle


def summarize_leg(raw_leg, index, origin, day, aircraft, diagnostics, sensitivity):
    points = fresh_points(raw_leg, diagnostics)
    row = dict(leg_id=index, aircraft=aircraft, raw_points=len(raw_leg), fresh_points=len(points),
               raw_start_utc=v1.iso_utc(origin + raw_leg[0].t), raw_end_utc=v1.iso_utc(origin + raw_leg[-1].t))
    if not points:
        return dict(row, return_status='unknown', reason='no_fresh_points'), [], Counter()
    time, lat, lon, heights, heading, ground, flags = (
        np.array([point[col] for point in points], dtype=dtype)
        for col, dtype in ((1, float), (2, float), (3, float), (4, float), (6, float), (7, int), (8, int))
    )
    wide_mask, small_mask = in_box(lat, lon, WIDE), in_box(lat, lon, SMALL)
    windows = small_windows(points, small_mask, diagnostics)
    xyz = unit_xyz(lat, lon)
    endpoint = float(arc_km(np.linalg.norm(xyz[-1] - xyz[0])))
    path = float(arc_km(np.linalg.norm(np.diff(xyz, axis=0), axis=1)).sum())
    gaps = np.diff(time)
    air = ground == 0
    heads, heading_counts, angle = endpoint_headings(time, heading, air)
    max_turn = max((v1.turn_metrics(heading[first:stop])[0]
                    for first, stop in sample_runs(time, air & np.isfinite(heading)) if stop - first >= 2), default=None)
    max_gap = float(gaps.max()) if len(gaps) else None
    if endpoint < 3 and path >= 20:
        sensitivity['geometry_pass'] += 1
        sensitivity['geometry_pass_missing_headings'] += angle is None
    if angle is not None:
        for name, (max_endpoint, min_path, min_angle) in RETURN_RULES.items():
            sensitivity[name] += endpoint < max_endpoint and path >= min_path and angle > min_angle
    closed = endpoint < 3 and path >= 20 and angle is not None and angle > 135
    sensitivity['primary_with_no_gap_over_30s'] += closed and (max_gap is not None and max_gap <= 30)
    # Fail a known geometric bound even when headings are absent.
    if closed:
        status = 'closed'
    elif endpoint >= 3 or path < 20 or angle is not None:
        status = 'not_closed'
    else:
        status = 'unknown'
    platforms, steps = height_platforms(time, heights, ground, (flags & 8) != 0)
    ground_spans = [[float(time[first]), float(time[stop - 1])] for first, stop in sample_runs(time, ground == 1)
                    if time[stop - 1] - time[first] >= 60]
    arrivals = np.flatnonzero(air[:-1] & (ground[1:] == 1) & (gaps <= GAP)) + 1
    transitions = []
    for position in arrivals.tolist():
        p = points[position]
        transitions.append(dict(leg_id=index, aircraft=aircraft, day=day, time_utc=v1.iso_utc(origin + p.t),
                                lat=p.lat, lon=p.lon, speed_mps=p.gs, gap_s=float(gaps[position - 1])))
    if small_mask.any():
        region = 'small_box'
    elif wide_mask.any():
        region = 'wide_box'
    else:
        region = 'outside_boxes'
    row.update(start_s=float(time[0]), end_s=float(time[-1]), trace_origin_utc=v1.iso_utc(origin),
               start_lat_lon=[float(lat[0]), float(lon[0])], end_lat_lon=[float(lat[-1]), float(lon[-1])],
               region=region, wide_box_point_fraction=float(wide_mask.mean()),
               small_box_point_fraction=float(small_mask.mean()), endpoint_distance_km=endpoint, path_km=path,
               endpoint_headings_deg=heads, endpoint_heading_counts=heading_counts, heading_difference_deg=angle,
               max_directional_turn_deg=max_turn, max_gap_s=max_gap, return_status=status,
               height_platforms=platforms, height_steps=steps, ground_spans_s=ground_spans, air_to_ground=len(transitions))
    return row, transitions, windows


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def day_file(out, day, prefix=0):
    return out / (f'sixday_smoke_{day}_{prefix}MiB.json' if prefix else f'sixday_day_{day}.json')


def publish_day(path, summary, spool):
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False, mode='w', encoding='utf-8', newline='\n') as stream:
            temporary = Path(stream.name)
            stream.write(dump(summary)[:-1] + HEADER_SUFFIX.decode('ascii'))
            spool.seek(0)
            for index, line in enumerate(spool):
                if index:
                    stream.write(',\n')
                stream.write(line.rstrip('\n'))
            stream.write('\n]}\n')
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def read_checkpoint(path, day, signatures, identity=None):
    with path.open('rb') as stream:
        header = stream.readline()
        stream.seek(-3, 2)
        footer = stream.read()
    if not header.endswith(HEADER_SUFFIX) or footer != b']}\n':
        raise ValueError(f'Malformed daily checkpoint: {path}')
    row = json.loads(header[:-len(HEADER_SUFFIX)] + b'}')
    if row['schema'] != SCHEMA or row['day'] != day or not row['complete'] or row['implementation_sha256'] != signatures:
        raise ValueError(f'Checkpoint version, day or completeness mismatch: {path}')
    for part in row['inputs']:
        if not part['sha256'] or part['bytes_read'] != part['bytes']:
            raise ValueError(f'Checkpoint lacks full input hashes: {path}')
    if identity is not None and identity != [{key: part[key] for key in item}
                                             for item, part in zip(identity, row['inputs'], strict=True)]:
        raise ValueError(f'Archive identity changed since {path}')
    return row


def scan_day(archive_dir, out, day, prefix):
    started = perf_counter()
    signatures = implementations()
    paths = parts_for(archive_dir, day)
    identity = input_identity(paths)
    path = day_file(out, day, prefix)
    if not prefix and path.exists():
        read_checkpoint(path, day, signatures, identity)
        print(f'{day}: using validated checkpoint', flush=True)
        return
    limit = prefix * 2**20
    diag, counts, windows, sensitivity = (Counter() for _ in range(4))
    transitions, returns, invalid_examples = [], [], []
    with TemporaryFile(mode='w+t', encoding='utf-8', newline='\n', dir=out) as spool:
        with v1.DayTar(paths) as stream:
            reader = PrefixReader(stream, limit) if prefix else stream
            with tarfile.open(fileobj=reader, mode='r|') as archive:
                end = -1
                for member in archive:
                    if prefix and archive.offset > limit:
                        break
                    end = archive.offset
                    if member.isfile() and Path(member.name).name.startswith('trace_full_'):
                        raw = archive.extractfile(member).read()
                        if len(raw) != member.size:
                            raise ValueError(f'Truncated tar member at {member.offset_data}')
                        diag['traces_read'] += 1
                        record = v1.decode_trace(raw)
                        try:
                            ident, origin = record['icao'], record['timestamp']
                            if not isinstance(ident, str) or not ident or not v1.numeric(origin):
                                raise ValueError('missing aircraft or trace origin')
                            points = v1.parse_points(record['trace'])
                        except (KeyError, TypeError, ValueError) as error:
                            diag['invalid_traces'] += 1
                            if len(invalid_examples) < 10:
                                invalid_examples.append(dict(member_offset=member.offset_data, reason=str(error)))
                        else:
                            aircraft = sha256(f'p31/sixday/{ident.lower()}'.encode()).hexdigest()
                            for leg in v1.raw_legs(points, diag):
                                key = f'{day}/{member.offset_data}/{leg[0].raw_index}'
                                row, hits, supply = summarize_leg(leg, key, origin, day, aircraft, diag, sensitivity)
                                counts['segments'] += 1
                                counts[row['return_status']] += 1
                                counts['with_fresh_points'] += row['fresh_points'] > 0
                                counts['height_platforms'] += len(row.get('height_platforms', ()))
                                counts['height_steps'] += len(row.get('height_steps', ()))
                                counts['ground_spans'] += len(row.get('ground_spans_s', ()))
                                row['small_box_windows'] = dict(supply)
                                if row['return_status'] == 'closed':
                                    returns.append(row)
                                transitions.extend(hits)
                                windows.update(supply)
                                spool.write(dump(row) + '\n')
                        if diag['traces_read'] % 10000 == 0:
                            print(f"{day}: {diag['traces_read']} traces, {counts['segments']} segments, "
                                  f"{stream.offset / 2**20:.0f} MiB, {perf_counter() - started:.0f}s", flush=True)
                    if prefix and archive.offset + tarfile.BLOCKSIZE > limit:
                        break
            if not prefix:
                stream.verify_end(end)
            for item, digest, consumed in zip(identity, stream.hashes, stream.part_bytes, strict=True):
                full = digest.hexdigest() if consumed == item['bytes'] else None
                if not prefix and (full is None or item['expected_sha256'] not in (None, full)):
                    raise ValueError(f"Input SHA-256 or size mismatch: {item['name']}")
                item.update(bytes_read=consumed, sha256=full, prefix_sha256=digest.hexdigest() if consumed else None)
        if input_identity(paths) != [{k: item[k] for k in ('name', 'bytes', 'mtime_ns', 'expected_sha256')} for item in identity]:
            raise ValueError(f'{day}: archive identity changed during scan')
        summary = dict(schema=SCHEMA, implementation_sha256=signatures, day=day, complete=not prefix, prefix_mib=prefix,
                       inputs=identity, elapsed_seconds=round(perf_counter() - started, 2), peak_rss_mib=v1.peak_rss_mib(),
                       diagnostics=dict(diag), invalid_examples=invalid_examples, counts=dict(counts, air_to_ground_transitions=len(transitions)),
                       return_sensitivity=dict(sensitivity), small_box_windows={key: windows[key] for key in WINDOWS},
                       closed_returns=returns, transitions=transitions)
        publish_day(path, summary, spool)
    print(f'{day}: {counts["segments"]} segments, {len(returns)} closed, {len(transitions)} transitions -> {path}', flush=True)


def airport_clusters(transitions):
    if not transitions:
        return []
    xyz = unit_xyz([p['lat'] for p in transitions], [p['lon'] for p in transitions])
    chord = 2 * math.sin(CLUSTER_KM / (2 * EARTH_KM))
    width = chord / math.sqrt(3)
    cells = defaultdict(list)
    for i, cell in enumerate(np.floor(xyz / width).astype(int).tolist()):
        cells[tuple(cell)].append(i)
    parent = {cell: cell for cell in cells}

    def root(cell):
        while parent[cell] != cell:
            parent[cell] = parent[parent[cell]]
            cell = parent[cell]
        return cell

    offsets = [offset for offset in product(range(-2, 3), repeat=3) if offset > (0, 0, 0)
               and sum(max(abs(axis) - 1, 0)**2 for axis in offset) <= 3]
    vectors = {cell: xyz[indices] for cell, indices in cells.items()}
    for current, here in vectors.items():
        for dx, dy, dz in offsets:
            nearby = (current[0] + dx, current[1] + dy, current[2] + dz)
            if nearby not in vectors:
                continue
            first, second = root(current), root(nearby)
            if first == second:
                continue
            a, b = here, vectors[nearby]
            if len(a) > len(b):
                a, b = b, a
            # Bound memory and stop at the first qualifying pair.
            if any(np.any(np.square(b - point).sum(axis=1) <= chord**2) for point in a):
                parent[second] = first

    groups = defaultdict(list)
    for cell, indices in cells.items():
        groups[root(cell)].extend(indices)
    output = []
    for indices in groups.values():
        if len(indices) < 3:
            continue
        points = xyz[indices]
        center = points.mean(axis=0)
        center /= np.linalg.norm(center)
        lon = math.degrees(math.atan2(center[1], center[0]))
        lat = math.degrees(math.atan2(center[2], math.hypot(center[0], center[1])))
        output.append(dict(lat=lat, lon=lon, n_transitions=len(indices),
                           n_aircraft=len({transitions[i]['aircraft'] for i in indices}),
                           n_days=len({transitions[i]['day'] for i in indices}),
                           radius_km=float(arc_km(np.linalg.norm(points - center, axis=1)).max())))
    return sorted(output, key=lambda item: (-item['n_transitions'], item['lat'], item['lon']))


def merge(out, days):
    started = perf_counter()
    signatures = implementations()
    totals, windows, sensitivity = Counter(), Counter(), Counter()
    per_day, transitions, returns = [], [], []
    for day in days:
        row = read_checkpoint(day_file(out, day), day, signatures)
        transitions.extend(row.pop('transitions'))
        returns.extend(row.pop('closed_returns'))
        totals.update(row['counts'])
        windows.update(row['small_box_windows'])
        sensitivity.update(row['return_sensitivity'])
        per_day.append(row)
    clusters = airport_clusters(transitions)
    report = dict(schema=SCHEMA, implementation_sha256=signatures, days=list(days), complete_sixday=tuple(days) == DAYS,
                  generated_at_utc=v1.iso_utc(), criteria={
                      'cut_leg_gap_gt_s': v1.LEG_GAP, 'continuity_gap_max_s': GAP,
                      'boxes': dict(wide=WIDE, small=SMALL), 'small_box_windows': WINDOWS,
                      'return_rules_endpoint_lt_path_gte_angle_gt': RETURN_RULES,
                      'endpoint_heading': {'airborne_fresh_first_or_last_s': v1.RETURN['endpoint_heading_s'],
                                           'minimum_points_each': v1.RETURN['min_headings_per_endpoint']},
                      'cluster': {'single_link_km': CLUSTER_KM, 'minimum_transitions': 3,
                                  'radius': 'maximum spherical distance from spherical mean center'},
                  }, counts=dict(totals, airport_clusters=len(clusters)), small_box_windows=dict(windows),
                  return_sensitivity=dict(sensitivity), per_day=per_day, closed_returns=returns, airport_clusters=clusters,
                  merge_seconds=round(perf_counter() - started, 2), merge_peak_rss_mib=v1.peak_rss_mib())
    v1.atomic_json(out / 'sixday_events.json', report)
    print(f'Merged {len(days)} day(s) | {dict(totals)} | {len(clusters)} airport clusters', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive-dir', type=Path, default=v1.ARCHIVES)
    parser.add_argument('--out-dir', type=Path, default=OUTPUT)
    parser.add_argument('--day', choices=DAYS, action='append', help='choose dates (default: all six)')
    parser.add_argument('--prefix-mib', type=int, default=0, help='scan only a single day prefix for smoke testing')
    parser.add_argument('--merge', action='store_true', help='only merge existing daily checkpoints')
    args = parser.parse_args()
    days = tuple(sorted(set(args.day))) if args.day else DAYS
    if args.prefix_mib < 0 or (args.prefix_mib and (args.merge or len(days) != 1)):
        parser.error('--prefix-mib requires one --day and cannot be merged')
    archive_dir, out = args.archive_dir.resolve(), args.out_dir.resolve()
    if out.is_relative_to(archive_dir) or archive_dir.is_relative_to(out):
        parser.error('Output and archive directories must be separate')
    out.mkdir(parents=True, exist_ok=True)
    if args.merge:
        merge(out, days)
    elif len(days) == 1:
        scan_day(archive_dir, out, days[0], args.prefix_mib)
    else:
        # The high-water RSS belongs to one day, and completed checkpoints survive interruption.
        for day in days:
            subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()), '--archive-dir', str(archive_dir),
                            '--out-dir', str(out), '--day', day], check=True)
        merge(out, days)


if __name__ == '__main__':
    main()
