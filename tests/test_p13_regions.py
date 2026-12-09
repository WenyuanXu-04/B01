"""Analytical crossing, gap and boundary policy counterexamples (@req REQ-49)."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import sys
import unittest

from b01.data.schemas import Region
from b01.tools.geometry import BoundaryPolicy
from b01.tools.kinematics import RegionClip, Sample, Span, TrackSeries
from b01.tools.region_intervals import CrossingWindows, EvidenceRegionClip, RegionPath, sampled_windows

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from p1_retrieval import check_relation


def rectangle(lower=0, upper=1):
    vertices = tuple((Decimal(str(x)), Decimal(str(y))) for x, y in
                     ((lower, 0), (upper, 0), (upper, 1), (lower, 1)))
    return Region("a", "多边形", vertices, "边界")


class RegionIntervalsTests(unittest.TestCase):
    def test_both_outside_interpolated_traversal_and_original_bracket(self):
        region = rectangle()
        track = TrackSeries([Sample(0, -1, .5), Sample(90, 2, .5)])
        clip = EvidenceRegionClip(region)
        result = clip.observe(RegionPath(track))
        self.assertEqual(result.visits, (Span(30, 60),))
        self.assertEqual(RegionClip(region).visits(track), result.visits)
        self.assertEqual([(e.time, e.entering, e.bracket, e.interpolated) for e in result.crossings()],
                         [(30, True, Span(0, 90), True), (60, False, Span(0, 90), True)])
        self.assertFalse(sampled_windows(clip, track).contact)
        chain = {"r": result.visits[0], "e": Span(0, 50)}
        rule = ["boundary_offset", "enter", "r", ["e"], 25, 35]
        self.assertTrue(check_relation(rule, chain, track, {"r": CrossingWindows(result, True)}, {}))
        self.assertFalse(check_relation(rule, chain, track, {"r": CrossingWindows(result, False)}, {}))

    def test_one_unobserved_cadence_slot_can_join_but_two_cannot(self):
        clip = EvidenceRegionClip(rectangle())
        lines = lambda times: TrackSeries([Sample(t, .1 + t / 1000, .5) for t in times], max_gap=25)
        track = lines([0, 20, 60, 80])
        self.assertEqual(clip.observe(RegionPath(track)).visits, (Span(0, 80),))
        original = clip.observe(RegionPath(track, repair_single_gap=False))
        self.assertEqual(original.visits, (Span(0, 20), Span(60, 80)))
        self.assertEqual(clip.observe(RegionPath(lines([0, 20, 80, 100]))).visits, (Span(0, 20), Span(80, 100)))

    def test_missing_position_can_join_but_observed_outside_or_conflict_cannot(self):
        clip = EvidenceRegionClip(rectangle())
        a, b, c, d = [Sample(t, .5, .5) for t in (0, 10, 30, 40)]
        unknown = TrackSeries([a, b, Sample(20), c, d], max_gap=12)
        result = clip.observe(RegionPath(unknown))
        self.assertEqual(result.visits, (Span(0, 40),))
        self.assertFalse(result.crossings())
        blocked = clip.observe(RegionPath(unknown, blocked_times={20}))
        self.assertEqual(blocked.visits, (Span(0, 10), Span(30, 40)))
        outside = TrackSeries([a, b, Sample(20, 2, .5), c, d], max_gap=12)
        witnessed = clip.observe(RegionPath(outside))
        self.assertEqual(len(witnessed.visits), 2)
        self.assertEqual([event.entering for event in witnessed.crossings()], [False, True])

    def test_starting_inside_counts_dwell_without_fabricating_entry(self):
        clip = EvidenceRegionClip(rectangle())
        track = TrackSeries([Sample(0, .5, .5), Sample(10, .75, .5), Sample(20, 1.25, .5)])
        obs = clip.observe(RegionPath(track))
        self.assertEqual(obs.visits, (Span(0, 15),))
        self.assertEqual([(item.time, item.entering) for item in obs.crossings()], [(15, False)])

    def test_boundary_can_be_included_excluded_or_unresolved(self):
        track = TrackSeries([Sample(0, .1, 0), Sample(20, .8, 0)])
        path = RegionPath(track)
        edge = rectangle()
        self.assertEqual(EvidenceRegionClip(edge, BoundaryPolicy.INCLUDE).observe(path).visits, (Span(0, 20),))
        self.assertFalse(EvidenceRegionClip(edge, BoundaryPolicy.EXCLUDE).observe(path).contact)
        unknown = EvidenceRegionClip(edge, BoundaryPolicy.UNRESOLVED)
        self.assertIsNone(unknown.membership((.5, 0)))
        self.assertFalse(unknown.observe(path).contact)

    def test_short_between_sample_visit_has_both_boundary_events(self):
        clip = EvidenceRegionClip(rectangle(0, .001))
        track = TrackSeries([Sample(0, -1, .5), Sample(1, 1, .5)])
        result = clip.observe(RegionPath(track))
        self.assertEqual([event.entering for event in result.crossings()], [True, False])
        self.assertAlmostEqual(result.visits[0].seconds, .0005)


if __name__ == "__main__":
    unittest.main()
