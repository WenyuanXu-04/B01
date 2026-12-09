"""Targeted P5 tests for graph relaxation, ranking, and preservation of model choices."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from b01.data.readers import iter_questions, make_context
from b01.data.schemas import Region
from b01.models.llm_client import ChatClient, LLMConfig, ModelRequestError
from b01.pipeline import _task1_row, _task2_row
from b01.tools.kinematics import Sample, Span, TrackSeries
from b01.tasks.task1 import MOCK_MODEL, _solve, option_order_for, run, task1_input_manifest
from b01.tasks.task1_digest import split_choices
from p5_candidates import _candidate, prepare
from p5_graphs import compile_graph
from p5_retrieval import RankingChatClient, parse_order
from p6_recall_diagnostic import HEIGHT, RACE, RACE_BASE, TIME, _track_choices, variant_graph
from test_p3_task1 import example_release, model_response


REGION = Region("区域 A", "多边形", tuple(
    (Decimal(x), Decimal(y)) for x, y in ((0, 0), (1, 0), (1, 1), (0, 1))), "boundary")


def ranked(ids, reason="区域重叠且阶段顺序相符"):
    return {"choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps({"ids": ids, "reason": reason}, ensure_ascii=False)}}]}


class CandidateTests(unittest.TestCase):
    def test_relaxation_order_preserves_trial_constraints(self):
        question = SimpleNamespace(identifier="example", regions=(REGION,), top_k=2)
        graph = {"events": {"a": ["cruise", 40], "b": ["racetrack", 40], "r": ["region", 40, REGION.identifier]},
                 "relations": [["direct", "a", "b", 30], ["coincide", ["b", "r"], 30]]}
        case = prepare(question, graph)
        series = TrackSeries((Sample(0), Sample(400)))
        strict = {"a": (Span(0, 60),), "b": (Span(70, 130),), "r": (Span(80, 140),)}
        relaxed_time = {**strict, "a": (Span(180, 240),)}
        relaxed_duration = {**relaxed_time, "b": (Span(70, 100),)}
        relaxed_region = {**relaxed_duration, "r": ()}
        for tier, cases in enumerate((strict, relaxed_time, relaxed_duration, relaxed_region,
                                      {**relaxed_region, "b": ()})):
            quality, _, checks = _candidate(series, case, cases, {}, set(), 0, {})
            self.assertEqual(quality[0], tier)
            self.assertEqual(checks["R1"], tier == 0)

    def test_coverage_fill_keeps_exact_utc_matches_ahead_of_other_dates(self):
        question = SimpleNamespace(identifier="example", regions=(), top_k=1)
        graph = {"events": {"a": ["cruise", 40]}, "relations": [],
                 "start_utc": ("2025-01-01T00:00:00+00:00", "2025-01-01T06:00:00+00:00")}
        case = prepare(question, graph)
        series = TrackSeries((Sample(0), Sample(400)))
        in_window, _, _ = _candidate(series, case, {"a": ()}, {}, set(), 0, {})
        outside, _, _ = _candidate(series, case, {"a": (Span(0, 400),)}, {}, set(), 1, {})
        self.assertEqual((in_window[0], outside[0]), (4, 4))
        self.assertLess(in_window, outside)

    def test_graph_compiler_handles_region_exclusion_and_phased_speed(self):
        region_b = Region("区域 B", REGION.geometry_type, REGION.vertices, REGION.coordinate_field)
        question = SimpleNamespace(identifier="example", regions=(REGION, region_b), instruction=(
            "找2025年6月18日上午起始，经过区域A且不经过区域B，先阶梯型加速，随后盘旋绕飞的航迹。"))
        graph = compile_graph(question)
        self.assertEqual(graph["negative_regions"], ["区域 B"])
        self.assertIn(["speed_stair_up", 0], graph["events"].values())
        self.assertIn(["after", "e2", "e1"], graph["relations"])
        self.assertEqual(graph["start_utc"][0], "2025-06-18T06:00:00+00:00")

    def test_diagnostics_change_one_constraint_without_mutating_original(self):
        graph = {"events": {"a": ["racetrack", 40], "z": ["band", 0, "height", 4000, 5000]},
                 "relations": [["direct", "a", "z", 75], ["band_on", ["a"], "height", 3900, 5100],
                               ["band_on", ["a"], "speed", 40, 80]]}
        timing = variant_graph(graph, TIME)
        self.assertEqual(timing["relations"][0][-1], 300)
        self.assertEqual(timing["relations"][1:], graph["relations"][1:])
        self.assertEqual(timing["events"], graph["events"])
        height = variant_graph(graph, HEIGHT)
        self.assertEqual(height["events"]["z"][3:], [3800, 5200])
        self.assertEqual(height["relations"][1][3:], [3700, 5300])
        self.assertEqual(height["relations"][::2], graph["relations"][::2])
        self.assertEqual(graph["events"]["z"][3:], [4000, 5000])
        self.assertEqual(graph["relations"][0][-1], 75)

    def test_racetrack_proxy_changes_only_racetrack_spans(self):
        question = SimpleNamespace(identifier="example", regions=(), top_k=1)
        case = prepare(question, {"events": {"r": ["racetrack", 40], "c": ["cruise", 0]}, "relations": []})
        outer, inner = Span(0, 45), Span(50, 95)
        events = {"racetrack": (outer, inner), "cruise": (outer,)}
        facts = {outer: SimpleNamespace(turn=-630), inner: SimpleNamespace(turn=740)}
        strict = _track_choices(case, None, events, {}, {}, facts, None, RACE_BASE)
        loose = _track_choices(case, None, events, {}, {}, facts, None, RACE)
        self.assertEqual(strict, {"r": (inner,), "c": (outer,)})
        self.assertEqual(loose, {"r": (outer, inner), "c": (outer,)})


class RankingTests(unittest.TestCase):
    def test_b_board_model_path_passes_the_graph_to_the_rank_prompt(self):
        question = SimpleNamespace(identifier="example", top_k=2, instruction="随后盘旋", regions=())
        case = prepare(question, {"events": {"e": ["orbit", 120]}, "relations": []})
        candidates = [{"id": ident, "start": "2025-01-01T00:00:00Z", "track_span": [0, 300, 300],
                       "soft_score": .9, "satisfied": ["Ee"], "partial": [], "unmet": [], "timeline": [],
                       "region_visits": {}, "other_phases": []} for ident in ("x", "y")]
        client = RankingChatClient(LLMConfig("Qwen3-4B-AWQ", "http://mock.invalid"))
        usage = {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14}
        with patch.object(client, "_post", return_value={**ranked([2, 1]), "usage": usage}) as post:
            self.assertEqual(_task2_row(case, candidates, client, Event()), (["y", "x"], "model", usage, 1))
        self.assertIn("Ee 盘旋≥120秒", post.call_args.args[0]["messages"][1]["content"])

    def test_b_board_propagates_other_gateway_request_rejections(self):
        rejection = ModelRequestError("request_rejected", "rejected", status_code=422, response_body="response_format")
        with self.assertRaises(ModelRequestError), patch("b01.pipeline.analyze_question", return_value={}), \
                patch("b01.pipeline.evaluate"), patch("b01.pipeline._solve", side_effect=rejection):
            _task1_row(SimpleNamespace(), object(), Event())

        question = SimpleNamespace(identifier="example", top_k=1, instruction="随后盘旋", regions=())
        case = prepare(question, {"events": {"e": ["orbit", 120]}, "relations": []})
        candidate = {"id": "x", "start": "2025-01-01T00:00:00Z", "track_span": [0, 300, 300],
                     "soft_score": .9, "satisfied": [], "partial": [], "unmet": [], "timeline": [],
                     "region_visits": {}, "other_phases": []}
        client = RankingChatClient(LLMConfig("Qwen3-8B-AWQ", "http://mock.invalid"))
        with patch.object(client, "_post", side_effect=rejection) as post, self.assertLogs("b01.models.llm_client", "ERROR"):
            with self.assertRaises(ModelRequestError):
                _task2_row(case, [candidate], client, Event())
        self.assertEqual(post.call_count, 1)

    def test_validates_length_uniqueness_and_candidate_membership(self):
        allowed = {1, 2}
        self.assertEqual(parse_order(ranked([2, 1]), allowed, 2)[0], [2, 1])
        self.assertEqual(parse_order(ranked([1, 2], "观测" * 120), allowed, 2)[0], [1, 2])
        for ids in ([1], [1, 1], [2, 3], [1, 2, 3], [True, 2]):
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                parse_order(ranked(ids), allowed, 2)

    def test_retries_once_then_uses_candidate_order(self):
        query = SimpleNamespace(top_k=2)
        entry = {"candidates": [{"id": "x"}, {"id": "y"}]}
        client = RankingChatClient(LLMConfig("Qwen3-4B-AWQ", "http://mock.invalid"))
        invalid = ranked([1, 1])
        with patch.object(client, "_post", side_effect=[invalid, ranked([2, 1])]) as post:
            result = client.rank(query, entry, "evidence")
            self.assertEqual((result["status"], result["ids"], post.call_count), ("model", ["y", "x"], 2))
        with patch.object(client, "_post", side_effect=[invalid, invalid]) as post:
            result = client.rank(query, entry, "evidence")
            self.assertEqual((result["status"], result["ids"], post.call_count), ("fallback", ["x", "y"], 2))


class TaskOnePreservationTests(unittest.TestCase):
    def test_exhausted_format_retries_preserve_first_model_result(self):
        with tempfile.TemporaryDirectory() as directory:
            root, out = Path(directory) / "input", Path(directory) / "output"
            example_release(root, n=1)
            responses = iter([model_response("D", "高" * 81), model_response("B", "低" * 81)])
            client = ChatClient(LLMConfig(MOCK_MODEL, "http://mock.invalid", max_attempts=2, backoff_s=0),
                                transport=lambda _: next(responses))
            report = run(root, out, client, mock=True)
            result = json.loads(Path(report["decisions"]).read_text(encoding="utf-8"))
            self.assertEqual(result["choice"], "D")
            self.assertIn("format_error", result)
            self.assertEqual(json.loads(result["first_response"]["content"])["choice"], "D")

    def test_option_permutation_moves_text_assertions_and_maps_choice_back(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "input"
            example_release(root, n=1)
            context = make_context("stage2", task1_input_manifest(root))
            question, = iter_questions(root, context, "segment")
            _, options = split_choices(question.instruction)
            labels = dict(zip("ABCD", option_order_for(question.identifier), strict=True))
            original = dict(options)
            phase = {"sample_id": question.identifier, "options": [
                {"option": letter, "assertions": [{"kind": "height", "claim": f"证据{index}", "actual": [index],
                                                   "status": "contradicted" if letter == "C" else "supported"}]}
                for index, letter in enumerate("ABCD", 1)]}

            def model(body):
                prompt = body["messages"][-1]["content"]
                for displayed, source in labels.items():
                    self.assertIn(f"{displayed}. {original[source]}", prompt)
                    index = "ABCD".index(source) + 1
                    status = "矛盾" if source == "C" else "支持"
                    self.assertIn(f"{displayed}1【{status}】证据{index}", prompt)
                selected = next(displayed for displayed, source in labels.items() if source == "C")
                return model_response(selected)

            client = ChatClient(LLMConfig(MOCK_MODEL, "http://mock.invalid"), transport=model)
            decision = _solve(client, question, phase, shuffle_options=True)
            self.assertEqual(decision["choice"], "C")
            self.assertEqual(decision["presented_to_original"][decision["model_choice"]], "C")
            evidence = root / "evidence"
            evidence.mkdir()
            (evidence / "run_phase.json").write_text(
                json.dumps({"source_manifest": task1_input_manifest(root)}), encoding="utf-8")
            (evidence / "phase_assertions.jsonl").write_text(json.dumps(phase) + "\n", encoding="utf-8")
            report = run(root, Path(directory) / "default", client, mock=True, phase_evidence=evidence)
            self.assertEqual(report["policy"]["option_order"], "sample_sha256_shuffle_v1")
            self.assertEqual(json.loads(Path(report["decisions"]).read_text(encoding="utf-8"))["choice"], "C")


if __name__ == "__main__":
    unittest.main()
