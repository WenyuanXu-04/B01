"""P31 interval compatibility and zero-score tiebreak regressions (@req REQ-58)."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from p31_task1_verify import (Span, VerifyGraph, Witness, allocated_chain, cohort, counter, decision,
                              grouped_results, infer, joined_window_scores, phrase, question_limit,
                              racetrack_diagnostic, regional_diagnostic, representative_events, speed_funnel,
                              time_of, verify_option)


class CohortTests(unittest.TestCase):
    def test_limit_accepts_positive_numbers_and_all(self):
        self.assertEqual([question_limit(v) for v in ('1', '20', '83', '250', 'all')],
                         [1, 20, 83, 250, 'all'])
        for value in ('0', '-5', '3.2', 'everything'):
            with self.subTest(value=value), self.assertRaises(argparse.ArgumentTypeError):
                question_limit(value)

    def test_expansion_preserves_pilot_and_routes_regions_to_observations(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            task = root / 'task1'
            task.mkdir()
            segment_ids = [f'seg_{i:06d}' for i in range(75)]
            rule_ids = [f'region_{i:06d}' for i in range(7)]
            event_id = 'region_000052'
            region_ids = rule_ids + [event_id]
            segment_path = task / '01_segment_questions.jsonl'
            segment_path.write_text('\n'.join(json.dumps({'样本编号': i}) for i in reversed(segment_ids)),
                                    encoding='utf-8')
            region_path = task / '02_region_questions.jsonl'
            ties = root / 'ties.json'
            roster = [(i, 'segment') for i in segment_ids] + [(i, 'region_rule') for i in rule_ids]
            records = [dict(sample_id=i, kind=k, zero_options=list('ABCD'))
                       for i, k in reversed(roster + [(event_id, 'region_event')])]
            records.append(dict(sample_id='other', kind='segment', zero_options=list('ABC')))
            ties.write_text(json.dumps(dict(rows=records)), encoding='utf-8')
            pilot, small = cohort(segment_path, ties, 20)
            self.assertIsNone(small['region_questions_sha256'])
            self.assertEqual(list(small['case_kinds']), segment_ids[:20])
            self.assertEqual(len(pilot), 20)
            with self.assertRaises(FileNotFoundError):
                cohort(segment_path, ties, 76)

            def region(identifier):
                stem = '目标在相对时刻0至2秒是否进入区域a？' if identifier == event_id else (
                    '[区域规则]\n区域a：\n规则 1. 速度不得超过 50 m/s\n[题目内容]\n关于区域a选哪项？')
                return {'样本编号': identifier,
                        '文本指令': stem + '\n' + '\n'.join(f'{k}. 区域a：未发生新的进入' for k in 'ABCD'),
                        '区域': [{'区域编号': 'a', '类型': '多边形', '坐标': [[0, 0], [4, 0], [4, 4], [0, 4]]}],
                        '航迹数据': {'航迹编号': identifier, '起始时间': '2026-01-01T00:00:00Z',
                                     '点位序列': [{'时间戳': t, '经度': 1, '纬度': 1, '高度': 20, '速度': 80}
                                                  for t in (0, 1, 2)]}}

            region_path.write_text('\n'.join(json.dumps(region(i)) for i in reversed(region_ids)), encoding='utf-8')
            questions, selection = cohort(segment_path, ties, 'all')
            self.assertEqual(questions[:20], pilot)
            self.assertEqual(list(selection['case_kinds']), segment_ids + region_ids)
            self.assertEqual(selection['eligible_by_group'], dict(segment=75, region_rule=7, region_event=1))
            self.assertEqual(cohort(segment_path, ties, 250), (questions, selection))

            checkpoint, args = object(), object()
            with patch.object(infer, 'timeline', return_value={'events': []}) as timeline:
                audit = regional_diagnostic(questions[-1], 'region_event', checkpoint, args)
                timeline.assert_called_once()
                self.assertEqual(timeline.call_args.args[2][0].gs, 80.)
                self.assertEqual(timeline.call_args.args[3:5], (checkpoint, args))
            self.assertIsNone(audit['unique_decidable'])
            self.assertEqual(audit['model_evidence'], {'events': []})
            result = grouped_results(selection, [], [audit], [{'case_id': rule_ids[0]}], False)
            self.assertEqual(result['region_event']['assertion_counts']['supported'], 4)
            self.assertEqual(result['region_event']['assessed_questions'], 0)
            self.assertIsNone(result['region_event']['unique_decidable_fraction'])
            self.assertEqual(result['region_rule']['failed_questions'], 1)


class EventIntervalTests(unittest.TestCase):
    def test_mixed_event_and_observability_ranges_in_assertion_graph(self):
        mixed_observation = {
            label: dict(observed=[[0, 300], (350, 800)], evaluated=[(0, 800)], uncertain=[[450, 500]])
            for label in ('straight', 'orbit')
        }
        events = [
            dict(event_id='phase', leg_id='leg', start_s=0, end_s=250, status='confirmed',
                 source='phase', evidence=[{'span_s': (0, 250)}], **{'class': 'straight'}),
            dict(event_id='model', leg_id='leg', start_s=(300, 310), end_s=[690, 700], status='confirmed',
                 source='model', arc_start_s=[300, 310], arc_end_s=(690, 700), **{'class': 'orbit'}),
        ]
        start = datetime(2025, 1, 1, tzinfo=timezone.utc)
        mixed = verify_option('直线飞行 → 盘旋绕飞', start, Span(0, 800), events, {}, 5., mixed_observation)
        normalized = [
            events[0] | dict(start_s=0., end_s=250.),
            events[1] | dict(start_s=300., end_s=700., arc_start_s=300., arc_end_s=700.),
        ]
        canonical_observation = {
            label: {key: [tuple(map(float, pair)) for pair in intervals] for key, intervals in data.items()}
            for label, data in mixed_observation.items()
        }
        canonical = verify_option('直线飞行 → 盘旋绕飞', start, Span(0, 800), normalized, {}, 5., canonical_observation)
        self.assertEqual(mixed, canonical)
        self.assertEqual([row['verdict'] for row in mixed['assertions']], ['supported'] * 3)
        self.assertEqual(mixed['assertions'][-1]['evidence_ids'], ['model', 'phase'])
        self.assertEqual(events[1]['arc_start_s'], [300, 310])
        self.assertEqual(time_of(events[1]), (300., 700.))
        self.assertEqual(infer.union_intervals([[0, 30], (20, 40), [50, 60]]), [(0., 40.), (50., 60.)])

    def test_gap_remains_unknown_at_explicit_time_and_excludes_coverage(self):
        event = dict(event_id='speed', leg_id='leg', start_s=0., end_s=100., status='confirmed',
                     observed_spans_s=[(0., 30.), (70., 100.)], **{'class': '减速'})
        visibility = {'deceleration': dict(observed=[(0, 30), (70, 100)], evaluated=[(0, 100)])}
        node = dict(id='n1', label='decel', kind='atom', negative=False,
                    modifiers={}, min_duration_s=0, window_s=(0., 100.))
        graph = VerifyGraph({'nodes': [node], 'edges': []}, Span(0, 100), [event], visibility, {}, {}, 5.)
        check = graph.verify('n1')
        self.assertEqual(check.verdict, 'unknown')
        self.assertAlmostEqual(check.detail['event_coverage'], .6)
        check = graph.verify('n1', (40., 60.))
        self.assertEqual(check.verdict, 'unknown')
        self.assertEqual(check.detail['event_coverage'], 0.)
        self.assertEqual(graph.verify('n1', (50., 50.)).verdict, 'unknown')
        self.assertEqual(graph.verify('n1', (20., 20.)).verdict, 'supported')

    def test_funnel_distinguishes_absent_labels_and_counts_retained_model_ids(self):
        windows = [dict(scale='mid', geometry_proxy_labels={'accel': 0, 'decel': None},
                        triggered_atoms=['decel'], localized_events={'decel': 2}, localization_failures={}),
                   dict(scale='mid', geometry_proxy_labels={'accel': 0, 'decel': 1},
                        triggered_atoms=['decel'], localized_events={},
                        localization_failures={'decel': 'below_min_localized_duration'})]
        model = dict(event_id='model', evidence=[dict(atom='decel', scale='mid')], **{'class': '减速'})
        measured = dict(event_id='other', evidence=[], **{'class': '减速'})
        options = {'A': {'assertions': [dict(kind='event', label='decel', verdict='supported', evidence_ids=['model']),
                                        dict(kind='event', label='decel', verdict='supported', evidence_ids=['other'])]}}
        row = speed_funnel(windows, [model, measured], options)['mid']['decel']
        self.assertIsNone(row['valid_label_windows'])
        self.assertIsNone(row['positive_label_windows'])
        self.assertEqual(row['proxy_valid_label_windows'], 1)
        self.assertEqual(row['proxy_positive_label_windows'], 1)
        self.assertEqual(row['threshold_windows'], 2)
        self.assertEqual(row['localized_events'], 2)
        self.assertEqual(row['table_events'], 1)
        self.assertEqual(row['supported_assertions'], 1)


class StageAllocationTests(unittest.TestCase):
    def test_representatives_keep_distinct_anchor_positions_without_covered_straights(self):
        def event(label, eid, lo, hi):
            return dict(event_id=eid, leg_id='leg', start_s=lo, end_s=hi,
                        source='model', status='confirmed', confidence=.8, **{'class': label})

        events = [event('直线', 'before', 0., 180.), event('直线', 'inside', 200., 330.),
                  event('直线', 'after', 350., 390.), event('盘旋', 'orbit', 180., 350.)]
        self.assertEqual(representative_events(events, 2, {'直线', '盘旋'})['直线'], ['before', 'after'])
        events = [event('匀速', 'old-long', 0., 300.), event('匀速', 'old-long2', 350., 650.),
                  event('匀速', 'between', 850., 1050.),
                  event('减速', 'down', 730., 800.), event('加速', 'up', 1100., 1150.)]
        self.assertEqual(representative_events(events, 2, {'减速', '加速', '匀速'})['匀速'], ['old-long', 'between'])

    def test_replay_scores_require_matching_window_identity(self):
        row = dict(leg_id='leg', scale='mid', window_start_s=0., observed_start_s=0., observed_end_s=240.,
                   points=12, short_context=False, eligible_atoms=['accel'], triggered_atoms=['accel'],
                   localized_events={}, localization_failures={'accel': 'below_min_localized_duration'})
        scores = row | {'triggered_probabilities': {'accel': .8}}
        self.assertEqual(joined_window_scores([row], [scores]), [scores])
        for invalid in (scores | {'observed_end_s': 239.}, scores | {'triggered_probabilities': {}}):
            with self.assertRaises(ValueError):
                joined_window_scores([row], [invalid])

    def test_height_hold_alias_keeps_height_scope_separate_from_general_cruise(self):
        start = datetime(2025, 1, 1, tzinfo=timezone.utc)
        span = Span(0, 300)
        text = '下降 → 巡航保持 → 爬升'
        scoped = phrase.parse_option(text, start, span, '请选择各阶段的高度变化顺序')
        ordinary = phrase.parse_option(text, start, span, '请选择飞行方式')
        self.assertTrue(scoped['height_sequence'])
        self.assertEqual([(n['label'], n['min_duration_s']) for n in scoped['nodes']],
                         [('descent', 30), ('level', 60), ('climb', 30)])
        self.assertIn('cruise', {n['label'] for n in ordinary['nodes']})

    def test_shape_audit_reports_missing_continuous_turn_from_raw_data(self):
        points = [infer.v1.Point(i, float(i * 10), 25., 120. + i * .002, 500., 50., 90., -1, 0, None, None, None)
                  for i in range(13)]
        result = racetrack_diagnostic({'leg': points}, [], None)
        self.assertEqual(result['status'], 'unknown')
        self.assertEqual(result['reason'], 'racetrack_insufficient_continuous_turns')
        self.assertTrue(result['by_leg']['leg']['straights'])
        self.assertEqual(result['stage_counts']['turns_passing_min_angle'], 0)

    def test_crossing_phases_allocate_on_observed_cut(self):
        nodes = [dict(id=k, label=label, kind='atom', modifiers={}, min_duration_s=minimum, window_s=None)
                 for k, label, minimum in [('a','accel',90), ('b','steady',85), ('c','decel',25)]]
        points = [infer.v1.Point(i, float(i * 5), 25., 120., 500., 50., 90., -1, 0, None, None, None)
                  for i in range(45)]
        phases = {'a': [Witness((0.,100.), 'leg', ('a',))],
                  'b': [Witness((80.,180.), 'leg', ('b',))],
                  'c': [Witness((175.,220.), 'leg', ('c',))]}
        events = [dict(event_id=k, leg_id='leg', start_s=phases[k][0].interval[0],
                       end_s=phases[k][0].interval[1], status='confirmed', **{'class': node['label']})
                  for node in nodes for k in (node['id'],)]
        verifier = VerifyGraph({'nodes': nodes, 'edges': []}, Span(0, 220), events, {}, {'leg': points}, {}, 5.)
        result = allocated_chain(verifier, ['a','b','c'], phases, True, {'a': {'FIRST'}, 'c': {'LAST'}})
        self.assertEqual([w.interval for w in result], [(0.,90.),(90.,175.),(175.,220.)])

        # A nested interval, reused ID or an unobserved cut cannot manufacture independent phases.
        for middle in (Witness((80.,95.), 'leg', ('b',)),
                       Witness((80.,180.), 'leg', ('a',)),
                       Witness((80.,180.), 'leg', ('b',), support=((80.,95.),(155.,180.)))):
            with self.subTest(middle=middle):
                self.assertIsNone(allocated_chain(verifier, ['a','b','c'], phases | {'b': [middle]}, True, {}))
        nodes[0]['window_s'] = (98., 98.)
        self.assertIsNone(allocated_chain(verifier, ['a','b','c'], phases, True, {}))

    def test_short_speed_fragments_do_not_extend_sustained_proof(self):
        base = dict(leg_id='leg', status='confirmed', source='model', evidence=[], boundary_status='observed')
        events = [infer.canonical_event(dict(base, event_id='short', start_s=0., end_s=90., **{'class': 'steady_short'})),
                  infer.canonical_event(dict(base, event_id='mid', start_s=85., end_s=240., **{'class': 'steady_speed'}))]
        episode, = infer.merge_v3_events(events)
        self.assertEqual((episode['start_s'], episode['end_s']), (0., 240.))
        node = dict(id='n1', label='steady', kind='atom', negative=False,
                    modifiers={}, min_duration_s=180, window_s=None)
        graph = VerifyGraph({'nodes': [node], 'edges': []}, Span(0, 240), [episode], {}, {}, {}, 5.)
        self.assertEqual([w.interval for w in graph.event_matches(node)], [(85., 240.)])
        self.assertEqual(graph.verify('n1').verdict, 'unknown')


def choice(*, unknown=0, contradicted=False, unparsed=0):
    proof = [counter('absence', 'orbit', (0., 90.), [], 'missing')] if contradicted else []
    assertion = dict(id='n1', canonical='orbit', verdict='contradicted' if contradicted else 'supported',
                     counterevidence=proof)
    return dict(graph={'roots': ['n1']}, assertions=[assertion], scored_assertion_ids=['n1'],
                supports=int(not contradicted), contradictions=int(contradicted), unknown=unknown,
                unparsed=unparsed, coverage=1 / (1 + unknown + unparsed))


class DecisionTests(unittest.TestCase):
    def test_one_fully_verified_minimum_breaks_zero_score_tie(self):
        result = decision({'A': choice(unknown=3), 'B': choice(), 'C': choice(contradicted=True)}, False)
        self.assertEqual(result['least_contradictions'], ['A', 'B'])
        self.assertEqual(result['selected_option'], 'B')
        self.assertEqual(result['tiebreak_reason'], 'fully_verified_unique')
        self.assertFalse(result['round011_full_evidence_unique'])

    def test_complete_ties_and_unresolved_text_do_not_break_ties(self):
        for choices in ({'A': choice(), 'B': choice(), 'C': choice(unknown=2)},
                        {'A': choice(unknown=1), 'B': choice(unknown=2)},
                        {'A': choice(), 'B': choice(unparsed=1)}):
            with self.subTest(choices=choices):
                self.assertIsNone(decision(choices, False)['selected_option'])

    def test_strict_zero_fallback_and_nonzero_rejection(self):
        result = decision({'A': choice(unknown=2), 'B': choice(contradicted=True)}, False)
        self.assertEqual(result['selected_option'], 'A')
        self.assertIsNone(result['tiebreak_reason'])
        nonzero = decision({'A': choice(contradicted=True), 'B': choice(contradicted=True, unknown=2)}, False)
        self.assertEqual(nonzero['minimum_score'], 1)
        self.assertIsNone(nonzero['selected_option'])
