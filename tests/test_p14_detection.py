"""Regression controls for cadence and real turn evidence (@req REQ-49)."""
from __future__ import annotations

from math import cos, sin
from pathlib import Path
import sys
import unittest

from b01.tools.kinematics import Sample, Span, TrackSeries

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from p14_detection import cruise_turn_boundaries, detect, motion_samples, observed_plateaus


class MotionCadenceTests(unittest.TestCase):
    def test_dense_noise_does_not_fragment_a_plateau(self):
        track = TrackSeries(Sample(t, t * .0007, 0, 4000 + (-1) ** t * .42, 78 + (-1) ** t * .085)
                            for t in range(601))
        events = detect(track, 5, {"speed_hold", "height_hold"})
        for key in ("speed_hold", "height_hold"):
            self.assertIn(Span(0, 600), events[key])

    def test_explicit_missing_data_and_long_gaps_survive_resampling(self):
        track = TrackSeries(Sample(t, t * .0007, 0, None if t == 37 else 4000, 78)
                            for t in (*range(61), *range(200, 251)))
        motion = motion_samples(track)
        self.assertEqual(tuple(t for t in (36, 37, 60, 200) if t in motion.times), (36, 37, 60, 200))
        self.assertIsNone(motion.at(37).height)
        self.assertIsNone(motion.at(120).xy)

    def test_irregular_three_to_seven_second_legs_keep_plateau_but_not_drift(self):
        times = sorted({t + offset for t in range(0, 600, 10) for offset in (0, 3)})
        stable = TrackSeries(Sample(t, t * .0007, 0, 4200 + (-1) ** i * .42, 68 + (-1) ** i * .085)
                             for i, t in enumerate(times))
        drifting = TrackSeries(Sample(t, t * .0007, 0, 4200 + .25 * t, 68 + .055 * t) for t in times)
        for field in ("height", "speed"):
            self.assertEqual(observed_plateaus(stable, field), (stable.span,))
            self.assertFalse(observed_plateaus(drifting, field))

    def test_sustained_turn_cuts_the_plateau_but_isolated_jump_does_not(self):
        radius = 2000
        speed = 70

        def points(turn, jump):
            for t in range(0, 521, 5):
                if turn and t > 400:
                    angle = (t - 400) * speed / radius
                    x, y = 400 * speed + radius * sin(angle), radius * (1 - cos(angle))
                else:
                    x, y = t * speed, 250 if jump and t == 400 else 0
                yield Sample(t, x / 111195, y / 111195, 4300, speed)

        cruise = (Span(0, 520),)
        bent = cruise_turn_boundaries(TrackSeries(points(True, False)), cruise)
        self.assertTrue(any(390 <= span.end <= 400 for span in bent))
        for jump in (True, False):
            self.assertFalse(cruise_turn_boundaries(TrackSeries(points(False, jump)), cruise))


if __name__ == "__main__":
    unittest.main()
