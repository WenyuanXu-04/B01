"""Counterexamples for exact deficit audit and controlled relaxations."""
from __future__ import annotations

from datetime import UTC, datetime
from itertools import product
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from b01.tools.kinematics import Span
from p5_candidates import prepare
from p12_distances import chain_misses, classification, key_for, nearest_chain, relation_miss
from p12_near_miss import relax


class NearMissTests(unittest.TestCase):
    def setUp(self):
        self.trajectory = SimpleNamespace(start_time=datetime(2026, 1, 1, tzinfo=UTC))
        self.track = SimpleNamespace(span=Span(0, 1000))
        self.question = SimpleNamespace(identifier="synthetic", regions=())

    def test_exact_search_matches_bruteforce_when_independent_checks_disagree(self):
        case = prepare(self.question, {
            "events": {"first": ["cruise", 100], "second": ["orbit", 120], "third": ["height_hold", 80]},
            "relations": [["direct", "first", "second", 75], ["coincide", ["second", "third"], 80]],
        })
        choices = {"first": (Span(0, 100), Span(400, 480)),
                   "second": (Span(140, 250), Span(530, 650)),
                   "third": (Span(155, 255), Span(540, 640))}
        brute = []
        for spans in product(*choices.values()):
            chain = dict(zip(choices, spans, strict=True))
            brute.append(key_for(chain_misses(self.trajectory, self.track, case, chain, {}, {}, {}, {})))
        best = nearest_chain(self.trajectory, self.track, case, choices, {}, {}, {}, {})
        self.assertEqual(best[0], min(brute))
        self.assertEqual(best[0][0], 1)
        self.assertEqual(classification(best[2]), "near")
        self.assertIsNone(nearest_chain(self.trajectory, self.track, case, choices, {}, {}, {}, {},
                                       cutoff=(0, 0, 0, 0)))

    def test_missing_event_is_not_a_short_numeric_deviation(self):
        case = prepare(self.question, {"events": {"a": ["cruise", 120], "b": ["racetrack", 150]},
                                       "relations": [["direct", "a", "b", 75]]})
        choices = {"a": (Span(0, 150),), "b": ()}
        _, _, misses = nearest_chain(self.trajectory, self.track, case, choices, {}, {}, {}, {})
        self.assertEqual({miss.key for miss in misses}, {"Eb", "R1"})
        self.assertTrue(all(miss.relative is None for miss in misses))
        self.assertEqual(classification(misses), "missing_evidence")

    def test_entire_crossing_bracket_controls_outside_distance(self):
        clip = SimpleNamespace(vertices=(), crossing_bracket=lambda track, at, entering: Span(120, 139))
        chain = {"r": Span(0, 125), "event": Span(100, 150)}
        rule = ["boundary_offset", "exit", "r", ["event"], 10, 30]
        miss = relation_miss("R1", {"r", "event"}, rule, chain, self.track, {"r": clip}, {}, {})
        self.assertEqual(miss.observed, [20, 39])
        self.assertEqual(miss.gap, 9)
        self.assertEqual(classification([miss]), "large_deficit")

    def test_relaxations_leave_the_other_constraints_frozen(self):
        graph = {"events": {"a": ["cruise", 100], "b": ["orbit", 200]}, "min_span": 350,
                 "relations": [["direct", "a", "b", 75], ["coincide", ["a", "b"], 50]]}
        case = prepare(self.question, graph)
        duration = relax(case, "duration", 0.9)
        self.assertEqual((duration.events["a"][1], duration.duration), (90, 315))
        self.assertEqual(duration.graph["relations"], graph["relations"])
        direct = relax(case, "direct", 1.5)
        overlap = relax(case, "coincide", 0.8)
        self.assertEqual(direct.graph["relations"], [["direct", "a", "b", 112.5], graph["relations"][1]])
        self.assertEqual(overlap.graph["relations"], [graph["relations"][0], ["coincide", ["a", "b"], 40]])
        self.assertEqual(overlap.events, case.events)


if __name__ == "__main__":
    unittest.main()
