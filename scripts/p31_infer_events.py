"""Scan an external track with a P31 v2 or v3 checkpoint and attach geometry.

@req REQ-58 Preserve observed event boundaries and match references after fitting.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from typing import NamedTuple

import numpy as np

import p31_event_dataset as dataset
import p31_phase_events as phase
import p31_predicates as v1
import p31_scan_sixday as scan
import p31_train_event as trainer


ARC_CLASSES = frozenset(('orbit', 'fly_around'))
V3_CLASS_ALIASES = {'accel': 'acceleration', 'decel': 'deceleration', 'steady': 'steady_speed'}
V3_TRANSITIONS = frozenset(('takeoff', 'touchdown'))
GROUND_ATOMS = ('taxi', 'parked', 'takeoff', 'touchdown')
V3_ALTITUDE = frozenset(('level', 'climb', 'descent', 'alt_fluctuation'))
V3_TRACK = frozenset(('straight', 'turn', 'orbit'))
V3_WINDOW_CRITERIA = dict(min_points=dict(short=5, mid=6, long=8, leg=6),
                          min_coverage_fraction=.6, prefer_mid_above_median_gap_s=15.)
V3_DECODE_CRITERIA = dict(point_probability_min=.5, boundary_probability_min=.5,
                          boundary_search_s=v1.CONTINUITY_GAP, continuity_gap_s=v1.CONTINUITY_GAP,
                          bridge_min_s=45., bridge_median_factor=2.,
                          min_duration_s=dict(short=40., mid=60., long=120., leg=60.),
                          orbit_geometry=dict(dataset.V3_CRITERIA['orbit']), hold=dict(v1.HOLD))
SPARSE_DECODE_CRITERIA = dict(min_windows=2, min_observed_fraction=.4, min_span_s=30., confidence_factor=.8)
SPARSE_FAILURES = frozenset(('no_positive_observed_token_run', 'below_min_localized_duration',
                             'below_min_effective_duration'))
V3_GEOMETRY_FIELDS = frozenset(('center_lat', 'center_lon', 'radius_m', 'radius_km', 'radius_cv', 'start_bearing_sin',
                               'start_bearing_cos', 'signed_sweep_deg', 'signed_turn_deg', 'signed_angle_deg',
                               'arc_deg', 'arc_start_s', 'arc_end_s', 'heading_points', 'fit_residual_km'))
MERGE_CRITERIA = dict(overlap_min_fraction=.5, overlap_denominator='shorter_original_event',
                      scope='same_leg_class_subtype_direction_and_boundary_kind', geometry_min_center_tolerance_km=1.,
                      geometry_radius_tolerance_fraction=.5)
V3_MERGE_CRITERIA = dict(gap_min_s=45., gap_median_factor=2., radius_difference_max_fraction=.5,
                         center_tolerance_min_km=1., center_tolerance_radius_fraction=.5)
EVENT_NAMES = {
    'accel': '加速', 'acceleration': '加速', 'decel': '减速', 'deceleration': '减速',
    'steady': '匀速', 'steady_speed': '匀速', 'steady_short': '匀速', 'level': '平高',
    'altitude_hold': '高度保持', 'hold_event': '高度保持', 'climb': '爬升', 'descent': '下降',
    'alt_fluctuation': '高度波动', 'speed_fluctuation': '速度波动', 'staircase': '高度阶梯',
    'alt_step': '高度阶梯', 'speed_step': '速度阶梯', 'speed_staircase': '速度阶梯',
    'straight': '直线', 'cruise': '巡航', 'turn': '转弯', 'orbit': '盘旋', 'fly_around': '绕飞',
    'out_and_back': '往返', 'parallel_return': '往返', 'figure_eight': '八字', 'racetrack': '跑道形',
    'approach': '进近', 'takeoff': '起飞', 'touchdown': '接地', 'taxi': '滑行', 'parked': '停放',
    'ground': '地面状态', 'ground_motion': '地面移动',
}
CANONICAL_NAMES = frozenset(EVENT_NAMES.values())
GROUND_NAMES = frozenset(EVENT_NAMES[atom] for atom in GROUND_ATOMS)
OPPOSITE = {'加速': '减速', '减速': '加速', '爬升': '下降', '下降': '爬升'}


class Window(NamedTuple):
    leg_id: str
    scale: str
    start: float
    points: list
    short_context: bool = False
    leg_median_gap_s: float | None = None


class Checkpoint(NamedTuple):
    torch: object
    model: object
    thresholds: np.ndarray
    include_proxy: bool
    fingerprint: str


def numeric(value, label, *, optional=False):
    if value is None and optional:
        return None
    if type(value) not in (float, int) or not isfinite(value):
        raise ValueError(f'{label} must be a finite number')
    return float(value)


def coordinates(lat, lon):
    lat, lon = numeric(lat, 'latitude'), numeric(lon, 'longitude')
    if not -90 <= lat <= 90 or not -180 <= lon <= 180:
        raise ValueError('Coordinates are outside latitude/longitude bounds')
    return lat, lon


def parse_track_point(row, i, flags=0):
    if isinstance(row, dict):
        time = row.get('时间戳', row.get('t'))
        lat = row.get('纬度', row.get('lat'))
        lon = row.get('经度', row.get('lon'))
        alt = row.get('高度', row.get('alt'))
        speed = row.get('速度', row.get('gs'))
        heading = row.get('航向角', row.get('trk'))
        ground = row.get('ground', -1)
        flags = row.get('flags', flags)
    elif isinstance(row, list) and len(row) >= 7:
        time, lat, lon, alt, speed, heading, ground = row[:7]
    else:
        raise ValueError('A point must be a track object or [t,lat,lon,alt,gs,trk,ground]')
    lat, lon = coordinates(lat, lon)
    if ground is None:
        ground = -1
    if ground not in (-1, 0, 1) or type(flags) is not int or flags < 0:
        raise ValueError('Invalid ground state or point flags')
    return v1.Point(i, numeric(time, 'observation time'), lat, lon, numeric(alt, 'altitude', optional=True),
                    numeric(speed, 'ground speed', optional=True), numeric(heading, 'heading', optional=True),
                    int(ground), flags, None, None, None)


def pick_track(payload, case_id):
    if isinstance(payload, dict) and 'cases' in payload:
        payload = payload['cases']
    if isinstance(payload, list):
        if case_id is None and len(payload) == 1:
            return payload[0]
        matches = [item for item in payload if isinstance(item, dict) and case_id is not None
                   and case_id in (item.get('case_id'), item.get('样本编号'), item.get('航迹编号'))]
        if len(matches) != 1:
            raise ValueError('Use --case-id to select exactly one trajectory from the list')
        return matches[0]
    if not isinstance(payload, dict):
        raise ValueError('Input must contain a trajectory object')
    return payload


def time_range(values):
    start, end = (numeric(value, 'reference time') for value in values)
    if start >= end:
        raise ValueError('Reference time must have start < end')
    return start, end


def read_track(path, case_id):
    item = pick_track(json.loads(path.read_text(encoding='utf-8-sig')), case_id)
    if not isinstance(item, dict):
        raise ValueError('Selected case must be a trajectory object')
    track = item.get('航迹数据', item.get('trajectory', item))
    if not isinstance(track, dict):
        raise ValueError('Selected trajectory must be an object')
    rows = track.get('点位序列', track.get('points'))
    if not isinstance(rows, list) or not rows:
        raise ValueError('Selected trajectory has no point observations')
    if track.get('速度单位', 'm/s') != 'm/s':
        raise ValueError('Track speeds must use m/s')
    identifier = str(item.get('case_id', track.get('航迹编号', item.get('样本编号', path.stem))))
    origin = track.get('trace_origin_utc_s', track.get('timestamp'))
    if origin is None and '起始时间' in track:
        utc = datetime.fromisoformat(track['起始时间'].replace('Z', '+00:00'))
        if utc.utcoffset() is None:
            raise ValueError('Trajectory origin must name its time zone')
        origin = utc.timestamp()
    origin = numeric(origin, 'trajectory origin', optional=True)
    auxiliary = track.get('point_auxiliary', ())
    aux_names = track.get('point_auxiliary_fields', ())
    if 'flags' in aux_names and len(auxiliary) != len(rows):
        raise ValueError('Point flags do not align with observed points')
    flags = (entry[aux_names.index('flags')] for entry in auxiliary) if 'flags' in aux_names else [0] * len(rows)
    points = [parse_track_point(row, i, flag) for i, (row, flag) in enumerate(zip(rows, flags, strict=True))]
    if 'context_before_s' in track or 'context_after_s' in track:
        # The review case provides overlapping lists. Core observations win duplicate times.
        by_time = {point.t: point for point in points}
        for field in ('context_before_s', 'context_after_s'):
            for row in track.get(field, ()):
                point = parse_track_point(row, len(by_time))
                by_time.setdefault(point.t, point)
        points = [by_time[t]._replace(raw_index=i) for i, t in enumerate(sorted(by_time))]
    judge = None
    if 'judge_start_s' in item or 'judge_end_s' in item:
        judge = time_range((item.get('judge_start_s'), item.get('judge_end_s')))
    return identifier, origin, points, judge


def derived_headings(points):
    """Derive course over ground for tracks with no heading channel at all."""
    if len(points) < 2 or any(point.trk is not None for point in points):
        return points, 'observed' if any(point.trk is not None for point in points) else 'absent'
    lat, lon = np.radians([[point.lat, point.lon] for point in points]).T
    delta = np.diff(lon)
    east = np.sin(delta) * np.cos(lat[1:])
    north = np.cos(lat[:-1]) * np.sin(lat[1:]) - np.sin(lat[:-1]) * np.cos(lat[1:]) * np.cos(delta)
    bearing = np.degrees(np.arctan2(east, north)) % 360
    times = np.array([point.t for point in points])
    xyz = scan.unit_xyz(np.degrees(lat), np.degrees(lon))
    moving = scan.arc_km(np.linalg.norm(np.diff(xyz, axis=0), axis=1)) >= .01
    valid = moving & (np.diff(times) <= v1.CONTINUITY_GAP)
    result = [point._replace(trk=float(bearing[i - 1]) if i and valid[i - 1] else None)
              for i, point in enumerate(points)]
    if valid[0]:
        result[0] = points[0]._replace(trk=float(bearing[0]))
    return result, 'derived_from_positions'


def parse_reference_point(text):
    fields = text.split(',')
    if len(fields) != 2:
        raise ValueError('Reference point must have the form lat,lon')
    return coordinates(*(float(value) for value in fields))


def geojson_polygons(value):
    """Extract local-area polygon rings from a GeoJSON geometry or feature container."""
    if not isinstance(value, dict):
        raise ValueError('Reference GeoJSON must be an object')
    kind = value.get('type')
    if kind == 'Feature':
        yield from geojson_polygons(value['geometry'])
    elif kind == 'FeatureCollection':
        for item in value['features']:
            yield from geojson_polygons(item)
    elif kind in ('Polygon', 'MultiPolygon'):
        polygons = [value['coordinates']] if kind == 'Polygon' else value['coordinates']
        for polygon in polygons:
            rings = []
            for ring in polygon:
                points = [coordinates(vertex[1], vertex[0]) for vertex in ring]
                if len(set(points)) < 3:
                    raise ValueError('A reference polygon ring needs at least three distinct vertices')
                if points[0] != points[-1]:
                    points.append(points[0])
                rings.append(points)
            if not rings:
                raise ValueError('A reference polygon needs an exterior ring')
            yield rings
    else:
        raise ValueError('Reference region requires Polygon or MultiPolygon GeoJSON')


def inside_ring(lat, lon, ring):
    y, lon_values = np.asarray(ring).T
    x = np.degrees(np.unwrap(np.radians(lon_values)))
    x += 360 * round((lon - float(x[:-1].mean())) / 360)
    cross = (y[:-1] > lat) != (y[1:] > lat)
    hits = x[:-1][cross] + (x[1:][cross] - x[:-1][cross]) * (lat - y[:-1][cross]) / (y[1:][cross] - y[:-1][cross])
    return np.count_nonzero(hits > lon) % 2 == 1


def ring_distance_km(center, ring):
    """Measure to edge interiors on the sphere, including across the date line."""
    lat, lon = np.asarray(ring).T
    vertices = scan.unit_xyz(lat, lon)
    best = float(np.linalg.norm(vertices - center, axis=1).min())
    for a, b in zip(vertices[:-1], vertices[1:], strict=True):
        normal = np.cross(a, b)
        length = np.linalg.norm(normal)
        if length <= 1e-12:
            continue
        normal /= length
        foot = center - np.dot(center, normal) * normal
        length = np.linalg.norm(foot)
        if length <= 1e-12:
            continue
        foot /= length
        if np.dot(np.cross(a, foot), normal) >= -1e-12 and np.dot(np.cross(foot, b), normal) >= -1e-12:
            best = min(best, float(np.linalg.norm(center - foot)))
    return float(scan.arc_km(best))


def compare_reference(event, point, region, interval, distance_km, min_coverage):
    lat, lon = event['center_lat'], event['center_lon']
    xyz = scan.unit_xyz(lat, lon)
    if point is not None:
        distance = float(scan.arc_km(np.linalg.norm(xyz - scan.unit_xyz(*point))))
    elif region:
        if any(inside_ring(lat, lon, rings[0]) and not any(inside_ring(lat, lon, hole) for hole in rings[1:])
               for rings in region):
            distance = 0.0
        else:
            distance = min(ring_distance_km(xyz, ring) for rings in region for ring in rings)
    else:
        distance = None
    coverage = None
    time_match = None
    if interval is not None:
        start, end = interval
        overlap = max(0., min(end, event['arc_end_s']) - max(start, event['arc_start_s']))
        coverage = overlap / (end - start)
        time_match = coverage + 1e-12 >= min_coverage
    match = distance <= distance_km if distance is not None else None
    return dict(distance_center_to_reference_km=distance, reference_match=match,
                reference_time_coverage=coverage, reference_time_match=time_match,
                fly_around_semantic=bool(match and (time_match is not False)))


def arc_hits(points):
    """Fit arcs to observed supports, including 300-second slices inside long windows."""
    supports = [points]
    if points[-1].t - points[0].t > dataset.SCALE_WINDOWS['mid']['window_s']:
        supports.extend(window for _, window in dataset.v2_windows(points, 'mid', min_points=v1.ORBIT['min_headings']))
    hits = {}
    for support in supports:
        for hit in dataset.turn_evidence(v1.Signals(support), allow_unknown_ground=True):
            hits.setdefault((hit.label, hit.start, hit.end, hit.direction), hit)
    return hits.values()


def windows_for_leg(leg_id, points, ground):
    for scale in dataset.SCALE_CLASSES:
        centers = [(hit.start + hit.end) / 2 for hit in ground] if scale == 'leg' else ()
        regular = list(dataset.v2_windows(points, scale, centers, min_points=dataset.MIN_POINTS))
        for start, window in regular:
            yield Window(leg_id, scale, start, window)
        if scale == 'long' and not regular and len(points) >= dataset.MIN_POINTS:
            if points[-1].t - points[0].t < dataset.SCALE_WINDOWS['long']['min_coverage_s'] and arc_hits(points):
                yield Window(leg_id, scale, points[0].t, points, short_context=True)


def encode_window(window):
    """Keep all sparse input observations and cap denser observations at 64."""
    points = window.points
    if len(points) > dataset.STEPS:
        points = [points[i] for i in np.linspace(0, len(points) - 1, dataset.STEPS, dtype=int)]
    return dataset.encode_points([dataset.point_row(point) for point in points], window.start,
                                 dataset.SCALE_WINDOWS[window.scale]['window_s'])


def load_checkpoint(path, summary_path, threshold):
    if not path.is_file():
        raise ValueError(f'Checkpoint file not found: {path}')
    summary_path = summary_path or path.with_name('summary.json')
    summary = dataset.read_json(summary_path) if summary_path.is_file() else {}
    fingerprint = dataset.digest(path)
    if summary.get('checkpoint_sha256', fingerprint) != fingerprint:
        raise ValueError('Checkpoint SHA-256 differs from its run summary')
    import torch

    state = torch.load(path, map_location='cpu', weights_only=True)
    try:
        hidden, channels, _ = state['conv.0.weight'].shape
        scale_shape = tuple(state['scale.weight'].shape)
        classes = state['window.weight'].shape[0]
    except (AttributeError, KeyError, ValueError) as error:
        raise ValueError('Checkpoint is missing the multiscale encoder weights') from error
    atoms = classes == len(dataset.ATOMS)
    class_order = dataset.ATOMS if atoms else dataset.CLASSES_V2
    schema = dataset.VERSION_V3 if atoms else dataset.VERSION_V2
    observation_channels = 12 if atoms else dataset.CHANNELS
    conv_channels = observation_channels + (len(dataset.FIELDS_V3) if atoms else 0)
    if classes != len(class_order) or channels != conv_channels or scale_shape != (8, len(trainer.SCALES)):
        raise ValueError('Checkpoint has incompatible multiscale class, input or scale dimensions')
    if summary and (summary.get('schema') != schema or tuple(summary.get('class_order', ())) != class_order
                    or tuple(summary.get('scale_order', ())) != trainer.SCALES):
        raise ValueError('Checkpoint summary differs from its canonical schema, class or scale order')
    if atoms and summary and (tuple(summary.get('field_order', ())) != dataset.FIELDS_V3
                              or tuple(summary.get('geometry_order', ())) != dataset.GEOMETRY_V3):
        raise ValueError('Checkpoint summary has an incompatible v3 field or geometry order')
    limits = np.array([summary.get('thresholds', {}).get(label, .5) if threshold is None else threshold
                       for label in class_order], dtype=float)
    if not np.isfinite(limits).all() or np.any((limits <= 0) | (limits >= 1)):
        raise ValueError('Model thresholds must be strictly between 0 and 1')
    model = trainer.model_class(multiscale=True, atoms=atoms)(hidden, observation_channels)
    model.load_state_dict(state, strict=True)
    return Checkpoint(torch, model, limits, bool(summary.get('include_proxy')), fingerprint)


def candidate(window, hit, score, *, label=None, direction=-1):
    points = window.points
    size = dataset.SCALE_WINDOWS[window.scale]['window_s']
    evidence = dict(**window_record(window), window_s=size,
                    max_gap_s=max((b.t - a.t for a, b in zip(points, points[1:])), default=0.),
                    confidence=score)
    if hit is None:
        return {'class': label, 'leg_id': window.leg_id, 'start_s': points[0].t, 'end_s': points[-1].t,
                'subtype': '', 'direction': direction if direction >= 0 else None, 'confidence': score,
                'status': 'unknown', 'source': 'model', 'boundary_status': 'window_only', 'evidence': [evidence]}
    role = 'proxy' if hit.label in dataset.PROXIES_V2 else 'confirmed'
    return {'class': hit.label, 'leg_id': window.leg_id, 'start_s': max(hit.start, points[0].t),
            'end_s': min(hit.end, points[-1].t), 'subtype': hit.subtype,
            'direction': hit.direction if hit.direction >= 0 else None, 'confidence': score,
            'status': role if score is not None else 'diagnostic',
            'source': 'model' if score is not None else 'geometry',
            'boundary_status': 'observed' if points[0].t <= hit.start <= hit.end <= points[-1].t else 'clipped',
            'evidence': [evidence], **(hit.geometry or {})}


def v3_event_class(atom, scale):
    if atom == 'steady' and scale == 'short':
        return 'steady_short'
    return V3_CLASS_ALIASES.get(atom, atom)


def median_gap(points):
    return float(np.median(np.diff([point.t for point in points]))) if len(points) > 1 else 0.


def window_record(window):
    points = window.points
    return dict(leg_id=window.leg_id, scale=window.scale, window_start_s=window.start,
                observed_start_s=points[0].t, observed_end_s=points[-1].t, points=len(points),
                coverage_s=points[-1].t - points[0].t, median_gap_s=median_gap(points),
                short_context=window.short_context)


def v3_windows_for_leg(leg_id, points, ground_events):
    """Build inference windows without changing the training window geometry."""
    rules = V3_WINDOW_CRITERIA
    t = np.asarray([p.t for p in points])
    cadence = median_gap(points)
    sparse = cadence > rules['prefer_mid_above_median_gap_s']
    preferred = []
    for scale in (('mid', 'short', 'long', 'leg') if sparse else dataset.V3_SCALES):
        if len(points) < rules['min_points'][scale]:
            continue
        settings = dataset.SCALE_WINDOWS[scale]
        size, step = settings['window_s'], settings['stride_s']
        first, tail = float(t[0]), max(float(t[0]), float(t[-1]) - size)
        centers = [(hit.start + hit.end) / 2 for hit in ground_events] if scale == 'leg' else ()
        starts = {max(first, min(float(center) - size / 2, tail)) for center in centers}
        starts.update(first + i * step for i in range(int((tail - first) // step) + 1))
        starts.add(tail)
        spans = []
        for start in sorted(starts):
            a, b = int(t.searchsorted(start)), int(t.searchsorted(start + size, side='right'))
            if b - a < rules['min_points'][scale] or t[b - 1] - t[a] < size * rules['min_coverage_fraction']:
                continue
            if scale == 'short' and any(lo <= t[a] and t[b - 1] <= hi for lo, hi in preferred):
                continue
            spans.append((t[a], t[b - 1]))
            yield Window(leg_id, scale, start, points[a:b], leg_median_gap_s=cadence)
        if sparse and scale == 'mid':
            preferred = union_intervals(spans)


def v3_legacy_windows(leg_id, points, ground_events):
    """Round 017 window construction, including the short-context fallback."""
    if len(points) < dataset.MIN_POINTS:
        return
    cadence = median_gap(points)
    for scale in dataset.V3_SCALES:
        centers = [(e.start + e.end) / 2 for e in ground_events] if scale == 'leg' else ()
        regular = list(dataset.v2_windows(points, scale, centers, min_points=dataset.MIN_POINTS))
        for start, window in regular:
            yield Window(leg_id, scale, start, window, leg_median_gap_s=cadence)
        if not regular and points[-1].t - points[0].t < dataset.SCALE_WINDOWS[scale]['min_coverage_s']:
            yield Window(leg_id, scale, points[0].t, points, short_context=True, leg_median_gap_s=cadence)


def v3_atom_observation(signal, *, positive=False):
    """Find observable tokens and links, with no assumed ground state."""
    valid = dataset.v3_observability(signal, {})
    # Official tracks can have usable flight geometry and height without an air/ground field.
    not_ground = signal.ground != 1
    for label in V3_ALTITUDE:
        valid[label] = not_ground & np.isfinite(signal.alt)
    for label in V3_TRACK:
        valid[label] = not_ground & np.isfinite(signal.trk)
    for label in ('steady', 'accel', 'decel', 'speed_fluctuation'):
        valid[label] = np.isfinite(signal.gs)
    if positive:
        for label in ('taxi', 'parked'):
            valid[label] &= signal.ground == 1
    delta = np.diff(signal.t)
    connected = (delta > 0) & (delta <= v1.CONTINUITY_GAP)
    same_altitude_source = np.diff(signal.flags & 8) == 0
    links = {label: connected & mask[:-1] & mask[1:] for label, mask in valid.items()}
    for label in V3_ALTITUDE:
        links[label] &= same_altitude_source
    return valid, links


def v3_observed_intervals(signal):
    _, links = v3_atom_observation(signal)
    result = {}
    for scale, atoms in dataset.V3_SCALES.items():
        for atom in atoms:
            label = v3_event_class(atom, scale)
            if label not in result:
                result[label] = union_intervals((signal.t[i], signal.t[i + 1]) for i in np.flatnonzero(links[atom]))
    return result


def v3_bridge_limit(window):
    rules = V3_DECODE_CRITERIA
    cadence = window.leg_median_gap_s if window.leg_median_gap_s is not None else median_gap(window.points)
    return max(rules['bridge_min_s'], rules['bridge_median_factor'] * cadence)


def v3_local_links(window, signal, atom, valid, strict):
    """Use raw links for coverage and admit short gaps only for episode identity."""
    if atom in GROUND_ATOMS:
        return strict
    delta = np.diff(signal.t)
    bridge = (delta > v1.CONTINUITY_GAP) & (delta <= v3_bridge_limit(window)) & valid[:-1] & valid[1:]
    if atom in V3_ALTITUDE:
        bridge &= np.diff(signal.flags & 8) == 0
    if atom in ('accel', 'decel'):
        sign = 1 if atom == 'accel' else -1
        bridge &= sign * np.diff(signal.gs) >= -delta * v1.WAVE['speed_deadband_mps2']
    return strict | bridge


def observed_links(signal, links, a, b):
    return union_intervals((signal.t[i], signal.t[i + 1]) for i in np.flatnonzero(links[a:b]) + a)


def span_length(spans):
    return sum(b - a for a, b in spans)


def v3_boundary_peak(values, times, anchor, first, last):
    rules = V3_DECODE_CRITERIA
    positions = np.arange(first, last + 1)
    near = positions[np.abs(times[positions] - times[anchor]) <= rules['boundary_search_s']]
    eligible = near[values[near] >= trainer.threshold_logits(rules['boundary_probability_min'])]
    return max(eligible, key=lambda i: (values[i], -abs(times[i] - times[anchor]), -i)) if len(eligible) else None


def v3_local_ranges(time, indices, valid, links, point_scores, boundary_scores):
    """Decode individual runs on the raw time axis and refine each endpoint independently."""
    times = time[indices]
    known = valid[indices]
    adjacent = np.array([links[a:b].all() for a, b in zip(indices, indices[1:])], dtype=bool)
    active = point_scores[:len(indices)] >= trainer.threshold_logits(V3_DECODE_CRITERIA['point_probability_min'])
    for first, last in phase.contiguous(known, adjacent):
        runs = list(phase.contiguous(active[first:last + 1]))
        for j, (begin, end) in enumerate(runs):
            a, b = first + begin, first + end
            before = first + runs[j - 1].last + 1 if j else first
            after = first + runs[j + 1].first - 1 if j + 1 < len(runs) else last
            lo = v3_boundary_peak(boundary_scores[0], times, a, before, b)
            hi = v3_boundary_peak(boundary_scores[1], times, b, a, after)
            left, right = a if lo is None else lo, b if hi is None else hi
            if left > right or (left == right and a < b):
                left, right, lo, hi = a, b, None, None
            yield int(indices[left]), int(indices[right]), lo is not None, hi is not None


def v3_curve_fit(signal, a, b):
    """Fit a circle using only the original observations of a supported span."""
    samples = slice(a, b + 1)
    heading = signal.trk[samples]
    dt = np.diff(signal.t[samples])
    if len(heading) < 2 or not np.isfinite(heading).all() or np.any(dt <= 0) or np.any(dt > v1.CONTINUITY_GAP):
        return {}, False
    _, cw, ccw = v1.turn_metrics(heading)
    angle = float(cw - ccw)
    if not angle:
        return {}, False
    raw, orbit = dataset.v3_turn_geometry(signal, a, b, angle)
    result = dict(raw, signed_angle_deg=angle, direction='clockwise' if angle > 0 else 'counterclockwise')
    if 'radius_m' in raw:
        radius = raw['radius_m'] / 1000.
        result.update(arc_start_s=float(signal.t[a]), arc_end_s=float(signal.t[b]), radius_km=radius,
                      arc_deg=abs(raw['signed_sweep_deg']), heading_points=b - a + 1,
                      fit_residual_km=raw['radius_cv'] * radius)
    return result, orbit


def fit_event_curve(signal, atom, a, b, support):
    if atom == 'turn' and span_length(support) < signal.t[b] - signal.t[a]:
        if not support:
            return {}, False
        a, b = (int(i) for i in np.searchsorted(signal.t, max(support, key=lambda s: s[1] - s[0])))
    return v3_curve_fit(signal, a, b)


def v3_decode_window(window, signal, indices, output, probabilities, thresholds, transitions):
    """Emit localized evidence and retain high-scoring windows with no usable interval."""
    valid, links = v3_atom_observation(signal, positive=True)
    events, unknown = [], []
    for atom in dataset.V3_SCALES[window.scale]:
        i = dataset.ATOMS.index(atom)
        score = float(probabilities[i])
        if atom in GROUND_ATOMS and not np.any(signal.ground >= 0):
            continue
        if score < thresholds[i]:
            continue
        label = v3_event_class(atom, window.scale)
        head_direction = int(output.direction[i].argmax()) if atom in trainer.V3_DIRECTIONS else None
        direction = {'climb': 1, 'accel': 1, 'descent': 0, 'decel': 0}.get(atom, -1)
        subtype = atom if atom in ('taxi', 'parked') else ''
        localized = []
        failure = 'no_positive_observed_token_run'
        minimum = V3_DECODE_CRITERIA['min_duration_s'][window.scale]
        connected = v3_local_links(window, signal, atom, valid[atom], links[atom])
        for a, b, start_peak, end_peak in v3_local_ranges(
                signal.t, indices, valid[atom], connected, output.points[i], output.boundary[i]):
            decoded = float(signal.t[a]), float(signal.t[b])
            if atom in V3_TRANSITIONS:
                failure = 'no_observed_transition'
                brackets = [span for span in transitions.get(atom, ())
                            if signal.t[0] <= span[0] <= span[1] <= signal.t[-1]
                            and decoded[0] <= span[1] and span[0] <= decoded[1]]
            else:
                if decoded[1] - decoded[0] < minimum:
                    failure = 'below_min_localized_duration'
                    continue
                brackets = [decoded]
            for start, end in brackets:
                lo, hi = np.searchsorted(signal.t, (start, end))
                support = observed_links(signal, links[atom], lo, hi)
                if atom not in V3_TRANSITIONS and span_length(support) + 1e-9 < minimum:
                    failure = 'below_min_effective_duration'
                    continue
                fit, orbit = fit_event_curve(signal, atom, a, b, support) if atom in ('orbit', 'turn') else ({}, False)
                if atom in ('orbit', 'turn') and not fit:
                    failure = 'raw_curve_fit_unresolved'
                    continue
                hit = dataset.MultiscaleEvent(label, start, end, direction=direction, subtype=subtype, geometry=fit or None)
                event = candidate(window, hit, score)
                event['boundary_status'] = 'observed' if (start_peak and end_peak) or atom in V3_TRANSITIONS else 'clipped'
                if atom not in V3_TRANSITIONS:
                    event.update(observed_spans_s=support, gap_s=max(0., end - start - span_length(support)))
                event['evidence'][0].update(atom=atom, checkpoint_schema=dataset.VERSION_V3, head_direction=head_direction,
                                            model_threshold=float(thresholds[i]), decoded_span_s=list(decoded),
                                            max_bridge_s=v3_bridge_limit(window) if atom not in GROUND_ATOMS else None,
                                            start_boundary_peak=start_peak, end_boundary_peak=end_peak,
                                            raw_orbit_fit=orbit if atom == 'orbit' else None)
                if atom == 'takeoff':
                    event['evidence'][0]['ground_to_air_bracket_s'] = [start, end]
                localized.append(event)
        if localized:
            events.extend(localized)
        else:
            entry = candidate(window, None, score, label=label, direction=direction)
            entry['evidence'][0].update(atom=atom, checkpoint_schema=dataset.VERSION_V3, head_direction=head_direction,
                                        model_threshold=float(thresholds[i]), reason=failure)
            unknown.append(entry)
    return events, unknown


def v3_window_scores(windows, checkpoint, batch_size):
    torch, model, _, _, _ = checkpoint
    for start in range(0, len(windows), batch_size):
        batch = windows[start:start + batch_size]
        support = [(v1.Signals(window.points), np.linspace(0, len(window.points) - 1,
                                                           min(len(window.points), dataset.STEPS), dtype=int))
                   for window in batch]
        x, fields = zip(*(dataset.v3_features(signal, indices, window.start, dataset.SCALE_WINDOWS[window.scale]['window_s'])
                          for window, (signal, indices) in zip(batch, support, strict=True)), strict=True)
        encoded = dict(x=np.stack(x), field_mask=np.stack(fields), scale=np.array([trainer.SCALES.index(w.scale) for w in batch],
                                                                                 dtype=np.int64))
        output = trainer.predict_v3(torch, model, encoded, torch.device('cpu'), len(batch))
        if not all(np.isfinite(head).all() for head in output):
            raise ValueError('v3 checkpoint returned non-finite scores')
        probabilities = np.exp(-np.logaddexp(0., -output.window.astype(np.float64)))
        for i, (window, (signal, indices)) in enumerate(zip(batch, support, strict=True)):
            yield window, signal, indices, trainer.AtomOutputs(*(head[i] for head in output)), probabilities[i]


def activation_row(window, signal, probabilities, thresholds):
    eligible = tuple(atom for atom in dataset.V3_SCALES[window.scale]
                     if atom not in GROUND_ATOMS or np.any(signal.ground >= 0))
    triggered = {atom: float(probabilities[i]) for i, atom in enumerate(dataset.ATOMS)
                 if atom in eligible and probabilities[i] >= thresholds[i]}
    return dict(**window_record(window), eligible_atoms=eligible,
                triggered_atoms=[atom for atom in eligible if atom in triggered], triggered_probabilities=triggered)


def sparse_window_decodes(audit, signals, direct_events, *, mode='strict'):
    """Require a unique admissible interval and no direct event anywhere on the track."""
    buckets, eligible = defaultdict(list), defaultdict(lambda: defaultdict(list))
    for row in audit:
        if row['scale'] in ('short', 'mid'):
            buckets[row['leg_id'], row['scale']].append(row)
    direct = {canonical_event(e)['class'] for e in direct_events
              if e['status'] == 'confirmed' and e['boundary_status'] != 'window_only' and not e.get('sparse_decoded')}
    events, groups = [], []
    rules = SPARSE_DECODE_CRITERIA
    for (leg, scale), rows in buckets.items():
        signal = signals[leg]
        _, links = v3_atom_observation(signal, positive=True)
        step = dataset.SCALE_WINDOWS[scale]['stride_s']
        rows.sort(key=lambda w: w['window_start_s'])
        adjacent = np.array([0 < b['window_start_s'] - a['window_start_s'] <= step + 1e-9
                             and b['observed_start_s'] <= a['observed_end_s']
                             for a, b in zip(rows, rows[1:])], dtype=bool)
        for atom in dataset.V3_SCALES[scale]:
            valid = np.array([atom in w['triggered_atoms']
                              and w['localization_failures'].get(atom) in SPARSE_FAILURES for w in rows])
            for first, last in phase.contiguous(valid, adjacent):
                members = rows[first:last + 1]
                start, end = members[0]['observed_start_s'], members[-1]['observed_end_s']
                lo, hi = np.searchsorted(signal.t, (start, end))
                support = observed_links(signal, links[atom], lo, hi)
                coverage = span_length(support) / (end - start) if end > start else 0.
                scores = [w.get('triggered_probabilities', {}).get(atom) for w in members]
                detail = dict(leg_id=leg, scale=scale, atom=atom, span_s=(start, end), observed_spans_s=support,
                              window_starts_s=[w['window_start_s'] for w in members], observed_fraction=coverage,
                              window_probabilities=scores)
                if len(members) < rules['min_windows']:
                    reason = 'single_positive_window'
                elif end - start < rules['min_span_s'] or coverage < rules['min_observed_fraction']:
                    reason = 'insufficient_span_or_observation'
                else:
                    reason = 'qualifying_interval'
                    eligible[atom][leg, start, end].append(detail)
                detail['reason'] = reason
                groups.append(detail)
    for atom, intervals in eligible.items():
        for (leg, start, end), views in intervals.items():
            labels = {EVENT_NAMES[v3_event_class(atom, row['scale'])] for row in views}
            if mode == 'off':
                reason = 'fallback_disabled'
            elif direct.intersection(labels):
                reason = 'direct_localization_available'
            elif len(intervals) != 1:
                reason = 'multiple_candidate_intervals'
            elif any(score is None for row in views for score in row['window_probabilities']):
                reason = 'archived_window_confidence_unavailable'
            else:
                event = sparse_event(atom, views, signals[leg])
                reason = 'sparse_decoded' if event else 'raw_curve_fit_unresolved'
                if event:
                    events.append(event)
            for row in views:
                row.update(reason=reason, qualifying_intervals_on_track=len(intervals))
    return events, groups


def sparse_event(atom, views, signal):
    """Build one event from scale views with identical observed bounds."""
    preferred = max(views, key=lambda row: (row['scale'] == 'mid', len(row['window_starts_s'])))
    start, end = preferred['span_s']
    leg = preferred['leg_id']
    support = preferred['observed_spans_s']
    direction = {'climb': 1, 'accel': 1, 'descent': 0, 'decel': 0}.get(atom)
    fit = {}
    if atom == 'turn':
        lo, hi = map(int, np.searchsorted(signal.t, (start, end)))
        fit, _ = fit_event_curve(signal, atom, lo, hi, support)
        if not fit:
            return None
        direction = fit.pop('direction')
    evidence = [dict(atom=atom, scale=row['scale'], leg_id=leg, window_start_s=window_start,
                     confidence=score, checkpoint_schema=dataset.VERSION_V3, sparse_decoded=True)
                for row in views
                for window_start, score in zip(row['window_starts_s'], row['window_probabilities'], strict=True)]
    return dict(leg_id=leg, start_s=start, end_s=end, source='sparse_fallback', status='confirmed',
                boundary_status='clipped', direction=direction, subtype='', sparse_decoded=True, observed_spans_s=support,
                gap_s=max(0., end - start - span_length(support)),
                confidence=float(np.mean([e['confidence'] for e in evidence])) * SPARSE_DECODE_CRITERIA['confidence_factor'],
                evidence=evidence, **fit, **{'class': v3_event_class(atom, preferred['scale'])})


def speed_label_proxy(signal, window, indices, reference):
    """Project frozen archive speed predicates onto the submitted telemetry, for diagnosis only."""
    if not {'accel', 'decel'} <= set(dataset.V3_SCALES[window.scale]):
        return {}
    known, events = reference
    lo, hi = np.searchsorted(signal.t, (window.points[0].t, window.points[-1].t))
    selected = np.searchsorted(signal.t, [window.points[i].t for i in indices])
    result = {}
    for atom in ('accel', 'decel'):
        candidates = [e for e in events if e.label == atom and e.last >= lo and e.first <= hi
                      and e.profile in ('', window.scale)]
        positive = any(np.any((selected >= e.first) & (selected <= e.last) & known[atom][selected])
                       for e in candidates)
        whole = known[atom][lo:hi + 1].all() and np.all(np.diff(signal.t[lo:hi + 1]) <= v1.CONTINUITY_GAP)
        result[atom] = 1 if positive else 0 if whole and not candidates else None
    return result


def infer_v3_windows(windows, checkpoint, transitions, batch_size, evaluated, uncertain, signals):
    thresholds = checkpoint[2]
    events, unlocalized, audit = [], [], []
    speed_reference = {leg_id: v3_speed_reference(signal) for leg_id, signal in signals.items()}
    for window, signal, indices, output, probabilities in v3_window_scores(windows, checkpoint, batch_size):
        row = activation_row(window, signal, probabilities, thresholds)
        span = float(signal.t[0]), float(signal.t[-1])
        if not window.short_context:
            for atom in row['eligible_atoms']:
                evaluated[v3_event_class(atom, window.scale)].append(span)
        local, missing = v3_decode_window(window, signal, indices, output, probabilities, thresholds,
                                          transitions.get(window.leg_id, {}))
        events.extend(local)
        unlocalized.extend(missing)
        for entry in missing:
            uncertain[entry['class']].append(span)
        row['geometry_proxy_labels'] = speed_label_proxy(signals[window.leg_id], window, indices,
                                                         speed_reference[window.leg_id])
        row['localized_events'] = dict(Counter(e['evidence'][0]['atom'] for e in local))
        row['localization_failures'] = {e['evidence'][0]['atom']: e['evidence'][0]['reason'] for e in missing}
        audit.append(row)
    return events, unlocalized, audit


def v3_speed_reference(signal):
    measured = list(dataset.v3_events(signal, {'accel', 'decel'})) if len(signal.t) > 1 else []
    return dataset.v3_observability(signal, {}), measured


def v3_refit_events(events, signals, uncertain):
    """Re-fit merged arcs, retaining a verified original member if the wider fit fails."""
    localized, missing, holds = [], [], []
    for event in events:
        label = event['class']
        if label not in ('盘旋', '转弯', '平高'):
            localized.append(event)
            continue
        signal = signals[event['leg_id']]
        start, end = event['start_s'], event['end_s']
        a, b = int(signal.t.searchsorted(start)), int(signal.t.searchsorted(end, side='right')) - 1
        if label == '平高':
            localized.append(event)
            height = signal.alt[a:b + 1]
            rule = V3_DECODE_CRITERIA['hold']
            if (end - start >= rule['min_duration_s'] and not event.get('gap_s') and np.isfinite(height).all()
                    and np.ptp(signal.flags[a:b + 1] & 8) == 0
                    and np.max(np.abs(height - np.median(height))) <= rule['max_median_deviation_m']
                    and abs(height[-1] - height[0]) / (end - start) <= rule['max_abs_mean_vertical_rate_mps']):
                evidence = [dict(piece, derived_from_event_id=event['event_id']) for piece in event['evidence']]
                holds.append({**{k: v for k, v in event.items() if k != 'event_id'},
                              'class': '高度保持', 'evidence': evidence})
            continue
        fit, orbit = fit_event_curve(signal, 'turn' if label == '转弯' else 'orbit', a, b, event_support(event))
        if not fit or (label == '盘旋' and not orbit):
            fragments = event.get('fragments', ())
            spans = sorted({tuple(p.get('arc_span_s') or p['span_s']) for p in fragments},
                           key=lambda s: (-(s[1] - s[0]), s))
            for lo, hi in spans:
                a = int(signal.t.searchsorted(lo))
                b = int(signal.t.searchsorted(hi, side='right')) - 1
                fallback, complete = v3_curve_fit(signal, a, b)
                if fallback and (label != '盘旋' or complete):
                    fit, orbit = fallback, complete
                    break
        refit = {key: value for key, value in event.items() if key not in V3_GEOMETRY_FIELDS}
        if (label == '盘旋' and not orbit) or not fit:
            uncertain['orbit' if label == '盘旋' else 'turn'].append((start, end))
            missing.append(dict(refit, boundary_status='window_only', status='unknown',
                                evidence=[dict(piece, reason='raw_curve_refit_unresolved') for piece in event['evidence']]))
        else:
            localized.append(dict(refit, **fit, geometry=dict(fit, source='raw_observations')))
    return sorted(localized + merge_v3_events(holds),
                  key=lambda event: (event['start_s'], event['end_s'], event['class'], event['leg_id'])), missing


def normalize_interval(interval) -> tuple[float, float]:
    """Read two seconds from an in-memory or JSON interval in endpoint order."""
    lo, hi = interval
    return float(lo), float(hi)


def normalize_event_bounds(start, end) -> tuple[float, float]:
    """Read scalar endpoints or the extremal seconds of bracketed endpoints."""
    if not isinstance(start, (list, tuple)) and not isinstance(end, (list, tuple)):
        return float(start), float(end)
    a = normalize_interval(start) if isinstance(start, (list, tuple)) else (float(start),) * 2
    b = normalize_interval(end) if isinstance(end, (list, tuple)) else (float(end),) * 2
    return min(*a, *b), max(*a, *b)


def normalize_event_times(event):
    """Copy scalar seconds into the event before sorting or comparing it."""
    normalized = dict(event)
    for first, last in (('start_s', 'end_s'), ('arc_start_s', 'arc_end_s')):
        if first in event and last in event:
            normalized[first], normalized[last] = normalize_event_bounds(event[first], event[last])
    return normalized


def canonical_event(raw):
    """Translate model, phase, and measurement labels at the event boundary."""
    event = normalize_event_times(raw)
    label = event['class']
    if label in CANONICAL_NAMES:
        return event
    subtype = event.get('subtype')
    if label == 'taxi_or_parked':
        name = {'taxi': '滑行', 'parked': '停放'}.get(subtype)
    elif label == 'fluctuation':
        name = {'height': '高度波动', 'speed': '速度波动'}.get(subtype)
    else:
        name = EVENT_NAMES.get(label)
    if name is None:
        raise ValueError(f"Unknown event name {label!r}/{subtype!r} from {event.get('source')} "
                         f"in {event.get('leg_id')} [{event['start_s']}, {event['end_s']}]")
    event['class'] = name
    if name == '匀速':
        event['profile'] = 'short_band' if label == 'steady_short' else 'sustained'
    if name in ('滑行', '停放') and not subtype:
        event['subtype'] = 'taxi' if name == '滑行' else 'parked'
    if label == 'parallel_return':
        event['subtype'] = 'parallel'
    if name in ('加速', '爬升', '减速', '下降') and event.get('direction') is None:
        event['direction'] = int(name in ('加速', '爬升'))
    return event


def canonical_unlocalized(event):
    # A v2 window head may have no resolved axis or ground subtype.
    if event['class'] == 'fluctuation' and not event.get('subtype'):
        return [dict(event, reason='legacy_axis_unlocalized', **{'class': axis})
                for axis in ('高度波动', '速度波动')]
    if event['class'] == 'taxi_or_parked' and not event.get('subtype'):
        return [dict(event, reason='legacy_ground_subtype_unlocalized', **{'class': label})
                for label in ('滑行', '停放')]
    return [canonical_event(event)]


def union_intervals(intervals) -> list[tuple[float, float]]:
    """Merge normalized intervals without filling positive gaps."""
    result = []
    for lo, hi in sorted(normalize_interval(interval) for interval in intervals):
        if hi <= lo:
            continue
        if result and lo <= result[-1][1]:
            result[-1] = (result[-1][0], max(result[-1][1], hi))
        else:
            result.append((lo, hi))
    return result


def compatible_arc(left, right):
    a = scan.unit_xyz(left['center_lat'], left['center_lon'])
    b = scan.unit_xyz(right['center_lat'], right['center_lon'])
    tolerance = max(MERGE_CRITERIA['geometry_min_center_tolerance_km'],
                    MERGE_CRITERIA['geometry_radius_tolerance_fraction'] * min(left['radius_km'], right['radius_km']))
    return left['direction'] == right['direction'] and scan.arc_km(np.linalg.norm(a - b)) <= tolerance


def merge_candidates(candidates):
    """Merge overlap-connected same-kind candidates while preserving the original fits."""
    def rank(event):
        confidence = event['confidence'] if event['confidence'] is not None else 0.
        return (event['boundary_status'] != 'window_only', confidence,
                event['end_s'] - event['start_s'], -event.get('fit_residual_km', 0.))

    groups = defaultdict(list)
    for raw_event in candidates:
        event = normalize_event_times(raw_event)
        key = (event['leg_id'], event['class'], event['subtype'], event['direction'], event['boundary_status'] == 'window_only')
        groups[key].append(event)

    result = []
    for key, group in groups.items():
        group.sort(key=lambda event: (event['start_s'], event['end_s']))
        roots = list(range(len(group)))

        def root(index):
            while roots[index] != index:
                roots[index] = roots[roots[index]]
                index = roots[index]
            return index

        for i, left in enumerate(group):
            for j in range(i + 1, len(group)):
                right = group[j]
                if right['start_s'] >= left['end_s']:
                    break
                intersection = min(left['end_s'], right['end_s']) - right['start_s']
                shorter = min(left['end_s'] - left['start_s'], right['end_s'] - right['start_s'])
                if intersection <= 0 or intersection < MERGE_CRITERIA['overlap_min_fraction'] * shorter:
                    continue
                if key[1] in ARC_CLASSES and 'center_lat' in left and 'center_lat' in right and not compatible_arc(left, right):
                    continue
                roots[root(j)] = root(i)
        components = defaultdict(list)
        for i, member in enumerate(group):
            components[root(i)].append(member)

        for members in components.values():
            representative = max(members, key=rank)
            start = min(member['start_s'] for member in members)
            end = max(member['end_s'] for member in members)
            confidence = max((member['confidence'] for member in members if member['confidence'] is not None), default=None)
            evidence, ids = [], []
            for member in members:
                locator = (key[:4], member['start_s'], member['end_s'], member['source'],
                           tuple((piece.get('scale'), piece.get('window_start_s')) for piece in member['evidence']))
                mid = member.get('event_id') or sha256(repr(locator).encode()).hexdigest()[:24]
                ids.append(mid)
                evidence.extend(dict(piece, member_event_id=mid, member_span_s=[member['start_s'], member['end_s']],
                                     source=member['source']) for piece in member['evidence'])
            event_key = (*key[:4], start, end)
            sources = sorted({member['source'] for member in members})
            result.append(dict(representative, start_s=start, end_s=end, confidence=confidence, evidence=evidence,
                               event_id=sha256(repr(event_key).encode()).hexdigest()[:24], member_event_ids=sorted(set(ids)),
                               source='merged' if len(members) > 1 else sources[0], member_sources=sources,
                               scales=sorted({piece['scale'] for piece in evidence})))
    return sorted(result, key=lambda event: (event['start_s'], event['end_s'], event['class'], event['leg_id']))


def event_support(event):
    return event.get('observed_spans_s', ((event['start_s'], event['end_s']),))


def consistent_identity(left, right):
    for key in ('direction', 'reference_id'):
        if left.get(key) is not None and right.get(key) is not None and left[key] != right[key]:
            return False
    if 'center_lat' in left and 'center_lat' in right:
        rules = V3_MERGE_CRITERIA
        radius = min(left['radius_km'], right['radius_km'])
        xyz = scan.unit_xyz(left['center_lat'], left['center_lon'])
        distance = float(scan.arc_km(np.linalg.norm(xyz - scan.unit_xyz(right['center_lat'], right['center_lon']))))
        if (distance > max(rules['center_tolerance_min_km'], radius * rules['center_tolerance_radius_fraction'])
                or abs(left['radius_km'] - right['radius_km']) > radius * rules['radius_difference_max_fraction']):
            return False
    return True


def no_reversal(left, right, opposing):
    # Counter-movement between the nearest member and the new fragment separates episodes.
    lo, hi = sorted(((left['start_s'] + left['end_s']) / 2, (right['start_s'] + right['end_s']) / 2))
    return not any(min(y, hi) > max(x, lo) for event in opposing for x, y in event_support(event))


def merge_v3_events(candidates, leg_cadence=None):
    """Coalesce overlapping and nearby fragments while keeping their observed support separate."""
    cadence = leg_cadence or {}
    groups = defaultdict(list)
    opposite = defaultdict(list)
    for event in candidates:
        label = event['class']
        if label not in CANONICAL_NAMES:
            raise ValueError(f"Noncanonical event in v3 merge: {label!r}")
        key = (event['leg_id'], label, event['status'], event['boundary_status'] == 'window_only')
        groups[key].append(event)
        if label in OPPOSITE and event['status'] == 'confirmed':
            opposite[event['leg_id'], label].append(event)

    def rank(event):
        score = event.get('confidence')
        return event['end_s'] - event['start_s'], score if score is not None else -1.

    merged = []
    for key, events in groups.items():
        opposition = opposite[key[0], OPPOSITE.get(key[1])]
        limit = max(V3_MERGE_CRITERIA['gap_min_s'], V3_MERGE_CRITERIA['gap_median_factor'] * cadence.get(key[0], 0.))
        clusters = []
        for event in sorted(events, key=lambda e: (e['start_s'], -e['end_s'], e['source'], e.get('event_id', ''))):
            for cluster in reversed(clusters):
                members, last = cluster
                if event['start_s'] - last['end_s'] > limit or not no_reversal(last, event, opposition):
                    continue
                if not all(consistent_identity(event, item) for item in members):
                    continue
                members.append(event)
                if event['end_s'] > last['end_s']:
                    cluster[1] = event
                break
            else:
                clusters.append([[event], event])
        for members, _ in clusters:
            vertical = key[1] in ('平高', '爬升', '下降')
            anchor = max(members, key=lambda e: ('center_lat' in e,
                                                 vertical and 'model' in (e.get('member_sources') or [e['source']]),
                                                 e['source'] not in ('height_stage', 'gapfill'), not e.get('sparse_decoded'),
                                                 e['boundary_status'] == 'observed', rank(e)))
            start = min(e['start_s'] for e in members)
            end = max(e['end_s'] for e in members)
            evidence, fragments, ids = [], [], set()
            for event in members:
                span = (event['start_s'], event['end_s'])
                member_id = event.get('event_id') or sha256(repr((key, span, event['source'],
                                                                 event['evidence'])).encode()).hexdigest()[:24]
                ids.update([member_id, *event.get('member_event_ids', ())])
                for piece in event['evidence']:
                    evidence.append({'member_event_id': member_id, 'member_span_s': span,
                                     'source': event['source'], **piece})
                arc_span = (event['arc_start_s'], event['arc_end_s']) if 'arc_start_s' in event else None
                fragments.extend(event.get('fragments') or [dict(
                    event_id=member_id, span_s=span, observed_spans_s=event_support(event),
                    arc_span_s=arc_span,
                    counter_spans_s=event.get('counter_spans_s', () if event.get('sparse_decoded') else event_support(event)),
                    sparse_decoded=bool(event.get('sparse_decoded')),
                    profile=event.get('profile'), subtype=event.get('subtype'),
                    source=event['source'], boundary_status=event['boundary_status'], confidence=event.get('confidence'))])
            observed = union_intervals(s for e in members for s in event_support(e))
            ids = sorted(ids)
            sources = sorted({s for e in members for s in (e.get('member_sources') or [e['source']])})
            direction = next((e['direction'] for e in members if e.get('direction') is not None), None)
            reference = next((e['reference_id'] for e in members if e.get('reference_id') is not None), None)
            event_id = sha256(repr((key, start, end, direction, reference, ids)).encode()).hexdigest()[:24]
            observed_members = [e for e in members if e['boundary_status'] == 'observed']
            boundaries = ('observed' if any(e['start_s'] == start for e in observed_members)
                          and any(e['end_s'] == end for e in observed_members) else 'clipped')
            merged.append(dict(anchor, start_s=start, end_s=end, direction=direction, reference_id=reference,
                               boundary_status=boundaries if not key[-1] else 'window_only',
                               source='merged' if len(sources) > 1 else sources[0], member_sources=sources,
                               evidence=evidence, fragments=fragments, event_id=event_id, member_event_ids=ids,
                               observed_spans_s=observed, gap_s=max(0., end - start - span_length(observed)),
                               sparse_decoded=any(e.get('sparse_decoded') for e in members),
                               merge_gap_limit_s=limit,
                               scales=sorted({piece.get('scale', 'leg') for piece in evidence}),
                               confidence=(anchor.get('confidence') if vertical else
                                           max((e['confidence'] for e in members if e.get('confidence') is not None),
                                               default=None))))
    return sorted(merged, key=lambda event: (event['start_s'], event['end_s'], event['class'], event['event_id']))


def observed_class_intervals(points, phase_rules):
    """Count valid adjacent observations using the fields needed for each detector."""
    s = v1.Signals(points)
    dt = np.diff(s.t)
    air = s.ground != 1
    known_ground = s.ground >= 0
    heading = air & np.isfinite(s.trk)
    height = air & np.isfinite(s.alt)
    speed = np.isfinite(s.gs)
    same_source = np.diff(s.flags & 8) == 0
    heading_links = heading[:-1] & heading[1:]
    height_links = height[:-1] & height[1:] & same_source
    speed_links = speed[:-1] & speed[1:]
    ground_links = known_ground[:-1] & known_ground[1:]
    required = {
        'orbit': heading_links, 'fly_around': heading_links, 'out_and_back': heading_links,
        'straight': heading_links, 'racetrack': heading_links, 'figure_eight': heading_links,
        'parallel_return': heading_links, 'climb': height_links, 'descent': height_links,
        'altitude_hold': height_links, 'staircase': height_links, 'fluctuation': height_links & speed_links,
        'acceleration': speed_links, 'deceleration': speed_links, 'steady_speed': speed_links,
        'speed_staircase': speed_links, 'cruise': heading_links & height_links & speed_links,
        'ground': ground_links, 'takeoff': ground_links & (height_links | ((s.ground[:-1] == 1) & (s.ground[1:] == 1))),
        'touchdown': ground_links & speed_links, 'taxi_or_parked': ground_links & speed_links,
        'approach': height_links & speed_links & ground_links,
    }
    result = {}
    for label, mask in required.items():
        gap = phase_rules['max_gap_s'] if phase_rules is not None and label in phase.CLASSES else v1.CONTINUITY_GAP
        pairs = np.flatnonzero(mask & (dt > 0) & (dt <= gap))
        result[label] = union_intervals((s.t[i], s.t[i+1]) for i in pairs)
    return result


def unknown_ground_events(legs):
    for leg_id, points in legs.items():
        if any(p.ground >= 0 for p in points):
            continue
        for atom in GROUND_ATOMS:
            reason = 'no_air_ground_field'
            event_id = sha256(f'{leg_id}/{atom}/{reason}'.encode()).hexdigest()[:24]
            yield dict(event_id=event_id, leg_id=leg_id, start_s=points[0].t, end_s=points[-1].t,
                       status='unknown', source='observation', boundary_status='window_only', confidence=None,
                       direction=None, reason=reason, evidence=[dict(reason=reason)], **{'class': EVENT_NAMES[atom]})


def uncovered_spans(span, occupied):
    left, right = span
    for start, end in occupied:
        if end <= left:
            continue
        if start >= right:
            break
        if left < start:
            yield left, start
        left = max(left, end)
        if left >= right:
            return
    if left < right:
        yield left, right


def height_stage_evidence(legs, occupied=()):
    covered = defaultdict(list)
    for event in occupied:
        if event['status'] == 'confirmed' and event['class'] in ('平高', '爬升', '下降'):
            covered[event['leg_id'], event['class']].extend(event_support(event))
    covered = {key: union_intervals(spans) for key, spans in covered.items()}
    stages, events = [], []
    previous = None
    for leg, points in legs.items():
        if previous is not None and previous < points[0].t:
            stages.append(dict(leg_id=None, label='unknown', span_s=(previous, points[0].t),
                               supports=[], reason='between_observed_legs'))
        previous = points[-1].t
        signal = v1.Signals(points)
        for row in phase.height_partition(signal):
            stages.append(dict(row, leg_id=leg))
            for support in row['supports']:
                label = row['label']
                direction = {'climb': 1, 'descent': 0}.get(label)
                name = EVENT_NAMES[label]
                for lo, hi in uncovered_spans(support['span_s'], covered.get((leg, name), ())):
                    a, b = int(signal.t.searchsorted(lo)), int(signal.t.searchsorted(hi, side='right')) - 1
                    if a >= b or signal.t[b] - signal.t[a] < phase.HEIGHT_STAGE_CRITERIA['min_duration_s']:
                        continue
                    start, end = float(signal.t[a]), float(signal.t[b])
                    strict = union_intervals((max(start, x), min(end, y)) for x, y in support['counter_spans_s'])
                    evidence = dict(height_stage=label, scale='leg', span_s=(start, end), source='gapfill',
                                    stage_span_s=support['span_s'], counter_spans_s=strict,
                                    altitude_range_m=(float(signal.alt[a:b+1].min()), float(signal.alt[a:b+1].max())),
                                    mean_vertical_rate_mps=float((signal.alt[b] - signal.alt[a]) / (end - start)))
                    events.append(dict(leg_id=leg, start_s=start, end_s=end, direction=direction, subtype='',
                                       source='gapfill', status='confirmed', confidence=None,
                                       boundary_status='observed', observed_spans_s=[(start, end)],
                                       counter_spans_s=strict, evidence=[evidence], **{'class': name}))
    return stages, events


def v3_supplements(legs, signals, direct, audit, *, sparse_fallback, phase_chain):
    sparse, groups = sparse_window_decodes(audit, signals, direct, mode=sparse_fallback)
    out = dict(sparse_fallback=sparse_fallback, phase_chain=phase_chain,
               sparse_decode_criteria=SPARSE_DECODE_CRITERIA, sparse_window_groups=groups)
    candidates = [*direct, *(canonical_event(event) for event in sparse)]
    if phase_chain == 'gapfill':
        stages, supplement = height_stage_evidence(legs, candidates)
        out.update(height_stages=stages, height_stage_criteria=phase.HEIGHT_STAGE_CRITERIA)
        candidates.extend(supplement)
    return candidates, out


def timeline(identifier, origin, raw_points, checkpoint, args, point, region, interval, *, measurement_events=()):
    legs, heading_source, ground, windows, gaps = {}, {}, {}, [], []
    signals, transitions = {}, {}
    legacy_windows = []
    compare_legacy = getattr(args, 'compare_legacy_windows', False)
    window_config = getattr(args, 'window_config', 'A')
    make_windows = v3_legacy_windows if window_config == 'B' else v3_windows_for_leg
    atoms = checkpoint is not None and len(checkpoint[2]) == len(dataset.ATOMS)
    phase_rules = (phase.criteria_with(getattr(args, 'phase_criteria', None))
                   if getattr(args, 'phase_events', True) else None)
    previous = None
    for raw in v1.raw_legs(raw_points, Counter()):
        leg_id = f'{identifier}/{raw[0].raw_index}'
        points, heading = derived_headings(scan.fresh_points(raw, Counter()))
        if not points:
            continue
        if previous is not None and points[0].t - previous[1] > v1.CONTINUITY_GAP:
            gaps.append(dict(leg_id=previous[0], next_leg_id=leg_id, start_s=previous[1], end_s=points[0].t))
        previous = leg_id, points[-1].t
        legs[leg_id], heading_source[leg_id] = points, heading
        ground[leg_id] = dataset.leg_motion(v1.Signals(points)) if len(points) >= 3 else []
        gaps.extend(dict(leg_id=leg_id, start_s=a.t, end_s=b.t) for a, b in zip(points, points[1:])
                    if b.t - a.t > v1.CONTINUITY_GAP)
        if atoms:
            signal = signals[leg_id] = v1.Signals(points)
            transitions[leg_id] = defaultdict(list)
            hits = dataset.v3_events(signal, V3_TRANSITIONS) if len(points) >= 3 else ()
            for hit in hits:
                transitions[leg_id][hit.label].append((float(signal.t[hit.first]), float(signal.t[hit.last])))
            ground_events = [dataset.MultiscaleEvent(label, a, b)
                             for label, brackets in transitions[leg_id].items() for a, b in brackets]
            windows.extend(make_windows(leg_id, points, ground_events))
            if compare_legacy:
                legacy_windows.extend(v3_legacy_windows(leg_id, points, ground_events))
        elif checkpoint:
            windows.extend(windows_for_leg(leg_id, points, ground[leg_id]))

    geometry, events, unlocalized, audit, legacy_audit = [], [], [], [], []
    observed, evaluated, uncertain = defaultdict(list), defaultdict(list), defaultdict(list)
    for leg_id, points in legs.items():
        availability = observed_class_intervals(points, phase_rules)
        if atoms:
            availability.update(v3_observed_intervals(signals[leg_id]))
        for label, spans in availability.items():
            observed[label].extend(spans)
        if phase_rules is not None:
            for label in phase.CLASSES:
                evaluated[label].append((points[0].t, points[-1].t))
    if not checkpoint:
        for leg_id, points in legs.items():
            supports = list(dataset.v2_windows(points, 'long', min_points=v1.ORBIT['min_headings']))
            short = points[-1].t - points[0].t < dataset.SCALE_WINDOWS['long']['min_coverage_s']
            if short:
                supports = [(points[0].t, points)]
            for start, support in supports:
                window = Window(leg_id, 'long', start, support, short)
                if len(support) >= v1.ORBIT['min_headings']:
                    for label in ARC_CLASSES:
                        evaluated[label].append((support[0].t, support[-1].t))
                geometry.extend(candidate(window, hit, None) for hit in arc_hits(support))
    elif atoms and windows:
        events, unlocalized, audit = infer_v3_windows(windows, checkpoint, transitions, args.batch_size,
                                                     evaluated, uncertain, signals)
    elif windows:
        torch, model, thresholds, include_proxy, _ = checkpoint
        x = np.stack([encode_window(window) for window in windows])
        scales = np.array([trainer.SCALES.index(window.scale) for window in windows], dtype=np.int64)
        logits, directions = trainer.predict(torch, model, x, torch.device('cpu'), args.batch_size,
                                             scale=scales, with_direction=True)
        if not np.isfinite(logits).all() or not np.isfinite(directions).all():
            raise ValueError('Checkpoint returned non-finite scores')
        probabilities = np.exp(-np.logaddexp(0., -logits.astype(np.float64)))
        indexes = {label: i for i, label in enumerate(dataset.CLASSES_V2)}
        for window, scores, directions_for_window in zip(windows, probabilities, directions, strict=True):
            eligible = set(dataset.SCALE_CLASSES[window.scale]) - dataset.DIAGNOSTIC_V2
            if not any(p.ground >= 0 for p in window.points):
                eligible -= {'taxi_or_parked', 'touchdown'}
            if not include_proxy:
                eligible -= dataset.PROXIES_V2
            span = window.points[0].t, window.points[-1].t
            for label in eligible:
                evaluated[label].append(span)
            selected = {label for label in eligible if scores[indexes[label]] >= thresholds[indexes[label]]}
            arcs = list(arc_hits(window.points)) if window.scale == 'long' else []
            for hit in arcs:
                arc = candidate(window, hit, None)
                i = indexes[hit.label]
                arc['evidence'][0].update(model_probability=float(scores[i]), model_threshold=float(thresholds[i]),
                                          model_head_enabled=hit.label in eligible)
                geometry.append(arc)
            localized = set()
            if selected:
                _, hits = dataset.v2_evidence(window.points, window.scale, ground[window.leg_id])
                for hit in [item for item in hits if item.label not in ARC_CLASSES] + arcs:
                    if hit.label in selected:
                        events.append(candidate(window, hit, float(scores[indexes[hit.label]])))
                        localized.add(hit.label)
            for label in sorted(selected - localized):
                i = indexes[label]
                direction = int(directions_for_window[i].argmax()) if label in trainer.V2_DIRECTIONS else -1
                entry = candidate(window, None, float(scores[i]), label=label, direction=direction)
                unlocalized.append(entry)
                uncertain[label].append(span)

    raw_candidate_count = len(events if checkpoint else geometry)
    geometry = merge_candidates(geometry)
    stage_candidates = [dict(found, leg_id=leg_id, subtype='', direction=found.get('direction'), status='confirmed',
                             source='phase', boundary_status='observed', evidence=[dict(found['evidence'], scale='leg',
                                                                                       heading_source=heading_source[leg_id])])
                        for leg_id, points in legs.items() for found in phase.detect(points, phase_rules)] if phase_rules is not None else []
    candidate_count = raw_candidate_count + len(stage_candidates) + (len(measurement_events) if atoms else 0)
    if atoms:
        direct = [canonical_event(e) for e in (*events, *stage_candidates, *measurement_events)]
        candidates, supplements = v3_supplements(
            legs, signals, direct, audit, sparse_fallback=getattr(args, 'sparse_fallback', 'off'),
            phase_chain=getattr(args, 'phase_chain', 'off') if phase_rules is not None else 'off')
        candidate_count = len(candidates)
        merged = merge_v3_events(candidates, {leg: median_gap(points) for leg, points in legs.items()})
        events, unresolved_refits = v3_refit_events(merged, signals, uncertain)
        unlocalized.extend(unresolved_refits)
        geometry = [event for event in events if 'geometry' in event and 'center_lat' in event]
        if compare_legacy:
            legacy_audit = [activation_row(w, signal, scores, checkpoint[2])
                            for w, signal, _, _, scores in v3_window_scores(legacy_windows, checkpoint, args.batch_size)]
    elif checkpoint:
        events = merge_candidates(events + stage_candidates)
    else:
        events = sorted(geometry + merge_candidates(stage_candidates),
                        key=lambda event: (event['start_s'], event['end_s'], event['class'], event['event_id']))
    if not atoms:
        events = [canonical_event(e) for e in events]
        geometry = [canonical_event(e) for e in geometry]
    for event in (events + geometry if checkpoint and not atoms else events):
        if event['class'] not in ('盘旋', '绕飞') or 'center_lat' not in event:
            continue
        if event['class'] == '绕飞':
            leg = legs[event['leg_id']]
            xyz = scan.unit_xyz([p.lat for p in leg], [p.lon for p in leg])
            event['closest_leg_point_km'] = dataset.center_to_leg_km(event, xyz)
        event['heading_source'] = heading_source[event['leg_id']]
        event.update(compare_reference(event, point, region, interval, args.reference_max_km, args.min_time_coverage))
    supplied = point is not None or bool(region)
    reference = None
    if supplied:
        reference = dict(kind='point' if point is not None else 'region', point=point,
                         distance_max_km=args.reference_max_km, time_s=interval,
                         min_time_coverage=args.min_time_coverage)
    unknown = list(unknown_ground_events(legs))
    events = sorted(events + unknown, key=lambda e: (e['start_s'], e['end_s'], e['class'], e['event_id']))
    result = dict(mode='checkpoint' if checkpoint else 'geometry_only',
                  timeline=dict(trajectory_id=identifier, trace_origin_utc_s=origin,
                                partition_or_run_id=checkpoint[-1] if checkpoint else 'geometry_only',
                                event_ids=[event['event_id'] for event in events], unobserved_intervals=gaps,
                                model_windows=dict(Counter(window.scale for window in windows)),
                                short_context_windows=sum(window.short_context for window in windows),
                                phase_criteria=phase_rules,
                                merge_criteria=V3_MERGE_CRITERIA if atoms else MERGE_CRITERIA,
                                candidate_event_count=candidate_count,
                                unavailable_ground_legs=sorted({event['leg_id'] for event in unknown}),
                                class_observability={label: dict(observed=union_intervals(spans),
                                                                evaluated=union_intervals(evaluated[label]),
                                                                uncertain=union_intervals(uncertain[label]))
                                                     for label, spans in observed.items()},
                                event_sources=dict(Counter(event['source'] for event in events))),
                  events=events, reference_match=any(event.get('reference_match') for event in events) if supplied else None,
                  fly_around_semantic=any(event.get('fly_around_semantic') for event in events),
                  reference=reference)
    if checkpoint:
        unresolved = merge_candidates(unlocalized)
        unresolved = [item for event in unresolved for item in canonical_unlocalized(event)]
        result.update(checkpoint_sha256=checkpoint[-1], geometry_candidates=geometry, unlocalized_windows=unresolved,
                      unlocalized_arc_windows=[event for event in unresolved if event['class'] in ('盘旋', '绕飞')])
        if atoms:
            result['timeline'].update(checkpoint_schema=dataset.VERSION_V3, v3_decode_criteria=V3_DECODE_CRITERIA,
                                      window_config=window_config,
                                      v3_window_criteria=V3_WINDOW_CRITERIA if window_config == 'A' else dataset.SCALE_WINDOWS,
                                      window_audit=audit,
                                      dedup_counts=dict(before=len(candidates), after=len(merged),
                                                        after_refit=len(events) - len(unknown),
                                                        unresolved_refits=len(unresolved_refits)), **supplements)
            if compare_legacy:
                result['timeline']['legacy_window_audit'] = legacy_audit
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, required=True, help='one case or official trajectory JSON')
    parser.add_argument('--case-id', help='select one track from a cases array')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--checkpoint', type=Path, help='existing v2 or v3 model.pt')
    mode.add_argument('--geometry-only', action='store_true', help='diagnose observed arcs without model execution')
    parser.add_argument('--summary', type=Path, help='run metadata and calibrated thresholds, defaults to sibling summary.json')
    parser.add_argument('--threshold', type=float, help='override per-class thresholds for a diagnostic run')
    parser.add_argument('--batch-size', type=int, default=64)
    parser.add_argument('--window-config', choices=('A', 'B'), default='A',
                        help='v3 window policy: A adaptive, B Round 017')
    parser.add_argument('--sparse-fallback', choices=('off', 'strict'), default='off')
    parser.add_argument('--phase-chain', choices=('off', 'gapfill'), default='off')
    parser.add_argument('--phase-events', action=argparse.BooleanOptionalAction, default=True,
                        help='append observed phase and shape events (default: enabled)')
    parser.add_argument('--phase-criteria', type=Path, help='optional JSON overrides for phase thresholds')
    reference = parser.add_mutually_exclusive_group()
    reference.add_argument('--reference', help='reference point as lat,lon')
    reference.add_argument('--reference-region', type=Path, help='reference GeoJSON Polygon or MultiPolygon')
    parser.add_argument('--reference-max-km', type=float, default=5.)
    parser.add_argument('--reference-time', type=float, nargs=2, metavar=('START', 'END'), help='required interval in track seconds')
    parser.add_argument('--min-time-coverage', type=float, default=1.)
    parser.add_argument('--out', type=Path, help='output JSON, defaults to stdout')
    args = parser.parse_args()
    if args.batch_size <= 0 or not isfinite(args.reference_max_km) or args.reference_max_km < 0:
        parser.error('Batch size must be positive and reference distance finite and non-negative')
    if not 0 < args.min_time_coverage <= 1:
        parser.error('--min-time-coverage must be in (0,1]')
    if args.geometry_only and (args.summary is not None or args.threshold is not None):
        parser.error('--summary and --threshold require --checkpoint')
    try:
        if args.phase_criteria is not None:
            if not args.phase_events:
                raise ValueError('--phase-criteria requires phase events')
            args.phase_criteria = phase.criteria_with(dataset.read_json(args.phase_criteria))
        identifier, origin, track, judge = read_track(args.input, args.case_id)
        point = parse_reference_point(args.reference) if args.reference is not None else None
        region = list(geojson_polygons(dataset.read_json(args.reference_region))) if args.reference_region else []
        if args.reference_region and not region:
            raise ValueError('The reference GeoJSON contains no polygons')
        interval = time_range(args.reference_time) if args.reference_time is not None else judge
        if args.summary is not None and not args.summary.is_file():
            raise ValueError(f'Run summary not found: {args.summary}')
        checkpoint = load_checkpoint(args.checkpoint, args.summary, args.threshold) if args.checkpoint else None
        result = timeline(identifier, origin, track, checkpoint, args, point, region, interval)
        if args.out:
            v1.atomic_json(args.out, result)
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    except (ImportError, OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        parser.exit(1, f'Event inference failed: {type(error).__name__}: {error}\n')


if __name__ == '__main__':
    main()
