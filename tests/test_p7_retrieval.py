"""Targeted checks for P7 continuity, graded matching and listwise subset selection."""
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timezone
from math import cos, pi, sin
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from b01.models.llm_client import LLMConfig
from b01.tools.continuous_events import _legs, _maximal, _racetrack_onsets, merge_compatible_events
from b01.tools.kinematics import Sample, Span, TrackSeries
from p5_candidates import prepare
from p5_graphs import compile_graph
from p5_retrieval import RankingChatClient
from p7_retrieval import scan
from p7_scoring import score_chain, upper_bound
from test_p5_pipeline import REGION, ranked


def straight(times, heights):
    return TrackSeries(Sample(t, 100 + t * 0.001, 30, z, 90) for t, z in zip(times, heights, strict=True))


class ContinuousEventsTests(unittest.TestCase):
    def test_level_straights_subsume_fragments_and_stop_at_sample_gaps(self):
        times = [*range(0, 601, 10), *range(900, 1201, 10)]
        track = straight(times, [4000 + 4 * (index % 2) for index in range(len(times))])
        merged = merge_compatible_events(track, {"cruise": (Span(10, 30), Span(50, 100))}, 5)
        self.assertEqual(merged["cruise"], (Span(0, 600), Span(900, 1200)))

    def test_monotonic_climb_bridges_short_plateau_and_stops_at_reversal(self):
        heights = [4000, 4020, 4040, 4040, 4041, 4065, 4085, 4065, 4045, 4025]
        track = straight(range(0, 100, 10), heights)
        merged = merge_compatible_events(track, {}, 5)
        self.assertEqual(merged["height_up"], (Span(0, 60),))
        self.assertEqual(merged["height_down"], (Span(60, 90),))

    def test_continuous_same_direction_laps_are_one_orbit(self):
        track = TrackSeries(Sample(i * 10, 110 + .025 * cos(i * pi / 18), 30 + .022 * sin(i * pi / 18),
                                   3500, 85) for i in range(73))
        merged = merge_compatible_events(track, {"orbit": (Span(0, 360), Span(360, 720))}, 5)
        self.assertEqual(merged["orbit"], (Span(0, 720),))
        self.assertEqual(merged["racetrack"], ())

    def test_older_broad_detection_does_not_remove_a_distinct_onset(self):
        broad, later = Span(401, 1106), Span(497, 1097)
        self.assertEqual(_maximal((broad, later), ()), (broad, later))
        self.assertEqual(_maximal((broad, later), (Span(497, 1106),)), (broad, Span(497, 1106)))

    def test_low_speed_cruise_requires_level_straight_motion(self):
        times = range(0, 601, 10)
        stable = TrackSeries(Sample(t, t * .0004, 0, 900 + 10 * (t % 30 == 0), 46) for t in times)
        climbing = TrackSeries(Sample(t, t * .0004, 0, 900 + t, 46) for t in times)
        stationary = TrackSeries(Sample(t, 0, 0, 900, 46) for t in times)
        self.assertIn(Span(0, 600), merge_compatible_events(stable, {}, 5)["cruise"])
        for track in (climbing, stationary):
            self.assertFalse(merge_compatible_events(track, {}, 5)["cruise"])

    def test_long_altitude_wave_and_rejects_drift(self):
        times = range(0, 1801, 10)
        wave = straight(times, [1000 + 100 * sin(t * pi / 120) for t in times])
        drift = straight(times, [1000 + t for t in times])
        self.assertGreaterEqual(max(s.seconds for s in merge_compatible_events(wave, {}, 5)["height_fluctuation"]), 1200)
        self.assertFalse(merge_compatible_events(drift, {}, 5)["height_fluctuation"])

    def test_racetrack_onset_uses_prior_turn_and_rejects_straight(self):
        times = range(0, 601, 10)
        turning = TrackSeries(Sample(t, .025 * cos(t * pi / 150), .025 * sin(t * pi / 150), 1000, 50)
                              for t in times)
        known = (Span(120, 600),)
        self.assertTrue(any(span.start < 60 for span in _racetrack_onsets(turning, _legs(turning), known)))
        level = straight(times, [1000] * len(times))
        self.assertFalse(_racetrack_onsets(level, _legs(level), known))


class ExplicitQueryAnchorTests(unittest.TestCase):
    def test_acceleration_anchor_binds_to_complex_end(self):
        text = "持续达15分钟的其他复杂机动。直接转为持续加速，加速过程的开始时刻位于复杂机动结束前2分钟至结束后1分钟之间。"
        graph = compile_graph(SimpleNamespace(identifier="fresh-x", instruction=text, regions=()))
        self.assertIn(["event_offset", "start", "e2", "end", "e1", -120, 60], graph["relations"])

    def test_region_dwell_and_exit_both_anchor_to_cruise(self):
        text = ("至少5分钟的航路巡航直接转为其他复杂机动。出现一次在区域 A内的停留，"
                "该停留与航路巡航重叠时长至少5分钟，且离开区域 A的时间完整落在航路巡航开始后3至9分钟之间。")
        graph = compile_graph(SimpleNamespace(identifier="fresh-y", instruction=text,
                                              regions=(SimpleNamespace(identifier="区域 A"),)))
        self.assertIn(["coincide", ["r1", "e1"], 300], graph["relations"])
        self.assertIn(["boundary_offset", "exit", "r1", ["e1"], 180, 540], graph["relations"])
        self.assertFalse(any(rel[0] == "coincide" and "e2" in rel[1] for rel in graph["relations"]))


class SoftRankingTests(unittest.TestCase):
    def test_full_phase_and_partial_order_keep_candidate_in_the_pool(self):
        q = SimpleNamespace(identifier="example", regions=())
        graph = {"events": {"a": ["cruise", 30], "b": ["orbit", 30]},
                 "relations": [["direct", "a", "b", 75]]}
        case = prepare(q, graph)
        choices = {"a": (Span(0, 40),), "b": (Span(180, 220),)}
        score, chain, checks = score_chain(None, case, choices, {}, {}, {}, [])
        self.assertEqual(chain["b"], Span(180, 220))
        self.assertLess(score, upper_bound(case, choices, []))
        self.assertGreater(score, 0)
        order_check = next(row for row in checks if row["id"] == "R1")
        self.assertEqual(order_check["status"], "部分")
        self.assertEqual(order_check["observed"]["gap_s"], 140)

    def test_shortlist_rerank_can_drop_candidates_and_preserves_unique_subset(self):
        query = SimpleNamespace(top_k=2)
        entry = {"candidates": [{"id": "first"}, {"id": "second"}, {"id": "third"}]}
        client = RankingChatClient(LLMConfig("Qwen3-4B-AWQ", "http://mock.invalid", backoff_s=0))
        with patch.object(client, "_post", side_effect=[ranked([3, 3]), ranked([3, 1])]):
            picked = client.rank(query, entry, "evidence", shortlist=True)
        self.assertEqual(picked["ids"], ["third", "first"])
        self.assertEqual(picked["attempts"], 2)
        with patch.object(client, "_post", side_effect=[ranked([4, 1]), ranked([1, 1])]):
            fallback = client.rank(query, entry, "evidence", shortlist=True)
        self.assertEqual(fallback["ids"], ["first", "second"])
        self.assertEqual(fallback["status"], "fallback")

    def test_completion_preserves_necessary_tracks_and_duration_priority(self):
        query = SimpleNamespace(identifier="fill-case", regions=(REGION,), top_k=2)
        graph = {"events": {"cruise": ["cruise", 30], "region": ["region", 0, REGION.identifier]}, "relations": []}
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        tracks = [
            SimpleNamespace(identifier=name, start_time=start, series=TrackSeries(
                (Sample(0, lon, .5, 500, 80), Sample(end, lon + .1, .5, 500, 80))))
            for name, lon, end in (("short", .1, 20), ("outside", 2.0, 100), ("valid", .1, 100))
        ]
        with patch.object(TrackSeries, "from_trajectory", side_effect=lambda trajectory: trajectory.series):
            pools, counts, _ = scan(tracks, [prepare(query, graph)], 5, allow_fill=True)
            self.assertEqual(counts["fill-case"]["necessary_pool"], 1)
            self.assertEqual([row["id"] for row in pools["fill-case"]], ["valid", "outside", "short"])
            self.assertEqual([row["candidate_source"] for row in pools["fill-case"]], ["strict", "fill", "fill"])
            self.assertFalse(pools["fill-case"][1]["relaxation"]["below_duration_floor"])
            self.assertTrue(pools["fill-case"][2]["relaxation"]["below_duration_floor"])

            query.top_k = 1
            pools, _, _ = scan(tracks, [prepare(query, graph)], 5, allow_fill=True)
            self.assertEqual([row["id"] for row in pools["fill-case"]], ["valid"])

    def test_listwise_completion_cannot_drop_the_necessary_candidate(self):
        query = SimpleNamespace(top_k=2)
        entry = {"candidates": [{"id": "kept"}, {"id": "fill_one", "relaxation": {"region": True}},
                                {"id": "fill_two", "relaxation": {"region": True}}]}
        client = RankingChatClient(LLMConfig("Qwen3-4B-AWQ", "http://mock.invalid", backoff_s=0))
        with patch.object(client, "_post", side_effect=[ranked([2, 3]), ranked([3, 1])]):
            result = client.rank(query, entry, "evidence", shortlist=True)
        self.assertEqual((result["ids"], result["attempts"]), (["fill_two", "kept"], 2))


if __name__ == "__main__":
    unittest.main()
