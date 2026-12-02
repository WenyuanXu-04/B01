"""Independent analytical cases for P1 window facts and all detector families."""
from __future__ import annotations

import math
import sys
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from b01.data.schemas import Region
from b01.tools.events import detect_events
from b01.tools.kinematics import RegionClip, Sample, Span, TrackSeries

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from p1_assertions import _angular_evidence, anchors_for, numerical_assertions
from p1_retrieval import match_chain


def linear(heights, speeds, step=10):
    lon = 0.0
    samples = []
    for i, (height, speed) in enumerate(zip(heights, speeds)):
        if i:
            lon += (speed or 0) * step / 111_195
        samples.append(Sample(i * step, lon, 0, height, speed, 90))
    return TrackSeries(samples)


def polygon(xmin=0.002, xmax=0.005, ymin=-0.01, ymax=0.01):
    vertices = tuple((Decimal(str(x)), Decimal(str(y))) for x, y in (
        (xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax)))
    return RegionClip(Region("region", "多边形", vertices, "坐标"))


def make_shape(kind):
    if kind == "circle":
        points = [(0.02 * math.cos(k * math.pi / 18), 0.02 * math.sin(k * math.pi / 18))
                  for k in range(37)]
    elif kind == "stadium":
        points = [(-0.04 + 0.008 * k, -0.01) for k in range(11)]
        points += [(0.04 + 0.01 * math.cos(-math.pi / 2 + k * math.pi / 12),
                    0.01 * math.sin(-math.pi / 2 + k * math.pi / 12)) for k in range(1, 13)]
        points += [(0.04 - 0.008 * k, 0.01) for k in range(1, 11)]
        points += [(-0.04 + 0.01 * math.cos(math.pi / 2 + k * math.pi / 12),
                    0.01 * math.sin(math.pi / 2 + k * math.pi / 12)) for k in range(1, 13)]
    else:
        points = [(-0.02 + 0.02 * math.cos(k * math.pi / 18), 0.02 * math.sin(k * math.pi / 18))
                  for k in range(37)]
        points += [(0.02 - 0.02 * math.cos(k * math.pi / 18), 0.02 * math.sin(k * math.pi / 18))
                   for k in range(1, 37)]
    return TrackSeries(Sample(i * 10, x, y, 1500, 90) for i, (x, y) in enumerate(points))


class MotionWindowTests(unittest.TestCase):
    def test_interpolation_extrema_duration_turn_and_circular_heading(self):
        track = TrackSeries([Sample(0, 0, 0, 100, 10, 350), Sample(10, 0.01, 0, 200, 20, 10),
                             Sample(20, 0.01, 0.01, 100, 30, 0)])
        half = track.at(5)
        self.assertAlmostEqual(half.longitude, 0.005)
        self.assertEqual((half.height, half.speed, half.heading), (150, 15, 0))
        facts = track.facts(Span(5, 15))
        self.assertEqual(facts.speed_range, (15, 25))
        self.assertEqual(facts.height_range, (150, 200))
        self.assertEqual(facts.height_rate, 0)
        self.assertAlmostEqual(facts.distance, 1111.95, places=1)
        self.assertAlmostEqual(facts.turn, -90, places=3)

    def test_gap_missing_and_bounded_band_remain_unknown(self):
        track = TrackSeries([Sample(0, 0, 0, 100, 10), Sample(10, 0.001, 0, None, 50),
                             Sample(200, 0.01, 0, 200, 80), Sample(210, 0.02, 0, 300, 60)])
        self.assertIsNone(track.at(5).height)
        self.assertIsNone(track.at(100).speed)
        self.assertIsNone(track.facts(Span(5, 205)).distance)
        self.assertEqual(track.band_intervals("speed", 60, 75), (Span(202.5, 210),))

    def test_polygon_crossing_is_linear_and_stationary_boundary_excluded(self):
        area = polygon()
        track = TrackSeries([Sample(0, 0, 0), Sample(100, 0.010, 0)])
        visits = area.visits(track)
        self.assertEqual(visits, (Span(20, 50),))
        self.assertEqual(area.crossing_bracket(track, 20, entering=True), Span(0, 100))
        self.assertEqual(area.crossing_bracket(track, 50, entering=False), Span(0, 100))
        edge = TrackSeries([Sample(0, 0.002, -0.005), Sample(30, 0.002, 0.005)])
        self.assertEqual(area.visits(edge), ())
        gap = TrackSeries([Sample(0, 0.003, 0), Sample(200, 0.004, 0)])
        self.assertEqual(area.visits(gap), ())

    def test_band_and_area_must_overlap_for_sustained_duration(self):
        area = polygon(0.002, 0.005)
        moment = TrackSeries([Sample(0, 0.003, 0, 0, 40), Sample(10, 0.003, 0, 0, 68),
                              Sample(20, 0.003, 0, 0, 40), Sample(60, 0.003, 0, 0, 40)])
        continuous = TrackSeries([Sample(0, 0.003, 0, 0, 65), Sample(20, 0.003, 0, 0, 68),
                                  Sample(30, 0.003, 0, 0, 70), Sample(60, 0.003, 0, 0, 66)])
        for track, expected in ((moment, False), (continuous, True)):
            events = {"r": area.visits(track), "v": track.band_intervals("speed", 60, 75)}
            self.assertEqual(match_chain(track, events, [["coincide", ["r", "v"], 30]], {}), expected)

    def test_assertion_units_anchors_and_eight_directions(self):
        track = TrackSeries([Sample(0, 0, 0, 100, 10, 90), Sample(10, 0.01, 0, 120, 15, 90),
                             Sample(20, 0.02, 0, 140, 20, 90)])
        tolerance = {kind: {"abs": 0.01, "rel": 0.02} for kind in
                     ("distance", "speed", "duration", "heading", "height", "height_rate")}
        clause = ("00时00分0秒至00时00分20秒向东飞行约2.22公里，持续20秒，"
                  "速度在36至72 m/s之间，航向约90°，爬升率约2米/秒")
        anchors = anchors_for(clause, datetime(2026, 1, 1, tzinfo=timezone.utc), track.span)
        records = {record.kind: record for record in numerical_assertions(clause, track, anchors, None, tolerance)}
        self.assertEqual(set(records), {"distance", "duration", "speed", "heading", "height_rate"})
        self.assertTrue(all(record.status == "supported" for record in records.values()))
        self.assertEqual(records["speed"].detail["selected_interpretation"], "km/h")
        self.assertEqual(len(records["speed"].detail["alternatives"]), 2)
        direction, = _angular_evidence(clause, track, anchors, None, tolerance, {})
        self.assertEqual(direction.status, "supported")


class EventTests(unittest.TestCase):
    def assert_detects(self, data, positive, negative):
        labels = set(positive) | set(negative)
        detected = detect_events(data, labels)
        for label in positive:
            self.assertTrue(detected[label], f"missing event {label}")
        for label in negative:
            self.assertFalse(detected[label], f"unexpected event {label}")

    def test_ground_taxi_takeoff_and_vertical_departure(self):
        ground = linear([600] * 12, [0] * 12)
        self.assert_detects(ground, {"ground", "height_hold", "speed_hold"},
                            {"taxi", "takeoff", "approach", "landing", "cruise", "enroute_climb"})
        taxi = linear([600] * 10, [0, 6, 8, 9, 9, 9, 9, 8, 7, 7])
        self.assert_detects(taxi, {"taxi"}, {"takeoff", "landing", "cruise"})
        departure = linear([600] * 6 + [620, 660, 730, 810, 900, 1000, 1110, 1220],
                           [0, 0, 5, 15, 24, 31, 41, 49, 58, 66, 73, 80, 80, 80])
        self.assert_detects(departure, {"takeoff", "height_up", "accelerate"}, {"landing", "approach"})
        climb = linear([1500 + 20 * i for i in range(18)], [90] * 18)
        self.assert_detects(climb, {"enroute_climb", "height_up"}, {"ground", "taxi", "takeoff", "enroute_descent"})

    def test_cruise_descent_approach_and_landing(self):
        cruise = linear([2200] * 25, [95] * 25)
        self.assert_detects(cruise, {"cruise", "speed_hold", "height_hold"},
                            {"enroute_climb", "enroute_descent", "takeoff", "landing"})
        descent = linear([3200 - 40 * i for i in range(34)], [115] * 34)
        self.assert_detects(descent, {"enroute_descent", "height_down"}, {"approach", "landing", "cruise"})
        arrival = linear([1500 - 30 * i for i in range(26)] + [720, 690, 660, 630, 600, 600, 600, 600, 600, 600],
                         [90 - i for i in range(26)] + [56, 48, 38, 30, 20, 15, 8, 4, 2, 0])
        self.assert_detects(arrival, {"approach", "landing", "decelerate"}, {"takeoff", "enroute_climb"})

    def test_stairs_and_speed_change_have_positive_and_negative_cases(self):
        stair = [100, 110, 130, 150, 170, 170, 170, 170, 170, 190, 210, 230, 250, 250, 250, 250]
        self.assert_detects(linear(stair, [80] * len(stair)), {"height_stair_up"},
                            {"height_stair_down", "speed_fluctuation", "accelerate", "decelerate"})
        self.assert_detects(linear(stair[::-1], [80] * len(stair)), {"height_stair_down"},
                            {"height_stair_up"})
        speed = [40, 42, 44, 46, 44, 42, 40, 42, 44, 46, 44, 42, 40]
        height = [800 + 20 * (v - 40) for v in speed]
        self.assert_detects(linear(height, speed),
            {"accelerate", "decelerate", "speed_fluctuation", "height_fluctuation"},
            {"height_stair_up", "height_stair_down"})
        self.assert_detects(linear([900] * 13, [40 + i for i in range(13)]),
                            {"accelerate"}, {"decelerate", "speed_fluctuation", "height_fluctuation"})

    def test_orbit_racetrack_figure_eight_and_open_trace(self):
        shapes = {"orbit", "racetrack", "figure_eight"}
        self.assert_detects(make_shape("circle"), {"orbit"}, shapes - {"orbit"})
        self.assert_detects(make_shape("stadium"), {"racetrack"}, {"figure_eight"})
        self.assert_detects(make_shape("eight"), {"figure_eight"}, {"racetrack"})
        self.assert_detects(linear([1000] * 38, [120] * 38), set(), shapes)


if __name__ == "__main__":
    unittest.main()
