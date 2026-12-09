"""Clock compilation regression for the P15 daypart audit (@req REQ-39)."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from p5_graphs import PERIOD_POLICIES, absolute_time_description, compile_graph, time_bounds
from p15_time_audit import prepare_audit


class TimeWindowTests(unittest.TestCase):
    def test_explicit_ranges_remain_utc_with_rollover(self):
        text = "起飞时间在2025年9月30日23:01:00至01:02:00"
        expected = ("2025-09-30T23:01:00+00:00", "2025-10-01T01:02:00+00:00")
        for policy in PERIOD_POLICIES:
            self.assertEqual(time_bounds(text, period_policy=policy), (expected, "takeoff"))
        self.assertEqual(absolute_time_description(text), ("clock", "2025年9月30日23:01:00至01:02:00", None))

    def test_shanghai_night_stops_at_local_midnight_or_next_morning(self):
        text = "起飞时间为2025年9月10日夜间"
        bounds = [time_bounds(text, period_policy=policy) for policy in PERIOD_POLICIES]
        self.assertEqual(bounds, [
            (("2025-09-10T18:00:00+00:00", "2025-09-11T06:00:00+00:00"), "takeoff"),
            (("2025-09-10T10:00:00+00:00", "2025-09-10T16:00:00+00:00"), "takeoff"),
            (("2025-09-10T10:00:00+00:00", "2025-09-10T22:00:00+00:00"), "takeoff"),
        ])

    def test_local_dawn_crosses_into_previous_utc_date(self):
        text = "2025年1月1日凌晨起始"
        expected = ("2024-12-31T16:00:00+00:00", "2024-12-31T22:00:00+00:00")
        for policy in PERIOD_POLICIES[1:]:
            self.assertEqual(time_bounds(text, period_policy=policy), (expected, None))
        self.assertEqual(time_bounds("盘旋开始前3至5分钟进入区域"), ((), None))

    def test_frozen_graph_variants_only_change_bounds(self):
        q = SimpleNamespace(identifier="scenario", instruction="2025年8月4日夜间先盘旋，随后进行跑道巡逻。", regions=())
        frozen = compile_graph(q)
        audited = prepare_audit(q, frozen, {})
        for case in audited.variants.values():
            self.assertEqual({key: value for key, value in case.graph.items() if key != "start_utc"},
                             {key: value for key, value in frozen.items() if key != "start_utc"})
        self.assertNotEqual(audited.variants["shanghai_day"].bounds, audited.original.bounds)


if __name__ == "__main__":
    unittest.main()
