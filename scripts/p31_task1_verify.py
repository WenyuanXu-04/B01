"""Verify Task 1 pilot assertions against P31's event table (@req REQ-58)."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from itertools import product
import json
from math import isfinite
from pathlib import Path
import re
from statistics import median
import os
import sys
import traceback
from time import perf_counter

import numpy as np

import p31_event_dataset as dataset
import p31_infer_events as infer
import p31_phase_events as phase
import p31_phrase_parser as phrase
from p31_predicates import atomic_json

sys.path.insert(0, str(dataset.ROOT / 'src'))
from b01.data.readers import QUESTION_FILES, iter_questions, make_context  # noqa: E402
from b01.tools.kinematics import Span  # noqa: E402
from p0_task1 import audit_question, split_options  # noqa: E402


DEFAULT_QUESTIONS = Path(r'E:\网信杯\数据集\B01赛题初赛数据集-stage2-A榜打榜使用\B01-初赛A榜打榜数据-发布版\task1\01_segment_questions.jsonl')
DEFAULT_TIES = dataset.ROOT / 'outputs/p9_20261203/task1_ties.json'
DEFAULT_OUTPUT = dataset.ROOT / 'outputs/p31_task1_pilot'
QUESTION_GROUPS = ('segment', 'region_rule', 'region_event')
PILOT_SIZE = 20
ASSERTION_VERDICTS = ('supported', 'contradicted', 'unknown', 'unparsed')
WEIGHTS = {'direct': 2, 'absence': 1}
VERIFICATION_CRITERIA = dict(event_support_min_fraction=.8, observation_min_fraction=.7,
                             event_absence_below_fraction=.2, exclusive_overlap_min_fraction=.5,
                             contradiction_weights=WEIGHTS, unique_max_score=0,
                             zero_score_tiebreak=dict(reason='fully_verified_unique',
                                                     require_no_unknown_contradicted_or_unparsed=True,
                                                     require_other_minimum_options_have_unknown=True))


def question_limit(value):
    if value == 'all':
        return value
    try:
        limit = int(value)
    except ValueError:
        limit = 0
    if limit <= 0:
        raise argparse.ArgumentTypeError('expected a positive integer or all')
    return limit


def cohort(questions_path, ties_path, limit):
    """Select the @req REQ-58 P9 roster, preserving the original segment prefix."""
    groups = {kind: [] for kind in QUESTION_GROUPS}
    seen = set()
    for record in dataset.read_json(ties_path)['rows']:
        if set(record['zero_options']) != set('ABCD'):
            continue
        identifier, kind = record['sample_id'], record['kind']
        if kind not in groups or identifier in seen:
            raise ValueError(f'Unknown group or duplicate P9 question: {kind}/{identifier}')
        seen.add(identifier)
        groups[kind].append(identifier)
    case_kinds = {case: kind for kind, members in groups.items() for case in sorted(members)}
    if not case_kinds:
        raise ValueError('P9 file contains no four-way ties')
    if limit != 'all':
        case_kinds = dict(list(case_kinds.items())[:limit])

    rows = {}
    with questions_path.open(encoding='utf-8-sig') as stream:
        for line in stream:
            if line.strip():
                item = json.loads(line)
                identifier = item['样本编号']
                if identifier in rows:
                    raise ValueError(f'Duplicate question {identifier}')
                rows[identifier] = item
    missing = set(groups['segment']) - rows.keys()
    if missing:
        raise ValueError(f'P9 segment IDs missing in questions: {", ".join(sorted(missing))}')
    region_path = questions_path.with_name(Path(QUESTION_FILES['region']).name)
    region_ids = {case for case, kind in case_kinds.items() if kind != 'segment'}
    region_hash = None
    if region_ids:
        if region_path.parent.name != Path(QUESTION_FILES['region']).parent.name:
            raise ValueError('Region questions require the published task1 directory layout')
        region_hash = dataset.digest(region_path)
        context = make_context('stage2', [dict(path=region_path.name, sha256=region_hash)])
        for item in iter_questions(region_path.parent.parent, context, 'region'):
            if item.identifier in rows:
                raise ValueError(f'Duplicate question {item.identifier}')
            rows[item.identifier] = item
        missing = region_ids - rows.keys()
        if missing:
            raise ValueError(f'P9 region IDs missing in questions: {", ".join(sorted(missing))}')
    selection = dict(kind='p9_four_way_ties', path=str(ties_path), sha256=dataset.digest(ties_path),
                     eligible_count=len(seen), eligible_by_group={kind: len(ids) for kind, ids in groups.items()},
                     case_kinds=case_kinds, pilot_case_ids=sorted(groups['segment'])[:PILOT_SIZE],
                     region_questions_sha256=region_hash)
    return [rows[identifier] for identifier in case_kinds], selection


def track_input(item):
    """Use the Round 008 observation adapter and preserve UTC-relative seconds."""
    track = item['航迹数据']
    if track.get('速度单位', 'm/s') != 'm/s':
        raise ValueError('Track speeds must use m/s')
    start = datetime.fromisoformat(track['起始时间'].replace('Z', '+00:00'))
    if start.utcoffset() is None:
        raise ValueError('Track start needs a UTC offset')
    points = [infer.parse_track_point(row, i) for i, row in enumerate(track['点位序列'])]
    if not points:
        raise ValueError('Empty track')
    return start, points, Span(min(point.t for point in points), max(point.t for point in points))


def question_regions(item):
    """Index named official polygons on the original [lon, lat] coordinate order."""
    regions = {}
    for region in item.get('区域', []):
        name = str(region['区域编号']).casefold().removeprefix('区域').strip()
        if name in regions:
            raise ValueError(f'Duplicate region {name}')
        regions[name] = list(infer.geojson_polygons({'type': 'Polygon', 'coordinates': [region['坐标']]}))
    return regions


def overlap(left, right):
    return max(0., min(left[1], right[1]) - max(left[0], right[0]))


def reference_match(event, spec, regions, default_km):
    """Evaluate the requested center-to-reference constraint on a localized arc."""
    point, region_id = spec['point'], spec['region']
    polygons = regions.get(region_id) if region_id is not None else None
    if (point is None and not polygons) or 'center_lat' not in event:
        return None
    value = infer.compare_reference(event, point, polygons, None, default_km, 1.)['distance_center_to_reference_km']
    criterion = spec['distance']
    threshold = criterion['km'] if criterion else default_km
    mode = criterion['mode'] if criterion else 'maximum'
    if mode == 'approximate':
        result = abs(value - threshold) <= max(.05, .05 * threshold)
    elif mode == 'minimum':
        result = value >= threshold
    else:
        result = value <= threshold
    return dict(distance_km=value, threshold_km=threshold, mode=mode, match=result)


def intersection_spans(left, right):
    return infer.union_intervals((max(a, c), min(b, d)) for a, b in left for c, d in right)


def covered_fraction(intervals, window):
    return min(1., sum(overlap(interval, window) for interval in infer.union_intervals(intervals)) / (window[1] - window[0]))


TRANSITIONS = {'takeoff', 'touchdown'}
ARC_PARENTS = {'盘旋', '八字', '跑道形'}
MAX_GAP = dataset.v1.CONTINUITY_GAP
EXCLUSIVE = {
    'climb': {'descent', 'hold_event'}, 'descent': {'climb', 'hold_event'},
    'level': {'climb', 'descent'}, 'hold_event': {'climb', 'descent'},
    'accel': {'decel', 'steady'}, 'decel': {'accel', 'steady'}, 'steady': {'accel', 'decel'},
    'straight': {'orbit'}, 'orbit': {'straight'}, 'taxi': {'parked'}, 'parked': {'taxi'},
}


def local_phase_evidence(identifier, points, required):
    """Measure Round 012 atoms absent from the current checkpoint, on the same observed legs."""
    events, seen, legs = [], defaultdict(list), {}
    v1 = dataset.v1
    for raw in v1.raw_legs(points, Counter()):
        leg_id = f'{identifier}/{raw[0].raw_index}'
        fresh, _ = infer.derived_headings(infer.scan.fresh_points(raw, Counter()))
        if len(fresh) < 2:
            continue
        legs[leg_id] = fresh
        if not required:
            continue
        signal = v1.Signals(fresh)
        t, h, s = signal.t, signal.alt, signal.gs
        connected = (np.diff(t) > 0) & (np.diff(t) <= MAX_GAP)
        sources = signal.flags & 8
        ground = signal.ground
        height_runs = list(phase.contiguous(np.isfinite(h) & (ground != 1), connected & (sources[:-1] == sources[1:])))
        speed_runs = list(phase.contiguous(np.isfinite(s), connected))

        def record(label, a, b, **params):
            if label in required:
                events.append({'class': label, 'event_id': f'{leg_id}:measurement:{label}:{a}-{b}',
                               'leg_id': leg_id, 'start_s': float(t[a]), 'end_s': float(t[b]), 'status': 'confirmed',
                               'source': 'measurement', 'boundary_status': 'observed',
                               'subtype': params.pop('subtype', ''), 'confidence': None,
                               'direction': params.pop('direction', None), 'evidence': [params]})

        def observed(labels, runs):
            for label in labels:
                seen[label].extend((float(t[a]), float(t[b])) for a, b in runs if a < b)

        observed(('level', 'alt_fluctuation'), height_runs)
        observed(('steady', 'steady_short', 'speed_fluctuation', 'accel', 'decel'), speed_runs)
        if 'level' in required:
            for run in height_runs:
                for a, b in phase.band_runs(run, h[:, None], (60.,)):
                    if t[b]-t[a] >= 30:
                        record('level', a, b, altitude_range_m=[float(h[a:b+1].min()), float(h[a:b+1].max())])
        for lo, hi in speed_runs:
            time, speed = t[lo:hi+1], s[lo:hi+1]
            for a, b in phase.band_runs(phase.Bounds(lo, hi), s[:, None], (4.,)):
                if t[b]-t[a] >= 60:
                    record('steady_short', a, b, speed_range_mps=[float(s[a:b+1].min()), float(s[a:b+1].max())])
            min_s = v1.STEADY['min_duration_s']
            if 'steady' in required and time[-1]-time[0] >= min_s:
                moments = v1.Moments(time, speed)
                last = -1
                for a, lower in enumerate(np.searchsorted(time, time+min_s)):
                    ends = np.arange(max(lower, last+1), len(time))
                    if not len(ends):
                        if last == len(time)-1 or lower == len(time):
                            break
                        continue
                    slopes, sd = moments.fit(a, ends)
                    delta = np.abs(slopes)*v1.STEADY['slope_reference_s']
                    valid = np.flatnonzero((sd <= v1.STEADY['max_speed_sd_mps']) &
                                           (delta <= v1.STEADY['max_abs_change_mps']))
                    if len(valid):
                        j = valid[-1]
                        last = int(ends[j])
                        record('steady', lo+a, lo+last, speed_sd_mps=float(sd[j]),
                               absolute_change_per_60s_mps=float(delta[j]))
            for label, sign in (('accel', 1), ('decel', -1)):
                if label not in required:
                    continue
                # Sustained same-direction anchors can accumulate the frozen net change over
                # a longer run. Near-zero changes split the run after one continuity gap.
                differences = np.diff(speed)
                nonzero = np.r_[0, np.cumsum(differences != 0)]
                agree = np.r_[0, np.cumsum(sign*differences > 0)]
                deadband = v1.WAVE['speed_deadband_mps2']*np.diff(time)
                strong = np.flatnonzero(sign*differences > deadband)
                reverse = np.r_[0, np.cumsum(sign*differences < -deadband)]
                limit = np.searchsorted(time, time+v1.TREND['max_duration_s'], side='right')
                intervals = []
                cuts = np.flatnonzero((np.diff(time[strong]) > MAX_GAP) | (np.diff(reverse[strong]) > 0))+1
                intervals.extend((int(group[0]), int(group[-1])+1) for group in np.split(strong,cuts) if len(group))

                def matches(a, b):
                    count = nonzero[b]-nonzero[a]
                    return ((count >= v1.TREND['min_nonzero_differences'])
                            & (agree[b]-agree[a] >= v1.TREND['min_direction_fraction']*count)
                            & (sign*(speed[b]-speed[a]) >= v1.TREND['min_net_change_mps']))

                sustained = [(a,b) for a,b in intervals if matches(a,b)]
                for a, end in enumerate(limit):
                    if any(left <= a < right for left,right in sustained):
                        continue
                    ends = np.arange(a+1,end)
                    good = ends[matches(a,ends)]
                    if len(good):
                        sustained.append((a,int(good[-1])))
                for a,b in sorted(set(sustained)):
                    record(label,lo+a,lo+b,net_change_mps=float(speed[b]-speed[a]),
                           nonzero_differences=int(nonzero[b]-nonzero[a]),
                           directional_differences=int(agree[b]-agree[a]),
                           speed_range_mps=[float(speed[a]),float(speed[b])])
        for label, runs, channel, amplitude, deadband in (
            ('alt_fluctuation', height_runs, h, 'min_altitude_range_m', 'altitude_deadband_mps'),
            ('speed_fluctuation', speed_runs, s, 'min_speed_range_mps', 'speed_deadband_mps2'),
        ):
            if label not in required:
                continue
            for a, b in runs:
                wave = v1.detect_wave_channel(signal, [(a,b+1)], channel, label, v1.WAVE[amplitude], v1.WAVE[deadband])
                if wave:
                    record(label, a, b, **wave)
        # Preserve explicit ground state. A missing state never creates an air/ground event.
        ground_runs = list(phase.contiguous((ground == 1) & np.isfinite(s), connected))
        observed(('ground_motion',), ground_runs)
        for a, b in phase.contiguous((ground == 1) & (s >= 2.), connected):
            if a < b:
                record('ground_motion', a, b, speed_range_mps=[float(s[a:b+1].min()), float(s[a:b+1].max())])
        for hit in dataset.leg_motion(signal):
            a, b = map(int, np.searchsorted(t, [hit.start, hit.end]))
            if b < len(t):
                record(hit.subtype or hit.label, a, b, subtype=hit.subtype)
        if 'turn' in required:
            headings = signal.trk
            delta = phase.signed_angle(np.diff(headings))
            rate = np.divide(delta, np.diff(t), out=np.zeros_like(delta), where=np.diff(t)>0)
            turns = list(phase.contiguous(np.isfinite(headings) & (ground != 1), connected))
            for part in turns:
                for turn in phase.turn_events(part, rate, delta, t, phase.CRITERIA):
                    record('turn', *turn.bounds, direction='clockwise' if turn.signed_deg > 0 else 'counterclockwise',
                           signed_angle_deg=turn.signed_deg)
            observed(('turn',), turns)
    added = {key: dict(observed=infer.union_intervals(windows), evaluated=infer.union_intervals(windows), uncertain=[])
             for key, windows in seen.items() if key in required}
    return events, added, legs


def effective_intervals(data):
    checked = intersection_spans(data.get('observed', ()), data.get('evaluated', ()))
    return subtract_intervals(checked, data.get('uncertain', ()))


def subtract_intervals(intervals, excluded):
    pieces = infer.union_intervals(intervals)
    for lo, hi in infer.union_intervals(excluded):
        pieces = [part for a, b in pieces for part in
                  ([(a, b)] if b <= lo or a >= hi else [(a, min(b, lo)), (max(a, hi), b)])
                  if part[0] < part[1]]
    return pieces


@dataclass(frozen=True)
class Witness:
    interval: tuple[float, float]
    leg: str
    ids: tuple
    uncertain: bool = False
    support: tuple | None = None

    @property
    def observed(self):
        return (self.interval,) if self.support is None else self.support

    def clipped(self, interval):
        support = None
        if self.support is not None:
            if interval[0] == interval[1]:
                support = (interval,) if any(a <= interval[0] <= b for a, b in self.observed) else ()
            else:
                support = tuple(intersection_spans(self.observed, [interval]))
        return replace(self, interval=interval, support=support)

    def intersection(self, other):
        lo, hi = max(self.interval[0], other.interval[0]), min(self.interval[1], other.interval[1])
        if self.leg == other.leg and lo <= hi:
            support = None
            if self.support is not None or other.support is not None:
                if lo == hi:
                    if self.clipped((lo, hi)).support == () or other.clipped((lo, hi)).support == ():
                        return None
                    support = ((lo, hi),)
                else:
                    support = tuple(intersection_spans(self.observed, other.observed))
                    if not support:
                        return None
            return Witness((lo, hi), self.leg, tuple(sorted(set(self.ids + other.ids))),
                           self.uncertain or other.uncertain, support)
        return None


@dataclass
class Check:
    verdict: str = 'unknown'
    reason: str = 'no_localized_event'
    candidates: list = field(default_factory=list)
    proof: list = field(default_factory=list)
    evidence: list = field(default_factory=list)
    detail: dict = field(default_factory=dict)


def evidence_ids(witnesses):
    return sorted({identifier for item in witnesses for identifier in item.ids})


def counter(mode, label, scope, ids, reason):
    return dict(kind=mode, weight=WEIGHTS[mode], label=label, scope_s=list(scope),
                evidence_ids=sorted(set(ids)), reason=reason)


def constraint_key(record):
    return record['kind'], record['label'], tuple(record['scope_s']), tuple(record['evidence_ids'])


def deduplicate_proofs(proofs):
    grouped = []
    for proof in sorted(proofs, key=lambda p: (-p['weight'], p['scope_s'][0], -p['scope_s'][1], p['label'])):
        window = proof['scope_s']
        if any(
            proof['kind']==other['kind'] and (
                proof['kind']=='direct' and window==other['scope_s'] and proof['evidence_ids']
                and proof['evidence_ids']==other['evidence_ids']
                or proof['kind']=='absence' and proof['label']==other['label']
                and other['scope_s'][0] <= window[0] <= window[1] <= other['scope_s'][1]
            ) for other in grouped
        ):
            continue
        grouped.append(proof)
    return grouped


def time_of(event):
    transition = event['class'] in TRANSITIONS or event['class'] in ('起飞', '接地')
    if transition:
        for detail in event.get('evidence', ()):
            if 'ground_to_air_bracket_s' in detail:
                lo, hi = infer.normalize_interval(detail['ground_to_air_bracket_s'])
                return min(lo, hi), max(lo, hi)
    lo, hi = infer.normalize_event_bounds(event['start_s'], event['end_s'])
    return min(lo, hi), max(lo, hi)


def event_data(witness, event_map):
    return [part for eid in witness.ids for event in (event_map[eid],) for part in (event, *event.get('evidence', ()))]


def variant_support(event, profile=None, subtype=None, *, counter=False):
    """Use only members that establish the requested qualifier on a merged episode."""
    if profile is None and subtype is None and not counter:
        return infer.event_support(event)
    fragments = event.get('fragments') or [dict(event, observed_spans_s=infer.event_support(event))]
    return infer.union_intervals(span for part in fragments
                                 if (profile is None or (part.get('profile') or 'sustained') == profile)
                                 and (subtype is None or part.get('subtype') == subtype)
                                 for span in (part.get('counter_spans_s', () if part.get('sparse_decoded')
                                                       else part['observed_spans_s'])
                                              if counter else part['observed_spans_s']))


class VerifyGraph:
    def __init__(self, graph, span, events, observability, legs, regions, default_km, height_stages=None, racetrack=None):
        self.graph, self.span, self.legs = graph, (span.start, span.end), legs
        self.regions, self.default_km = regions, default_km
        self.events = {e['event_id']: infer.canonical_event(e) for e in events if e['status'] != 'unknown'}
        self.unavailable_ground = {e['leg_id'] for e in events if e.get('reason') == 'no_air_ground_field'}
        self.by_type = defaultdict(list)
        for event in self.events.values():
            self.by_type[event['class']].append(event)
        self.nodes = {n['id']: n for n in graph['nodes']}
        self.children = defaultdict(list)
        for edge in graph['edges']:
            if edge['relation'] in ('AND', 'OR'):
                self.children[edge['target']].append((edge['relation'], edge['source']))
        self.effective = {label: effective_intervals(data) for label, data in observability.items()}
        self.height_support = None
        if graph.get('height_sequence') and height_stages is not None:
            self.height_support = defaultdict(list)
            for stage in height_stages:
                self.height_support[stage['leg_id'], stage['label']].extend(s['span_s'] for s in stage['supports'])
        self.racetrack = racetrack
        self.results = {}

    def signature(self, key):
        node = self.nodes[key]
        mods = {k: ([{a: b for a,b in item.items() if a not in ('source_span','text')} for item in v] if k == 'numeric' else v)
                for k,v in node['modifiers'].items()}
        return (node['label'], tuple(node['window_s'] or ()), node['negative'], node['min_duration_s'],
                json.dumps(mods, ensure_ascii=False, sort_keys=True),
                tuple(sorted((op, self.signature(child)) for op, child in self.children[key])))

    def scope(self, key, override=None):
        window = self.nodes[key]['window_s'] or self.span
        if override is None:
            return tuple(window)
        return max(window[0], override[0]), min(window[1], override[1])

    def label_for_observation(self, node):
        label, mods = node['label'], node['modifiers']
        if label == 'steady' and mods.get('profile') == 'short_band':
            return 'steady_short'
        if label == 'out_and_back' and mods.get('subtype') == 'parallel':
            return 'parallel_return'
        if label == 'orbit' and mods.get('subtype') == 'referenced_arc':
            return 'fly_around'
        return label

    def inspected(self, key):
        node = self.nodes[key]
        label = self.label_for_observation(node)
        mods = node['modifiers']
        if node['kind'] == 'atom':
            if label in ('runway_pattern', 'near_ground', 'reference_convergence'):
                return []
            spec = mods.get('reference')
            if spec and (spec.get('problem') or (spec.get('region') and spec['region'] not in self.regions)):
                return []
            base = {'steady': 'steady_speed', 'accel': 'acceleration', 'decel': 'deceleration', 'alt_step': 'staircase',
                    'speed_step': 'speed_staircase', 'hold_event': 'altitude_hold',
                    'taxi': 'taxi_or_parked', 'parked': 'taxi_or_parked'}.get(label, label)
            return (infer.union_intervals([*self.effective.get(label, ()), *self.effective.get(base, ())])
                    if base != label else self.effective.get(label, ()))
        if node['label'] in ('return_cruise', 'circuit', 'approach'):
            first = self.children[key][0][1]
            return self.inspected(first)
        parts = [self.inspected(child) for _, child in self.children[key]]
        if not parts:
            return []
        result = parts[0]
        for intervals in parts[1:]:
            result = intersection_spans(result, intervals)
        return result

    def room(self, key):
        """Minimum potentially admissible unobserved slot for this atom or phrase."""
        node = self.nodes[key]
        return max(30., node['min_duration_s']) if node['label'] not in TRANSITIONS else 15.

    def absence(self, key, window, candidates=(), *, timed=False):
        observed = self.inspected(key)
        if window[1] <= window[0] or not observed:
            return None
        coverage = covered_fraction(observed, window)
        if coverage < VERIFICATION_CRITERIA['observation_min_fraction']:
            return None
        if timed:
            if covered_fraction([w.interval for w in candidates], window) >= VERIFICATION_CRITERIA['event_absence_below_fraction']:
                return None
        elif any(b-a >= self.room(key) for a,b in subtract_intervals([window], observed)):
            return None
        if any(w.uncertain for w in candidates):
            return None
        return coverage

    def event_matches(self, node):
        label, mods = node['label'], node['modifiers']
        classes = ('盘旋', '绕飞') if label == 'orbit' and mods.get('subtype') == 'referenced_arc' else (
            infer.EVENT_NAMES.get(label, label),)
        for event in (e for cls in sorted(classes) for e in self.by_type[cls]):
            kind = event['class']
            if event['status'] == 'proxy' and not (kind in ('盘旋', '绕飞') and mods.get('reference')):
                continue
            profile = mods.get('profile', 'sustained') if label == 'steady' else None
            subtype = 'parallel' if label == 'out_and_back' and mods.get('subtype') == 'parallel' else None
            if label == 'racetrack':
                angles = next((d['turn_angles_deg'] for d in event.get('evidence', ()) if 'turn_angles_deg' in d), None)
                if angles and any(not 150 <= abs(angle) <= 210 for angle in angles):
                    continue
            if label == 'orbit' and 'arc_start_s' in event:
                lo, hi = event['arc_start_s'], event['arc_end_s']
                interval = min(lo, hi), max(lo, hi)
            else:
                interval = time_of(event)
            support = (tuple(intersection_spans(variant_support(event, profile, subtype), [interval]))
                       if 'observed_spans_s' in event or profile or subtype else None)
            if self.height_support is not None and label in ('level', 'climb', 'descent'):
                observed = (interval,) if support is None else support
                for stage in self.height_support[event['leg_id'], label]:
                    stage_support = tuple(intersection_spans(observed, [stage]))
                    if stage_support:
                        yield Witness((stage_support[0][0], stage_support[-1][1]), event['leg_id'],
                                      (event['event_id'],), support=stage_support)
                continue
            if support == () and interval[0] == interval[1] and label in TRANSITIONS:
                support = (interval,)
            if support:
                pieces = []
                for lo, hi in support:
                    if not pieces or lo - pieces[-1][-1][1] > event.get('merge_gap_limit_s', MAX_GAP):
                        pieces.append([])
                    pieces[-1].append((lo, hi))
                for spans in pieces:
                    yield Witness((spans[0][0], spans[-1][1]), event['leg_id'], (event['event_id'],),
                                  support=tuple(spans))
            elif support is None:
                yield Witness(interval, event['leg_id'], (event['event_id'],), support=support)

    def sample(self, witness):
        return [p for p in self.legs.get(witness.leg, ()) if any(a <= p.t <= b for a, b in witness.observed)]

    def exclusive(self, node, window, found):
        """Compare same-axis observations within a stated interval only."""
        labels = EXCLUSIVE.get(node['label'], ())
        if not labels or node['modifiers'].get('reference'):
            return []
        alternatives = [e for label in labels for e in self.by_type[infer.EVENT_NAMES[label]]
                        if e['status']=='confirmed']
        references = [(item.leg,item.interval) for item in found if not item.uncertain] or [(None,window)]
        return [e for e in alternatives if any((leg is None or e['leg_id']==leg)
                and bounds[1] > bounds[0]
                and covered_fraction(variant_support(e, profile='sustained' if e['class'] == '匀速' else None,
                                                      counter=True), bounds) >=
                VERIFICATION_CRITERIA['exclusive_overlap_min_fraction']
                for leg,bounds in references)]

    def qualify(self, node, witness):
        """Return separate modifier measurements, leaving unavailable evidence indeterminate."""
        mods = node['modifiers']
        detail = event_data(witness, self.events)
        def get(key):
            return next((item[key] for item in detail if key in item and item[key] is not None), None)

        checks = []
        turn = mods.get('turn_direction')
        if turn:
            actual = get('direction')
            if actual in (None, -1) and get('clockwise') is not None:
                actual = 'clockwise' if get('clockwise') else 'counterclockwise'
            expected = 'clockwise' if turn in ('顺时针', '右转', '右向') else 'counterclockwise'
            checks.append(('turn_direction', actual, actual == expected if actual in ('clockwise','counterclockwise') else None))
        if 'step_direction' in mods:
            actual = get('direction')
            checks.append(('step_direction', actual, actual == mods['step_direction'] if actual in (0, 1) else None))
        if mods.get('reference'):
            spec = mods['reference']
            arc = next((self.events[i] for i in witness.ids if 'center_lat' in self.events[i]), None)
            match = reference_match(arc, spec, self.regions, self.default_km) if arc and 'problem' not in spec else None
            checks.append(('reference', match, match['match'] if match is not None else None))
        if mods.get('closed'):
            pts = self.sample(witness)
            if len(pts) >= 2:
                xyz = infer.scan.unit_xyz([pts[0].lat, pts[-1].lat], [pts[0].lon, pts[-1].lon])
                distance = float(infer.scan.arc_km(np.linalg.norm(xyz[0]-xyz[1])))
                radius, arc = get('radius_km'), get('arc_deg')
                limit = 3. if node['label'] == 'out_and_back' else .5*radius if radius and arc is not None else None
                checks.append(('closed', distance, distance < limit and (arc is None or abs(arc) >= 330) if limit else None))
            else:
                checks.append(('closed', None, None))
        if mods.get('self_crossing'):
            actual = self_crossing(self.sample(witness), get('turn_spans_s'))
            checks.append(('self_crossing', actual, actual))
        if mods.get('periodic'):
            flips = get('change_times_s')
            periods = np.subtract(flips[2:], flips[:-2])[::2].tolist() if flips and len(flips) >= 5 else None
            checks.append(('periodic', periods, max(periods) <= 1.3*min(periods) if periods else None))
        if 'count' in mods:
            n, unit = mods['count']
            arc = get('arc_deg')
            # A single localized circular arc can count complete turns. A racetrack/parallel
            # candidate only certifies one instance, not the total in a longer phase.
            actual = abs(arc)/360 if unit == '圈' and arc is not None else None
            checks.append(('count', actual, abs(actual-float(n)) <= .15 if actual is not None else None))
        if mods.get('heading'):
            actual = get('mean_heading_deg')
            expected = {'向北':0, '向东北':45, '向东':90, '向东南':135, '向南':180, '向西南':225,
                        '向西':270, '向西北':315}.get(mods['heading'].replace('正',''))
            checks.append(('heading', actual, abs(phase.signed_angle(actual-expected)) <= 22.5
                           if actual is not None and expected is not None else None))
        if mods.get('roll_phase'):
            # The adjacent air/ground event and its relative order provide the operational qualifier.
            other = 'takeoff' if mods['roll_phase'] == 'outbound' else 'touchdown'
            candidates = [time_of(e) for e in self.by_type[infer.EVENT_NAMES[other]] if e['leg_id'] == witness.leg]
            adjacent = any(0 <= (a-witness.interval[1] if other == 'takeoff' else witness.interval[0]-b) <= MAX_GAP
                           for a,b in candidates)
            checks.append(('roll_phase', other, True if adjacent else None))
        if mods.get('landing_phase'):
            checks.append(('landing_phase', None, None))
        if mods.get('ground_only'):
            states = {p.ground for p in self.sample(witness)}
            checks.append(('ground_only', sorted(states), False if 0 in states else True if states=={1} else None))
        for number in mods.get('numeric', ()):
            actual = numeric_value(number, witness, self.sample(witness), get)
            checks.append((number['kind'], actual, numeric_match(number, actual)))
        return checks

    def verify(self, key, context=None):
        if (key, context) in self.results:
            return self.results[key, context]
        node = self.nodes[key]
        window = self.scope(key, context)
        found, opposing, details = [], [], []
        child_checks = []
        if node['kind'] == 'atom':
            candidates = list(self.event_matches(node))
        elif node['label'] == 'return_cruise':
            child_checks = [self.verify(child, window) for _,child in self.children[key]]
            candidates = self.return_cruise_candidates(child_checks)
        else:
            children = self.children[key]
            child_checks = [self.verify(child, window) for _, child in children]
            if children[0][0] == 'OR':
                candidates = [w for check in child_checks for w in check.candidates]
            else:
                candidates = child_checks[0].candidates
                for check in child_checks[1:]:
                    candidates = list(dict.fromkeys(w for a,b in product(candidates, check.candidates)
                                                    if (w := a.intersection(b)) is not None))
        explicit = node['window_s'] is not None
        timed = explicit and window[1] > window[0] and node['label'] not in TRANSITIONS
        for item in candidates:
            a,b = item.interval
            if explicit and window[0] == window[1]:
                if not a <= window[0] <= b:
                    continue
            elif b < window[0] or a > window[1]:
                continue
            clipped = item.clipped((max(a,window[0]), min(b,window[1])))
            if clipped.support == ():
                continue
            duration = infer.span_length((item if node['kind']=='atom' else clipped).observed)
            if duration < node['min_duration_s']:
                if timed and clipped.interval[1] > clipped.interval[0]:
                    found.append(replace(clipped, uncertain=True))
                continue
            mods = self.qualify(node, clipped if timed else item)
            if mods:
                details.append(dict(evidence_ids=list(item.ids), measurements=mods))
            if any(ok is False for _,_,ok in mods):
                opposing.append(clipped)
            else:
                found.append(replace(clipped, uncertain=clipped.uncertain or any(ok is None for _,_,ok in mods)))
        positive = [w for w in found if not w.uncertain]
        conflicts = self.exclusive(node,window,found) if timed else []
        if timed and node['modifiers'].get('reference'):
            fraction = max((covered_fraction(w.observed, window) for w in positive), default=0.)
        else:
            fraction = covered_fraction([s for w in positive for s in w.observed], window) if timed else float(bool(positive))
        coverage = covered_fraction(self.inspected(key), window) if window[1] > window[0] else 0.
        check = Check(candidates=found, evidence=evidence_ids(positive),
                      detail=dict(effective_observation=coverage, event_coverage=fraction))
        if details:
            check.detail['modifier_measurements'] = details
        proven_absence = self.absence(key, window, found, timed=timed)
        if conflicts and found:
            check.reason = 'unresolved_positive_and_opposed_evidence'
            check.evidence = sorted(set(check.evidence) | {e['event_id'] for e in conflicts})
            check.candidates = [replace(w, uncertain=True) for w in found]
        elif fraction >= VERIFICATION_CRITERIA['event_support_min_fraction']:
            check.verdict, check.reason = 'supported', 'observed_matching_event'
        elif conflicts and not found:
            check.verdict, check.reason = 'contradicted', 'mutually_exclusive_observed_events'
            check.evidence = sorted({e['event_id'] for e in conflicts})
            check.proof = [counter('direct',node['label'],window,check.evidence,check.reason)]
        elif opposing and not found and (timed and
              covered_fraction([s for w in opposing for s in w.observed], window) >= VERIFICATION_CRITERIA['event_support_min_fraction']
              or proven_absence is not None):
            check.verdict, check.reason = 'contradicted', 'observed_modifier_conflict'
            check.evidence = evidence_ids(opposing)
            check.proof = [counter('direct', node['label'], window, check.evidence, check.reason)]
        elif not found and child_checks and node['label'] != 'return_cruise' and (failed := self.child_conflict(key, child_checks)):
            check.verdict, check.reason = 'contradicted', 'compound_constraint_conflict'
            check.proof = failed
            check.evidence = sorted({eid for proof in failed for eid in proof['evidence_ids']})
        elif (proven_absence is not None and (timed or not found)
              and node['label'] not in ('approach', 'circuit', 'return_cruise')):
            check.verdict, check.reason = 'contradicted', 'event_absent_in_adequately_observed_window'
            check.proof = [counter('absence', node['label'], window, check.evidence, check.reason)]
        elif any(item.uncertain for item in found):
            check.reason = 'modifier_or_child_evidence_missing'
        elif node['label'] in infer.GROUND_ATOMS and self.legs and self.legs.keys() <= self.unavailable_ground:
            check.reason = 'no_air_ground_field'
        elif node['modifiers'].get('reference', {}).get('problem'):
            check.reason = node['modifiers']['reference']['problem']
        elif node['label'] in ('runway_pattern', 'near_ground', 'reference_convergence'):
            check.reason = 'external_runway_or_reference_evidence_missing'
        elif node['label'] == 'racetrack' and self.racetrack is not None and not found:
            check.reason = self.racetrack['reason']
        if node['negative']:
            self.negate(node, window, check)
        elif check.verdict == 'contradicted':
            check.candidates = []
        elif timed and check.verdict == 'unknown':
            check.candidates = [replace(w, uncertain=True) for w in check.candidates]
        self.results[key, context] = check
        return check

    def child_conflict(self, key, checks):
        disjunction = self.children[key][0][0] == 'OR'
        failed = [c for c in checks if c.verdict == 'contradicted']
        if not failed or (disjunction and len(failed) != len(checks)):
            return []
        if not disjunction:
            return [p for c in failed for p in c.proof]
        # Individual disproved branches cannot score independently for an alternative.
        proofs = [p for c in failed for p in c.proof]
        mode = 'absence' if any(p['kind'] == 'absence' for p in proofs) else 'direct'
        return [counter(mode, self.nodes[key]['label'], self.scope(key),
                        [eid for p in proofs for eid in p['evidence_ids']], 'all_alternatives_disproved')]

    def negate(self, node, window, check):
        if check.verdict == 'supported':
            check.verdict, check.reason = 'contradicted', 'observed_event_conflicts_with_negation'
            check.proof = [counter('direct', node['label'], window, check.evidence, check.reason)]
        elif check.verdict == 'contradicted':
            check.verdict, check.reason, check.proof = 'supported', 'event_negation_verified', []
        check.candidates = []

    def return_cruise_candidates(self, checks):
        returning, straight, level, steady = checks
        eligible = [item for a,b,c in product(straight.candidates, level.candidates, steady.candidates)
                    if (pair := a.intersection(b)) is not None and (item := pair.intersection(c)) is not None
                    and infer.span_length(item.observed) >= 60]
        out = []
        for witness in returning.candidates:
            return_event = self.events[witness.ids[0]]
            descriptors = next((d['straights'] for d in event_data(witness, self.events) if 'straights' in d
                                and len(d['straights']) == 2
                                and all(overlap(witness.interval, s['span_s']) > 0 for s in d['straights'])), ())
            if not variant_support(return_event, subtype='parallel') or len(descriptors) != 2:
                out.append(replace(witness, uncertain=True))
                continue
            matches = [[w for w in eligible if w.leg == witness.leg
                        and infer.span_length(intersection_spans(w.observed, [leg['span_s']])) >= 60]
                       for leg in descriptors]
            if all(matches):
                for a,b in product(*matches):
                    if set(a.ids).isdisjoint(b.ids) or a.interval[1] <= b.interval[0]:
                        out.append(replace(witness, ids=tuple(sorted(set(witness.ids+a.ids+b.ids))),
                                           uncertain=witness.uncertain or a.uncertain or b.uncertain))
        return out

    def stages(self, key):
        """Detach subordinate straight portions from separate trajectory stages."""
        found = self.verify(key).candidates
        if self.nodes[key]['label'] not in ('straight', 'flat', 'cruise'):
            return found
        shapes = [event for label in ARC_PARENTS for event in self.by_type[label] if event['status'] != 'proxy']
        min_s = self.nodes[key]['min_duration_s']
        result = []
        for item in found:
            enclosed = [time_of(event) for event in shapes if event['leg_id'] == item.leg]
            for piece in subtract_intervals([item.interval], enclosed):
                witness = item.clipped(tuple(piece))
                if infer.span_length(witness.observed) >= min_s:
                    result.append(witness)
        return result

    def boundary(self, key, which, candidates):
        index = 0 if which == 'FIRST' else 1
        edge = self.span[index]
        region = (edge, min(edge+self.room(key)+MAX_GAP, self.span[1])) if index == 0 else (
            max(edge-self.room(key)-MAX_GAP,self.span[0]), edge)
        fits = [w for w in candidates if abs(w.interval[index]-edge) <= MAX_GAP]
        if any(not w.uncertain for w in fits):
            return Check('supported', 'observed_phase_at_boundary', candidates=fits, evidence=evidence_ids(fits))
        if fits:
            return Check(reason='boundary_candidate_has_unresolved_evidence', candidates=fits)
        prior = self.verify(key)
        if prior.proof:
            return Check('contradicted','boundary_phase_absent',proof=prior.proof,evidence=prior.evidence)
        if not candidates:
            return Check(reason='boundary_phase_unlocalized')
        if self.absence(key, region, [], timed=True) is None:
            return Check(reason='boundary_observation_incomplete')
        anchor = min(candidates, key=lambda w: abs(w.interval[index]-edge))
        ids = evidence_ids([anchor])
        problem = 'phase_occurs_away_from_requested_boundary'
        p = counter('absence', self.nodes[key]['label'], region, ids, problem)
        return Check('contradicted',problem,proof=[p],evidence=ids,detail={'checked_boundary_s':list(region)})

    def order(self, left, right, a, b):
        forward = [(x,y) for x,y in product(a,b) if ordered(x,y)]
        if any(not x.uncertain and not y.uncertain for x,y in forward):
            pair = next((x,y) for x,y in forward if not x.uncertain and not y.uncertain)
            return Check('supported','observed_order',evidence=evidence_ids(pair))
        if forward:
            return Check(reason='ordered_candidates_have_unresolved_evidence')
        for key in (left,right):
            check = self.verify(key)
            if check.proof:
                return Check('contradicted','ordered_endpoint_disproved',proof=check.proof,evidence=check.evidence)
        if a and b and not any(w.uncertain for w in a+b):
            reverse = all(ordered(y,x) for x,y in product(a,b))
            repeating = self.signature(left) == self.signature(right) and all(set(x.ids)&set(y.ids) for x,y in product(a,b))
            relevant_windows = ((self.span[0], max(w.interval[0] for w in b)),
                                (min(w.interval[1] for w in a),self.span[1]))
            ruled_out = all(self.absence(key,self.scope(key,window)) is not None or
                            window[1]-window[0] < self.room(key)
                            for key,window in zip((left,right),relevant_windows,strict=True))
            if ruled_out and (reverse or repeating):
                reason = 'only_reverse_order_among_observed_events' if reverse else 'one_episode_cannot_fill_two_phases'
                ids = evidence_ids(a+b)
                proof = counter('direct', f'{self.nodes[left]["label"]}>{self.nodes[right]["label"]}', self.span, ids, reason)
                return Check('contradicted',reason,proof=[proof],evidence=ids)
        elif bool(a) != bool(b):
            missing, neighbors = (right,a) if a else (left,b)
            possible = ((min(w.interval[1] for w in a),self.span[1]) if a else
                        (self.span[0],max(w.interval[0] for w in b)))
            scope = self.scope(missing,possible)
            coverage = self.absence(missing,scope)
            nested = self.verify(missing).candidates
            if coverage is not None and not nested and not any(w.uncertain for w in neighbors):
                ids = evidence_ids(neighbors)
                reason = 'ordered_endpoint_absent_in_adequately_observed_window'
                proof = counter('absence',self.nodes[missing]['label'],scope,[],reason)
                return Check('contradicted',reason,proof=[proof],evidence=ids,
                             detail={'missing_window_s':list(scope),'effective_observation':coverage})
        return Check(reason='no_resolved_ordered_witness')


def ordered(first, second):
    return (set(first.ids).isdisjoint(second.ids) and first.interval[0] < second.interval[0]
            and first.interval[1] <= second.interval[0])


def chain_candidates(keys, by_stage, contiguous=False):
    """Find one coherent path. Two pairwise witnesses may disagree on their middle stage."""
    paths = [(w,) for w in by_stage[keys[0]] if not w.uncertain]
    for key in keys[1:]:
        updated = {}
        for path,w in product(paths,by_stage[key]):
            prev = path[-1]
            if w.uncertain or not ordered(prev,w) or any(set(w.ids)&set(old.ids) for old in path[:-1]):
                continue
            if contiguous and (prev.leg != w.leg or w.interval[0]-prev.interval[1] > MAX_GAP):
                continue
            # Retain alternatives with different evidence histories, even if the last event agrees.
            next_path = (*path,w)
            updated.setdefault((w,frozenset(evidence_ids(next_path))),next_path)
        paths = list(updated.values())
        if not paths:
            break
    return next(iter(paths),None)


CLIPPABLE_PHASES = frozenset(('accel', 'decel', 'steady', 'level', 'hold_event', 'climb', 'descent',
                              'straight', 'flat', 'cruise'))
REPRESENTATIVE_LIMIT = 2


def representative_events(events, limit, anchor_classes=()):
    """Rank by duration and confidence, preserving distinct positions around direct anchors."""
    groups, shaped = defaultdict(list), defaultdict(list)
    for event in events:
        groups[event['class']].append(event)
        if event['class'] in ARC_PARENTS and event['status'] != 'proxy':
            shaped[event['leg_id']].append(time_of(event))

    support = {}
    for event in events:
        spans = infer.event_support(event)
        if not spans and event['class'] in ('起飞', '接地'):
            start, end = time_of(event)
            if start == end:
                spans = [(start, end)]
        if event['class'] == '直线':
            usable = subtract_intervals([time_of(event)], shaped[event['leg_id']])
            measured = []
            for interval in usable:
                actual = intersection_spans(spans, [interval])
                if infer.span_length(actual) >= phrase.DURATION['straight']:
                    measured.extend(actual)
            spans = measured
        support[event['event_id']] = spans

    def rank(event):
        confidence = event.get('confidence')
        return (-infer.span_length(support[event['event_id']]),
                -(confidence if confidence is not None else -1.), event['start_s'], event['event_id'])

    anchors = []
    for label in sorted(anchor_classes):
        direct = []
        for event in groups[label]:
            if event['status'] != 'confirmed' or event.get('sparse_decoded'):
                continue
            fragments = event.get('fragments') or [dict(event, observed_spans_s=infer.event_support(event))]
            observed = infer.union_intervals(
                span for piece in fragments if piece.get('source') != 'gapfill'
                for span in piece['observed_spans_s'])
            if observed:
                direct.append((label, event['leg_id'], observed[0][0], observed[-1][1]))
        if len(direct) == 1:
            anchors.extend(direct)

    def position(event):
        measured = support[event['event_id']]
        lo_event, hi_event = (measured[0][0], measured[-1][1]) if measured else time_of(event)
        return tuple(-1 if hi_event <= lo else 1 if lo_event >= hi else 0
                     for label, leg, lo, hi in anchors if label != event['class'] and leg == event['leg_id'])

    result = {}
    for label, candidates in sorted(groups.items()):
        if not candidates:
            continue
        ranked = sorted((e for e in candidates if support[e['event_id']]), key=rank)
        if len(ranked) > limit > 1:
            first = ranked[0]
            rest = sorted(ranked[1:], key=lambda e: position(e) == position(first))
            ranked = [first, *rest]
        result[label] = [e['event_id'] for e in ranked[:limit]]
    return result


def allocated_chain(verifier, keys, by_stage, contiguous, boundaries):
    """Find a chain using chronological, observed cuts through partially overlapping phases."""
    times = {leg: np.asarray([p.t for p in points]) for leg, points in verifier.legs.items()}
    stages = [sorted((w for w in by_stage[key] if not w.uncertain),
                     key=lambda w: (w.interval[1], w.interval[0], w.ids)) for key in keys]

    def trim(witness, interval, key):
        if interval != witness.interval:
            node = verifier.nodes[key]
            modifiers = node['modifiers']
            if (node['label'] not in CLIPPABLE_PHASES or modifiers.keys() - {'profile', 'numeric'}
                    or any(n['kind'] not in ('duration', 'speed', 'height') for n in modifiers.get('numeric', ()))):
                return None
            clipped = witness.clipped(interval)
            support = clipped.observed
            duration = infer.span_length(support)
            if duration <= 0 or duration < node['min_duration_s']:
                return None
            if node['window_s']:
                lo, hi = node['window_s']
                if lo == hi and not any(a <= lo <= b for a, b in support):
                    return None
                if lo < hi and covered_fraction(support, (lo, hi)) < VERIFICATION_CRITERIA['event_support_min_fraction']:
                    return None
            clipped = clipped.clipped((support[0][0], support[-1][1]))
            if any(ok is not True for _, _, ok in verifier.qualify(node, clipped)):
                return None
            witness = clipped
        for edge in boundaries.get(key, ()):
            idx = 0 if edge == 'FIRST' else 1
            if abs(witness.interval[idx] - verifier.span[idx]) > MAX_GAP:
                return None
        return witness

    def cuts(left, right):
        a, b = left.interval
        c, d = right.interval
        if b <= c and a < c:
            yield b, c
        elif left.leg == right.leg and a < c < b < d:
            # Two distinct phases must each have some evidence outside the overlap.
            if not any(x < c for x, _ in left.observed) or not any(y > b for _, y in right.observed):
                return
            samples = times.get(left.leg, np.empty(0))
            i, j = np.searchsorted(samples, [c, b])
            for cut in sorted({c, b, *samples[i:j]}):
                yield float(cut), float(cut)

    def walk(index, current, path, used):
        if index + 1 == len(keys):
            tail = trim(current, current.interval, keys[index])
            if tail is not None:
                return (*path, tail)
            return None
        for following in stages[index + 1]:
            if used.intersection(following.ids) or (contiguous and current.leg != following.leg):
                continue
            for end, start in cuts(current, following):
                left = trim(current, (current.interval[0], end), keys[index])
                right = trim(following, (start, following.interval[1]), keys[index + 1])
                if left is None or right is None or not ordered(left, right):
                    continue
                if contiguous and right.interval[0] - left.interval[1] > MAX_GAP:
                    continue
                result = walk(index + 1, right, (*path, left), used.union(right.ids))
                if result is not None:
                    return result
        return None

    for first in stages[0]:
        path = walk(0, first, (), frozenset(first.ids))
        if path is not None:
            return path
    return None


def order_evidence(witness):
    return dict(span_s=witness.interval, observed_spans_s=witness.observed, event_ids=witness.ids, leg_id=witness.leg)


def order_diagnostic(left, right):
    left = [w for w in left if not w.uncertain]
    right = [w for w in right if not w.uncertain]
    pairs = [(a, b) for a, b in product(left, right) if set(a.ids).isdisjoint(b.ids)]
    chronological = sum(a.interval[0] < b.interval[0] for a, b in pairs)
    if not left or not right:
        problem = 'stage_witness_missing'
    elif not pairs:
        problem = 'distinct_episode_missing'
    elif not chronological:
        problem = 'no_increasing_stage_starts'
    else:
        problem = 'no_complete_nonoverlapping_chain'
    same_leg = [(a, b) for a, b in pairs if a.leg == b.leg]
    return dict(left_candidates=[order_evidence(w) for w in left],
                right_candidates=[order_evidence(w) for w in right],
                max_overlap_s=max((overlap(a.interval, b.interval) for a, b in same_leg), default=0.),
                max_observed_overlap_s=max((infer.span_length(intersection_spans(a.observed, b.observed))
                                            for a, b in same_leg), default=0.),
                chronological_pairs=chronological, allocation_blocker=problem)


def render_check(base, check, signature, witnesses=False):
    value = dict(base, verdict=check.verdict, reason=check.reason, evidence_ids=check.evidence,
                 counterevidence=check.proof, **check.detail, canonical=signature)
    if witnesses:
        value['witnesses'] = [dict(span_s=w.interval, leg_id=w.leg, evidence_ids=list(w.ids),
                                   uncertain=w.uncertain) for w in check.candidates]
    return value


def verify_option(text, start, span, events, regions, default_km, observability=None, legs=None, stem='', graph=None,
                  *, resolve_overlap=False, height_stages=None, racetrack=None, representatives=None):
    graph = graph if graph is not None else phrase.parse_option(text,start,span,stem)
    verifier = VerifyGraph(graph,span,events,observability or {},legs or {},regions,default_km,
                           height_stages=height_stages, racetrack=racetrack)
    roots = graph['roots']
    assertions = [render_check(dict(n, kind='event' if n['kind']=='atom' else 'formula'),verifier.verify(n['id']),
                               verifier.signature(n['id']),True) for n in graph['nodes']]
    nodes = {a['id']:a for a in assertions}
    all_order = [edge for edge in graph['edges'] if edge['relation']=='BEFORE']
    stage_events = {key:verifier.stages(key) for key in roots}
    boundaries = defaultdict(set)
    for item in [e for e in graph['edges'] if e['relation'] in ('FIRST','LAST')]:
        key = item['source']
        status = verifier.boundary(key,item['relation'],stage_events[key])
        assertions.append(render_check(dict(item,kind='order'),status,(item['relation'],verifier.signature(key))))
        if status.verdict == 'supported':
            stage_events[key] = status.candidates
            boundaries[key].add(item['relation'])
    chain_events = stage_events
    if representatives is not None:
        allowed = {eid for identifiers in representatives.values() for eid in identifiers}
        chain_events = {key: [w for w in witnesses if allowed.issuperset(w.ids)]
                        for key, witnesses in stage_events.items()}
    for group in order_groups(all_order):
        keys = [group[0]['source'], *(e['target'] for e in group)]
        path = chain_candidates(keys,chain_events, graph['complete'])
        allocated = resolve_overlap and path is None
        if allocated:
            path = allocated_chain(verifier, keys, chain_events, graph['complete'], boundaries)
        checks = [verifier.order(a,b,stage_events[a],stage_events[b]) for a,b in zip(keys,keys[1:])]
        for i,(edge,check) in enumerate(zip(group,checks,strict=True)):
            if path:
                pair = path[i:i+2]
                reason = 'observed_nonoverlapping_allocation' if allocated else 'observed_coherent_stage_chain'
                check = Check('supported', reason, evidence=evidence_ids(pair),
                              detail=dict(allocated_pair=[order_evidence(w) for w in pair]) if resolve_overlap else {})
            elif check.verdict == 'supported':
                check = Check(reason='no_coherent_multistage_chain')
            a,b = edge['source'],edge['target']
            if resolve_overlap and check.verdict == 'unknown':
                check.detail.update(order_diagnostic(stage_events[a], stage_events[b]))
                if representatives is not None:
                    check.detail['left_representative_ids'] = evidence_ids(chain_events[a])
                    check.detail['right_representative_ids'] = evidence_ids(chain_events[b])
            assertions.append(render_check(dict(edge,kind='order'),check,
                                          ('BEFORE',verifier.signature(a),verifier.signature(b))))
    assertions.extend(dict(error,verdict='unparsed',evidence_ids=[],counterevidence=[]) for error in graph['unparsed'])
    scored = [nodes[key] for key in roots] + [a for a in assertions if a['kind']=='order']
    counts = Counter(a['verdict'] for a in assertions)
    return dict(text=text, graph=graph, assertions=assertions, scored_assertion_ids=[a['id'] for a in scored],
                supports=counts['supported'], contradictions=counts['contradicted'], unknown=counts['unknown'],
                unparsed=counts['unparsed'], coverage=(counts['supported']+counts['contradicted'])/len(assertions) if assertions else 0.)


def order_groups(edges):
    group = []
    for edge in edges:
        if group and group[-1]['target'] != edge['source']:
            yield group
            group = []
        group.append(edge)
    if group:
        yield group


def assign_scores(options):
    """Count shared forms once and propagate an underlying counterexample through the graph once."""
    mandatory = [{a['canonical']:a for a in option['assertions'] if a.get('id') in option['scored_assertion_ids']}
                 for option in options.values()]
    common = set.intersection(*(set(m) for m in mandatory)) if mandatory else set()
    shared = {}
    for key in sorted(common, key=repr):
        rows = [m[key] for m in mandatory]
        if all(a['verdict'] == 'contradicted' for a in rows):
            keys = set.intersection(*({constraint_key(p) for p in a['counterevidence']} for a in rows))
            shared.update((constraint_key(p),p) for p in rows[0]['counterevidence'] if constraint_key(p) in keys)
    shared_proofs = deduplicate_proofs(shared.values())
    base = sum(p['weight'] for p in shared_proofs)
    for option,forms in zip(options.values(),mandatory,strict=True):
        proofs = {constraint_key(p):p for a in forms.values() if a['verdict']=='contradicted' for p in a['counterevidence']}
        counted = deduplicate_proofs([*shared_proofs, *(p for key,p in proofs.items() if key not in shared)])
        option.update(score=sum(p['weight'] for p in counted),shared_score=base,counterevidence=counted)


def fully_verified(option):
    return bool(option['supports'] and not (option['unknown'] or option['contradictions'] or option['unparsed']))


def decision(options, diagnostic):
    assign_scores(options)
    minimum = min(option['score'] for option in options.values())
    best = [key for key,option in options.items() if option['score']==minimum]
    fully_verified_best = [key for key in best if fully_verified(options[key])]
    strict_unique = len(best)==1 and minimum==VERIFICATION_CRITERIA['unique_max_score']
    tiebreak = (minimum==VERIFICATION_CRITERIA['unique_max_score'] and len(best)>1
                and len(fully_verified_best)==1
                and all(options[key]['unknown']>0 for key in best if key!=fully_verified_best[0]))
    chosen = best[0] if strict_unique else fully_verified_best[0] if tiebreak else None
    parsed = any(option['graph']['roots'] for option in options.values())
    if chosen is not None:
        reason = 'geometry_only_diagnostic' if diagnostic else None
    elif not parsed:
        reason = 'unparseable'
    elif len(best)==len(options) and minimum==0:
        reason = 'all_tied_zero_contradictions'
    elif len(best)!=1:
        reason = 'minimum_contradictions_tie'
    else:
        reason = 'all_options_conflict'
    winner = options[chosen] if chosen is not None else None
    return dict(minimum_score=minimum,least_contradictions=best, selected_option=chosen if reason is None else None,
                unique_decidable=reason is None, observed_evidence_candidate=chosen,
                tiebreak_reason='fully_verified_unique' if tiebreak else None,
                fully_verified_minimum_options=fully_verified_best,
                winner_unresolved=winner['unknown']+winner['unparsed'] if winner is not None else None,
                round011_full_evidence_unique=bool(strict_unique and winner and winner['coverage']==1 and winner['supports']),
                refusal_reason=reason,all_zero_contradictions=minimum==0 and len(best)==len(options))


def self_crossing(points, turn_spans):
    if len(points) < 4 or not turn_spans or len(turn_spans) != 2:
        return None
    series = [[p for p in points if a <= p.t <= b] for a,b in turn_spans]
    if min(map(len, series)) < 2:
        return None
    vectors = [np.asarray([(p.lon, p.lat) for p in leg]) for leg in series]
    # A strict intersection of nonadjacent observed edges certifies a crossover.
    def cross(a, b, c):
        return (b[0]-a[0])*(c[1]-a[1]) - (b[1]-a[1])*(c[0]-a[0])
    return next((True for a,b in zip(vectors[0], vectors[0][1:])
                 for c,d in zip(vectors[1], vectors[1][1:])
                 if cross(a,b,c)*cross(a,b,d) < 0 and cross(c,d,a)*cross(c,d,b) < 0), None)


def numeric_value(number, witness, pts, fields):
    kind, measure = number['kind'], number['measure']
    if kind == 'duration':
        return [witness.interval[1]-witness.interval[0]]
    if kind == 'turn_angle':
        value = fields('signed_angle_deg')
        if value is None:
            value = fields('arc_deg')
        return [abs(value)] if value is not None else None
    parameter = {'radius': 'radius_km', 'heading': 'mean_heading_deg', 'height_rate': 'mean_vertical_rate_mps',
                 'distance': 'endpoint_displacement_m'}.get(kind)
    if parameter:
        value = fields(parameter)
        return [float(value)*(1000 if kind == 'radius' else 1)] if value is not None else None
    if kind not in ('speed','height') or not pts:
        return None
    values = [p.gs if kind == 'speed' else p.alt for p in pts]
    if any(value is None for value in values) or (kind == 'height' and len({p.flags & 8 for p in pts}) > 1):
        return None
    if max((b.t-a.t for a,b in zip(pts, pts[1:])), default=0) > MAX_GAP:
        return None
    if measure == 'range':
        return [min(values), max(values)]
    if measure == 'endpoints':
        return [values[0], values[-1]]
    if measure in ('first', 'last', 'change'):
        return [values[0] if measure == 'first' else values[-1] if measure == 'last' else abs(values[-1]-values[0])]
    if number['bound'] == 'maximum':
        return [max(values)]
    if number['bound'] == 'minimum':
        return [min(values)]
    return [float(median(values))]


def numeric_match(number, actual):
    expected = number['values']
    if actual is None or len(actual) != len(expected):
        return None
    limits = [max(0.5, .05*abs(x)) if number['approximate'] else 0.5 for x in expected]
    if number['bound'] == 'band':
        lo,hi = sorted(expected)
        return actual[0] >= lo-limits[0] and actual[-1] <= hi+limits[-1]
    if number['bound'] == 'minimum':
        return actual[0] >= expected[0]-limits[0]
    if number['bound'] == 'maximum':
        return actual[0] <= expected[0]+limits[0]
    differences = [phase.signed_angle(a-b) if number['kind']=='heading' else a-b for a,b in zip(actual,expected)]
    return all(abs(delta)<=limit for delta,limit in zip(differences,limits,strict=True))


def racetrack_diagnostic(legs, events, criteria):
    raw, total = {}, Counter()
    for leg, points in legs.items():
        audit = {}
        phase.detect(points, criteria, racetrack_audit=audit)
        if audit:
            raw[leg] = audit
            total.update(audit['stage_counts'])
    sequence = [
        dict(event_id=e['event_id'], leg_id=e['leg_id'], label=e['class'], span_s=time_of(e),
             signed_angle_deg=e.get('signed_angle_deg', e.get('signed_turn_deg')),
             arc_deg=e.get('arc_deg'), source=e['source'])
        for e in events if e['class'] in ('转弯', '直线', '跑道形')]
    localized = [e['event_id'] for e in events if e['class'] == '跑道形']
    if localized and total['shapes_with_half_circle_angles']:
        reason = 'racetrack_geometry_present'
    elif total['raw_shapes']:
        reason = ('racetrack_not_retained' if total['shapes_with_half_circle_angles']
                  else 'racetrack_turn_angles_outside_half_circle')
    elif not total['adjacent_turn_pairs']:
        reason = 'racetrack_insufficient_continuous_turns'
    elif not total['same_direction_pairs']:
        reason = 'racetrack_turn_directions_conflict'
    elif not total['combinations_with_two_straights']:
        reason = 'racetrack_straight_leg_missing_or_disconnected'
    elif not total['combinations_with_parallel_axes']:
        reason = 'racetrack_parallel_legs_unconfirmed'
    else:
        reason = 'racetrack_duration_insufficient'
    return dict(status='localized' if reason == 'racetrack_geometry_present' else 'unknown',
                reason=reason, stage_counts=dict(total), by_leg=raw, localized_event_ids=localized, event_sequence=sequence)


def verify_question(item, checkpoint, args, archived=None, score_archive=None):
    """Compare the options against live inference or an explicitly archived event table."""
    identifier = item['样本编号']
    start, points, span = track_input(item)
    regions = question_regions(item)
    try:
        stem, options = split_options(item['文本指令'])
    except ValueError:
        stem = item['文本指令']
        options = {key: '' for key in 'ABCD'}
    standard = {k: phrase.parse_option(t, start, span, stem, height_staging=False) for k, t in options.items()}
    height_on = args.phase_chain == 'gapfill'
    graphs = {k: phrase.parse_option(t, start, span, stem) for k, t in options.items()} if height_on else standard
    atoms = [n for g in graphs.values() for n in g['nodes'] if n['kind']=='atom']
    direct_atoms = [n for g in standard.values() for n in g['nodes'] if n['kind'] == 'atom']
    needed = {n['label'] for n in direct_atoms} | {label for n in direct_atoms for label in EXCLUSIVE.get(n['label'], ())}
    needed.update('steady_short' for n in direct_atoms if n['modifiers'].get('profile') == 'short_band')
    phase_results, atom_observability, legs = local_phase_evidence(
        identifier, points, needed if args.phase_events and archived is None else set())
    v3 = archived is not None or (checkpoint is not None and len(checkpoint[2]) == len(dataset.ATOMS))
    if archived is None:
        result = infer.timeline(identifier, start.timestamp(), points, checkpoint, args, None, [], None,
                                measurement_events=phase_results if v3 else ())
    else:
        result = replay_timeline(archived, args, legs, score_archive)
    source = result['events'] if v3 else sorted(result['events'] + [infer.canonical_event(e) for e in phase_results],
                                                key=lambda e: (e['start_s'], e['end_s'], e['class'], e['event_id']))
    result['timeline']['event_ids'] = [event['event_id'] for event in source]
    usable = [event for event in source if event['boundary_status'] != 'window_only'
              and event['status'] in ('confirmed', 'proxy', 'diagnostic')]
    anchor_classes = {infer.EVENT_NAMES[n['label']] for n in atoms if n['label'] in infer.EVENT_NAMES}
    representatives = representative_events(usable, REPRESENTATIVE_LIMIT, anchor_classes) if v3 else None
    if v3:
        result['timeline']['chain_representative_ids'] = representatives
    observability = result['timeline']['class_observability'] | atom_observability
    result['timeline']['class_observability'] = observability
    evidence = usable + [e for e in source if e.get('reason') == 'no_air_ground_field']
    racetrack = None
    if args.phase_events and any(node['label'] == 'racetrack' for node in atoms):
        racetrack = racetrack_diagnostic(legs, usable, getattr(args, 'phase_criteria', None))
        result['timeline']['racetrack_diagnostic'] = racetrack
    options = {key: verify_option(text, start, span, evidence, regions, args.reference_max_km, observability, legs,
                                  stem, graphs[key], resolve_overlap=v3,
                                  height_stages=result['timeline'].get('height_stages'), racetrack=racetrack,
                                  representatives=representatives)
               for key, text in options.items()}
    counts = Counter(event['class'] for event in usable)
    if v3:
        result['timeline']['speed_funnel'] = speed_funnel(result['timeline'].get('window_audit'), usable, options,
                                                         result['timeline']['model_windows'],
                                                         result['timeline'].get('sparse_window_groups'))
    return dict(case_id=identifier, stem=stem, observation_count=len(points), observed_span_s=[span.start, span.end],
                timeline=dict(result['timeline'], raw_events=len(source), localized_events=len(usable),
                              localized_by_class=dict(counts), additional_measurement_events=len(phase_results),
                              baseline_localized_events=sum(e['boundary_status'] != 'window_only' for e in result['events']),
                              model_unlocalized_arcs=len(result.get('unlocalized_arc_windows', ()))),
                events=source, options=options, **decision(options, checkpoint is None and archived is None))


def regional_diagnostic(question, kind, checkpoint, args):
    """Audit scoped observations and retain the model timeline for later evidence binding."""
    audit = audit_question(question, comparisons={})
    if audit['kind'] != kind:
        raise ValueError(f'Region kind differs from P9 roster: {audit["kind"]} != {kind}')
    observations = question.trajectory.observations
    result = None
    if checkpoint is not None:
        points = []
        for i, p in enumerate(observations):
            fields = dict(t=p.offset_seconds, lat=p.latitude, lon=p.longitude,
                          alt=p.altitude_m, gs=p.speed_mps, trk=p.heading_degrees)
            points.append(infer.parse_track_point({k: float(v) if v is not None else None
                                                   for k, v in fields.items()}, i))
        result = infer.timeline(question.identifier, question.trajectory.start_time.timestamp(), points,
                                checkpoint, args, None, [], None)
    _, choices = split_options(question.instruction)
    options = {}
    for opt in audit['options']:
        records = []
        for assertion in opt['assertions']:
            record = dict(assertion)
            verdict = record.pop('status')
            if record['kind'] in ('unparsed', 'rule_clause', 'region_clause'):
                verdict = 'unparsed'
            record.update(verdict=verdict)
            records.append(record)
        options[opt['option']] = dict(text=choices[opt['option']], assertions=records)

    def encode_decimal(value):
        if isinstance(value, Decimal):
            return str(value)
        raise TypeError(f'Unexpected regional evidence type: {type(value).__name__}')

    unanswered = [record for option in options.values() for record in option['assertions']
                  if record['verdict'] in ('unknown', 'unparsed')]
    gaps = ['region_scope_unbound']
    if any(record['verdict'] == 'unparsed' for record in unanswered):
        gaps.append('unparsed_assertion')
    if kind == 'region_event' and any(record['verdict'] == 'unknown' for record in unanswered):
        gaps.append('insufficient_boundary_observation')
    return dict(case_id=question.identifier, kind=kind, evidence_mode='scoped_observation_diagnostic',
                observation_count=len(observations), unique_decidable=None,
                refusal_reason='region_evidence_not_bound_to_p31_assertions',
                failure_modes=gaps, options=json.loads(json.dumps(options, default=encode_decimal)), model_evidence=result)


def joined_window_scores(base, donor):
    """Attach saved checkpoint probabilities only to identical real window executions."""
    def key(w):
        return w['leg_id'], w['scale'], w['window_start_s']

    indexed = {key(w): w for w in donor}
    fields = ('observed_start_s', 'observed_end_s', 'points', 'short_context', 'eligible_atoms',
              'triggered_atoms', 'localized_events', 'localization_failures')
    if len(indexed) != len(donor) or len({key(w) for w in base}) != len(base) or {key(w) for w in base} != indexed.keys():
        raise ValueError('Replay score archive does not contain the same distinct windows')
    rows = []
    for row in base:
        supplement = indexed[key(row)]
        if any(row[field] != supplement[field] for field in fields):
            raise ValueError(f'Replay score archive disagrees at window {key(row)}')
        scores = supplement.get('triggered_probabilities', {})
        if set(scores) != set(row['triggered_atoms']) or any(not isfinite(p) or not 0 <= p <= 1 for p in scores.values()):
            raise ValueError(f'Replay score archive has missing or invalid probabilities at {key(row)}')
        rows.append(dict(row, triggered_probabilities=scores))
    return rows


def replay_timeline(archived, args, legs, score_archive=None):
    timeline = dict(archived['timeline'])
    old_config = timeline.get('window_config') or ('A' if 'v3_window_criteria' in timeline else 'B')
    if timeline.get('checkpoint_schema') != dataset.VERSION_V3 or old_config != args.window_config:
        raise ValueError(f'Archive does not match v3 window config {args.window_config}')
    if timeline.get('height_stages') or any(e.get('sparse_decoded') or e['source'] == 'gapfill'
                                            for e in archived['events']):
        raise ValueError('Controlled replay requires baseline events before sparse or height supplements')
    candidates = [infer.canonical_event(e) for e in archived['events'] if e['boundary_status'] != 'window_only'
                  and e['status'] in ('confirmed', 'proxy', 'diagnostic')]
    if score_archive is not None:
        score_timeline = score_archive['timeline']
        for field in ('model_windows', 'v3_window_criteria', 'v3_decode_criteria'):
            if timeline.get(field) != score_timeline.get(field):
                raise ValueError(f'Replay score archive differs in {field}')
        timeline['window_audit'] = joined_window_scores(timeline['window_audit'], score_timeline['window_audit'])
    signals = {leg: infer.v1.Signals(points) for leg, points in legs.items()}
    candidates, supplements = infer.v3_supplements(
        legs, signals, candidates, [w for w in timeline.get('window_audit', ()) if w['leg_id'] in signals],
        sparse_fallback=args.sparse_fallback, phase_chain=args.phase_chain)
    merged = infer.merge_v3_events(candidates, {leg: infer.median_gap(points) for leg, points in legs.items()})
    timeline.update(window_config=args.window_config, candidate_event_count=len(candidates),
                    merge_criteria=infer.V3_MERGE_CRITERIA, event_sources=dict(Counter(e['source'] for e in merged)),
                    dedup_counts=dict(before=len(candidates), after=len(merged), after_refit=None,
                                      unresolved_refits=None), **supplements)
    return dict(timeline=timeline, events=merged + list(infer.unknown_ground_events(legs)))


def evidence_examples(rows):
    """Extract three reproducible option-to-event witness chains where available."""
    def rank(row):
        options = row['options'].values()
        signatures = {item for option in options for assertion in option['assertions'] for item in assertion['evidence_ids']}
        contrast = max(option['supports'] for option in options) - min(option['supports'] for option in options)
        ordered = sum(assertion['verdict'] != 'unknown' for option in options for assertion in option['assertions']
                      if assertion['kind'] == 'order')
        narrowed = len(options) - len(row['least_contradictions'])
        return bool(row['observed_evidence_candidate']), narrowed, ordered, bool(signatures), contrast, len(signatures)

    examples = []
    for row in sorted((r for r in rows if r['observed_evidence_candidate']), key=rank, reverse=True)[:3]:
        options = {key: dict(supports=option['supports'], score=option['score'], contradictions=option['contradictions'],
                             coverage=option['coverage'], text=option['text'], graph=option['graph'],
                             counterevidence=option['counterevidence'], assertions=option['assertions'])
                   for key, option in row['options'].items()}
        used = {event_id for option in options.values() for assertion in option['assertions'] for event_id in assertion['evidence_ids']}
        examples.append(dict(case_id=row['case_id'], events=[event for event in row['events'] if event['event_id'] in used],
                             options=options, refusal_reason=row['refusal_reason'], least_contradictions=row['least_contradictions'],
                             observed_evidence_candidate=row['observed_evidence_candidate']))
    return examples


def trigger_rates(windows):
    evaluated, triggered = Counter(), Counter()
    for window in windows:
        scale = window['scale']
        evaluated.update((scale, atom) for atom in window['eligible_atoms'])
        triggered.update((scale, atom) for atom in window['triggered_atoms'])
    return {scale: {atom: dict(eligible_windows=evaluated[scale, atom], threshold_windows=triggered[scale, atom],
                               rate=triggered[scale, atom] / evaluated[scale, atom] if evaluated[scale, atom] else None)
                    for atom in atoms} for scale, atoms in dataset.V3_SCALES.items()}


def speed_funnel(windows, events, options, window_counts=None, sparse_groups=None):
    """Report each stage separately. The stage2 question file supplies no window truth labels."""
    result = {}
    for scale in ('short', 'mid'):
        rows = [row for row in windows or () if row['scale'] == scale]
        result[scale] = {}
        for atom in ('accel', 'decel'):
            retained = {event['event_id'] for event in events if event['class'] == infer.EVENT_NAMES[atom]
                        and any(e.get('atom') == atom and e.get('scale') == scale for e in event['evidence'])}
            labels = [row['geometry_proxy_labels'].get(atom) for row in rows]
            assertions = [a for opt in options.values() for a in opt['assertions'] if a['verdict'] == 'supported'
                          and retained.intersection(a['evidence_ids'])]
            groups = [g for g in sparse_groups or () if g['scale'] == scale and g['atom'] == atom]
            result[scale][atom] = dict(total_windows=(window_counts or {}).get(scale, len(rows)),
                                       valid_label_windows=None, positive_label_windows=None,
                                       label_status='no_official_window_labels',
                                       proxy_valid_label_windows=sum(label is not None for label in labels) if windows is not None else None,
                                       proxy_positive_label_windows=labels.count(1) if windows is not None else None,
                                       threshold_windows=sum(atom in row['triggered_atoms'] for row in rows) if windows is not None else None,
                                       localized_events=sum(row['localized_events'].get(atom, 0) for row in rows) if windows is not None else None,
                                       table_events=len(retained),
                                       supported_assertions=sum(a.get('label') == atom for a in assertions),
                                       supported_order_assertions=sum(a['kind'] == 'order' for a in assertions),
                                       sparse_candidate_counts=dict(Counter(g['reason'] for g in groups))
                                       if sparse_groups is not None else None,
                                       sparse_table_events=sum(e['event_id'] in retained and any(
                                           p.get('sparse_decoded') and p.get('atom') == atom and p.get('scale') == scale
                                           for p in e['evidence']) for e in events),
                                       localization_failures=dict(Counter(row['localization_failures'][atom]
                                                                           for row in rows
                                                                           if atom in row['localization_failures']))
                                       if windows is not None else None)
    return result


def summarize(rows, diagnostic, errors):
    """Count assertion coverage and refusals without a correctness metric."""
    options = [option for row in rows for option in row['options'].values()]
    statuses = Counter(assertion['verdict'] for opt in options for assertion in opt['assertions'])
    order = Counter(assertion['verdict'] for opt in options for assertion in opt['assertions'] if assertion['kind'] == 'order')
    missing_behaviors = Counter(assertion['label'] for opt in options for assertion in opt['assertions']
                               if assertion['kind'] in ('event','formula') and assertion['verdict']=='unknown')
    unparsed_terms = Counter(assertion['text'] for opt in options for assertion in opt['assertions']
                             if assertion['verdict']=='unparsed')
    total = sum(statuses.values())
    event_counts = [row['timeline']['localized_events'] for row in rows]
    candidate_counts = [row['timeline']['candidate_event_count'] for row in rows]
    result = dict(completed_questions=len(rows), failed_questions=len(errors),
                unique_decidable=None if diagnostic else sum(row['unique_decidable'] for row in rows),
                unique_decidable_fraction=None if diagnostic or not rows else sum(row['unique_decidable'] for row in rows) / len(rows),
                observed_evidence_unique=sum(row['observed_evidence_candidate'] is not None for row in rows),
                round011_full_evidence_unique=sum(row['round011_full_evidence_unique'] for row in rows),
                uniquely_ranked_minimum=sum(len(row['least_contradictions']) == 1 for row in rows),
                strict_zero_score_unique=sum(len(row['least_contradictions'])==1 and row['minimum_score']==0 for row in rows),
                tiebreak_counts=dict(Counter(row['tiebreak_reason'] for row in rows if row['tiebreak_reason'])),
                all_zero_contradictions=sum(row['all_zero_contradictions'] for row in rows),
                unparseable_questions=sum(row['refusal_reason'] == 'unparseable' for row in rows),
                questions_with_unparsed_assertions=sum(any(opt['unparsed'] for opt in row['options'].values()) for row in rows),
                questions_with_localized_events=sum(bool(row['timeline']['localized_events']) for row in rows),
                questions_with_supported_assertions=sum(any(opt['supports'] for opt in row['options'].values()) for row in rows),
                options_with_unparsed=sum(bool(option['unparsed']) for option in options),
                assertion_counts={kind: statuses[kind] for kind in ('supported', 'contradicted', 'unknown', 'unparsed')},
                order_counts=dict(order), missing_behaviors=dict(missing_behaviors), unparsed_terms=dict(unparsed_terms),
                event_counts={row['case_id']: row['timeline']['localized_events'] for row in rows},
                localized_events_per_question=dict(median=median(event_counts) if event_counts else None,
                                                    max=max(event_counts, default=None)),
                candidates_before_merge_per_question=dict(median=median(candidate_counts) if candidate_counts else None,
                                                           max=max(candidate_counts, default=None)),
                assertion_coverage=(statuses['supported'] + statuses['contradicted']) / total if total else 0.,
                refusal_reasons=dict(Counter(row['refusal_reason'] for row in rows if row['refusal_reason'])))
    v3_rows = [row['timeline'] for row in rows if 'dedup_counts' in row['timeline']]
    if v3_rows:
        result['v3_merge_counts'] = {
            stage: dict(median=median(t['dedup_counts'][stage] for t in v3_rows),
                        max=max(t['dedup_counts'][stage] for t in v3_rows))
            for stage in ('before', 'after', 'after_refit') if v3_rows[0]['dedup_counts'][stage] is not None}
    if v3_rows and 'window_audit' in v3_rows[0]:
        result['v3_trigger_rates'] = trigger_rates(w for timeline in v3_rows for w in timeline['window_audit'])
        if 'legacy_window_audit' in v3_rows[0]:
            legacy = trigger_rates(
                w for timeline in v3_rows for w in timeline['legacy_window_audit'])
            result['legacy_window_trigger_rates'] = legacy
            for scale, atoms in result['v3_trigger_rates'].items():
                for atom, after in atoms.items():
                    old_rate = legacy[scale][atom]['rate']
                    after['delta_from_round017_windows'] = (after['rate'] - old_rate
                                                           if after['rate'] is not None and old_rate is not None else None)
    return result


def unresolved_modes(row):
    """Describe remaining option ties using their actual unresolved assertions."""
    if row['observed_evidence_candidate'] is not None:
        return None
    options = [row['options'][key] for key in row['least_contradictions']]
    unknowns = [[a for a in opt['assertions'] if a['verdict'] == 'unknown'] for opt in options]
    shared = set.intersection(*({repr(a['canonical']) for a in seq if a['kind'] == 'event'}
                                for seq in unknowns)) if len(options) > 1 else set()
    missing = [a for seq in unknowns for a in seq]
    modes = []
    if shared:
        modes.append('shared_unknown_atom')
    if len(row['fully_verified_minimum_options']) > 1:
        modes.append('multiple_fully_verified')
    if any(a['kind'] == 'order' for a in missing):
        modes.append('unresolved_order_chain')
    if any(a['kind'] != 'order' for a in missing):
        modes.append('insufficient_local_evidence')
    if any(opt['unparsed'] for opt in options):
        modes.append('unparsed_assertion')
    return dict(modes=modes or [row['refusal_reason']],
                unknown_atoms=sorted({a['label'] for a in missing if a['kind'] == 'event'}),
                unknown_reasons=dict(Counter(a['reason'] for a in missing)))


def grouped_results(selection, segment_rows, region_rows, errors, geometry_only):
    case_kinds = selection['case_kinds']
    metrics = {}
    for kind in QUESTION_GROUPS:
        segment = kind == 'segment'
        rows = segment_rows if segment else [row for row in region_rows if row['kind'] == kind]
        counts = Counter(a['verdict'] for row in rows for opt in row['options'].values() for a in opt['assertions'])
        total = sum(counts.values())
        assessed = len(rows) if segment and not geometry_only else 0
        if segment:
            failures = {row['case_id']: modes for row in rows if (modes := unresolved_modes(row)) is not None}
        else:
            failures = {row['case_id']: dict(modes=row['failure_modes']) for row in rows}
        metrics[kind] = dict(
            eligible_questions=selection['eligible_by_group'][kind],
            requested_questions=sum(group == kind for group in case_kinds.values()),
            completed_questions=len(rows), failed_questions=sum(case_kinds[e['case_id']] == kind for e in errors),
            assessed_questions=assessed, unique_decidable=sum(row['unique_decidable'] for row in rows) if assessed else None,
            assertion_counts={verdict: counts[verdict] for verdict in ASSERTION_VERDICTS},
            assertion_coverage=(counts['supported'] + counts['contradicted']) / total if total else None,
            evidence_mode=('geometry_only_diagnostic' if geometry_only else 'p31_assertion_graph') if segment
            else 'scoped_observation_diagnostic',
            failure_modes=dict(Counter(mode for failure in failures.values() for mode in failure['modes'])),
            remaining_cases=failures,
        )
        stats = metrics[kind]
        stats['unique_decidable_fraction'] = stats['unique_decidable'] / assessed if assessed else None
    return metrics


def cohort_gates(selection, segments):
    """Keep unassessed cases outside both the confirmed successes and failures."""
    if selection['eligible_by_group'] != dict(segment=75, region_rule=7, region_event=1):
        return None
    assessed = {row['case_id']: row['unique_decidable'] for row in segments}
    pilot = set(selection['pilot_case_ids'])

    def gate(evaluated, size, target):
        unique = sum(evaluated)
        pending = size - len(evaluated)
        remaining = max(0, target - unique)
        status = 'passed' if not remaining else 'failed' if remaining > pending else 'pending'
        return dict(target_unique=target, total_questions=size, assessed_questions=len(evaluated),
                    confirmed_unique=unique, unassessed_questions=pending, status=status,
                    additional_unique_needed=remaining, exact_gap_to_target=remaining if not pending else None)

    return dict(segment_holdout=gate([ok for case, ok in assessed.items() if case not in pilot], 55, 44),
                region=gate([], 8, 6), total=gate(list(assessed.values()), 83, 67))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--questions', type=Path, default=DEFAULT_QUESTIONS)
    parser.add_argument('--ties', type=Path, default=DEFAULT_TIES)
    parser.add_argument('--limit', type=question_limit, default=PILOT_SIZE,
                        help='number of P9 four-way ties to verify, or all (default: 20)')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--checkpoint', type=Path, help='v2 or v3 model checkpoint')
    mode.add_argument('--replay-events', type=Path, help='re-verify archived v3 events without running a model')
    mode.add_argument('--geometry-only', action='store_true', help='run the local diagnostic without scoring a model')
    parser.add_argument('--replay-window-scores', type=Path, help='attach verified window probabilities to a replay')
    parser.add_argument('--summary', type=Path, help='checkpoint metadata, defaults to its sibling summary.json')
    parser.add_argument('--reference-max-km', type=float, default=5.)
    parser.add_argument('--batch-size', type=int, default=64)
    parser.add_argument('--window-config', choices=('A', 'B'), default='A',
                        help='v3 window policy: A adaptive, B Round 017')
    parser.add_argument('--sparse-fallback', choices=('off', 'strict'), default='off')
    parser.add_argument('--phase-chain', choices=('off', 'gapfill'), default='off')
    parser.add_argument('--phase-events', action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument('--phase-criteria', type=Path, help='optional JSON overrides for observed phase thresholds')
    parser.add_argument('--compare-legacy-windows', action='store_true',
                        help='score the Round 017 windows with the same v3 checkpoint for a paired threshold audit')
    parser.add_argument('--out', type=Path)
    args = parser.parse_args()
    if (args.batch_size < 1 or not isfinite(args.reference_max_km) or args.reference_max_km < 0
            or (args.summary is not None and args.checkpoint is None)
            or (args.replay_window_scores is not None and args.replay_events is None)):
        parser.error('Check the batch size, reference distance and checkpoint summary options')
    if args.phase_chain == 'gapfill' and not args.phase_events:
        parser.error('--phase-chain gapfill requires phase events')
    args.min_time_coverage = 1.
    ablation = f'C{int(args.sparse_fallback == "strict") + 2 * int(args.phase_chain == "gapfill")}'
    output_dir = DEFAULT_OUTPUT / 'round023'
    output = args.out or output_dir / (
        f'geometry_{"smoke" if args.limit == 5 else "pilot"}_{args.limit}.json' if args.geometry_only
        else f'{"replay" if args.replay_events else "pilot"}_{ablation}_{args.window_config}_{args.limit}.json')
    try:
        if args.phase_criteria is not None and not args.phase_events:
            raise ValueError('--phase-criteria requires phase events')
        args.phase_criteria = (phase.criteria_with(dataset.read_json(args.phase_criteria) if args.phase_criteria else None)
                               if args.phase_events else None)
        if not args.ties.is_file():
            raise ValueError(f'P9 ties file not found: {args.ties}')
        questions, selection = cohort(args.questions, args.ties, args.limit)
        replay = dataset.read_json(args.replay_events) if args.replay_events else None
        donor = dataset.read_json(args.replay_window_scores) if args.replay_window_scores else None
        questions_hash = dataset.digest(args.questions)
        archived, score_rows = {}, {}
        case_ids = list(selection['case_kinds'])
        if replay is not None:
            if (replay['questions_sha256'] != questions_hash or replay.get('errors')
                    or replay.get('status') != 'complete' or not replay.get('checkpoint_sha256')):
                raise ValueError('Replay requires a complete checkpoint event archive for the same question file')
            archived = {row['case_id']: row for row in replay['questions']}
            if any(identifier not in archived for identifier in case_ids):
                raise ValueError('Replay is missing requested cases')
            if any(kind != 'segment' for kind in selection['case_kinds'].values()):
                raise ValueError('P31 event replay currently supports segment assertions only')
        if donor is not None:
            identity = ('checkpoint_sha256', 'questions_sha256', 'phase_criteria', 'verification_criteria')
            if donor.get('mode') != 'checkpoint' or donor.get('status') != 'complete' or donor.get('errors') or any(
                    replay.get(field) != donor.get(field) for field in identity):
                raise ValueError('Window score archive must come from the same complete checkpoint and question run')
            score_rows = {row['case_id']: row for row in donor['questions']}
            if any(identifier not in score_rows for identifier in case_ids):
                raise ValueError('Window score archive is missing requested cases')
        if args.summary is not None and not args.summary.is_file():
            raise ValueError(f'Run summary not found: {args.summary}')
        checkpoint = infer.load_checkpoint(args.checkpoint, args.summary, None) if args.checkpoint else None
        if args.compare_legacy_windows and (checkpoint is None or len(checkpoint[2]) != len(dataset.ATOMS)
                                           or args.window_config != 'A'):
            raise ValueError('--compare-legacy-windows requires a v3 checkpoint with window config A')
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, ImportError) as error:
        parser.exit(1, f'Pilot initialization failed: {type(error).__name__}: {error}\n')
    rows, region_rows, errors = [], [], []
    started = perf_counter()
    for identifier, question in zip(case_ids, questions, strict=True):
        kind = selection['case_kinds'][identifier]
        try:
            if kind == 'segment':
                row = verify_question(question, checkpoint, args, archived.get(identifier), score_rows.get(identifier))
            else:
                row = regional_diagnostic(question, kind, checkpoint, args)
        except (OSError, KeyError, TypeError, ValueError, RuntimeError) as error:
            if os.environ.get('P31_RAISE') == '1':
                raise
            print(f'{identifier}: {type(error).__name__}: {error}', file=sys.stderr, flush=True)
            errors.append(dict(case_id=identifier, error=f'{type(error).__name__}: {error}',
                                trace=traceback.format_exc()[-1500:]))
            continue
        if kind != 'segment':
            region_rows.append(row)
            print(f'{identifier}: {kind} | {row["refusal_reason"]}', flush=True)
            continue
        rows.append(row)
        print(f'{row["case_id"]}: {row["timeline"]["localized_events"]} localized events | '
              f'{row["refusal_reason"] or row["selected_option"]}', flush=True)
    statistics = summarize(rows, args.geometry_only,
                           [error for error in errors if selection['case_kinds'][error['case_id']] == 'segment'])
    groups = grouped_results(selection, rows, region_rows, errors, args.geometry_only)
    run_mode = 'archived_events_replay' if replay else 'geometry_only_diagnostic' if args.geometry_only else 'checkpoint'
    v3 = replay is not None or (checkpoint is not None and len(checkpoint[2]) == len(dataset.ATOMS))
    gates = cohort_gates(selection, rows) if v3 and ablation == 'C2' and args.window_config == 'A' else None
    document = dict(schema='p31-task1-pilot-v3', mode=run_mode, window_config=args.window_config if v3 else None,
                    ablation=ablation if v3 else None, sparse_fallback=args.sparse_fallback, phase_chain=args.phase_chain,
                    chain_representative_limit=REPRESENTATIVE_LIMIT if v3 else None,
                    status='incomplete' if errors else 'complete', limit=args.limit, requested_questions=len(questions),
                    completed_questions=len(rows) + len(region_rows), failed_questions=len(errors),
                    selection=selection, questions_sha256=questions_hash,
                    implementation_sha256=dataset.digest(Path(__file__)), parser_sha256=dataset.digest(Path(phrase.__file__)),
                    inference_sha256=dataset.digest(Path(infer.__file__)),
                    phase_criteria=args.phase_criteria, phase_implementation_sha256=dataset.digest(Path(phase.__file__)),
                    merge_criteria=infer.V3_MERGE_CRITERIA if v3 else infer.MERGE_CRITERIA,
                    verification_criteria=VERIFICATION_CRITERIA,
                    checkpoint_sha256=checkpoint[-1] if checkpoint else replay['checkpoint_sha256'] if replay else None,
                    replay_source_sha256=dataset.digest(args.replay_events) if replay else None,
                    replay_window_scores_sha256=dataset.digest(args.replay_window_scores) if donor else None,
                    replay_source_inference_sha256=replay.get('inference_sha256') if replay else None,
                    reference_max_km=args.reference_max_km,
                    case_ids=case_ids, statistics=statistics, questions=rows, region_diagnostics=region_rows,
                    groups=groups, gates=gates,
                    evidence_examples=evidence_examples(rows), errors=errors, elapsed_seconds=round(perf_counter() - started, 3))
    output.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(output, document)
    print(f'{document["completed_questions"]}/{len(questions)} completed, {len(errors)} failed, '
          f'segment coverage={statistics["assertion_coverage"]:.2%} -> {output}', flush=True)
    return int(bool(errors))


if __name__ == '__main__':
    raise SystemExit(main())
