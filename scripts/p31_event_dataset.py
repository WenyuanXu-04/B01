"""Build sparse P31 event examples from fingerprinted dense ADS-B archives.

@req REQ-58 Dense labels and sparse inputs stay separate across independent splits.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date
from hashlib import file_digest, sha256
import json
from math import isfinite
from pathlib import Path
import random
import tarfile
from tempfile import NamedTemporaryFile
from time import perf_counter
from typing import NamedTuple

import numpy as np

import p31_label_factory as sparse
import p31_phase_events as phase
import p31_predicates as v1
import p31_scan_sixday as scan


ROOT = v1.ROOT
BASE = ROOT / 'outputs/p31_20261208'
HUMAN_CASES = BASE / 'review_pack/cases.json'
OUTPUT = ROOT / 'outputs/p31_event'
CLASSES = ('hold', 'monotonic', 'stepped', 'oscillate', 'orbit', 'ground')
HEIGHT = CLASSES[:4]
DIRECTIONS = ('monotonic', 'stepped')
STEPS, MIN_POINTS = 64, 8
LEGACY_CHANNELS, CHANNELS = 8, 11
FLOAT32_MAX = float(np.finfo(np.float32).max)
WINDOWS = {180: dict(window_s=180, stride_s=90, min_points=40, min_coverage_s=150), 300: v1.WINDOW}
# Keep the same time units as the trainer's encoding of human-review windows.
TIME_SCALE_S = 300
MIN_TOTAL, MIN_POSITIVE = 10_000, 30
RARE = ('orbit', 'stepped', 'oscillate', 'ground')
RARE_LEG_LIMIT = 512
VERSION = 'p31-event-v1'
PROFILE_V1, PROFILE_V2 = 'v1_6class', 'v2_12class'
VERSION_V2 = 'p31-event-v2'
PROFILE_V3, VERSION_V3 = 'v3_atoms', 'p31-event-v3'
ATOMS = ('level', 'climb', 'descent', 'alt_fluctuation', 'steady', 'accel', 'decel', 'speed_fluctuation',
         'straight', 'turn', 'orbit', 'taxi', 'parked', 'takeoff', 'touchdown')
FIELDS_V3 = ('position', 'height', 'speed', 'heading', 'air_ground', 'vertical_rate', 'turn_rate', 'speed_rate')
GEOMETRY_V3 = ('center_e_m', 'center_n_m', 'log_radius_m', 'start_bearing_sin', 'start_bearing_cos',
               'signed_sweep_deg', 'signed_turn_deg')
CLASSES_V2 = tuple(name for name, _, _ in v1.PREDICATES)
PROXIES_V2 = frozenset(('fly_around', 'approach'))
DIAGNOSTIC_V2 = frozenset(('out_and_back',))
SCALE_CLASSES = {
    'short': ('acceleration', 'deceleration'),
    'mid': ('steady_speed', 'altitude_hold', 'fluctuation'),
    'long': ('orbit', 'fly_around', 'staircase', 'out_and_back', 'approach'),
    'leg': ('touchdown', 'taxi_or_parked'),
}
SCALE_WINDOWS = {name: dict(window_s=size, stride_s=stride, min_points=count, min_coverage_s=span)
                 for name, size, stride, count, span in (('short', 120, 60, 24, 90), ('mid', 300, 150, 60, 240),
                                                        ('long', 900, 300, 60, 600), ('leg', 300, 150, 24, 90))}
SUPPLEMENT_TARGET = 64
SEED = 20261208
QUANTIZATION_M = 25 * v1.FT_M
V3_SCALES = {
    'short': ('level', 'climb', 'descent', 'steady', 'accel', 'decel', 'straight', 'turn'),
    'mid': ('level', 'climb', 'descent', 'alt_fluctuation', 'steady', 'accel', 'decel', 'speed_fluctuation',
            'straight', 'turn'),
    'long': ('turn', 'orbit'),
    'leg': ('taxi', 'parked', 'takeoff', 'touchdown'),
}
V3_RARE_SCALES = dict(orbit='long', turn='short', takeoff='leg', touchdown='leg')
V3_CRITERIA = dict(
    continuity_gap_s=v1.CONTINUITY_GAP,
    level=dict(min_duration_s=30, half_band_m=30),
    vertical={k: v for k, v in phase.CRITERIA.items() if k.startswith('vertical_')},
    short_steady=dict(min_duration_s=60, half_band_mps=2),
    steady=dict(v1.STEADY),
    trend=dict(v1.TREND, sustained_pause_s=v1.CONTINUITY_GAP, sustained_deadband_mps2=v1.WAVE['speed_deadband_mps2']),
    fluctuation=dict(v1.WAVE, min_points=5, context_s=300, stride_s=150),
    straight={k: v for k, v in phase.CRITERIA.items() if k.startswith('straight_')},
    turn={k: v for k, v in phase.CRITERIA.items() if k.startswith('turn_')},
    orbit=dict(v1.ORBIT, min_fit_turn_deg=v1.ARC['min_directional_turn_deg']),
    ground=dict(v1.GROUND, parked_max_displacement_m=30., taxi_moving_speed_gt_mps=0.),
    takeoff=dict(climb_deadline_s=phase.CRITERIA['takeoff_climb_deadline_s'],
                 min_climb_s=phase.CRITERIA['vertical_min_duration_s']),
    touchdown=dict(v1.LAND), boundary_projection_max_s=v1.CONTINUITY_GAP,
    turn_geometry_min_sparse_points=2, circle_geometry_min_sparse_points=3,
    projection_m_per_latitude_deg=v1.METERS_PER_LAT_DEG,
    rare_supplement_target_per_day=SUPPLEMENT_TARGET, minimum_sparse_points=MIN_POINTS,
    sparse_target_gap_s=sparse.SPARSE_TARGET_GAP, sparse_dropout=sparse.SPARSE_DROPOUT,
    sparse_long_gap_probability=sparse.LONG_GAP_PROB, sparse_long_gap_s=sparse.LONG_GAP_RANGE,
    scale_windows=SCALE_WINDOWS,
    wide_box=dict(v1.BOX),
)


class Event(NamedTuple):
    label: str
    start: float
    end: float
    direction: int = -1


class MultiscaleEvent(NamedTuple):
    label: str
    start: float
    end: float
    direction: int = -1
    subtype: str = ''
    reference: tuple[float, float, float] | None = None  # latitude, longitude, first ground time
    support_end: float | None = None
    geometry: dict | None = None


class AtomEvent(NamedTuple):
    label: str
    first: int
    last: int
    direction: int = -1
    profile: str = ''
    support_last: int | None = None
    geometry: dict | None = None


def digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def aircraft_id(icao):
    return sha256(f'b01/p31/review/{icao.lower()}'.encode('ascii')).hexdigest()


def split_for(day, aircraft, smoke):
    bucket = int(aircraft[:8], 16) % 100
    if smoke:
        return 'train' if bucket < 80 else 'validation'
    if day in scan.DAYS[:4] and bucket < 70:
        return 'train'
    if day == scan.DAYS[4] and 70 <= bucket < 85:
        return 'validation'
    if day == scan.DAYS[5] and bucket >= 85:
        return 'test'
    return None


def read_json(path):
    return json.loads(path.read_bytes())


def versions():
    return {Path(name).name: digest(Path(name)) for name in (__file__, v1.__file__, scan.__file__, sparse.__file__)}


def sample_points(rows, rng):
    """Rows contain only time, position, height, speed, track and ground state."""
    points = [{'t': row[0], 'row': row} for row in rows]
    kept = [point['row'] for point in sparse._sparsify(points, rng)]
    if len(kept) > STEPS:
        kept = [kept[i] for i in np.linspace(0, len(kept) - 1, STEPS, dtype=int)]
    return kept


def normalized_rate(previous, current, elapsed, scale, *, circular=False):
    """Return a finite float32-representable rate from two observed values."""
    if previous is None or current is None:
        return 0.0
    delta = current - previous
    if circular:
        delta = (delta + 180) % 360 - 180
    rate = delta / (elapsed * scale)
    return rate if abs(rate) <= FLOAT32_MAX else 0.0


def encode_points(points, start, time_scale_s=TIME_SCALE_S):
    """Encode sparse observations and backward rates at their original timestamps."""
    x = np.zeros((CHANNELS, STEPS), dtype=np.float32)
    lat0, lon0 = points[0][1:3]
    previous_time = points[0][0]
    previous_height = previous_speed = previous_heading = None
    for i, (time, lat, lon, height, speed, heading, ground) in enumerate(points):
        height, speed, heading = (value if value is not None and isfinite(value) else None
                                  for value in (height, speed, heading))
        # Missing scalars use -1 in the normalized channels; true ground heights use 0.
        altitude = height / 10000 if height is not None else 0 if ground == 1 else -1
        radians = np.radians(heading) if heading is not None else None
        x[:LEGACY_CHANNELS, i] = ((time - start) / time_scale_s, (lat - lat0) * 111.32 / 50,
                                 ((lon - lon0 + 180) % 360 - 180) * 111.32 * np.cos(np.radians(lat0)) / 50,
                                 altitude, speed / 100 if speed is not None else -1,
                                 np.sin(radians) if radians is not None else 0,
                                 np.cos(radians) if radians is not None else 0, 1)
        elapsed = time - previous_time
        if 0 < elapsed <= v1.CONTINUITY_GAP:
            x[LEGACY_CHANNELS:, i] = (normalized_rate(previous_height, height, elapsed, 10),
                                      normalized_rate(previous_heading, heading, elapsed, 5, circular=True),
                                      normalized_rate(previous_speed, speed, elapsed, 2))
        previous_time, previous_height, previous_speed, previous_heading = time, height, speed, heading
    return x


def platforms(times, altitude):
    """Use the Experiment A height band with the Round 005a platform duration."""
    start = 0
    low = high = altitude[0]
    for stop in range(1, len(times) + 1):
        if (stop < len(times) and max(high, altitude[stop]) - min(low, altitude[stop]) <= 60
                and abs(altitude[stop] - altitude[stop - 1]) <= 2 * QUANTIZATION_M + 1e-8):
            low, high = min(low, altitude[stop]), max(high, altitude[stop])
            continue
        duration = times[stop - 1] - times[start]
        if duration >= 20:
            t = times[start:stop] - times[start]
            t -= t.mean()
            values = altitude[start:stop]
            rate = (t @ (values - values[0])) / (t @ t)
            center = float(np.median(values))
            if abs(rate) <= .18 and max(high - center, center - low) <= 30:
                yield float(times[start]), float(times[stop - 1]), center
        if stop < len(times):
            start, low, high = stop, altitude[stop], altitude[stop]


def reversals(altitude):
    """A reversal must move two 25-foot quanta against the latest extremum."""
    extreme = altitude[0]
    direction = turns = 0
    for value in altitude[1:]:
        delta = value - extreme
        if not direction:
            if abs(delta) >= 2 * QUANTIZATION_M:
                direction = 1 if delta > 0 else -1
                extreme = value
        elif direction * delta > 0:
            extreme = value
        elif direction * delta <= -2 * QUANTIZATION_M:
            turns += 1
            direction = -direction
            extreme = value
    return turns


def height_event(signal, min_coverage_s):
    runs = list(signal.height_runs())
    if not runs:
        return None
    first, stop = max(runs, key=lambda r: signal.t[r[1] - 1] - signal.t[r[0]])
    t, alt = signal.t[first:stop], signal.alt[first:stop]
    if t[-1] - t[0] < min_coverage_s:
        return None
    delta = alt[-1] - alt[0]
    span = float(t[0]), float(t[-1])
    direction = int(delta > 0)
    turn_count = reversals(alt)
    width = np.ptp(alt)
    if abs(delta) < 50 and (width < 50 or turn_count == 0):
        return Event('hold', *span)
    if abs(delta) >= 50 and turn_count <= 1:
        bands = list(platforms(t, alt))
        steps = [(a, b) for a, b in zip(bands, bands[1:]) if (b[2] - a[2]) * (1 if direction else -1) >= 50]
        if steps:
            return Event('stepped', steps[0][0][0], steps[-1][1][1], direction)
    if turn_count >= 2 and width >= 50:
        return Event('oscillate', *span)
    if abs(delta) >= 50 and turn_count == 0:
        return Event('monotonic', *span, direction)
    return None


def motion_events(signal):
    orbit = v1.detect_turns(signal, orbit_only=True).get('orbit')
    ground = v1.detect_ground_motion(signal)
    events = [Event('ground', *item['interval']) for item in ground.values()]
    if orbit is not None:
        events.append(Event('orbit', *orbit['interval']))
    return events


def window_targets(window, start, anchors, settings):
    signal = v1.Signals(window)
    size, coverage = settings['window_s'], settings['min_coverage_s']
    event = height_event(signal, coverage)
    events = ([event] if event else []) + motion_events(signal)
    for anchor in anchors:
        if size == 180 and anchor.label in HEIGHT:
            continue
        overlap = min(anchor.end, start + size) - max(anchor.start, start)
        if overlap >= min(size, anchor.end - anchor.start) / 2:
            if anchor.label in HEIGHT:
                events = [item for item in events if item.label not in HEIGHT]
                event = anchor
            events.append(anchor)
    observed = signal.t[-1] - signal.t[0] >= coverage and np.diff(signal.t).max() <= v1.CONTINUITY_GAP
    orbit_observed = observed and np.all((signal.ground == 1) | ((signal.ground == 0) & np.isfinite(signal.trk)))
    ground_observed = observed and np.all((signal.ground == 0) | ((signal.ground == 1) & np.isfinite(signal.gs)))
    known = [event is not None] * len(HEIGHT) + [orbit_observed, ground_observed]
    # Prefer a verified whole-leg interval for stable event IDs across overlapping windows.
    chosen = {item.label: item for item in events}
    return chosen, known


def point_row(point):
    return (point.t, point.lat, point.lon, point.alt, point.gs, point.trk, point.ground)


def make_example(window, start, leg_id, aircraft, partition, anchors, seed, settings):
    rng = random.Random(f'{seed}/{leg_id}/{start:.6f}')
    points = sample_points([point_row(p) for p in window], rng)
    if len(points) < MIN_POINTS:
        return None
    chosen, known = window_targets(window, start, anchors, settings)
    y = np.array([label in chosen for label in CLASSES], dtype=np.uint8)
    label_mask = np.asarray(known, dtype=np.uint8) | y
    if not label_mask.any():
        return None
    x = encode_points(points, start)
    bounds = np.zeros((len(CLASSES), 2), dtype=np.float32)
    boundary_mask = np.zeros_like(bounds, dtype=np.uint8)
    event_ids = [''] * len(CLASSES)
    point_y = np.zeros((len(CLASSES), STEPS), dtype=np.uint8)
    ids = np.asarray([p[0] for p in points])
    for i, label in enumerate(CLASSES):
        if label not in chosen:
            continue
        item = chosen[label]
        event_ids[i] = sha256(f'{leg_id}/{label}/{item.start:.6f}/{item.end:.6f}'.encode()).hexdigest()[:24]
        point_y[i, :len(points)] = (ids >= item.start) & (ids <= item.end)
        bounds[i] = np.clip(np.array([item.start, item.end]) - start, 0, settings['window_s']) / TIME_SCALE_S
        boundary_mask[i] = [window[0].t < item.start < window[-1].t,
                            window[0].t < item.end < window[-1].t]
    direction = [chosen[label].direction if label in chosen else -1 for label in DIRECTIONS]
    return dict(x=x, y=y, label_mask=label_mask, point_y=point_y,
                bounds=bounds, boundary_mask=boundary_mask, direction=direction,
                direction_mask=[value >= 0 for value in direction], aircraft_id=aircraft,
                leg_id=leg_id, event_id=event_ids, split=partition, window_start_s=start)


def rare_targets(row, window_s):
    targets = {}
    if (row.get('max_directional_turn_deg') or 0) >= 270:
        targets['orbit'] = None
    ground = row.get('ground_spans_s', ())
    if ground:
        start, end = max(ground, key=lambda span: span[1] - span[0])
        targets['ground'] = (start + end) / 2
    steps = [item for item in row.get('height_steps', ()) if abs(item['delta_m']) >= 50]
    bands = row.get('height_platforms', ())
    candidates = [(a, b) for a, b in zip(bands, bands[1:])
                  if abs(b['median_m'] - a['median_m']) >= 50 and b['start_s'] - a['end_s'] <= window_s - 40
                  and abs(a['vertical_rate_mps']) <= .18 and abs(b['vertical_rate_mps']) <= .18
                  and a['altitude_source'] == b['altitude_source']]
    if candidates:
        a, b = max(candidates, key=lambda pair: abs(pair[1]['median_m'] - pair[0]['median_m']))
        targets['stepped'] = (a['start_s'], a['end_s'], b['start_s'], b['end_s'])
    for a, b, c in zip(steps, steps[1:], steps[2:]):
        if a['delta_m'] * b['delta_m'] < 0 and b['delta_m'] * c['delta_m'] < 0:
            targets['oscillate'] = (a['start_s'] + c['end_s']) / 2
            break
    return targets


def leg_index(path, day, seed, settings, prefix_bytes):
    wide, reservoirs = {}, defaultdict(list)
    seen = Counter()
    rng = random.Random(f'{seed}/{day}/rare')
    with path.open('rb') as stream:
        header = stream.readline()
        if not header.endswith(scan.HEADER_SUFFIX):
            raise ValueError(f'{path}: six-day scan header format mismatch')
        meta = json.loads(header[:-len(scan.HEADER_SUFFIX)] + b'}')
        if meta['day'] != day or not meta['complete']:
            raise ValueError(f'{path}: expected the complete {day} scan')
        count = 0
        for line in stream:
            if line == b']}\n':
                break
            if not line.strip():
                continue
            row = json.loads(line.rstrip(b',\r\n'))
            count += 1
            if (row['fresh_points'] < settings['min_points']
                    or row['end_s'] - row['start_s'] < settings['window_s']):
                continue
            source_day, offset, index = row['leg_id'].split('/')
            if source_day != day:
                raise ValueError(f'{path}: mismatched source day in {row["leg_id"]}')
            key = int(offset), int(index)
            if prefix_bytes and key[0] >= prefix_bytes:
                continue
            if row['wide_box_point_fraction'] > 0:
                wide[key] = {}
                continue
            for label, center in rare_targets(row, settings['window_s']).items():
                seen[label] += 1
                pool = reservoirs[label]
                if len(pool) < RARE_LEG_LIMIT:
                    pool.append((key, center))
                else:
                    pos = rng.randrange(seen[label])
                    if pos < len(pool):
                        pool[pos] = key, center
        if line != b']}\n' or count != meta['counts']['segments']:
            raise ValueError(f'{path}: truncated or mismatched leg rows ({count})')
    outside = defaultdict(dict)
    for label, pool in reservoirs.items():
        for key, center in pool:
            outside[key][label] = center
    return wide, outside, meta['inputs']


def centered_window(points, center, settings):
    times = np.asarray([p.t for p in points])
    size = settings['window_s']
    start = max(times[0], min(center - size / 2, times[-1] - size))
    first, stop = times.searchsorted([start, start + size])
    window = points[first:stop]
    if len(window) >= settings['min_points'] and window[-1].t - window[0].t >= settings['min_coverage_s']:
        return float(start), window
    return None


def step_from_observations(points, platform_spans):
    """Confirm both platform spans in the raw observations inside the candidate window."""
    observations = []
    source = None
    for start, end in zip(platform_spans[::2], platform_spans[1::2], strict=True):
        band = [point for point in points if start <= point.t <= end]
        if len(band) < 2 or band[-1].t - band[0].t < 20:
            return None
        if source is None:
            source = band[0].flags & 8
        if any(point.ground != 0 or point.alt is None or (point.flags & 8) != source for point in band):
            return None
        t = np.array([point.t - band[0].t for point in band])
        altitude = np.asarray([point.alt for point in band])
        if np.diff(t).max() > v1.CONTINUITY_GAP:
            return None
        t -= t.mean()
        center = float(np.median(altitude))
        if np.max(np.abs(altitude - center)) > 30 or abs((t @ (altitude - center)) / (t @ t)) > .18:
            return None
        observations.append(center)
    delta = observations[1] - observations[0]
    if abs(delta) < 50:
        return None
    return Event('stepped', platform_spans[0], platform_spans[-1], int(delta > 0))


def archive_windows(paths, index, expected, diagnostics, prefix_bytes, archive_detail, *, with_origin=False):
    locators = defaultdict(set)
    for offset, first in index:
        locators[offset].add(first)
    with v1.DayTar(paths) as reader:
        source = scan.PrefixReader(reader, prefix_bytes) if prefix_bytes else reader
        if prefix_bytes and reader.sizes != [item['bytes'] for item in expected]:
            raise ValueError('archive part sizes differ from the six-day scan')
        end = -1
        with tarfile.open(fileobj=source, mode='r|') as bundle:
            for member in bundle:
                if prefix_bytes and bundle.offset > prefix_bytes:
                    break
                end = bundle.offset
                if member.offset_data not in locators:
                    continue
                if not member.isfile() or not Path(member.name).name.startswith('trace_full_'):
                    raise ValueError(f'Invalid trace locator at {member.offset_data}')
                record = v1.decode_trace(bundle.extractfile(member).read())
                expected_legs = locators.pop(member.offset_data)
                for leg in v1.raw_legs(v1.parse_points(record['trace']), diagnostics):
                    first = leg[0].raw_index
                    if first in expected_legs:
                        expected_legs.remove(first)
                        located = aircraft_id(record['icao']), (member.offset_data, first), leg
                        yield (*located, record['timestamp']) if with_origin else located
                if expected_legs:
                    raise ValueError(f'Leg locators not reconstructed at {member.offset_data}: {sorted(expected_legs)}')
        if prefix_bytes:
            while source.read(1024 * 1024):
                pass
            if reader.offset != prefix_bytes or end < 0 or any(offset < end for offset in locators):
                raise ValueError('incomplete archive prefix or missing trace locators inside it')
            archive_detail['archive_prefix'] = dict(bytes_read=reader.offset, complete_members_end_byte=end,
                parts=[dict(name=path.name, bytes_read=n, sha256=seen_hash.hexdigest())
                       for path, n, seen_hash in zip(paths, reader.part_bytes, reader.hashes, strict=True) if n])
            return
        reader.verify_end(end)
        if locators:
            raise ValueError(f'{len(locators)} trace locators missing from source archive')
        for path, item, n, seen_hash in zip(paths, expected, reader.part_bytes, reader.hashes, strict=True):
            if n != item['bytes'] or seen_hash.hexdigest() != item['sha256']:
                raise ValueError(f'{path}: content differs from six-day scan input SHA-256 or size')


def scan_day(day, archive_dir, scan_dir, held_out, seed, settings, smoke_limit, prefix_bytes):
    started = perf_counter()
    paths = scan.parts_for(archive_dir, day)
    diagnostics = Counter()
    wide, outside, expected = leg_index(scan.day_file(scan_dir, day), day, seed, settings, prefix_bytes)
    archive_detail = dict(archive_parts=expected)
    smoke = bool(smoke_limit or prefix_bytes)
    base, positives, supplements = [], Counter(), defaultdict(list)
    for aircraft, key, raw_leg in archive_windows(paths, wide.keys() | outside.keys(), expected, diagnostics,
                                                 prefix_bytes, archive_detail):
        partition = split_for(day, aircraft, smoke)
        if aircraft in held_out or partition is None:
            diagnostics['excluded_legs'] += 1
            continue
        leg_id = f'{day}/{key[0]}/{key[1]}'
        if key in wide:
            for fragment in v1.box_fragments(raw_leg, diagnostics):
                for start, window in v1.eligible(fragment, settings):
                    if smoke_limit and len(base) >= smoke_limit:
                        break
                    row = make_example(window, start, leg_id, aircraft, partition, (), seed, settings)
                    if row:
                        base.append(row)
                        positives.update(label for label, present in zip(CLASSES, row['y']) if present)
        else:
            points = scan.fresh_points(raw_leg, diagnostics)
            anchors = None
            for label, hint in outside[key].items():
                if len(supplements[label]) >= 2 * MIN_POSITIVE:
                    continue
                evidence = ()
                if hint is None:
                    if anchors is None:
                        anchors = motion_events(v1.Signals(points))
                    orbit = next((item for item in anchors if item.label == 'orbit'), None)
                    if orbit is None:
                        continue
                    center = (orbit.start + orbit.end) / 2
                    evidence = (orbit,)
                elif label == 'stepped':
                    center = (hint[1] + hint[2]) / 2
                else:
                    center = hint
                candidate = centered_window(points, center, settings)
                if candidate:
                    start, window = candidate
                    if label == 'stepped' and settings['window_s'] == 300:
                        step = step_from_observations(window, hint)
                        if step:
                            evidence = (step,)
                    row = make_example(window, start, leg_id, aircraft, partition, evidence, seed, settings)
                    if row and row['y'][CLASSES.index(label)]:
                        supplements[label].append(row)
    used = set()
    added = dict.fromkeys(RARE, 0)
    for label in RARE:
        for row in supplements[label]:
            if positives[label] >= MIN_POSITIVE:
                break
            locator = row['leg_id'], row['window_start_s']
            if locator in used:
                continue
            used.add(locator)
            base.append(row)
            diagnostics['outside_rare_windows'] += 1
            added[label] += 1
            positives.update(name for name, present in zip(CLASSES, row['y']) if present)
    return base, dict(archive_detail, diagnostics=dict(diagnostics), supplements_by_target=added,
                      elapsed_seconds=round(perf_counter() - started, 2))


FORMAT = {
    'x': ((CHANNELS, STEPS), np.float32), 'y': ((6,), np.uint8), 'label_mask': ((6,), np.uint8),
    'point_y': ((6, STEPS), np.uint8), 'bounds': ((6, 2), np.float32), 'boundary_mask': ((6, 2), np.uint8),
    'direction': ((2,), np.int8), 'direction_mask': ((2,), np.uint8), 'aircraft_id': ((), 'U64'),
    'leg_id': ((), 'U48'), 'event_id': ((6,), 'U24'), 'split': ((), 'U10'), 'window_start_s': ((), np.float64),
}


def write_shard(path, rows, layout=FORMAT):
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            np.savez_compressed(stream, **{key: np.asarray([row[key] for row in rows], dtype=dtype).reshape(len(rows), *shape)
                                          for key, (shape, dtype) in layout.items()})
        except Exception:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def v2_windows(points, scale, centers=(), *, grid=True, min_points=None):
    """Return eligible regular, tail, and event-centered windows on the same clock."""
    settings = SCALE_WINDOWS[scale]
    minimum = settings['min_points'] if min_points is None else min_points
    if len(points) < minimum:
        return
    size, step = settings['window_s'], settings['stride_s']
    times = np.asarray([point.t for point in points])
    first = float(times[0])
    tail = max(first, float(times[-1]) - size)
    starts = {max(first, min(float(center) - size / 2, tail)) for center in centers}
    if grid:
        starts.update(first + i * step for i in range(int((tail - first) // step) + 1))
        starts.add(tail)
    for start in sorted(starts):
        a = times.searchsorted(start)
        b = times.searchsorted(start + size, side='right')
        if b - a >= minimum and times[b - 1] - times[a] >= settings['min_coverage_s']:
            yield start, points[a:b]


def leg_motion(signal):
    """Find state transitions and verified ground events before taking input windows."""
    result = []
    t, g, s = signal.t, signal.ground, signal.gs
    gaps = np.diff(t)
    land = np.flatnonzero((g[:-2] == 0) & (g[1:-1] == 1) & (g[2:] == 1)
                         & (gaps[:-1] <= v1.LAND['max_each_gap_s']) & (gaps[1:] <= v1.LAND['max_each_gap_s'])
                         & (s[1:-1] >= v1.LAND['min_first_ground_speed_mps']))
    for i in land:
        ref = float(signal.lat[i + 1]), float(signal.lon[i + 1]), float(t[i + 1])
        result.append(MultiscaleEvent('touchdown', float(t[i]), ref[2], reference=ref, support_end=float(t[i + 2])))
    for first, stop in signal.ground_speed_runs():
        if t[stop - 1] - t[first] < v1.GROUND['min_taxi_duration_s']:
            continue
        ground = v1.Signals(signal.points[first:stop])
        for kind, hit in v1.detect_ground_motion(ground).items():
            if kind == 'taxi':
                result.append(MultiscaleEvent('taxi_or_parked', *hit['interval'], subtype=kind))
        parked = (g == 1) & (s < v1.GROUND['parked_all_speed_lt_mps'])
        for a, b in ground.runs(parked[first:stop]):
            if ground.t[b - 1] - ground.t[a] >= v1.GROUND['min_parked_duration_s']:
                result.append(MultiscaleEvent('taxi_or_parked', *ground.interval(a, b), subtype='parked'))
    return result


def turn_evidence(signal, *, allow_unknown_ground=False):
    """Use the frozen geometry thresholds on each observed heading run."""
    air = signal.ground != 1 if allow_unknown_ground else signal.ground == 0
    for a, b in signal.runs(air & np.isfinite(signal.trk)):
        if b - a < v1.ORBIT['min_headings']:
            continue
        turn, cw, ccw = v1.turn_metrics(signal.trk[a:b])
        if turn < v1.ARC['min_directional_turn_deg'] or turn / (cw + ccw) < v1.ORBIT['min_direction_consistency']:
            continue
        lon = signal.lon[a:b]
        wrapped = (lon - lon[0] + 180) % 360 - 180
        circle = v1.circle_metrics(v1.xy_metres(signal.lat[a:b], wrapped))
        if circle and circle['radius_cv'] <= v1.ORBIT['max_radius_cv']:
            name = 'orbit' if turn >= v1.ORBIT['min_directional_turn_deg'] else 'fly_around'
            east, north = circle['center_xy_m']
            lat0 = float(signal.lat[a])
            center_lat = lat0 + north / v1.METERS_PER_LAT_DEG
            lon_unit = v1.METERS_PER_LAT_DEG * np.cos(np.radians(lat0))
            center_lon = float((lon[0] + east / lon_unit + 180) % 360 - 180)
            start, end = signal.interval(a, b)
            geometry = dict(center_lat=center_lat, center_lon=center_lon, radius_km=circle['mean_radius_m'] / 1000,
                            arc_start_s=start, arc_end_s=end, arc_deg=turn, heading_points=b - a,
                            direction='clockwise' if cw >= ccw else 'counterclockwise',
                            fit_residual_km=circle['radius_cv'] * circle['mean_radius_m'] / 1000,
                            closest_arc_point_km=circle['closest_radius_m'] / 1000)
            yield MultiscaleEvent(name, start, end, direction=int(cw >= ccw), geometry=geometry)


def center_to_leg_km(geometry, leg_xyz):
    """Return spherical distance from the fitted center to the nearest observation of its leg."""
    center = scan.unit_xyz(geometry['center_lat'], geometry['center_lon'])
    return float(scan.arc_km(np.linalg.norm(leg_xyz - center, axis=1).min()))


def return_evidence(signal):
    rule = v1.RETURN
    if not np.all((signal.ground == 0) & np.isfinite(signal.trk)) or np.any(np.diff(signal.t) > rule['max_gap_s']):
        return None
    _, _, angle = scan.endpoint_headings(signal.t, signal.trk, signal.ground == 0)
    if angle is None or angle <= rule['heading_difference_gt_deg']:
        return None
    xyz = scan.unit_xyz(signal.lat, signal.lon)
    if scan.arc_km(np.linalg.norm(xyz[-1] - xyz[0])) >= rule['endpoint_distance_lt_km']:
        return None
    if scan.arc_km(np.linalg.norm(np.diff(xyz, axis=0), axis=1)).sum() >= rule['min_path_km']:
        return MultiscaleEvent('out_and_back', *signal.interval(0, len(signal.t)))
    return None


def approach_evidence(signal, arrivals):
    """Require a same-leg, observed arrival to anchor the descent proxy."""
    rules = v1.DESCENT
    for first, stop in signal.height_runs(barometric_only=True):
        end = signal.t[stop - 1]
        for ref in arrivals:
            if not 0 < ref[2] - end <= 180:
                continue
            a = max(first, int(signal.t.searchsorted(end - 300)))
            terminal_points = rules['terminal_speed_points']
            if stop - a < terminal_points:
                continue
            drop = signal.alt[a] - signal.alt[stop - 1]
            speed = signal.gs[stop - terminal_points:stop]
            if (drop < rules['min_drop_m'] or -drop / (end - signal.t[a]) > rules['max_mean_vertical_rate_mps']
                    or not np.isfinite(speed).all() or np.median(speed) > rules['max_terminal_median_speed_mps']
                    or signal.alt[stop - 1] > rules['max_terminal_baro_altitude_m']):
                continue
            xyz = scan.unit_xyz([signal.lat[a], signal.lat[stop - 1], ref[0]],
                                [signal.lon[a], signal.lon[stop - 1], ref[1]])
            initial, terminal = scan.arc_km(np.linalg.norm(xyz[:2] - xyz[2], axis=1))
            if terminal <= 15 and initial - terminal >= 3:
                yield MultiscaleEvent('approach', *signal.interval(a, stop), direction=0, reference=ref)


def v2_evidence(points, scale, ground_events):
    signal = v1.Signals(points)
    covered = SCALE_WINDOWS[scale]['min_coverage_s']

    def observed(runs):
        return any(signal.t[b - 1] - signal.t[a] >= covered for a, b in runs)

    known, hits = set(), []
    if scale in ('short', 'mid'):
        speed_known = observed(signal.speed_runs())
        speed = v1.detect_speed(signal)
        names = SCALE_CLASSES['short'] if scale == 'short' else ('steady_speed',)
        if speed_known:
            known.update(names)
        for label in names:
            if label in speed:
                direction = {'acceleration': 1, 'deceleration': 0}.get(label, -1)
                hits.append(MultiscaleEvent(label, *speed[label]['interval'], direction=direction))
        if scale == 'mid':
            if observed(signal.height_runs()):
                known.add('altitude_hold')
                if speed_known:
                    known.add('fluctuation')
            hold = v1.detect_altitude_hold(signal)
            wave = v1.detect_fluctuation(signal)
            if hold:
                hits.append(MultiscaleEvent('altitude_hold', *hold['interval']))
            if wave:
                for channel in wave['channels']:
                    kind = 'height' if channel['field'] == 'altitude_m' else 'speed'
                    hits.append(MultiscaleEvent('fluctuation', *channel['interval'], subtype=kind))
    elif scale == 'long':
        if observed(signal.air_heading_runs()):
            known.update(('orbit', 'out_and_back'))
        if observed(signal.height_runs()):
            known.add('staircase')
        hits.extend(turn_evidence(signal))
        stair = v1.detect_staircase(signal).get('staircase')
        if stair:
            plateaus = stair['platforms']
            hits.append(MultiscaleEvent('staircase', plateaus[0]['interval'][0], plateaus[-1]['interval'][1],
                                        direction=int(stair['total_change_m'] > 0)))
        returning = return_evidence(signal)
        if returning:
            hits.append(returning)
        hits.extend(approach_evidence(signal, [hit.reference for hit in ground_events if hit.label == 'touchdown']))
    else:
        continuous = np.all(np.diff(signal.t) <= v1.CONTINUITY_GAP)
        if continuous and np.all((signal.ground == 0) | ((signal.ground == 1) & np.isfinite(signal.gs))):
            known.update(SCALE_CLASSES['leg'])
        lo, hi = signal.t[0], signal.t[-1]
        for hit in ground_events:
            if hit.label == 'touchdown':
                visible = lo <= hit.start and hit.support_end <= hi
            else:
                span = v1.GROUND['min_taxi_duration_s' if hit.subtype == 'taxi' else 'min_parked_duration_s']
                a, b = max(lo, hit.start), min(hi, hit.end)
                visible = b - a >= span
                if visible and hit.subtype == 'taxi':
                    speed = signal.gs[(signal.t >= a) & (signal.t <= b)]
                    visible = v1.GROUND['taxi_mean_speed_min_mps'] <= speed.mean() <= v1.GROUND['taxi_mean_speed_max_mps']
            if visible:
                hits.append(hit)
    return known, hits


def v2_example(points, start, scale, source, leg_id, aircraft, partition, origin, seed, ground_events):
    size = SCALE_WINDOWS[scale]['window_s']
    rng = random.Random(f'{seed}/{leg_id}/{scale}/{start:.6f}')
    kept = sample_points([point_row(point) for point in points], rng)
    if len(kept) < MIN_POINTS:
        return None
    known, hits = v2_evidence(points, scale, ground_events)
    # Preserve the best-supported event when a class fires more than once in a single window.
    picked = {}
    for hit in sorted(hits, key=lambda hit: (-(min(hit.end, points[-1].t) - max(hit.start, points[0].t)), hit.start)):
        picked.setdefault(hit.label, hit)
    if not picked and not known:
        return None
    labels = np.asarray([label in picked for label in CLASSES_V2], dtype=np.uint8)
    label_mask = labels | np.asarray([label in known for label in CLASSES_V2], dtype=np.uint8)
    stamps = np.array([point[0] for point in kept])
    n = len(CLASSES_V2)
    row = dict(x=encode_points(kept, start, size), classes=labels, label_mask=label_mask,
               direction=np.full(n, -1, np.int8), bounds=np.zeros((n, 2), dtype=np.float32),
               boundary_mask=np.zeros((n, 2), dtype=np.uint8), point_y=np.zeros((n, STEPS), np.uint8),
               proxy=np.array([label in picked and label in PROXIES_V2 for label in CLASSES_V2], dtype=np.uint8),
               subtype=[''] * n, event_id=[''] * n, event_span_s=np.zeros((n, 2), dtype=np.float64),
               reference=np.zeros((n, 3), dtype=np.float64), reference_mask=np.zeros(n, dtype=np.uint8),
               aircraft_id=aircraft, leg_id=leg_id, split=partition, trace_origin_utc_s=origin,
               window_start_s=start, window_s=size, scale=scale, source=source, _events=picked)
    for i, label in enumerate(CLASSES_V2):
        hit = picked.get(label)
        if hit is None:
            continue
        bounds = np.array([hit.start, hit.end])
        row['event_span_s'][i] = bounds
        row['bounds'][i] = np.clip((bounds - start) / size, 0, 1)
        row['boundary_mask'][i] = (points[0].t <= bounds) & (bounds <= points[-1].t)
        row['point_y'][i, :len(stamps)] = (hit.start <= stamps) & (stamps <= hit.end)
        row['direction'][i] = hit.direction
        row['subtype'][i] = hit.subtype
        if hit.reference is not None:
            row['reference'][i] = hit.reference
            row['reference_mask'][i] = 1
    row['direction_mask'] = row['direction'] >= 0
    return row


def v2_hints(row):
    """Cheap whole-leg filters. Every resulting positive is checked against raw observations."""
    hints = {}
    duration = row['end_s'] - row['start_s']
    if row.get('air_to_ground'):
        hints['touchdown'] = None
    if row.get('ground_spans_s'):
        a, b = max(row['ground_spans_s'], key=lambda pair: pair[1] - pair[0])
        hints['taxi_or_parked'] = (a + b) / 2
    if row['fresh_points'] < SCALE_WINDOWS['long']['min_points'] or duration < SCALE_WINDOWS['long']['min_coverage_s']:
        return hints
    turn = row.get('max_directional_turn_deg') or 0
    if turn >= v1.ARC['min_directional_turn_deg']:
        hints['fly_around'] = None
    if turn >= v1.ORBIT['min_directional_turn_deg']:
        hints['orbit'] = None
    if row['return_status'] == 'closed' and row['max_gap_s'] <= v1.CONTINUITY_GAP:
        hints['out_and_back'] = (row['start_s'] + row['end_s']) / 2
    if row.get('air_to_ground'):
        hints['approach'] = None
    platforms_by_source = defaultdict(list)
    for band in row.get('height_platforms', ()):
        platforms_by_source[band['altitude_source']].append(band)
    for bands in platforms_by_source.values():
        if len(bands) < v1.STAIR['platform_count']:
            continue
        low = min(bands, key=lambda band: band['median_m'])
        high = max(bands, key=lambda band: band['median_m'])
        if high['median_m'] - low['median_m'] >= v1.STAIR['min_total_m']:
            hints['staircase'] = (low['start_s'] + high['end_s']) / 2
            break
    return hints


def v2_leg_index(path, day, seed, prefix_bytes):
    wide, reservoirs, seen = set(), defaultdict(list), Counter()
    rng = random.Random(f'{seed}/{day}/v2/rare')
    with path.open('rb') as stream:
        header = stream.readline()
        if not header.endswith(scan.HEADER_SUFFIX):
            raise ValueError(f'{path}: scan header format mismatch')
        meta = json.loads(header[:-len(scan.HEADER_SUFFIX)] + b'}')
        if meta['day'] != day or not meta['complete']:
            raise ValueError(f'{path}: expected the complete {day} scan')
        count = 0
        for line in stream:
            if line == b']}\n':
                break
            if not line.strip():
                continue
            item = json.loads(line.rstrip(b',\r\n'))
            count += 1
            source_day, offset, first = item['leg_id'].split('/')
            if source_day != day:
                raise ValueError(f'{path}: mismatched source day in {item["leg_id"]}')
            locator = int(offset), int(first)
            if prefix_bytes and locator[0] >= prefix_bytes:
                continue
            if item['fresh_points'] < 24 or item['end_s'] - item['start_s'] < 90:
                continue
            if item['wide_box_point_fraction'] > 0:
                wide.add(locator)
                continue
            for label, center in v2_hints(item).items():
                seen[label] += 1
                pool = reservoirs[label]
                if len(pool) < RARE_LEG_LIMIT:
                    pool.append((locator, center))
                else:
                    pos = rng.randrange(seen[label])
                    if pos < RARE_LEG_LIMIT:
                        pool[pos] = locator, center
        if line != b']}\n' or count != meta['counts']['segments']:
            raise ValueError(f'{path}: truncated or mismatched leg rows ({count})')
    outside = defaultdict(dict)
    for label, pool in reservoirs.items():
        for locator, center in pool:
            outside[locator][label] = center
    return wide, outside, meta['inputs'], dict(seen)


def assign_v2_event_ids(rows):
    """Coalesce overlapping observations of the same class, direction, subtype and reference."""
    groups = defaultdict(list)
    for row in rows:
        for i, label in enumerate(CLASSES_V2):
            hit = row['_events'].get(label)
            if hit:
                key = row['leg_id'], label, hit.direction, hit.subtype, hit.reference
                groups[key].append((hit.start, hit.end, i, row))
        del row['_events']
    for key, candidates in groups.items():
        components = []
        for start, end, i, row in sorted(candidates, key=lambda candidate: candidate[:2]):
            same = False
            if components:
                lo, hi, members = components[-1]
                overlap = min(hi, end) - start
                same = overlap >= max(0, min(hi - lo, end - start)) / 2 and start <= hi
            if same:
                members.append((row, i))
                components[-1] = lo, max(hi, end), members
            else:
                components.append((start, end, [(row, i)]))
        for lo, hi, members in components:
            event_id = sha256(f'{key}/{lo:.6f}/{hi:.6f}'.encode()).hexdigest()[:24]
            for row, i in members:
                row['event_id'][i] = event_id


def v2_arc_metadata(rows):
    """Index representative arc evidence and supporting windows by shard event ID."""
    events, rankings = {}, {}
    for row in rows:
        for label, geometry in row['_arcs'].items():
            i = CLASSES_V2.index(label)
            event_id = row['event_id'][i]
            window = dict(start_s=row['window_start_s'], window_s=row['window_s'], scale=row['scale'],
                          source=row['source'])
            rank = (geometry['arc_end_s'] - geometry['arc_start_s'], -geometry['fit_residual_km'])
            event = events.setdefault(event_id, dict(event_id=event_id, label=label, leg_id=row['leg_id'],
                                                      trace_origin_utc_s=row['trace_origin_utc_s'], supporting_windows=[]))
            event['supporting_windows'].append(window)
            if event_id not in rankings or rank > rankings[event_id]:
                event.update(geometry, fit_window=window)
                rankings[event_id] = rank
    return events


def v2_date_split(days):
    if set(days) <= set(scan.DAYS):
        return dict(train=list(scan.DAYS[:4]), validation=[scan.DAYS[4]], test=[scan.DAYS[5]])
    return dict(train=list(days[:-2]), validation=[days[-2]], test=[days[-1]])


def split_v2(day, aircraft, smoke, dates):
    if smoke:
        return split_for(day, aircraft, True)
    bucket = int(aircraft[:8], 16) % 100
    name = 'train' if bucket < 70 else 'validation' if bucket < 85 else 'test'
    return name if day in dates[name] else None


def scan_day_v2(day, archive_dir, scan_dir, held_out, seed, date_split, smoke_limit, prefix_bytes):
    started = perf_counter()
    paths = scan.parts_for(archive_dir, day)
    diagnostics = Counter()
    wide, outside, expected, supply = v2_leg_index(scan.day_file(scan_dir, day), day, seed, prefix_bytes)
    archive_detail = dict(archive_parts=expected, outside_candidate_legs=supply)
    base, supplements, positives = [], defaultdict(list), Counter()
    smoke = bool(smoke_limit or prefix_bytes)
    for aircraft, key, raw_leg, origin in archive_windows(paths, wide | outside.keys(), expected, diagnostics,
                                                          prefix_bytes, archive_detail, with_origin=True):
        partition = split_v2(day, aircraft, smoke, date_split)
        if aircraft in held_out or partition is None:
            diagnostics['excluded_legs'] += 1
            continue
        leg_id = f'{day}/{key[0]}/{key[1]}'
        fresh = scan.fresh_points(raw_leg, diagnostics)
        if len(fresh) < 24:
            continue
        signal = v1.Signals(fresh)
        motion = leg_motion(signal)
        leg_xyz = scan.unit_xyz(signal.lat, signal.lon)
        ground_centers = [(hit.start + hit.end) / 2 for hit in motion]
        arrival_centers = [hit.end - 150 for hit in motion if hit.label == 'touchdown']

        def rows_for(points, scale, source, centers=()):
            for start, window in v2_windows(points, scale, centers):
                row = v2_example(window, start, scale, source, leg_id, aircraft, partition, origin, seed, motion)
                if row:
                    arcs = {label: hit.geometry for label, hit in row['_events'].items() if hit.geometry is not None}
                    if 'fly_around' in arcs:
                        geometry = arcs['fly_around']
                        arcs['fly_around'] = dict(geometry, closest_leg_point_km=center_to_leg_km(geometry, leg_xyz))
                    row['_arcs'] = arcs
                    yield row

        if key in wide:
            if smoke_limit and len(base) >= smoke_limit:
                continue
            used = set()
            for fragment in v1.box_fragments(raw_leg, diagnostics):
                for scale in SCALE_CLASSES:
                    centers = tuple(center for center in ground_centers if fragment[0].t <= center <= fragment[-1].t) if scale == 'leg' else ()
                    for row in rows_for(fragment, scale, 'leg' if scale == 'leg' else 'window', centers):
                        locator = scale, round(row['window_start_s'], 6)
                        if locator not in used and (not smoke_limit or len(base) < smoke_limit):
                            used.add(locator)
                            base.append(row)
                            positives.update(label for label, flag in zip(CLASSES_V2, row['classes']) if flag)
        else:
            hints = outside[key]
            for scale in ('long', 'leg'):
                wanted = {label for label in SCALE_CLASSES[scale] if label in hints
                          and len(supplements[label]) < 2 * SUPPLEMENT_TARGET}
                if not wanted:
                    continue
                centers = [hints[label] for label in sorted(wanted) if hints[label] is not None]
                if scale == 'leg':
                    centers.extend(ground_centers)
                else:
                    centers.extend(arrival_centers)
                    if wanted & {'orbit', 'fly_around'}:
                        centers.extend((hit.start + hit.end) / 2 for hit in turn_evidence(signal) if hit.label in wanted)
                for row in rows_for(fresh, scale, 'supplement', centers):
                    for label in sorted(wanted & row['_events'].keys()):
                        supplements[label].append(row)
                        wanted.remove(label)
                    if not wanted:
                        break
    used = set()
    supplemented = Counter()
    for label in CLASSES_V2:
        for row in supplements[label]:
            if positives[label] >= SUPPLEMENT_TARGET:
                break
            locator = row['leg_id'], row['scale'], round(row['window_start_s'], 6)
            if locator in used:
                continue
            used.add(locator)
            base.append(row)
            supplemented[label] += 1
            positives.update(name for name, flag in zip(CLASSES_V2, row['classes']) if flag)
    assign_v2_event_ids(base)
    return base, dict(archive_detail, diagnostics=dict(diagnostics), supplement_selections=dict(supplemented),
                      elapsed_seconds=round(perf_counter() - started, 2))


def v2_layout():
    n = len(CLASSES_V2)
    layout = {key: FORMAT[key] for key in ('x', 'aircraft_id', 'leg_id', 'split', 'window_start_s')}
    layout.update(classes=((n,), np.uint8), label_mask=((n,), np.uint8), point_y=((n, STEPS), np.uint8),
                  bounds=((n, 2), np.float32), boundary_mask=((n, 2), np.uint8), direction=((n,), np.int8),
                  direction_mask=((n,), np.uint8), event_id=((n,), 'U24'), event_span_s=((n, 2), np.float64),
                  proxy=((n,), np.uint8), subtype=((n,), 'U8'), reference=((n, 3), np.float64),
                  reference_mask=((n,), np.uint8), trace_origin_utc_s=((), np.float64),
                  window_s=((), np.uint16), scale=((), 'U5'), source=((), 'U10'))
    return layout


def v3_xy(lat, lon, lat0, lon0):
    """East/north in metres in the same local frame as the input coordinates."""
    unit = V3_CRITERIA['projection_m_per_latitude_deg']
    return np.column_stack((((lon - lon0 + 180) % 360 - 180) * unit * np.cos(np.radians(lat0)),
                            (lat - lat0) * unit))


def v3_speed_trends(time, speed):
    """Find all short sign-consistent anchors and supported sustained episodes."""
    rules = V3_CRITERIA['trend']
    differences = np.diff(speed)
    nonzero = np.r_[0, np.cumsum(differences != 0)]
    limits = np.searchsorted(time, time + rules['max_duration_s'], side='right')
    deadband = rules['sustained_deadband_mps2'] * np.diff(time)
    for label, sign in (('accel', 1), ('decel', -1)):
        signed = sign * differences
        agrees = np.r_[0, np.cumsum(signed > 0)]

        def qualifies(a, b):
            count = nonzero[b] - nonzero[a]
            return ((count >= rules['min_nonzero_differences'])
                    & (agrees[b] - agrees[a] >= rules['min_direction_fraction'] * count)
                    & (sign * (speed[b] - speed[a]) >= rules['min_net_change_mps']))

        strong = np.flatnonzero(signed > deadband)
        reverse = np.r_[0, np.cumsum(signed < -deadband)]
        cuts = np.flatnonzero((np.diff(time[strong]) > rules['sustained_pause_s']) | (np.diff(reverse[strong]) > 0))
        spans = [(int(group[0]), int(group[-1]) + 1) for group in np.split(strong, cuts + 1) if len(group)]
        spans = [(a, b) for a, b in spans if qualifies(a, b)]
        for a, limit in enumerate(limits):
            ends = np.arange(a + rules['min_nonzero_differences'], limit)
            matches = ends[qualifies(a, ends)]
            if len(matches):
                spans.append((a, int(matches[-1])))
        merged = []
        for a, b in sorted(spans):
            if merged and a <= merged[-1][1]:
                left, right = merged[-1]
                if b <= right:
                    continue
                if qualifies(left, b):
                    merged[-1] = left, b
                    continue
            merged.append((a, b))
        for a, b in merged:
            yield label, a, b, int(sign > 0)


def v3_steady(time, speed):
    rules = V3_CRITERIA['steady']
    fits = v1.Moments(time, speed)
    first = 0
    for a, end in enumerate(np.searchsorted(time, time + rules['min_duration_s'])):
        if end == len(time):
            break
        if a < first:
            continue
        ends = np.arange(end, len(time))
        slope, sd = fits.fit(a, ends)
        matches = ends[(sd <= rules['max_speed_sd_mps'])
                       & (abs(slope) * rules['slope_reference_s'] <= rules['max_abs_change_mps'])]
        if len(matches):
            first = int(matches[-1])
            yield a, first


def v3_waves(signal, runs, values, label, amplitude, deadband):
    """Bound the analysis context and connect overlapping positive spans on one run."""
    rules = V3_CRITERIA['fluctuation']
    for a, b in runs:
        time = signal.t[a:b]
        tail = max(time[0], time[-1] - rules['context_s'])
        starts = sorted({*np.arange(time[0], tail, rules['stride_s']), tail})
        episodes = []
        for start in starts:
            lo = a + int(np.searchsorted(time, start))
            stop = a + int(np.searchsorted(time, start + rules['context_s'], side='right'))
            if stop - lo < rules['min_points']:
                continue
            if v1.detect_wave_channel(signal, [(lo, stop)], values, label, rules[amplitude], rules[deadband]):
                if episodes and lo <= episodes[-1][1]:
                    episodes[-1] = episodes[-1][0], stop - 1
                else:
                    episodes.append((lo, stop - 1))
        yield from (AtomEvent(label, first, last) for first, last in episodes)


def v3_turn_geometry(signal, first, last, angle):
    rules = V3_CRITERIA['orbit']
    geometry = dict(signed_turn_deg=float(angle))
    if last - first + 1 < rules['min_headings'] or abs(angle) < rules['min_fit_turn_deg']:
        return geometry, False
    support = slice(first, last + 1)
    sweep, cw, ccw = v1.turn_metrics(signal.trk[support])
    if sweep < rules['min_fit_turn_deg'] or sweep / (cw + ccw) < rules['min_direction_consistency']:
        return geometry, False
    lat, lon = signal.lat[first], signal.lon[first]
    xy = v3_xy(signal.lat[support], signal.lon[support], lat, lon)
    circle = v1.circle_metrics(xy)
    if circle is None or circle['radius_cv'] > rules['max_radius_cv']:
        return geometry, False
    east, north = circle['center_xy_m']
    unit = V3_CRITERIA['projection_m_per_latitude_deg']
    lon_unit = unit * np.cos(np.radians(lat))
    if abs(lon_unit) <= np.finfo(float).eps:
        return geometry, False
    offsets = xy - (east, north)
    bearings = np.unwrap(np.arctan2(offsets[:, 0], offsets[:, 1]))
    signed_sweep = float(np.degrees(bearings[-1] - bearings[0]))
    if signed_sweep * angle <= 0:
        return geometry, False
    geometry.update(center_lat=float(lat + north / unit),
                    center_lon=float((lon + east / lon_unit + 180) % 360 - 180),
                    radius_m=circle['mean_radius_m'], radius_cv=circle['radius_cv'],
                    start_bearing_sin=float(np.sin(bearings[0])), start_bearing_cos=float(np.cos(bearings[0])),
                    signed_sweep_deg=signed_sweep)
    return geometry, sweep >= rules['min_directional_turn_deg']


def v3_ground_events(signal, labels, climbing):
    time, speed, ground = signal.t, signal.gs, signal.ground
    rules = V3_CRITERIA['ground']
    if labels & {'taxi', 'parked'}:
        for a, b in signal.runs((ground == 1) & np.isfinite(speed)):
            if 'taxi' in labels:
                moving = speed[a:b] > rules['taxi_moving_speed_gt_mps']
                for left, right in phase.contiguous(moving):
                    first, last = a + left, a + right
                    average = speed[first:last + 1].mean()
                    if (time[last] - time[first] >= rules['min_taxi_duration_s']
                            and rules['taxi_mean_speed_min_mps'] <= average <= rules['taxi_mean_speed_max_mps']):
                        if (signal.lat[last], signal.lon[last]) != (signal.lat[first], signal.lon[first]):
                            yield AtomEvent('taxi', first, last)
            if 'parked' in labels:
                for left, right in phase.contiguous(speed[a:b] < rules['parked_all_speed_lt_mps']):
                    first, last = a + left, a + right
                    if time[last] - time[first] >= rules['min_parked_duration_s']:
                        xyz = scan.unit_xyz(signal.lat[first:last + 1], signal.lon[first:last + 1])
                        displacement = 1000 * scan.arc_km(np.linalg.norm(xyz - xyz[0], axis=1))
                        if displacement.max() <= rules['parked_max_displacement_m']:
                            yield AtomEvent('parked', first, last)
    if 'takeoff' in labels:
        rule = V3_CRITERIA['takeoff']
        gaps = np.diff(time)
        for edge in np.flatnonzero((ground[:-1] == 1) & (ground[1:] == 0) & (gaps <= v1.CONTINUITY_GAP)):
            first = int(edge + 1)
            deadline = int(time.searchsorted(time[first] + rule['climb_deadline_s'], side='right')) - 1
            for climb in climbing:
                a, b = max(first, climb.first), min(deadline, climb.last)
                if a >= b or time[b] - time[a] < rule['min_climb_s']:
                    continue
                if np.all(ground[first:b + 1] == 0) and np.all(gaps[first:b] <= v1.CONTINUITY_GAP):
                    yield AtomEvent('takeoff', first - 1, first, support_last=b)
                break
    if 'touchdown' in labels:
        rule = V3_CRITERIA['touchdown']
        allowed = np.diff(time) <= rule['max_each_gap_s']
        for a in np.flatnonzero((ground[:-2] == 0) & (ground[1:-1] == 1) & (ground[2:] == 1)
                                & allowed[:-1] & allowed[1:]
                                & (speed[1:-1] >= rule['min_first_ground_speed_mps'])):
            yield AtomEvent('touchdown', int(a), int(a + 1), support_last=int(a + 2))


def v3_events(signal, labels):
    """Measure atoms on dense continuous runs before any windowing or sparsification."""
    time, height, speed, heading = signal.t, signal.alt, signal.gs, signal.trk
    air = signal.ground == 0
    height_valid = air & np.isfinite(height)
    source = signal.flags & 8
    height_runs = list(signal.runs(height_valid, source))
    speed_runs = list(signal.speed_runs())
    connected = np.diff(time) <= V3_CRITERIA['continuity_gap_s']
    events = []
    if labels & {'climb', 'descent', 'takeoff'}:
        rule = V3_CRITERIA['vertical']
        links = connected & height_valid[:-1] & height_valid[1:] & (source[:-1] == source[1:])
        rate = np.diff(height) / np.diff(time)
        for label, sign in (('climb', 1), ('descent', -1)):
            if label not in labels and (label != 'climb' or 'takeoff' not in labels):
                continue
            for a, last in phase.contiguous(links & (sign * rate >= rule['vertical_min_abs_rate_mps'])):
                b = last + 1
                if time[b] - time[a] >= rule['vertical_min_duration_s']:
                    events.append(AtomEvent(label, a, b, int(sign > 0)))
    if 'level' in labels:
        rule = V3_CRITERIA['level']
        for a, b in height_runs:
            for first, last in phase.band_runs(phase.Bounds(a, b - 1), height, 2 * rule['half_band_m']):
                if time[last] - time[first] >= rule['min_duration_s']:
                    events.append(AtomEvent('level', first, last))
    if labels & {'steady', 'accel', 'decel'}:
        for a, b in speed_runs:
            if 'steady' in labels:
                short = V3_CRITERIA['short_steady']
                for first, last in phase.band_runs(phase.Bounds(a, b - 1), speed, 2 * short['half_band_mps']):
                    if time[last] - time[first] >= short['min_duration_s']:
                        events.append(AtomEvent('steady', first, last, profile='short'))
                if time[b - 1] - time[a] >= V3_CRITERIA['steady']['min_duration_s']:
                    events.extend(AtomEvent('steady', a + first, a + last, profile='mid')
                                  for first, last in v3_steady(time[a:b], speed[a:b]))
            if labels & {'accel', 'decel'}:
                events.extend(AtomEvent(label, a + first, a + last, direction)
                              for label, first, last, direction in v3_speed_trends(time[a:b], speed[a:b]))
    if 'alt_fluctuation' in labels:
        events.extend(v3_waves(signal, height_runs, height, 'alt_fluctuation', 'min_altitude_range_m',
                              'altitude_deadband_mps'))
    if 'speed_fluctuation' in labels:
        events.extend(v3_waves(signal, speed_runs, speed, 'speed_fluctuation', 'min_speed_range_mps',
                              'speed_deadband_mps2'))
    if labels & {'straight', 'turn', 'orbit'}:
        delta = phase.signed_angle(np.diff(heading))
        rate = delta / np.diff(time)
        xy = v3_xy(signal.lat, signal.lon, signal.lat[0], signal.lon[0])
        for a, b in signal.runs(air & np.isfinite(heading)):
            if b - a < 2:
                continue
            if 'straight' in labels:
                support = slice(a, b)
                unwrapped = np.degrees(np.unwrap(np.radians(heading[support])))
                rules = V3_CRITERIA['straight']
                events.extend(AtomEvent('straight', a + first, a + last) for first, last in
                              phase.straight_events(time[support], unwrapped, rate[a:b - 1],
                                                    connected[a:b - 1], xy[support], rules))
            if labels & {'turn', 'orbit'}:
                for turn in phase.turn_events(phase.Bounds(a, b - 1), rate, delta, time, V3_CRITERIA['turn']):
                    first, last = turn.bounds
                    geometry, orbit = v3_turn_geometry(signal, first, last, turn.signed_deg)
                    direction = int(turn.signed_deg > 0)
                    if 'turn' in labels:
                        events.append(AtomEvent('turn', first, last, direction, geometry=geometry))
                    if orbit and 'orbit' in labels:
                        events.append(AtomEvent('orbit', first, last, direction, geometry=geometry))
    if labels & set(V3_SCALES['leg']):
        events.extend(v3_ground_events(signal, labels, [item for item in events if item.label == 'climb']))
    return sorted((event for event in events if event.label in labels),
                  key=lambda event: (event.first, event.last, event.label, event.profile))


def v3_observability(signal, detected):
    """Required raw fields and ambiguous ground observations for each atom."""
    air, ground = signal.ground == 0, signal.ground == 1
    height, speed, heading = np.isfinite(signal.alt), np.isfinite(signal.gs), np.isfinite(signal.trk)
    height_valid, heading_valid = air & height, air & heading
    known = {label: height_valid.copy() for label in ('level', 'climb', 'descent', 'alt_fluctuation')}
    known.update({label: speed.copy() for label in ('steady', 'accel', 'decel', 'speed_fluctuation')})
    known.update({label: heading_valid.copy() for label in ('straight', 'turn', 'orbit')})
    max_taxi = V3_CRITERIA['ground']['taxi_mean_speed_max_mps']
    known.update(taxi=air | (ground & speed & (signal.gs <= max_taxi)),
                 parked=air | (ground & speed), takeoff=ground | (air & height),
                 touchdown=air | (ground & speed))
    for event in detected.get('taxi', ()):
        # Taxi uses the run mean, so an individual speed above the mean cap is still observed.
        known['taxi'][event.first:event.last + 1] = True
    for edge in np.flatnonzero(air[:-1] & ground[1:]):
        rule = V3_CRITERIA['touchdown']
        if (edge + 2 == len(air) or not ground[edge + 2]
                or not np.isfinite(signal.gs[edge + 1]) or signal.gs[edge + 1] < rule['min_first_ground_speed_mps']
                or np.any(np.diff(signal.t[edge:edge + 3]) > rule['max_each_gap_s'])):
            known['touchdown'][edge:edge + 2] = False
    continuous = np.diff(signal.t) <= V3_CRITERIA['continuity_gap_s']
    same_height_source = np.diff(signal.flags & 8) == 0
    for label, valid in known.items():
        links = continuous & valid[:-1] & valid[1:]
        if label in ('level', 'climb', 'descent', 'alt_fluctuation'):
            links &= same_height_source
        known[label] = np.r_[links, False] | np.r_[False, links]
    return known


def v3_features(signal, selected, start, size):
    """Append explicit air/ground and gate first differences across dense gaps."""
    kept_rows = [point_row(signal.points[index]) for index in selected]
    x = np.zeros((12, STEPS), np.float32)
    x[:CHANNELS] = encode_points(kept_rows, start, size)
    count = len(selected)
    available = (np.isfinite(signal.lat[selected]) & np.isfinite(signal.lon[selected]), np.isfinite(signal.alt[selected]),
                 np.isfinite(signal.gs[selected]), np.isfinite(signal.trk[selected]), signal.ground[selected] >= 0)
    field_mask = np.zeros((len(FIELDS_V3), STEPS), np.uint8)
    field_mask[:5, :count] = available
    x[11, :count] = signal.ground[selected]
    valid_gap = np.diff(signal.t) <= V3_CRITERIA['continuity_gap_s']
    source = signal.flags & 8
    for i, (a, b) in enumerate(zip(selected, selected[1:]), 1):
        elapsed = signal.t[b] - signal.t[a]
        if not 0 < elapsed <= V3_CRITERIA['continuity_gap_s'] or not valid_gap[a:b].all():
            continue
        field_mask[5:, i] = (np.isfinite(signal.alt[a:b + 1]).all() and (source[a:b + 1] == source[a]).all(),
                             np.isfinite(signal.trk[a:b + 1]).all(), np.isfinite(signal.gs[a:b + 1]).all())
    x[8:11] *= field_mask[5:]
    return x, field_mask


def v3_event_id(aircraft, origin, time, hit):
    locator = f'{aircraft}/{hit.label}/{hit.profile}/{origin + time[hit.first]:.6f}/{origin + time[hit.last]:.6f}'
    return sha256(locator.encode('ascii')).hexdigest()[:24]


def v3_example(signal, window, start, scale, source, identity, seed, events, known):
    leg_id, aircraft, partition, origin = identity
    size = SCALE_WINDOWS[scale]['window_s']
    rng = random.Random(f'{seed}/{leg_id}/{scale}/{start:.6f}')
    kept = sample_points([point_row(point) for point in window], rng)
    if len(kept) < MIN_POINTS:
        return None
    time = signal.t
    indices = time.searchsorted([point[0] for point in kept])
    count = len(indices)
    lo, hi = time.searchsorted([window[0].t, window[-1].t])
    x, field_mask = v3_features(signal, indices, start, size)
    lat0, lon0 = float(signal.lat[indices[0]]), float(signal.lon[indices[0]])
    n = len(ATOMS)
    row = dict(x=x, field_mask=field_mask, coord_origin_lat_lon=(lat0, lon0),
               y_atom=np.zeros(n, np.uint8), label_mask=np.zeros(n, np.uint8),
               point_y=np.zeros((n, STEPS), np.uint8), point_label_mask=np.zeros((n, STEPS), np.uint8),
               boundary=np.zeros((n, 2, STEPS), np.uint8), boundary_mask=np.zeros((n, 2, STEPS), np.uint8),
               geometry=np.zeros((n, len(GEOMETRY_V3)), np.float32),
               geometry_mask=np.zeros((n, len(GEOMETRY_V3)), np.uint8),
               direction=np.full(n, -1, np.int8), direction_mask=np.zeros(n, np.uint8),
               event_id=[''] * n, event_span_s=np.zeros((n, 2), np.float64), _events={},
               window_start_s=start, window_s=size, scale=scale, source=source, leg_id=leg_id,
               aircraft_id=aircraft, split=partition, trace_origin_utc_s=origin)
    for label in V3_SCALES[scale]:
        i = ATOMS.index(label)
        candidates = [event for event in events.get(label, ())
                      if event.last >= lo and event.first <= hi and event.profile in ('', scale)]
        valid = known[label][indices].copy()
        usable = []
        for event in candidates:
            occupied = (event.first <= indices) & (indices <= event.last)
            if event.support_last is not None and not (lo <= event.first <= event.support_last <= hi):
                valid[occupied] = False
            else:
                usable.append((event, occupied))
        positive = [(event, occupied & valid) for event, occupied in usable if (occupied & valid).any()]
        row['point_label_mask'][i, :count] = valid
        row['boundary_mask'][i, :, :count] = valid
        for event, occupied in usable:
            if not (occupied & valid).any():
                continue
            row['point_y'][i, :count] |= occupied & valid
            for side, endpoint in enumerate((event.first, event.last)):
                if not indices[0] <= endpoint <= indices[-1]:
                    row['boundary_mask'][i, side, :count][occupied] = 0
                    continue
                nearest = int(np.argmin(np.abs(time[indices] - time[endpoint])))
                a, b = sorted((endpoint, int(indices[nearest])))
                if (time[b] - time[a] <= V3_CRITERIA['boundary_projection_max_s'] and valid[nearest]
                        and known[label][a:b + 1].all()
                        and np.all(np.diff(time[a:b + 1]) <= V3_CRITERIA['continuity_gap_s'])):
                    row['boundary'][i, side, nearest] = 1
                else:
                    row['boundary_mask'][i, side, :count][occupied] = 0
        row['boundary_mask'][i] |= row['boundary'][i]
        if not positive:
            entire = (known[label][lo:hi + 1].all()
                      and np.all(np.diff(time[lo:hi + 1]) <= V3_CRITERIA['continuity_gap_s']))
            row['label_mask'][i] = entire and not candidates
            continue
        row['y_atom'][i] = row['label_mask'][i] = 1
        datum, support = max(positive, key=lambda item: (
            min(item[0].last, hi) - max(item[0].first, lo), int(item[1].sum()), -item[0].first))
        row['event_id'][i] = v3_event_id(aircraft, origin, time, datum)
        row['event_span_s'][i] = time[[datum.first, datum.last]]
        for event, _ in positive:
            event_id = v3_event_id(aircraft, origin, time, event)
            record = dict(atom=event.label, start_s=float(time[event.first]), end_s=float(time[event.last]),
                          leg_id=leg_id, aircraft_id=aircraft, direction=event.direction,
                          trace_origin_utc_s=origin, profile=event.profile, geometry=event.geometry)
            if event.support_last is not None:
                record['support_end_s'] = float(time[event.support_last])
            row['_events'][event_id] = record
        complete = indices[0] <= datum.first <= datum.last <= indices[-1]
        if complete and datum.direction >= 0:
            row['direction'][i] = datum.direction
            row['direction_mask'][i] = 1
        if complete and datum.geometry and support.sum() >= V3_CRITERIA['turn_geometry_min_sparse_points']:
            geometry = dict(datum.geometry)
            if 'radius_m' in geometry and support.sum() >= V3_CRITERIA['circle_geometry_min_sparse_points']:
                east, north = v3_xy(geometry['center_lat'], geometry['center_lon'], lat0, lon0)[0]
                geometry.update(center_e_m=east, center_n_m=north, log_radius_m=np.log(geometry['radius_m']))
            else:
                geometry = {'signed_turn_deg': geometry['signed_turn_deg']}
            for j, field in enumerate(GEOMETRY_V3):
                if field in geometry:
                    row['geometry'][i, j] = geometry[field]
                    row['geometry_mask'][i, j] = 1
    return row if row['label_mask'].any() else None


def v3_date_split(days):
    count = len(days)
    train = 2 * count // 3
    validation = max(1, count // 7)
    return dict(train=list(days[:train]), validation=list(days[train:train + validation]),
                test=list(days[train + validation:]))


def v3_archive_legs(paths, prefix_bytes, diagnostics, detail):
    """Stream archive members once and retain the exact processed input fingerprint."""
    identity = scan.input_identity(paths)
    with v1.DayTar(paths) as stream:
        if prefix_bytes > sum(stream.sizes):
            raise ValueError('requested archive prefix exceeds archive size')
        reader = scan.PrefixReader(stream, prefix_bytes) if prefix_bytes else stream
        end = -1
        with tarfile.open(fileobj=reader, mode='r|') as archive:
            for member in archive:
                if prefix_bytes and archive.offset > prefix_bytes:
                    break
                end = archive.offset
                if member.isfile() and Path(member.name).name.startswith('trace_full_'):
                    raw = archive.extractfile(member).read()
                    if len(raw) != member.size:
                        raise ValueError(f'truncated trace at {member.offset_data}')
                    record = v1.decode_trace(raw)
                    diagnostics['traces_read'] += 1
                    yield member.offset_data, record
                if prefix_bytes and archive.offset + tarfile.BLOCKSIZE > prefix_bytes:
                    break
        if prefix_bytes:
            while reader.read(1024 * 1024):
                pass
            if stream.offset != prefix_bytes or end < 0:
                raise ValueError('archive prefix incomplete')
        else:
            stream.verify_end(end)
        if identity != scan.input_identity(paths):
            raise ValueError('archive identity changed during v3 scan')
        inputs = []
        for item, n, hashed in zip(identity, stream.part_bytes, stream.hashes, strict=True):
            sha = hashed.hexdigest() if n else None
            if not prefix_bytes and (n != item['bytes'] or item['expected_sha256'] not in (None, sha)):
                raise ValueError(f"archive SHA-256 or size mismatch: {item['name']}")
            inputs.append(dict(item, bytes_read=n, sha256=sha))
        detail.update(archive_parts=inputs, archive_bytes_read=stream.offset, complete_members_end_byte=end)


def scan_day_v3(day, archive_dir, held_out, seed, dates, smoke_limit, prefix_bytes):
    started = perf_counter()
    diagnostics, detail = Counter(), {}
    rows, catalog = [], {}
    rare_counts, source_counts = Counter(), Counter()
    smoke = bool(smoke_limit or prefix_bytes)
    target = V3_CRITERIA['rare_supplement_target_per_day']
    for offset, record in v3_archive_legs(scan.parts_for(archive_dir, day), prefix_bytes, diagnostics, detail):
        aircraft = aircraft_id(record['icao'])
        partition = split_v2(day, aircraft, smoke, dates)
        if partition is None or aircraft in held_out:
            diagnostics['excluded_traces'] += 1
            continue
        origin = float(record['timestamp'])
        for raw in v1.raw_legs(v1.parse_points(record['trace']), diagnostics):
            diagnostics['legs_read'] += 1
            wide = list(v1.box_fragments(raw, diagnostics))
            wide = [fragment for fragment in wide if len(fragment) >= SCALE_WINDOWS['short']['min_points']]
            pending = {label for label in V3_RARE_SCALES if rare_counts[label] < target}
            if not wide and not pending:
                continue
            fresh = scan.fresh_points(raw, diagnostics)
            if len(fresh) < SCALE_WINDOWS['short']['min_points']:
                continue
            identity = (f'{day}/{offset}/{raw[0].raw_index}', aircraft, partition, origin)
            # Use the same deduplicated points for the label clock and every selected window.
            if wide:
                wide = [fragment for fragment in v1.box_fragments(fresh, diagnostics)
                        if len(fragment) >= SCALE_WINDOWS['short']['min_points']]
            signal = v1.Signals(fresh)
            detected = defaultdict(list)
            for event in v3_events(signal, set(ATOMS) if wide else pending):
                detected[event.label].append(event)
            if not wide and not detected:
                continue
            known = v3_observability(signal, detected)
            seen = set()

            def add_windows(points, scale, source, selected, *, grid):
                centers = [(signal.t[event.first] + signal.t[event.last]) / 2
                           for label in selected for event in detected.get(label, ())
                           if points[0].t <= signal.t[event.first] <= points[-1].t]
                for start, window in v2_windows(points, scale, centers, grid=grid):
                    key = scale, start
                    if key in seen:
                        continue
                    row = v3_example(signal, window, start, scale, source, identity, seed, detected, known)
                    if row is None or (not grid and not any(row['y_atom'][ATOMS.index(label)] for label in selected)):
                        continue
                    seen.add(key)
                    catalog.update(row.pop('_events'))
                    rows.append(row)
                    source_counts[source] += 1
                    rare_counts.update(label for label in V3_RARE_SCALES if row['y_atom'][ATOMS.index(label)])
                    if (smoke_limit and len(rows) >= smoke_limit) or (not grid and all(rare_counts[label] >= target for label in selected)):
                        return

            for fragment in wide:
                for scale in V3_SCALES:
                    if smoke_limit and len(rows) >= smoke_limit:
                        break
                    centered = V3_SCALES['leg'] if scale == 'leg' else ()
                    add_windows(fragment, scale, 'leg' if scale == 'leg' else 'window', centered, grid=True)
            for scale in V3_SCALES:
                if smoke_limit and len(rows) >= smoke_limit:
                    break
                wanted = [label for label, use_scale in V3_RARE_SCALES.items()
                          if use_scale == scale and rare_counts[label] < target and detected.get(label)]
                if wanted:
                    add_windows(fresh, scale, 'supplement', wanted, grid=False)
    return rows, catalog, dict(detail, diagnostics=dict(diagnostics), sample_sources=dict(source_counts),
                               rare_positive_windows=dict(rare_counts), elapsed_seconds=round(perf_counter() - started, 2))


def v3_layout():
    n = len(ATOMS)
    return dict(x=((12, STEPS), np.float32), field_mask=((len(FIELDS_V3), STEPS), np.uint8),
                coord_origin_lat_lon=((2,), np.float64),
                y_atom=((n,), np.uint8), label_mask=((n,), np.uint8),
                point_y=((n, STEPS), np.uint8), point_label_mask=((n, STEPS), np.uint8),
                boundary=((n, 2, STEPS), np.uint8), boundary_mask=((n, 2, STEPS), np.uint8),
                geometry=((n, len(GEOMETRY_V3)), np.float32), geometry_mask=((n, len(GEOMETRY_V3)), np.uint8),
                direction=((n,), np.int8), direction_mask=((n,), np.uint8),
                event_id=((n,), 'U24'), event_span_s=((n, 2), np.float64), aircraft_id=((), 'U64'),
                leg_id=((), 'U48'), split=((), 'U10'), window_start_s=((), np.float64), window_s=((), np.uint16),
                scale=((), 'U5'), trace_origin_utc_s=((), np.float64), source=((), 'U10'))


def summarize(out, days, metadata, smoke, seed, signatures, settings, *, allow_partial=False,
              min_samples=MIN_TOTAL, min_positive=MIN_POSITIVE):
    groups, y_counts, split_counts = {}, Counter(), Counter()
    positives = defaultdict(lambda: defaultdict(set))
    total_samples = 0
    gaps, num_points = [], []
    train_counts = Counter()
    aircraft, legs = set(), set()
    for day in days:
        path = out / metadata[day]['filename']
        with np.load(path, allow_pickle=False) as shard:
            x, y = shard['x'], shard['y']
            if x.shape != (len(y), CHANNELS, STEPS) or not np.isfinite(x).all():
                raise ValueError(f'Invalid sparse observation shape or values in {path}')
            a, l, s, events = (shard[key] for key in ('aircraft_id', 'leg_id', 'split', 'event_id'))
            total_samples += len(y)
            aircraft.update(a.tolist())
            legs.update(l.tolist())
            split_counts.update(s.tolist())
            for plane, leg, partition in zip(a, l, s, strict=True):
                for key in (('aircraft', plane), ('leg', leg)):
                    if groups.setdefault(key, partition) != partition:
                        raise ValueError(f'{key[0]} appears across splits')
            lengths = x[:, 7].sum(axis=1)
            num_points.extend(lengths.tolist())
            gaps.extend((np.diff(x[:, 0], axis=1)[x[:, 7, 1:] == 1] * TIME_SCALE_S).tolist())
            metadata[day]['samples'] = len(y)
            metadata[day]['positives'] = {label: int(y[:, i].sum()) for i, label in enumerate(CLASSES)}
            for i, label in enumerate(CLASSES):
                selected = y[:, i] == 1
                y_counts[label] += int(selected.sum())
                train_counts[label] += int(np.count_nonzero(selected & (s == 'train')))
                if selected.any():
                    for key, values in (('aircraft', a), ('legs', l), ('events', events[:, i])):
                        positives[label][key].update(values[selected].tolist())
                    positives[label]['dates'].add(day)
    classes = {label: dict(positives=y_counts[label], aircraft=len(positives[label]['aircraft']),
                           legs=len(positives[label]['legs']), events=len(positives[label]['events']),
                           dates=len(positives[label]['dates'])) for label in CLASSES}
    failures = []
    if not smoke:
        if tuple(days) != scan.DAYS:
            failures.append('the complete six-day date set is required')
        if total_samples < min_samples:
            failures.append(f'{total_samples} samples < {min_samples}')
        failures.extend(f'{label}: {y_counts[label]} positives < {min_positive}'
                        for label in CLASSES if y_counts[label] < min_positive)
        failures.extend(f'{label}: no training positives' for label in CLASSES if not train_counts[label])
    required_splits = ('train', 'validation') if smoke else ('train', 'validation', 'test')
    failures.extend(f'no samples in {split}' for split in required_splits if not split_counts[split])
    partial = bool(failures) and allow_partial and not smoke
    mode = 'smoke' if smoke else 'partial' if partial else 'full'
    result = dict(settings, schema=VERSION, mode=mode, seed=seed, implementation_sha256=signatures,
                  channels=CHANNELS, time_scale_s=TIME_SCALE_S,
                  supplement_label_source={'orbit': 'verified whole-leg event with window overlap',
                                           'ground': 'whole-leg ground span for centering, window-local label'},
                  total_samples=total_samples, aircraft=len(aircraft), legs=len(legs), split_counts=dict(split_counts),
                  date_split={'train': list(scan.DAYS[:4]), 'validation': [scan.DAYS[4]], 'test': [scan.DAYS[5]]} if not smoke else None,
                  partition='hash 70/15/15 intersected with date split' if not smoke else 'single-day aircraft hash 80/20',
                  dates=metadata, classes=classes, training_positives=dict(train_counts),
                  sparse_points={f'p{q}': float(np.percentile(num_points, q)) if num_points else None for q in (10, 50, 90)},
                  sparse_gap_s={f'p{q}': float(np.percentile(gaps, q)) if gaps else None for q in (10, 50, 90)},
                  thresholds={'min_samples': min_samples, 'min_positive': min_positive},
                  gates_passed=not failures, failures=failures)
    v1.atomic_json(out / 'dataset_stats.json', result)
    print(f'{total_samples} samples | {dict(split_counts)} | positives {dict(y_counts)}', flush=True)
    if partial:
        print('Partial dataset written; gates failed: ' + '; '.join(failures), flush=True)
    elif failures:
        raise ValueError('; '.join(failures))


def summarize_v2(out, days, metadata, smoke, seed, signatures, date_split, *, allow_partial, min_samples, min_positive):
    groups, by_scale, by_class, training = {}, defaultdict(list), defaultdict(Counter), Counter()
    distinct = defaultdict(lambda: defaultdict(set))
    splits, num_points, gap_s = Counter(), [], []
    sources = dict(window='window_positives', leg='leg_scan_positives', supplement='whole_leg_supplement_positives')
    for day in days:
        detail = metadata[day]
        with np.load(out / detail['filename'], allow_pickle=False) as shard:
            x, labels, scale, source, size = (shard[key] for key in ('x', 'classes', 'scale', 'source', 'window_s'))
            planes, legs, names = (shard[key] for key in ('aircraft_id', 'leg_id', 'split'))
            masks, event_ids, proxy = (shard[key] for key in ('label_mask', 'event_id', 'proxy'))
            if x.shape != (len(labels), CHANNELS, STEPS) or labels.shape != (len(x), len(CLASSES_V2)):
                raise ValueError(f'{day}: v2 shard shape mismatch')
            lengths = x[:, 7].sum(axis=1)
            if (not np.isfinite(x).all() or not np.array_equal(x[:, 7], np.arange(STEPS) < lengths[:, None])
                    or (lengths < MIN_POINTS).any() or (labels > masks).any()
                    or not np.array_equal(event_ids != '', labels != 0) or (proxy > labels).any()
                    or any(scale_name not in SCALE_WINDOWS or length != SCALE_WINDOWS[scale_name]['window_s']
                           for scale_name, length in zip(scale, size, strict=True))):
                raise ValueError(f'{day}: invalid v2 masks, events or scales')
            for plane, leg, name in zip(planes, legs, names, strict=True):
                if name != split_v2(day, plane, smoke, date_split) or not leg.startswith(day + '/'):
                    raise ValueError(f'{day}: sample split differs from its date or aircraft partition')
                for key in (('aircraft', plane), ('leg', leg)):
                    if groups.setdefault(key, name) != name:
                        raise ValueError(f'{key[0]} crosses partitions')
            splits.update(names.tolist())
            num_points.extend(lengths.tolist())
            gap_s.extend((np.diff(x[:, 0], axis=1) * size[:, None])[x[:, 7, 1:] == 1].tolist())
            for name in SCALE_WINDOWS:
                by_scale[name].extend(lengths[scale == name].tolist())
            detail['samples'] = len(x)
            detail['scale_counts'] = {name: int((scale == name).sum()) for name in SCALE_WINDOWS}
            detail['positives'] = {}
            for i, label in enumerate(CLASSES_V2):
                positive = labels[:, i] == 1
                by_class[label]['positives'] += int(positive.sum())
                by_class[label]['proxy_positives'] += int(proxy[:, i].sum())
                for name, field in sources.items():
                    by_class[label][field] += int((positive & (source == name)).sum())
                detail['positives'][label] = int(positive.sum())
                training[label] += int((positive & (names == 'train')).sum())
                if positive.any():
                    for field, values in (('events', event_ids[:, i]), ('aircraft', planes), ('legs', legs)):
                        distinct[label][field].update(values[positive].tolist())
                    distinct[label]['dates'].add(day)

    def percentiles(values):
        return {f'p{q}': float(np.percentile(values, q)) if values else None for q in (10, 50, 90)}

    n = len(num_points)
    classes = {label: dict(by_class[label], direct_positives=by_class[label]['positives'] - by_class[label]['proxy_positives'],
                           role='proxy' if label in PROXIES_V2 else 'diagnostic' if label in DIAGNOSTIC_V2 else 'direct',
                           **{field: len(distinct[label][field]) for field in ('events', 'aircraft', 'legs', 'dates')})
               for label in CLASSES_V2}
    required = ('train', 'validation') if smoke else ('train', 'validation', 'test')
    failures = [f'no samples in {name}' for name in required if not splits[name]]
    if not smoke:
        if n < min_samples:
            failures.append(f'{n} samples < {min_samples}')
        for label, row in classes.items():
            if row['role'] == 'direct' and (row['positives'] < min_positive or not training[label]):
                failures.append(f'{label}: {row["positives"]} positives ({training[label]} train), requires {min_positive} total and training positives')
    partial = bool(failures) and allow_partial and not smoke
    result = dict(schema=VERSION_V2, profile=PROFILE_V2, mode='smoke' if smoke else 'partial' if partial else 'full',
                  channels=CHANNELS, steps=STEPS, time_scale_s='window_s', seed=seed, implementation_sha256=signatures,
                  total_samples=n, split_counts=dict(splits), date_split=None if smoke else date_split,
                  partition='single-day aircraft hash 80/20' if smoke else 'aircraft hash 70/15/15 intersected with date split',
                  scales={name: dict(settings, classes=SCALE_CLASSES[name], samples=len(by_scale[name]),
                                     fraction=len(by_scale[name]) / n if n else 0,
                                     sparse_points=percentiles(by_scale[name])) for name, settings in SCALE_WINDOWS.items()},
                  aircraft=sum(key[0] == 'aircraft' for key in groups), legs=sum(key[0] == 'leg' for key in groups),
                  dates=metadata, class_order=CLASSES_V2, classes=classes, training_positives=dict(training),
                  sparse_points=percentiles(num_points), sparse_gap_s=percentiles(gap_s),
                  thresholds=dict(min_samples=min_samples, min_positive=min_positive, supplement_target=SUPPLEMENT_TARGET),
                  gates_passed=not failures, failures=failures)
    v1.atomic_json(out / 'dataset_stats.json', result)
    print(f'{n} samples | {dict(splits)} | positives { {label: row["positives"] for label, row in classes.items()} }', flush=True)
    if failures and not partial:
        raise ValueError('; '.join(failures))
    if partial:
        print('Partial dataset written; gates failed: ' + '; '.join(failures), flush=True)


def summarize_v3(out, days, metadata, smoke, seed, signatures, dates, *, allow_partial, min_samples, min_positive):
    layout = v3_layout()
    splits, scale_counts, aircraft, legs = Counter(), Counter(), defaultdict(set), defaultdict(set)
    event_ids, positive_aircraft, positive_legs = (defaultdict(set) for _ in range(3))
    positives, training, point_positive, point_known, offsets_known, circle_known, boundary_pos = (
        np.zeros(len(ATOMS), np.int64) for _ in range(7))
    per_day = {}
    for day in days:
        detail = metadata[day]
        shard = out / detail['filename']
        sidecar = out / detail['atom_events']['filename']
        if digest(shard) != detail['sha256'] or digest(sidecar) != detail['atom_events']['sha256']:
            raise ValueError(f'{day}: v3 shard or event catalog digest mismatch')
        catalog = read_json(sidecar)['events']
        with np.load(shard, allow_pickle=False) as data:
            count = len(data['x'])
            for key, (shape, dtype) in layout.items():
                if data[key].shape != (count, *shape) or data[key].dtype != np.dtype(dtype):
                    raise ValueError(f'{day}: invalid v3 shape or dtype for {key}')
            x, field = data['x'], data['field_mask']
            observed = x[:, 7, :] == 1
            label, mask = data['y_atom'], data['label_mask']
            point, point_mask = data['point_y'], data['point_label_mask']
            boundary, boundary_mask = data['boundary'], data['boundary_mask']
            direction, direction_mask = data['direction'], data['direction_mask']
            geom, geom_mask = data['geometry'], data['geometry_mask']
            ids = data['event_id']
            if (not np.isfinite(x).all() or not np.isfinite(geom).all()
                    or np.any(label > mask) or np.any(point > point_mask) or np.any(boundary > boundary_mask)
                    or not np.array_equal(label.astype(bool), point.any(axis=2))
                    or np.any((ids != '') != label) or not set(ids[ids != '']) <= catalog.keys()
                    or np.any(point_mask & ~observed[:, None, :]) or np.any(field & ~observed[:, None, :])
                    or np.any(field[:, 5:, 0]) or np.any(x[:, 8:11, :] * (1 - field[:, 5:, :]))
                    or np.any(boundary_mask & ~point_mask[:, :, None, :])
                    or np.any((direction >= 0) != direction_mask) or np.any(direction_mask > label)
                    or np.any(geom_mask.any(axis=2) > label) or np.any(geom * (1 - geom_mask))):
                raise ValueError(f'{day}: inconsistent v3 observation or supervision masks')
            available = field[:, 4, :].astype(bool)
            if np.any(~np.isin(x[:, 11, :][available], [0, 1])) or np.any(x[:, 11, :][observed & ~available] != -1):
                raise ValueError(f'{day}: invalid explicit air/ground encoding')
            scale, split = data['scale'], data['split']
            for name, labels in V3_SCALES.items():
                selected = scale == name
                disabled = [i for i, label_name in enumerate(ATOMS) if label_name not in labels]
                if (np.any(data['window_s'][selected] != SCALE_WINDOWS[name]['window_s'])
                        or np.any(mask[selected][:, disabled]) or np.any(point_mask[selected][:, disabled])):
                    raise ValueError(f'{day}: invalid scale supervision for {name}')
            if not set(scale) <= V3_SCALES.keys() or not set(split) <= {'train', 'validation', 'test'}:
                raise ValueError(f'{day}: unknown scale or split')
            for name in set(split):
                picked = split == name
                if not smoke and day not in dates[name]:
                    raise ValueError(f'{day}: violates date slot for {name}')
                aircraft[name].update(data['aircraft_id'][picked].tolist())
                legs[name].update(data['leg_id'][picked].tolist())
            for i, atom in enumerate(ATOMS):
                picked = label[:, i].astype(bool)
                positive_aircraft[atom].update(data['aircraft_id'][picked].tolist())
                positive_legs[atom].update(data['leg_id'][picked].tolist())
            splits.update(split.tolist())
            scale_counts.update(scale.tolist())
            positives += label.sum(axis=0, dtype=np.int64)
            training += label[split == 'train'].sum(axis=0, dtype=np.int64)
            point_positive += point.sum(axis=(0, 2), dtype=np.int64)
            point_known += point_mask.sum(axis=(0, 2), dtype=np.int64)
            offsets_known += geom_mask.any(axis=2).sum(axis=0, dtype=np.int64)
            circle_known += geom_mask[:, :, :6].all(axis=2).sum(axis=0, dtype=np.int64)
            boundary_pos += boundary.sum(axis=(0, 2, 3), dtype=np.int64)
            per_day[day] = dict(detail, samples=count, scale_counts=dict(Counter(scale.tolist())))
        for event_id, event in catalog.items():
            event_ids[event['atom']].add(event_id)
    for a, b in (('train', 'validation'), ('train', 'test'), ('validation', 'test')):
        if aircraft[a] & aircraft[b] or legs[a] & legs[b]:
            raise ValueError(f'v3 aircraft or leg leakage between {a} and {b}')
    total = sum(splits.values())
    failures = []
    if not total:
        failures.append('no eligible v3 samples')
    if not smoke:
        if total < min_samples or any(splits[name] == 0 for name in ('train', 'validation', 'test')):
            failures.append(f'need at least {min_samples} samples and three nonempty splits')
        failures.extend(f'{atom}: train positives {training[i]} < {min_positive}' for i, atom in enumerate(ATOMS)
                        if training[i] < min_positive)
    counts = {
        atom: dict(positive_windows=int(positives[i]), train_positive_windows=int(training[i]),
                   aircraft=len(positive_aircraft[atom]), legs=len(positive_legs[atom]), events=len(event_ids[atom]),
                   positive_points=int(point_positive[i]), labeled_points=int(point_known[i]),
                   point_positive_fraction=float(point_positive[i] / point_known[i]) if point_known[i] else None,
                   boundary_positive_tokens=int(boundary_pos[i]), geometry_nonempty_windows=int(offsets_known[i]),
                   geometry_full_circle_windows=int(circle_known[i]))
        for i, atom in enumerate(ATOMS)
    }
    report = dict(schema=VERSION_V3, profile=PROFILE_V3, seed=seed, implementation_sha256=signatures,
                  mode='smoke' if smoke else 'partial' if failures else 'full', criteria=V3_CRITERIA,
                  channels=12, steps=STEPS, class_order=list(ATOMS), field_order=list(FIELDS_V3),
                  geometry_order=list(GEOMETRY_V3), total_samples=total, split_counts=dict(splits), date_split=dates,
                  partition='single-day aircraft hash 80/20' if smoke else 'date slots intersect aircraft hash 70/15/15',
                  aircraft=len(set().union(*aircraft.values())), legs=len(set().union(*legs.values())),
                  scales={scale: dict(SCALE_WINDOWS[scale], atoms=V3_SCALES[scale], samples=scale_counts[scale],
                                      fraction=scale_counts[scale] / total if total else 0.)
                          for scale in V3_SCALES},
                  classes=counts, scarce_atoms=[a for a, info in counts.items() if info['positive_windows'] < min_positive],
                  dates=per_day, gates_passed=not failures, failures=failures,
                  gates=dict(min_samples=min_samples, min_positive=min_positive, allow_partial=allow_partial))
    v1.atomic_json(out / 'dataset_stats.json', report)
    print(f'{total} v3 samples, {dict(splits)}, scarce atoms={report["scarce_atoms"]}', flush=True)
    if not total or (failures and not allow_partial):
        raise ValueError('; '.join(failures))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--days', nargs='+', default=list(scan.DAYS), metavar='YYYY-MM-DD')
    parser.add_argument('--archive-dir', type=Path, default=v1.ARCHIVES)
    parser.add_argument('--scan-dir', type=Path, default=BASE / 'sixday')
    parser.add_argument('--human-cases', type=Path, default=HUMAN_CASES)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--seed', type=int, default=SEED)
    parser.add_argument('--profile', choices=(PROFILE_V1, PROFILE_V2, PROFILE_V3), default=PROFILE_V1)
    parser.add_argument('--window-s', type=int, choices=WINDOWS, help='v1 label window in seconds (default: 300)')
    parser.add_argument('--smoke-limit', type=int, default=0, help='one-day real-data smoke with this cap on wide-box windows')
    parser.add_argument('--prefix-mib', type=int, default=0, help='one-day real-data smoke on this archive prefix in MiB')
    parser.add_argument('--allow-partial', action='store_true',
                        help='retain non-smoke outputs that fail dataset gates, marked as partial')
    parser.add_argument('--min-samples', type=int, default=MIN_TOTAL,
                        help=f'minimum total sample count for the full-data gate (default: {MIN_TOTAL})')
    parser.add_argument('--min-positive', type=int, default=MIN_POSITIVE,
                        help=f'minimum positives per class for the full-data gate (default: {MIN_POSITIVE})')
    args = parser.parse_args()
    days = tuple(sorted(set(args.days)))
    atoms = args.profile == PROFILE_V3
    multiscale = args.profile != PROFILE_V1
    args.out = args.out or (OUTPUT.with_name('p31_event_v3') if atoms else OUTPUT)
    smoke = bool(args.smoke_limit or args.prefix_mib)
    if args.smoke_limit < 0 or args.prefix_mib < 0 or (smoke and len(days) != 1):
        parser.error('--smoke-limit and --prefix-mib require one day and non-negative values')
    if args.min_samples < 0 or args.min_positive < 0:
        parser.error('--min-samples and --min-positive must be non-negative')
    try:
        if any(date.fromisoformat(day).isoformat() != day for day in days):
            raise ValueError
    except ValueError:
        parser.error('--days must use YYYY-MM-DD')
    outside_original_days = not set(days) <= set(scan.DAYS)
    if not multiscale and outside_original_days:
        parser.error('--profile v1_6class supports 2026-12-01 through 2026-12-06')
    if multiscale and args.window_s is not None:
        parser.error(f'--profile {args.profile} uses class-specific scales; omit --window-s')
    if (outside_original_days or atoms) and not smoke and len(days) < 3:
        parser.error('at least three dates are required for new-date train, validation, and test partitions')
    if args.out.resolve().is_relative_to(args.archive_dir.resolve()):
        parser.error('output must be outside the archive directory')
    try:
        for day in days:
            scan.parts_for(args.archive_dir, day)
        held_out = {row['icao_hash'] for row in read_json(args.human_cases)}
        signatures = versions() | {'human_cases': digest(args.human_cases)}
        if atoms:
            signatures[Path(phase.__file__).name] = digest(Path(phase.__file__))
        args.out.mkdir(parents=True, exist_ok=True)
        meta = {}
        settings = WINDOWS[args.window_s or 300]
        dates = (v3_date_split(days) if atoms else v2_date_split(days)) if multiscale and not smoke else None
        layout = v3_layout() if atoms else v2_layout() if multiscale else FORMAT
        prefix_bytes = args.prefix_mib * 1024**2
        for day in days:
            path = args.out / f'events_{day}.npz'
            if path.exists():
                raise FileExistsError(f'use a fresh output directory; {path} already exists')
            if atoms:
                rows, events, detail = scan_day_v3(day, args.archive_dir, held_out, args.seed, dates,
                                                  args.smoke_limit, prefix_bytes)
            elif multiscale:
                rows, detail = scan_day_v2(day, args.archive_dir, args.scan_dir, held_out, args.seed, dates,
                                           args.smoke_limit, prefix_bytes)
            else:
                rows, detail = scan_day(day, args.archive_dir, args.scan_dir, held_out, args.seed, settings,
                                        args.smoke_limit, prefix_bytes)
            write_shard(path, rows, layout)
            if atoms:
                sidecar = args.out / f'events_meta_{day}.json'
                v1.atomic_json(sidecar, dict(schema='p31-atom-meta-v1', day=day, events=events))
                detail['atom_events'] = dict(filename=sidecar.name, sha256=digest(sidecar), events=len(events))
            elif multiscale:
                sidecar = args.out / f'events_meta_{day}.json'
                events = v2_arc_metadata(rows)
                v1.atomic_json(sidecar, dict(schema='p31-arc-meta-v1', day=day, events=events))
                detail['event_geometry'] = dict(filename=sidecar.name, sha256=digest(sidecar), events=len(events))
            meta[day] = dict(detail, filename=path.name, sha256=digest(path))
            v1.atomic_json(args.out / f'events_{day}.json', meta[day])
            print(f'{day}: {len(rows)} examples in {detail["elapsed_seconds"]} s', flush=True)
        gates = dict(allow_partial=args.allow_partial, min_samples=args.min_samples, min_positive=args.min_positive)
        if atoms:
            summarize_v3(args.out, days, meta, smoke, args.seed, signatures, dates, **gates)
        elif multiscale:
            summarize_v2(args.out, days, meta, smoke, args.seed, signatures, dates, **gates)
        else:
            summarize(args.out, days, meta, smoke, args.seed, signatures, settings, **gates)
    except (OSError, ValueError, KeyError, tarfile.TarError) as error:
        parser.exit(1, f'Event dataset build failed: {error}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
