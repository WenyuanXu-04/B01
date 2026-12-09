"""V3 decoder regressions for supported time ranges and raw geometry (@req REQ-58)."""

from collections import defaultdict
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import p31_infer_events as infer


def point(i, time, lat=25., lon=120., heading=90., ground=-1):
    return infer.v1.Point(i, time, lat, lon, 500., 50., heading, ground, 0, None, None, None)


def scores(atom, count):
    n, steps = len(infer.dataset.ATOMS), infer.dataset.STEPS
    i = infer.dataset.ATOMS.index(atom)
    output = infer.trainer.AtomOutputs(np.full(n, -5.), np.full((n, steps), -5.),
                                      np.full((n, 2, steps), -5.), np.full((n, 7), 1e5),
                                      np.tile([5., -5.], (n, 1)))
    output.window[i] = 5.
    output.points[i, :count] = 5.
    probabilities = np.full(n, .01)
    probabilities[i] = .99
    return i, output, probabilities, np.full(n, .5)


class V3DecodeTests(unittest.TestCase):
    def test_v3_timeline_uses_window_atoms_and_retains_missing_boundaries(self):
        track = [point(i, 5. * i) for i in range(25)]
        atoms = infer.dataset.ATOMS
        checkpoint = infer.Checkpoint(SimpleNamespace(device=lambda name: name), object(), np.full(len(atoms), .5),
                                      False, 'fixture')
        args = SimpleNamespace(phase_events=False, reference_max_km=5., min_time_coverage=1., batch_size=2,
                               compare_legacy_windows=True)

        def predict(_torch, _model, arrays, _device, _batch_size):
            n = len(arrays['x'])
            self.assertEqual(arrays['x'].shape, (n, 12, 64))
            self.assertEqual(arrays['field_mask'].shape, (n, 8, 64))
            heads = infer.trainer.AtomOutputs(np.full((n, 15), -5.), np.full((n, 15, 64), -5.),
                                             np.full((n, 15, 2, 64), -5.), np.zeros((n, 15, 7)),
                                             np.zeros((n, 15, 2)))
            short = arrays['scale'] == infer.trainer.SCALES.index('short')
            accel, decel = atoms.index('accel'), atoms.index('decel')
            heads.window[short, accel] = heads.window[short, decel] = 10.
            heads.points[short, accel, 1:11] = 10.
            heads.boundary[short, accel, 0, 1] = heads.boundary[short, accel, 1, 10] = 10.
            return heads

        with patch.object(infer.trainer, 'predict_v3', side_effect=predict):
            result = infer.timeline('track', 0., track, checkpoint, args, None, [], None)
        event, = [e for e in result['events'] if e['status'] != 'unknown']
        self.assertEqual((event['class'], event['start_s'], event['end_s']), ('加速', 5., 50.))
        self.assertEqual(result['timeline']['checkpoint_schema'], infer.dataset.VERSION_V3)
        self.assertEqual(result['timeline']['class_observability']['deceleration']['uncertain'], [(0., 120.)])
        self.assertEqual([e['class'] for e in result['unlocalized_windows']], ['减速'])
        row, = result['timeline']['window_audit']
        self.assertEqual(row['triggered_atoms'], ['accel', 'decel'])
        self.assertEqual(row['localized_events'], {'accel': 1})
        self.assertEqual(row['geometry_proxy_labels'], {'accel': 0, 'decel': 0})
        legacy = result['timeline']['legacy_window_audit']
        self.assertEqual(next(w for w in legacy if w['scale'] == 'short')['triggered_atoms'], ['accel', 'decel'])
        self.assertEqual(result['timeline']['dedup_counts']['before'], 1)

    def test_raw_gap_and_boundary_peaks_make_two_events(self):
        time = [0, 10, 25, 40, 55, 70, 125, 140, 155, 170, 185]
        points = [point(i, t) for i, t in enumerate(time)]
        indices = np.arange(len(points))
        window = infer.Window('leg', 'mid', 0., points)
        i, output, probabilities, thresholds = scores('accel', len(points))
        output.points[i, 0] = -5.
        output.boundary[i, 0, [1, 6]] = 8.
        output.boundary[i, 1, [5, 10]] = 8.
        events, missing = infer.v3_decode_window(window, infer.v1.Signals(points), indices, output,
                                                  probabilities, thresholds, {})
        self.assertEqual(missing, [])
        self.assertEqual([(e['start_s'], e['end_s']) for e in events], [(10., 70.), (125., 185.)])
        self.assertEqual([(e['class'], e['direction']) for e in events], [('acceleration', 1)] * 2)
        self.assertTrue(all(e['boundary_status'] == 'observed' for e in events))

    def test_orbit_refits_original_observations_after_merge(self):
        unit = infer.v1.METERS_PER_LAT_DEG
        angles = np.linspace(0., 2 * np.pi, 61)
        points = [
            point(i, i * 10., 25. + 1000 * np.cos(a) / unit,
                  120. + 1000 * np.sin(a) / (unit * np.cos(np.radians(25.))), (np.degrees(a) + 90) % 360)
            for i, a in enumerate(angles)
        ]
        signal = infer.v1.Signals(points)
        # Decode just 21 tokens. The raw fit should still consume all 61 positions.
        indices = np.arange(0, len(points), 3)
        window = infer.Window('leg', 'long', 0., points)
        i, output, probabilities, thresholds = scores('orbit', len(indices))
        output.boundary[i, 0, 0] = output.boundary[i, 1, len(indices) - 1] = 8.
        events, missing = infer.v3_decode_window(window, signal, indices, output, probabilities, thresholds, {})
        self.assertEqual(missing, [])
        canonical = [infer.canonical_event(e) for e in events]
        merged, missing = infer.v3_refit_events(infer.merge_v3_events(canonical + canonical),
                                               {'leg': signal}, defaultdict(list))
        self.assertEqual(missing, [])
        event, = merged
        self.assertEqual(event['geometry']['source'], 'raw_observations')
        self.assertEqual(event['heading_points'], 61)
        self.assertEqual(event['direction'], 'clockwise')
        self.assertAlmostEqual(event['radius_km'], 1., places=3)
        self.assertAlmostEqual(event['signed_sweep_deg'], 360., places=6)
        self.assertTrue(infer.compare_reference(event, (25., 120.), [], (0., 600.), 5., 1.)['reference_match'])
        self.assertFalse(infer.compare_reference(event, (28., 120.), [], (0., 600.), 5., 1.)['reference_match'])

    def test_ground_unknown_cannot_establish_takeoff(self):
        points = [point(i, 10 * i) for i in range(12)]
        signal = infer.v1.Signals(points)
        window = infer.Window('leg', 'leg', 0., points)
        _, output, probabilities, thresholds = scores('takeoff', len(points))
        events, missing = infer.v3_decode_window(window, signal, np.arange(len(points)), output,
                                                  probabilities, thresholds, {})
        self.assertEqual(events, [])
        self.assertEqual(missing, [])
        unknown = list(infer.unknown_ground_events({'leg': points}))
        self.assertEqual({e['class'] for e in unknown}, {'滑行', '停放', '起飞', '接地'})
        self.assertTrue(all(e['status'] == 'unknown' and e['reason'] == 'no_air_ground_field' for e in unknown))
        row = infer.activation_row(window, signal, probabilities, thresholds)
        self.assertEqual(row['eligible_atoms'], ())
        self.assertEqual(row['triggered_atoms'], [])
        self.assertEqual(infer.v3_observed_intervals(signal)['takeoff'], [])

    def test_sparse_windows_prefer_mid_with_short_tail_fallback(self):
        points = [point(i, i * 24.) for i in range(25)]
        windows = list(infer.v3_windows_for_leg('leg', points, ()))
        self.assertEqual(windows[0].scale, 'mid')
        self.assertNotIn('short', {w.scale for w in windows})
        short, = infer.v3_windows_for_leg('short-fragment', points[:5], ())
        self.assertEqual(short.scale, 'short')
        self.assertEqual(infer.window_record(short)['coverage_s'], 96.)
        self.assertEqual(infer.window_record(short)['median_gap_s'], 24.)
        self.assertEqual(list(infer.v3_windows_for_leg('too-short', points[:4], ())), [])

    def test_bridge_does_not_fill_observed_coverage_or_cross_reversal(self):
        times = [0., 10., 20., 60., 70., 80.]
        points = [point(i, t) for i, t in enumerate(times)]
        _, output, probabilities, thresholds = scores('accel', len(points))
        indices = np.arange(len(points))

        def decode(track):
            window = infer.Window('leg', 'short', 0., track)
            return infer.v3_decode_window(window, infer.v1.Signals(track), indices, output,
                                          probabilities, thresholds, {})

        events, missing = decode(points)
        self.assertEqual(missing, [])
        event, = events
        self.assertEqual(event['observed_spans_s'], [(0., 20.), (60., 80.)])
        self.assertEqual(event['gap_s'], 40.)
        brief_support = [point(i, t) for i, t in enumerate((0., 5., 10., 50., 55., 60.))]
        events, missing = decode(brief_support)
        self.assertEqual(events, [])
        self.assertEqual(missing[0]['evidence'][0]['reason'], 'below_min_effective_duration')
        for changed in ([p._replace(gs=40.) if p.t >= 60 else p for p in points],
                        [p._replace(gs=None) if p.t == 60 else p for p in points]):
            events, missing = decode(changed)
            self.assertEqual(events, [])
            self.assertEqual(missing[0]['evidence'][0]['reason'], 'below_min_localized_duration')

    def test_canonical_dedup_keeps_provenance_without_filling_gaps(self):
        def member(label, a, b, source='model', **fields):
            raw = dict(start_s=a, end_s=b, leg_id='leg', source=source, evidence=[{'scale': 'short'}],
                       status='confirmed', boundary_status='observed', **{'class': label})
            return infer.canonical_event(raw | fields)

        a = member('decel', 0., 100.)
        b = member('deceleration', 30., 130., 'measurement')
        c = member('decel', 178., 200., event_id='c')
        merged = infer.merge_v3_events([a, b, c], {'leg': 24.})
        event, = merged
        self.assertEqual(event['class'], '减速')
        self.assertEqual(event['member_sources'], ['measurement', 'model'])
        self.assertEqual((event['start_s'], event['end_s'], event['gap_s']), (0., 200., 48.))
        self.assertEqual(event['observed_spans_s'], [(0., 130.), (178., 200.)])
        self.assertIn('c', event['member_event_ids'])
        self.assertEqual(len(event['fragments']), 3)
        self.assertEqual(merged, infer.merge_v3_events([c, a, b], {'leg': 24.}))
        self.assertEqual(len(infer.merge_v3_events([a, b, c])), 2)
        self.assertEqual(len(infer.merge_v3_events([a, b, c | {'start_s': 175.}])), 1)
        self.assertEqual(len(infer.merge_v3_events([a, b, c | {'direction': 1}], {'leg': 24.})), 2)
        opposite = member('acceleration', 66., 69.)
        self.assertEqual(len(infer.merge_v3_events([a, b, opposite])), 3)
        self.assertEqual(len(infer.merge_v3_events([a | {'reference_id': 'A'}, b | {'reference_id': 'B'}])), 2)
        with self.assertRaisesRegex(ValueError, 'Unknown event name'):
            infer.canonical_event(a | {'class': 'undeclared'})

    def test_b_windows_keep_round017_point_requirement(self):
        points = [point(i, 24. * i) for i in range(6)]
        active = list(infer.v3_windows_for_leg('leg', points, ()))
        self.assertEqual([w.scale for w in active], ['short'])
        self.assertEqual(list(infer.v3_legacy_windows('leg', points, ())), [])

    def test_sparse_fallback_needs_adjacent_scored_windows_and_measured_coverage(self):
        track = [point(i, float(i * 20)) for i in range(24)]
        signal = infer.v1.Signals(track)

        def row(start, observed, score):
            return dict(leg_id='leg', scale='mid', window_start_s=start, observed_start_s=observed[0],
                        observed_end_s=observed[1], triggered_atoms=['accel'],
                        triggered_probabilities={'accel': score}, localization_failures={'accel': 'below_min_localized_duration'})

        a = row(0., (0., 300.), .7)
        b = row(150., (160., 440.), .9)
        events, groups = infer.sparse_window_decodes([a, b], {'leg': signal}, [])
        event, = events
        self.assertTrue(event['sparse_decoded'])
        self.assertEqual((event['start_s'], event['end_s'], event['observed_spans_s']), (0., 440., [(0., 440.)]))
        self.assertAlmostEqual(event['confidence'], .64)
        self.assertEqual(groups[0]['reason'], 'sparse_decoded')
        self.assertEqual(len(event['evidence']), 2)
        other_leg = [w | {'leg_id': 'other'} for w in (a, b)]
        none, cross_leg = infer.sparse_window_decodes([a, b, *other_leg], {'leg': signal, 'other': signal}, [])
        self.assertFalse(none)
        self.assertEqual({g['reason'] for g in cross_leg}, {'multiple_candidate_intervals'})
        direct = dict(event_id='local', leg_id='other', start_s=700., end_s=800., source='measurement',
                      status='confirmed', boundary_status='observed', evidence=[], **{'class': 'accel'})
        none, blocked = infer.sparse_window_decodes([a, b], {'leg': signal}, [direct])
        self.assertFalse(none)
        self.assertEqual(blocked[0]['reason'], 'direct_localization_available')
        none, off = infer.sparse_window_decodes([a, b], {'leg': signal}, [], mode='off')
        self.assertFalse(none)
        self.assertEqual(off[0]['reason'], 'fallback_disabled')
        cases = [(b | {'window_start_s': 300.}, signal, 'single_positive_window'),
                 (b | {'triggered_probabilities': {}}, signal, 'archived_window_confidence_unavailable'),
                 (b, infer.v1.Signals([point(i, t) for i, t in enumerate((0., 20., 160., 440.))]),
                  'insufficient_span_or_observation')]
        for second, observed, reason in cases:
            with self.subTest(reason=reason):
                rejected, diagnostics = infer.sparse_window_decodes([a, second], {'leg': observed}, [])
                self.assertFalse(rejected)
                self.assertTrue(all(g['reason'] == reason for g in diagnostics))

    def test_height_stages_partition_time_without_turning_a_gap_into_a_phase(self):
        samples = [(0., 500.), (20., 540.), (40., 580.), (80., 580.), (100., 580.),
                   (150., 700.), (170., 660.), (190., 620.)]
        track = [point(i, t)._replace(alt=h) for i, (t, h) in enumerate(samples)]
        stages, events = infer.height_stage_evidence({'leg': track})
        self.assertEqual([(r['label'], r['span_s']) for r in stages],
                         [('climb', (0., 40.)), ('level', (40., 100.)), ('unknown', (100., 150.)),
                          ('descent', (150., 190.))])
        level = next(e for e in events if e['class'] == '平高')
        self.assertEqual(level['observed_spans_s'], [(40., 100.)])
        self.assertEqual(level['counter_spans_s'], [(80., 100.)])
        self.assertEqual(level['source'], 'gapfill')
        _, filled = infer.height_stage_evidence({'leg': track}, [level | {'observed_spans_s': [(40., 80.)]}])
        self.assertNotIn('平高', {event['class'] for event in filled})

    def test_height_gapfill_respects_existing_class_coverage(self):
        track = [point(i, float(20 * i)) for i in range(12)]
        occupied = dict(leg_id='leg', start_s=40., end_s=100., status='confirmed',
                        observed_spans_s=[(40., 100.)], **{'class': '平高'})
        _, additions = infer.height_stage_evidence({'leg': track}, [occupied])
        self.assertEqual([(e['start_s'], e['end_s'], e['source']) for e in additions],
                         [(0., 40., 'gapfill'), (100., 220., 'gapfill')])
        self.assertTrue(all(piece['source'] == 'gapfill' for e in additions for piece in e['evidence']))


class CheckpointFormatTests(unittest.TestCase):
    def test_v2_and_v3_select_distinct_encoder_shapes(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'model.pt'
            path.write_bytes(b'placeholder')
            for atoms, classes, channels, conv_channels in ((False, 12, 11, 11), (True, 15, 12, 20)):
                with self.subTest(atoms=atoms):
                    state = {'conv.0.weight': np.empty((16, conv_channels, 5)),
                             'scale.weight': np.empty((8, 4)), 'window.weight': np.empty((classes, 40))}
                    torch = Mock(load=Mock(return_value=state))
                    encoder = Mock()
                    factory = Mock(return_value=encoder)
                    with patch.dict(sys.modules, {'torch': torch}), patch.object(infer.trainer, 'model_class', return_value=factory) as make_model:
                        loaded = infer.load_checkpoint(path, None, None)
                    make_model.assert_called_once_with(multiscale=True, atoms=atoms)
                    factory.assert_called_once_with(16, channels)
                    encoder.load_state_dict.assert_called_once_with(state, strict=True)
                    self.assertEqual(len(loaded.thresholds), classes)
                    self.assertEqual(loaded[-1], infer.dataset.digest(path))
