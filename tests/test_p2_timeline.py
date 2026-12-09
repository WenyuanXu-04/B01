"""Independent P2 checks for confidence, temporal phase binding and recovery (@req REQ-50)."""
from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

from b01.tools.event_coverage import recover_events
from b01.tools.event_timeline import EventTimeline
from b01.tools.kinematics import Sample, Span, TrackSeries

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from p2_assertions import (
    LOW_CONFIDENCE, NO_TIME_ANCHOR, PHASE_NOT_DETECTED, SAMPLE_GAP,
    _scope_for_phase, _sequence_groups, check_phase, check_sequence,
)
from p1_assertions import PHASE
from p10_phases import observations, parse_sequence, verify_sequence


def line(step=10, count=51, gap=False):
    return TrackSeries(Sample(t, t * 0.0007, 0, 900, 78)
                       for i in range(count) if not (gap and 10 <= i <= 29) for t in [i * step])


class TimelineTests(unittest.TestCase):
    def test_window_distinguishes_presence_and_confident_conflict(self):
        timeline = EventTimeline(line(), {"height_hold": (Span(0, 130),), "height_down": (Span(130, 420),)})
        record = check_phase(timeline, "height_hold", "高度保持", Span(40, 100), mode="window")
        self.assertEqual(record["status"], "supported")
        self.assertEqual(record["actual"][0]["observed_intervals"], ({"start": 0, "end": 130},))
        self.assertEqual(record["actual"][0]["confidence_level"], "high")
        self.assertEqual(check_phase(timeline, "height_hold", "高度保持",
                                    Span(160, 280), mode="window")["status"], "contradicted")
        self.assertEqual(check_phase(timeline, "height_hold", "未出现高度保持",
                                    Span(40, 100), mode="window", negative=True)["status"], "contradicted")

    def test_previous_clock_checks_actual_onset_and_not_region_clip(self):
        text = "随后进入航路巡航"
        match = PHASE.search(text)
        mode, anchor = _scope_for_phase(text, match, (), Span(10, 120))
        self.assertEqual((mode, anchor), ("onset", Span(120, 120)))
        timeline = EventTimeline(line(), {"cruise": (Span(130, 320),)})
        founded = check_phase(timeline, "cruise", text, anchor, mode=mode, tolerance_s=16)
        self.assertEqual(founded["status"], "supported")
        self.assertEqual(founded["actual"][0]["onset_bracket"], {"start":120, "end":130})
        record = check_phase(timeline, "cruise", text, Span(200, 200), mode=mode,
                             visits=(Span(200, 270),), tolerance_s=16)
        self.assertEqual((record["status"], record["unknown_reason"]), ("unknown", LOW_CONFIDENCE))

    def test_four_unknown_causes(self):
        sparse = EventTimeline(line(gap=True), {"cruise": (Span(0, 20),)})
        window = check_phase(sparse, "cruise", "巡航", Span(110, 280), mode="window")
        self.assertEqual(window["unknown_reason"], SAMPLE_GAP)
        timeline = EventTimeline(line(), {"cruise": (Span(0, 20),)})
        self.assertEqual(check_phase(timeline, "cruise", "巡航")["unknown_reason"], LOW_CONFIDENCE)
        self.assertEqual(check_phase(timeline, "orbit", "盘旋")["unknown_reason"], PHASE_NOT_DETECTED)
        self.assertEqual(check_phase(timeline, "orbit", "盘旋", visits=())["unknown_reason"], NO_TIME_ANCHOR)

    def test_order_keeps_simultaneous_compound_phase_and_respects_visit(self):
        text = "减速爬升→平飞"
        groups = _sequence_groups(text)
        self.assertEqual(groups, [["decelerate", "height_up"], ["height_hold"]])
        timeline = EventTimeline(line(), {"decelerate": (Span(50, 120),),
            "height_up": (Span(70, 140),), "height_hold": (Span(160, 230),)})
        result = check_sequence(timeline, text, groups)
        self.assertEqual((result["status"], result["actual"][0]), ("supported", {"start": 70, "end": 120}))
        inverse = check_sequence(timeline, "平飞后爬升", [["height_hold"], ["height_up"]], (Span(60, 250),))
        self.assertEqual(inverse["status"], "contradicted")


class CoverageRecoveryTests(unittest.TestCase):
    def test_overlap_of_continuous_same_turn_cycles_extends_one_event(self):
        track = TrackSeries(Sample(i * 10, 0.02 * math.cos(i * math.pi / 18),
                                   0.01 * math.sin(i * math.pi / 18), 300, 60) for i in range(115))
        baseline = {"racetrack": (Span(0, 460), Span(300, 760), Span(620, 1080))}
        recovery = recover_events(track, baseline, 4)
        self.assertEqual(recovery["racetrack"], (Span(0, 1080),))
        broken = TrackSeries(p for p in track.samples if not 450 <= p.t <= 630)
        self.assertFalse(any(s.start == 0 and s.end == 1080
                             for s in recover_events(broken, baseline, 4).get("racetrack", ())))

    def test_takeoff_with_moving_ground_lead_in(self):
        track = TrackSeries([Sample(0, 0, 0, 15, 5), Sample(8, 0.001, 0, 15, 21),
            Sample(16, 0.003, 0, 130, 47), Sample(24, 0.007, 0, 240, 56),
            Sample(34, 0.012, 0, 380, 64)])
        recovered = recover_events(track, {}, 4.9)["takeoff"]
        self.assertEqual(recovered, (Span(0, 24),))
        spike = TrackSeries([track.samples[0], Sample(8, 0.001, 0, 6000, 235), *track.samples[2:]])
        self.assertFalse(recover_events(spike, {}, 4.9).get("takeoff"))
        self.assertFalse(recover_events(TrackSeries(track.samples[1:]), {}, 4.9).get("takeoff"))

    def test_sustained_height_plateau_and_descent_have_distinct_evidence(self):
        samples = [Sample(10 * i, 0.006 * i, 0, 1200 + (i % 3 - 1) * 5, 65) for i in range(61)]
        samples.extend(Sample(i * 10, 0.006 * i, 0, 1200 - (i - 60) * 11 + (i % 3) * 3, 65)
                       for i in range(61, 131))
        track = TrackSeries(samples)
        events = recover_events(track, {}, 4.9)
        self.assertTrue(events["height_hold"])
        self.assertTrue(events["height_down"])
        self.assertLessEqual(events["height_hold"][-1].end, events["height_down"][0].start)


class P10SequenceEvidenceTests(unittest.TestCase):
    def test_reverse_requires_observed_order_and_keeps_missing_unknown(self):
        track = line()
        timeline = EventTimeline(track, {"height_up": (Span(10, 120),),
                                         "height_down": (Span(200, 360),)})
        self.assertEqual(verify_sequence(timeline, "下降→爬升", parse_sequence("下降→爬升"))["status"], "contradicted")
        text = "平飞→爬升"
        self.assertEqual(verify_sequence(timeline, text, parse_sequence(text))["status"], "unknown")
        sparse = EventTimeline(line(gap=True), {"height_up": (Span(0, 80),), "height_down": (Span(300, 490),)})
        self.assertEqual(verify_sequence(sparse, "下降→爬升", parse_sequence("下降→爬升"))["status"], "unknown")

    def test_order_can_use_a_supported_alternative_boundary(self):
        text = "爬升转换为平飞"
        timeline = EventTimeline(line(), {"height_up": (Span(0, 100), Span(0, 160)),
                                         "height_hold": (Span(100, 220),)})
        groups = parse_sequence(text)
        self.assertEqual(groups, [["height_up"], ["height_hold"]])
        result = verify_sequence(timeline, text, groups)
        self.assertEqual(result["status"], "supported")
        self.assertEqual(result["actual"][0]["end"], 100)

    def test_straight_geometry_and_return_are_separate_evidence(self):
        track = TrackSeries(Sample(i * 10, min(i, 10) * 0.006 - max(i - 10, 0) * 0.006, 0, 900, 78)
                            for i in range(21))
        recovered = observations(track, {}, {}, 4.0)
        self.assertEqual(recovered["straight_level"], [Span(0, 100), Span(100, 200)])
        self.assertEqual(recovered["out_and_back"], [Span(0, 200)])
        self.assertEqual(parse_sequence("直线飞行→往返巡航"), [["straight_level"], ["out_and_back"]])
        self.assertFalse(observations(line(), {}, {}, 4.0)["out_and_back"])


if __name__ == "__main__":
    unittest.main()
