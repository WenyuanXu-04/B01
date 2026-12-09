"""Run the frozen p26 Task 1 event facts on the external Experiment B windows.

@req REQ-56 Preserve the archive, extracted files, and native event evidence.
"""

from __future__ import annotations

import argparse
import ast
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
from math import isclose
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
from time import perf_counter
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = 'Geclaudex_Harness_code_p26'
P26_ZIP = Path('E:/网信杯/提交_20261204') / f'{PACKAGE}.zip'
P26_SHA256 = '84ef7924c73e871959de139102832453ca7494c79161b156b6d6f22691162db6'
EXTRACT_DIR = ROOT / 'tmp' / 'p26_readonly'
TARGETS = {'hold': 'height_hold', 'fluct': 'height_fluctuation'}
LABELS = (*TARGETS, 'unknown', 'not_implemented')
TARGETS5 = {
    'hold': {'height_hold': None},
    'stepped': {'height_stair_up': 'up', 'height_stair_down': 'down'},
    'oscillate': {'height_fluctuation': None},
    'monotonic': {'height_up': 'up', 'height_down': 'down'},
}
LABELS5 = ('hold', 'oscillate', 'stepped', 'monotonic', 'unknown')
ROW_FIELDS5 = ('p26_label5', 'p26_direction5', 'p26_evidence5')
REPORT_FIELDS5 = ('label5_counts', 'mapping5', 'label5_run')
PHASE_RESOLUTION_SOURCE = 'src/b01/pipeline.py'
KEY_FILES = (
    PHASE_RESOLUTION_SOURCE, 'scripts/p2_assertions.py', 'src/b01/data/schemas.py',
    'src/b01/tools/kinematics.py', 'src/b01/tools/events.py',
    'src/b01/tools/event_coverage.py', 'src/b01/tools/event_timeline.py',
)


def tree_hashes(root):
    hashes = {}
    for path in sorted(root.rglob('*')):
        if path.is_symlink() or path.is_junction():
            raise ValueError(f'Unexpected linked path in extracted tree: {path}')
        if path.is_file():
            hashes[path.relative_to(root).as_posix()] = sha256(path.read_bytes()).hexdigest()
    return hashes


def load_frozen_tree(zip_path):
    payload = zip_path.read_bytes()
    if sha256(payload).hexdigest() != P26_SHA256:
        raise ValueError('p26 archive SHA-256 differs from the frozen handover')
    if not EXTRACT_DIR.resolve().is_relative_to(ROOT) or EXTRACT_DIR.resolve() != EXTRACT_DIR:
        raise ValueError('p26 extraction directory must be an ordinary workspace path')
    with ZipFile(BytesIO(payload)) as archive:
        expected = {info.filename: sha256(archive.read(info)).hexdigest()
                    for info in archive.infolist() if not info.is_dir()}
        if not EXTRACT_DIR.exists():
            EXTRACT_DIR.mkdir()
            archive.extractall(EXTRACT_DIR)
    if not EXTRACT_DIR.is_dir() or tree_hashes(EXTRACT_DIR) != expected:
        raise ValueError('Extracted p26 tree differs from the frozen archive')
    return EXTRACT_DIR / PACKAGE, expected


def height_resolution(package):
    # Read the literal without importing the submission pipeline and its model client.
    tree = ast.parse((package / PHASE_RESOLUTION_SOURCE).read_bytes())
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == 'FACT_TOLERANCES'
            for target in statement.targets
        ):
            return ast.literal_eval(statement.value)['height']['abs']
    raise ValueError('Frozen pipeline has no FACT_TOLERANCES literal')


def load_cases(path):
    data = path.read_bytes()
    cases = json.loads(data, parse_float=Decimal)
    if not isinstance(cases, list) or not cases:
        raise ValueError('Expected a nonempty list of cases')
    ids = [case['case_id'] for case in cases]
    if any(not isinstance(case_id, str) or not case_id for case_id in ids) or len(set(ids)) != len(ids):
        raise ValueError('Case IDs must be nonempty and unique')
    return cases, sha256(data).hexdigest()


def adapt_track(case, source, line, dataset):
    from b01.data.schemas import Observation, SourceLocation, Trajectory
    from b01.tools.kinematics import TrackSeries
    from b01.tools.temporal import parse_utc

    origin = case['source_file']['trace_time_origin_utc']
    observations = tuple(
        Observation(offset_seconds=Decimal(t), longitude=Decimal(lon), latitude=Decimal(lat),
                    altitude_m=Decimal(alt) if alt is not None else None,
                    speed_mps=Decimal(speed) if speed is not None else None,
                    heading_degrees=Decimal(heading) if heading is not None else None,
                    source_row=index)
        for index, (t, lat, lon, alt, speed, heading, _) in enumerate(case['points'], 1)
    )
    trajectory = Trajectory(dataset, case['case_id'], parse_utc(origin), observations,
                            SourceLocation(str(source), line), origin, 'external ADS-B SI units')
    return TrackSeries.from_trajectory(trajectory)


def height_facts(track, span):
    facts = track.facts(span)
    return {
        'height_range_m': facts.height_range if facts else None,
        'height_median_m': facts.height_median if facts else None,
        'net_height_rate_mps': facts.height_rate if facts else None,
    }


def best_event(timeline, event_type, judge):
    from b01.tools.event_timeline import STRONG_CONFIDENCE, overlap_seconds

    candidates = []
    for event in timeline.candidates(event_type):
        intersection = event.span.intersection(judge)
        if intersection is None or event.confidence < STRONG_CONFIDENCE:
            continue
        observed_seconds = overlap_seconds(event.observed_intervals, intersection)
        if observed_seconds > 0:
            candidates.append((intersection.seconds, observed_seconds, event.confidence,
                               -event.span.start, event, intersection))
    if not candidates:
        return None
    seconds, observed_seconds, _, _, event, intersection = max(candidates, key=lambda row: row[:4])
    return {
        'event': event.as_dict(),
        'intersection_s': [intersection.start, intersection.end],
        'overlap_s': seconds,
        'observed_overlap_s': observed_seconds,
        'event_height_facts': height_facts(timeline.track, event.span),
        'intersection_height_facts': height_facts(timeline.track, intersection),
    }


def classify_five(timeline, judge):
    from b01.tools.event_timeline import STRONG_CONFIDENCE, overlap_seconds
    from p2_assertions import check_phase

    candidates = {}
    supported = []
    for priority, (label, phases) in enumerate(TARGETS5.items()):
        candidates[label] = {}
        for phase, direction in phases.items():
            assertion = check_phase(timeline, phase, phase, judge, mode='window')
            spans = [event.span for event in timeline.candidates(phase) if event.confidence >= STRONG_CONFIDENCE]
            seconds = overlap_seconds(spans, judge)
            candidates[label][phase] = {'direction': direction, 'overlap_s': seconds,
                                        'coverage_fraction': min(1.0, seconds / judge.seconds),
                                        'p26_window_assertion': assertion}
            if assertion['status'] == 'supported':
                supported.append((seconds, priority, label, phase, direction))

    evidence = {'by_label': candidates, 'selected_event_type': None, 'reason': 'no_supported_whole_window_assertion'}
    label, direction = 'unknown', None
    if supported:
        largest = max(result[0] for result in supported)
        leaders = [result for result in supported if isclose(result[0], largest, rel_tol=0, abs_tol=1e-7)]
        _, priority, candidate_label, phase, candidate_direction = min(leaders, key=lambda result: result[1])
        if sum(result[1] == priority for result in leaders) > 1:
            evidence['reason'] = 'tied_opposite_directions'
        else:
            label, direction = candidate_label, candidate_direction
            evidence.update(selected_event_type=phase, reason='maximum_supported_whole_window_coverage')
    return {'p26_label5': label, 'p26_direction5': direction, 'p26_evidence5': evidence}


def classify_case(case, track, resolution):
    from b01.tools.event_coverage import recover_events
    from b01.tools.event_timeline import EventTimeline
    from b01.tools.events import PHASE_NAMES, detect_events
    from b01.tools.kinematics import Span
    from p2_assertions import check_phase

    judge = Span(float(case['judge_start_s']), float(case['judge_end_s']))
    if not isclose(judge.seconds, 180, rel_tol=0, abs_tol=1e-6):
        raise ValueError(f"{case['case_id']}: expected a finite 180-second judgment interval")
    baseline = detect_events(track)
    timeline = EventTimeline(track, baseline, recover_events(track, baseline, resolution))
    by_label = {}
    for label, event_type in TARGETS.items():
        if event_type not in PHASE_NAMES:
            by_label[label] = {'status': 'not_implemented', 'event_type': event_type}
            continue
        best = best_event(timeline, event_type, judge)
        by_label[label] = {
            'status': 'detected' if best else 'unknown',
            'event_type': event_type,
            'best_event': best,
            'p26_window_assertion': check_phase(timeline, event_type, event_type, judge, mode='window'),
        }

    scored = [(candidate['best_event']['overlap_s'], label) for label, candidate in by_label.items()
              if candidate['status'] == 'detected']
    selected = None
    if scored:
        largest = max(seconds for seconds, _ in scored)
        leaders = [label for seconds, label in scored if isclose(seconds, largest, abs_tol=1e-7, rel_tol=0)]
        if len(leaders) == 1:
            selected = leaders[0]
            label, note = selected, 'largest_observed_event_intersection'
        else:
            label, note = 'unknown', 'equal_largest_overlap_between_labels'
    elif all(candidate['status'] == 'not_implemented' for candidate in by_label.values()):
        label, note = 'not_implemented', 'no_target_detector'
    else:
        label, note = 'unknown', 'no_high_confidence_target_event_with_observed_judge_overlap'

    return {
        'case_id': case['case_id'],
        'judge_start_s': judge.start,
        'judge_end_s': judge.end,
        'p26_label': label,
        'p26_evidence': {
            'point_count': len(track.samples),
            'track_span_s': [track.span.start, track.span.end],
            'judge_height_coverage': timeline.coverage(judge, ('height',)),
            'judge_height_facts': height_facts(track, judge),
            'by_label': by_label,
            'selected_event_type': TARGETS.get(selected),
        },
        'p26_events': [event for events in timeline.as_dict().values() for event in events],
        'mapping_note': note,
        **classify_five(timeline, judge),
    }


def run(cases_path, zip_path):
    started = perf_counter()
    started_at = datetime.now(timezone.utc)
    cases, cases_hash = load_cases(cases_path)
    package, hashes = load_frozen_tree(zip_path)
    resolution = height_resolution(package)
    sys.dont_write_bytecode = True
    sys.path[:0] = [str(package / 'src'), str(package / 'scripts')]

    from b01.data.schemas import DatasetContext
    from b01.tools.event_timeline import STRONG_CONFIDENCE, TIMELINE_NAMES
    from b01.tools.events import PHASE_NAMES

    dataset = DatasetContext('external', cases_hash)
    rows = [classify_case(case, adapt_track(case, cases_path, index, dataset), resolution)
            for index, case in enumerate(cases, 1)]
    loaded = {name: Path(module.__file__).resolve().relative_to(package).as_posix()
              for name, module in sorted(sys.modules.items())
              if name == 'b01' or name.startswith('b01.') or name in {'p0_task1', 'p1_assertions', 'p2_assertions'}}
    if tree_hashes(EXTRACT_DIR) != hashes or sha256(zip_path.read_bytes()).hexdigest() != P26_SHA256:
        raise ValueError('The extracted p26 tree or ZIP changed during the run')
    counts = Counter(row['p26_label'] for row in rows)
    counts5 = Counter(row['p26_label5'] for row in rows)
    runtime = round(perf_counter() - started, 6)
    return {
        'p26_version': PACKAGE,
        'p26_zip': str(zip_path),
        'p26_zip_sha256': P26_SHA256,
        'extracted_root': str(EXTRACT_DIR),
        'extracted_file_sha256': hashes,
        'key_file_sha256': {name: hashes[f'{PACKAGE}/{name}'] for name in KEY_FILES},
        'verified_unchanged_after_run': True,
        'started_at_utc': started_at.isoformat(timespec='seconds'),
        'runtime_seconds': runtime,
        'input_sha256': cases_hash,
        'case_count': len(rows),
        'label_counts': {label: counts[label] for label in LABELS},
        'label5_counts': {label: counts5[label] for label in LABELS5},
        'fact_layer': {
            'entry': 'p2_assertions.evaluate event path: detect_events -> recover_events -> EventTimeline',
            'source_modules': loaded,
            'height_resolution_m': resolution,
            'strong_confidence': STRONG_CONFIDENCE,
            'native_detector_types': PHASE_NAMES,
            'timeline_only_types': {key: TIMELINE_NAMES[key] for key in TIMELINE_NAMES.keys() - PHASE_NAMES.keys()},
            'observed_type_counts': dict(sorted(Counter(event['label'] for row in rows for event in row['p26_events']).items())),
        },
        'mapping': {
            'target_event_types': TARGETS,
            'input': 'case.points on the original trace-relative time axis, with altitude in m and speed in m/s',
            'selection': 'Largest intersection among high-confidence target events with positive observed overlap. '
                         'Equal largest overlaps between target labels are unknown.',
            'window_assertions': 'Native p26 whole-window checks are reported separately from the overlap mapping.',
        },
        'mapping5': {
            'target_event_types_and_directions': TARGETS5,
            'selection': 'Require native p26 whole-window supported status. Rank by union coverage of strong '
                         'events within the judge interval. Break class ties by hold, stepped, oscillate, monotonic. '
                         'Opposite-direction ties and lack of support are unknown.',
        },
        'label5_run': {'started_at_utc': started_at.isoformat(timespec='seconds'), 'runtime_seconds': runtime,
                       'adapter_sha256': sha256(Path(__file__).read_bytes()).hexdigest()},
        'cases': rows,
    }


def extend_report(existing, rerun):
    # Native events contain tuples in memory and arrays in the saved JSON.
    rerun = json.loads(json.dumps(rerun, allow_nan=False))
    for key in ('p26_zip_sha256', 'input_sha256', 'extracted_file_sha256', 'case_count', 'label_counts'):
        if existing[key] != rerun[key]:
            raise ValueError(f'Previous report differs from rerun in {key}')
    rows = []
    for old, new in zip(existing['cases'], rerun['cases'], strict=True):
        if any(old.get(key) != value for key, value in new.items() if key not in ROW_FIELDS5):
            raise ValueError(f"Previous evidence differs for {new['case_id']}")
        rows.append({**old, **{key: new[key] for key in ROW_FIELDS5}})
    return {**existing, **{key: rerun[key] for key in REPORT_FIELDS5}, 'cases': rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--p26-zip', type=Path, default=P26_ZIP)
    parser.add_argument('--update-label5', action='store_true', help='append the five-label evidence to a matching old report')
    args = parser.parse_args()
    if (args.out.suffix.lower() != '.json' or args.out.resolve().is_relative_to(EXTRACT_DIR.resolve())
            or args.out.resolve() == args.cases.resolve()):
        parser.error('--out must be a separate JSON file outside the extraction directory')
    try:
        if args.out.exists() and not args.update_label5:
            raise FileExistsError(f'Output already exists: {args.out}')
        old_bytes = args.out.read_bytes() if args.update_label5 else None
        report = run(args.cases, args.p26_zip)
        if old_bytes is not None:
            report = extend_report(json.loads(old_bytes), report)
        payload = (json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8')
        args.out.parent.mkdir(parents=True, exist_ok=True)
        if old_bytes is None:
            output = args.out.open('xb')
            try:
                with output:
                    output.write(payload)
            except OSError:
                args.out.unlink(missing_ok=True)
                raise
        else:
            with NamedTemporaryFile(dir=args.out.parent, delete=False) as output:
                temporary = Path(output.name)
            try:
                temporary.write_bytes(payload)
                if args.out.read_bytes() != old_bytes:
                    raise ValueError('Previous report changed during rerun')
                temporary.replace(args.out)
            finally:
                temporary.unlink(missing_ok=True)
    except (OSError, ValueError, TypeError, KeyError) as error:
        parser.exit(1, f'p26 external run failed: {error}\n')
    print(f"{report['case_count']} cases | {report['label5_counts']} | {report['label5_run']['runtime_seconds']:.3f}s")
    print(f"p26 ZIP SHA-256: {report['p26_zip_sha256']}")
    print(f'Output: {args.out}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
