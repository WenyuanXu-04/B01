"""Analytical synthetic tests for exact observed-time/region tools."""
from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal, localcontext
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from b01.data.schemas import DatasetContext, Observation, Region, SourceLocation, Trajectory
from b01.tools.temporal import (TimePrecisionError, TimeWindow, absolute_epoch_seconds,
    absolute_time, decimal_seconds, group_observations, parse_utc,
    relative_seconds, select_observations)
from b01.tools.geometry import (BoundaryPolicy, GeometryError, PointLocation,
    point_location, prepare_polygon, region_observation_facts)


def polygon(vertices, identifier="synthetic-region"):
    """Create independent synthetic geometry, never an official question."""
    return Region(identifier, "多边形", tuple((Decimal(str(x)), Decimal(str(y)))
                  for x, y in vertices), "坐标")


def point(seconds, x, y, row=1, altitude=None, speed=None):
    """Create observed samples with explicit source rows and missing values."""
    return Observation(Decimal(str(seconds)), Decimal(str(x)), Decimal(str(y)),
        None if altitude is None else Decimal(str(altitude)),
        None if speed is None else Decimal(str(speed)), None, row)


def trajectory(points):
    """Create an isolated synthetic track with a UTC start."""
    return Trajectory(DatasetContext("stage1", "synthetic"), "synthetic-track",
        parse_utc("2026-01-31T23:59:59.5Z"), tuple(points),
        SourceLocation("synthetic.jsonl", 7), "2026-01-31T23:59:59.5Z", "release_readme")


class TemporalTests(unittest.TestCase):
    """Check precision and explicit time semantics independent of local timezone."""

    def test_utc_offset_normalization(self):
        """An explicit UTC+8 instant converts to the preceding UTC day."""
        t = parse_utc("2026-02-01T01:02:03.125+08:00")
        self.assertEqual(t.isoformat(), "2026-01-31T17:02:03.125000+00:00")

    def test_cross_month_roundtrip_and_negative_offset(self):
        """Both forwards and backwards offsets round-trip exactly."""
        start = parse_utc("2026-01-31T23:59:59.5Z")
        for seconds in ["0.75", "-1.25", "86400.000001"]:
            with self.subTest(seconds=seconds):
                instant = absolute_time(start, seconds)
                self.assertEqual(relative_seconds(start, instant), Decimal(seconds))
        self.assertEqual(absolute_time(start, "0.75").isoformat(),
                         "2026-02-01T00:00:00.250000+00:00")

    def test_epoch_fraction_preserves_submicroseconds(self):
        """Fine input precision remains available without datetime rounding."""
        start = parse_utc("1970-01-01T00:00:00Z")
        self.assertEqual(absolute_epoch_seconds(start, "0.0000001"), Fraction(1, 10_000_000))
        with self.assertRaises(TimePrecisionError):
            absolute_time(start, "0.0000001")

    def test_precision_independent_of_decimal_context(self):
        """A caller's small Decimal precision cannot silently round seconds."""
        start = parse_utc("1970-01-01T00:00:00Z")
        with localcontext() as ctx:
            ctx.prec = 3
            t = absolute_time(start, "123456789.123456")
            self.assertEqual(relative_seconds(start, t), Decimal("123456789.123456"))

    def test_reject_missing_timezone_invalid_formats_and_dates(self):
        """Reject ambiguous clocks and non-ISO separators instead of guessing."""
        for text in ["2026-01-01T00:00:00", "2026-02-30T00:00:00Z",
                     "2026-01-01 00:00:00.0000001Z", "00:00:00", ""]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_utc(text)
        with self.assertRaises(ValueError):
            absolute_time(datetime(2026, 1, 1), 1)

    def test_significant_precision_vs_trailing_zero(self):
        """Extra zeros do not change an instant but significant digits do."""
        self.assertEqual(parse_utc("2026-01-01T00:00:00.100000000Z").microsecond, 100000)
        with self.assertRaises(TimePrecisionError):
            parse_utc("2026-01-01T00:00:00.100000001Z")

    def test_seconds_refuse_float_bool_and_nonfinite(self):
        """Exact APIs do not accept binary floats or nonfinite values."""
        for value in [0.1, True, "NaN", "Infinity", ""]:
            with self.subTest(value=value), self.assertRaises((TypeError, ValueError)):
                decimal_seconds(value)

    def test_all_endpoint_conventions(self):
        """Check all four window conventions without a hidden default."""
        for left in [False, True]:
            for right in [False, True]:
                w = TimeWindow(Decimal(0), Decimal(10), left, right)
                self.assertEqual(w.contains(0), left)
                self.assertEqual(w.contains(10), right)
                self.assertTrue(w.contains(5))
                self.assertFalse(w.contains(-1))
                self.assertFalse(w.contains(11))

    def test_zero_length_and_invalid_windows(self):
        """Only a doubly closed zero-length window contains its single instant."""
        self.assertTrue(TimeWindow(0, 0, True, True).contains(0))
        self.assertFalse(TimeWindow(0, 0, True, False).contains(0))
        with self.assertRaises(ValueError):
            TimeWindow(2, 1, True, True)
        with self.assertRaises(TypeError):
            TimeWindow(0, 1, 1, True)

    def test_selection_and_groups_preserve_rows(self):
        """Filter without changing original order; group stably without losing rows."""
        points = (point(2, 1, 1, 20), point(0, 1, 1, 10), point(2, 1, 1, 21), point(3, 2, 2, 30))
        w = TimeWindow(0, 2, True, True)
        self.assertEqual([p.source_row for p in select_observations(points, w)], [20, 10, 21])
        groups = group_observations(points, w)
        self.assertEqual([g.offset_seconds for g in groups], [Decimal(0), Decimal(2)])
        self.assertEqual([p.source_row for p in groups[1].observations], [20, 21])
        self.assertEqual(groups[1].exact_duplicate_count, 1)
        self.assertFalse(groups[1].has_conflict)
        self.assertEqual(points[0].source_row, 20)


class GeometryTests(unittest.TestCase):
    """Use analytical polygons, edge cases and metamorphic invariants."""

    def setUp(self):
        """Use a simple square whose expected relations are analytical."""
        self.region = polygon([(0, 0), (2, 0), (2, 2), (0, 2)])
        self.prepared = prepare_polygon(self.region)

    def test_inside_outside_edge_and_vertex(self):
        """Boundary is a separate outcome, including vertices and horizontal edges."""
        for x, y, expected in [(1, 1, "inside"), (3, 1, "outside"),
            (1, 0, "boundary"), (2, 1, "boundary"), (0, 0, "boundary"), (-1, 0, "outside")]:
            with self.subTest(x=x, y=y):
                self.assertEqual(point_location(x, y, self.prepared).value, expected)

    def test_rectangle_grid_matches_analytic_inequalities(self):
        """Compare a grid with an independent rectangle formula."""
        for x in range(-2, 7):
            for y in range(-2, 7):
                a, b = Fraction(x, 2), Fraction(y, 2)
                expected = "inside" if 0 < a < 2 and 0 < b < 2 else (
                    "boundary" if 0 <= a <= 2 and 0 <= b <= 2 else "outside")
                self.assertEqual(point_location(a, b, self.prepared).value, expected)

    def test_triangle_grid_matches_halfplanes(self):
        """Check diagonal boundaries independently of ray/winding logic."""
        tri = prepare_polygon(polygon([(0, 0), (4, 0), (0, 4)]))
        for x in range(-1, 6):
            for y in range(-1, 6):
                expected = "inside" if x > 0 and y > 0 and x + y < 4 else (
                    "boundary" if x >= 0 and y >= 0 and x + y <= 4 else "outside")
                self.assertEqual(point_location(x, y, tri).value, expected)

    def test_concave_notch(self):
        """A concave notch is not inside merely because it lies in the bbox."""
        shape = prepare_polygon(polygon([(0, 0), (3, 0), (3, 1), (1, 1), (1, 3), (0, 3)]))
        self.assertEqual(point_location(2, 2, shape), PointLocation.OUTSIDE)
        self.assertEqual(point_location("0.5", 2, shape), PointLocation.INSIDE)
        self.assertEqual(point_location(1, 2, shape), PointLocation.BOUNDARY)

    def test_reversal_rotation_and_explicit_closure(self):
        """Ring orientation, starting vertex and optional closure do not change facts."""
        vertices = self.region.vertices
        variants = [vertices[::-1], vertices[1:] + vertices[:1], vertices + vertices[:1]]
        for v in variants:
            prepared = prepare_polygon(replace(self.region, vertices=v))
            for x, y in [(1, 1), (2, 1), (3, 1)]:
                self.assertEqual(point_location(x, y, prepared), point_location(x, y, self.prepared))

    def test_exact_near_boundary_ignores_decimal_context(self):
        """Points arbitrarily close to an edge are not merged by a tolerance."""
        inside = Decimal("1.999999999999999999999999999999999999")
        outside = Decimal("2.000000000000000000000000000000000001")
        with localcontext() as ctx:
            ctx.prec = 3
            self.assertEqual(point_location(inside, 1, self.prepared), PointLocation.INSIDE)
            self.assertEqual(point_location(outside, 1, self.prepared), PointLocation.OUTSIDE)

    def test_invalid_rings_and_adjacent_overlap(self):
        """Reject degeneracy, retracing and self intersections."""
        cases = [[(0, 0), (1, 1)], [(0, 0), (1, 0), (2, 0)],
                 [(0, 0), (2, 2), (0, 2), (2, 0)],
                 [(0, 0), (2, 0), (1, 0), (1, 2)],
                 [(0, 0), (2, 0), (2, 2), (2, 0), (0, 2)]]
        for vertices in cases:
            with self.subTest(vertices=vertices), self.assertRaises(GeometryError):
                prepare_polygon(polygon(vertices))

    def test_collinear_forward_vertex_supported(self):
        """A redundant forward vertex does not create overlapping edges."""
        shape = prepare_polygon(polygon([(0, 0), (1, 0), (2, 0), (2, 2), (0, 2)]))
        self.assertEqual(point_location(1, 1, shape), PointLocation.INSIDE)

    def test_unsupported_wrap_geometry_and_bad_coordinates(self):
        """Do not silently choose a spherical or dateline interpretation."""
        for region in [polygon([(179, 0), (-179, 0), (-179, 2), (179, 2)]),
                       replace(self.region, geometry_type="circle")]:
            with self.assertRaises(GeometryError):
                prepare_polygon(region)
        for x, y in [(181, 0), (0, -91), ("NaN", 0)]:
            with self.assertRaises(GeometryError):
                point_location(x, y, self.prepared)
        with self.assertRaises(TypeError):
            point_location(0.1, 1, self.prepared)

    def test_explicit_boundary_policies(self):
        """Unknown/include/exclude remain distinguishable in the tool response."""
        tr = trajectory([point(0, 0, 1)])
        for policy, expected in [(BoundaryPolicy.UNRESOLVED, None),
            (BoundaryPolicy.INCLUDE, True), (BoundaryPolicy.EXCLUDE, False)]:
            facts = region_observation_facts(tr, self.region, window=None, boundary_policy=policy)
            self.assertIs(facts.groups[0].membership, expected)
            self.assertEqual(facts.as_dict()["boundary_policy"], policy.value)
        with self.assertRaises(ValueError):
            region_observation_facts(tr, self.region, window=None, boundary_policy="guess")

    def test_same_time_disagreement_unknown_and_missing_mask(self):
        """Spatial disagreement is unknown and missing speed remains missing."""
        tr = trajectory([point(0, 1, 1, 1), point(0, 3, 1, 2, speed=0)])
        facts = region_observation_facts(tr, self.region, window=None,
                                       boundary_policy=BoundaryPolicy.UNRESOLVED)
        group = facts.groups[0]
        self.assertIsNone(group.membership)
        self.assertIn("membership_conflict", group.flags)
        self.assertIn("conflicting_observations", group.flags)
        self.assertEqual(group.evidence[0].validity_mask, (False, False, False))
        self.assertEqual(group.evidence[1].validity_mask, (False, True, False))
        self.assertEqual(len(tr.observations), 2)

    def test_conflicting_altitudes_do_not_hide_consistent_membership(self):
        """Report measurement conflict while retaining an unambiguous spatial fact."""
        tr = trajectory([point(0, 1, 1, 1, altitude=1), point(0, 1, 1, 2, altitude=2)])
        group = region_observation_facts(tr, self.region, window=None,
            boundary_policy=BoundaryPolicy.UNRESOLVED).groups[0]
        self.assertIs(group.membership, True)
        self.assertIn("conflicting_observations", group.flags)
        self.assertNotIn("membership_conflict", group.flags)

    def test_exact_duplicates_are_retained_and_counted(self):
        """Identical observations remain traceable to both source rows."""
        tr = trajectory([point(0, 1, 1, 3), point(0, 1, 1, 4)])
        group = region_observation_facts(tr, self.region, window=None,
            boundary_policy=BoundaryPolicy.UNRESOLVED).groups[0]
        self.assertEqual(group.exact_duplicate_count, 1)
        self.assertEqual([e.source_row for e in group.evidence], [3, 4])
        self.assertNotIn("conflicting_observations", group.flags)

    def test_unknown_group_blocks_state_change_inference(self):
        """Do not bridge a boundary/uncertain observation to claim an event."""
        tr = trajectory([point(0, -1, 1), point(1, 0, 1), point(2, 1, 1)])
        facts = region_observation_facts(tr, self.region, window=None,
                                       boundary_policy=BoundaryPolicy.UNRESOLVED)
        self.assertEqual(facts.state_changes, ())

    def test_state_changes_are_sample_brackets_not_exact_crossings(self):
        """A sparse inside sample supplies no exact entry time or dwell duration."""
        tr = trajectory([point(10, 1, 1, 2), point(0, -1, 1, 1), point(20, 3, 1, 3)])
        facts = region_observation_facts(tr, self.region, window=None,
                                       boundary_policy=BoundaryPolicy.UNRESOLVED)
        self.assertEqual([g.offset_seconds for g in facts.groups], [0, 10, 20])
        self.assertEqual([s.direction for s in facts.state_changes],
                         ["outside_to_inside", "inside_to_outside"])
        result = facts.as_dict()
        self.assertIsNone(result["continuous_entry_times"])
        self.assertIsNone(result["continuous_dwell_seconds"])
        self.assertEqual(result["interpolation"], "none")
        self.assertEqual(tr.observations[0].source_row, 2)

    def test_window_does_not_invent_boundary_samples_or_visits(self):
        """A window between samples stays empty even if motion might cross it."""
        tr = trajectory([point(0, -1, 1), point(10, 3, 1)])
        facts = region_observation_facts(tr, self.region,
            window=TimeWindow(3, 7, True, True), boundary_policy=BoundaryPolicy.UNRESOLVED)
        self.assertTrue(facts.as_dict()["no_observations"])
        self.assertEqual(facts.groups, ())
        self.assertEqual(facts.state_changes, ())

    def test_window_endpoint_selection_is_respected(self):
        """Filtering keeps only actual samples under the declared endpoint policy."""
        tr = trajectory([point(0, -1, 1, 1), point(10, 1, 1, 2), point(20, 3, 1, 3)])
        facts = region_observation_facts(tr, self.region,
            window=TimeWindow(0, 10, False, True), boundary_policy=BoundaryPolicy.UNRESOLVED)
        self.assertEqual(len(facts.groups), 1)
        self.assertEqual(facts.groups[0].offset_seconds, 10)
        self.assertEqual(facts.as_dict()["source"], {"path": "synthetic.jsonl", "line": 7})
        self.assertEqual(facts.as_dict()["trajectory_key"], ["stage1", "synthetic", "synthetic-track"])


if __name__ == "__main__":
    unittest.main()
