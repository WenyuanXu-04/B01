"""CPU checks for the chat protocol, pure digest and checkpoint sequence (@req REQ-51, REQ-52)."""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from b01.data.readers import iter_questions, make_context
from b01.models.llm_client import ChatClient, LLMConfig, ModelRequestError, TokenUsage
from b01.tasks.task1 import MOCK_MODEL, Task1BatchError, run, task1_input_manifest
from b01.tasks.task1_digest import build_digest, split_choices


def model_response(choice="B", reason="有该阶段的观测。"):
    return {"choices": [{"finish_reason": "stop", "message": {
        "content": json.dumps({"choice": choice, "reason": reason}, ensure_ascii=False)}}]}


@contextmanager
def mock_http(actions):
    calls = []
    remaining = iter(actions)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, self.headers.get("Authorization"), body))
            status, headers, response, delay = next(remaining)
            time.sleep(delay)
            payload = json.dumps(response).encode("utf-8")
            try:
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except ConnectionError:
                pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1/", calls
        finally:
            server.shutdown()
            thread.join()


def example_release(root, n=3):
    folder = root / "task1"
    folder.mkdir(parents=True)
    trajectory = {"航迹编号": "synthetic", "起始时间": "2026-01-01T00:00:00Z",
        "点位序列": [{"时间戳": i * 10, "经度": 100 + i / 100, "纬度": 20, "高度": 1100,
                      "速度": 75 + i, "航向角": 90} for i in range(17)]}
    rows = [{"样本编号": f"toy-{i}", "航迹数据": trajectory,
        "文本指令": f"题面记号-{i}，以下描述哪项符合观测？\n"
                    "A. 00时00分0秒至00时01分0秒向东。\nB. 00时00分40秒时约230米。\n"
                    "C. 速度持续增加。\nD. 00时02分0秒结束。"} for i in range(n)]
    (folder / "01_segment_questions.jsonl").write_text("".join(
        json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    (folder / "02_region_questions.jsonl").write_text("", encoding="utf-8")


class ChatTests(unittest.TestCase):
    def test_compatible_http_path_auth_and_retry(self):
        payload = model_response()
        payload["usage"] = {"prompt_tokens": 40, "completion_tokens": 10, "total_tokens": 50}
        actions = [(429, {"Retry-After": "0"}, {"error": "ignored"}, 0),
                   (200, {}, payload, 0)]
        with mock_http(actions) as (url, calls):
            config = LLMConfig.from_env({"LLM_MODEL": "Qwen/Qwen3-4B-AWQ", "LLM_BASE_URL": url,
                                         "LLM_API_KEY": "test-key"}, backoff_s=0)
            self.assertNotIn("test-key", repr(config))
            client = ChatClient(config)
            decision = client.complete("模拟摘要")
        self.assertEqual((decision.choice, decision.attempts), ("B", 2))
        self.assertEqual([call[:2] for call in calls], [("/v1/chat/completions", "Bearer test-key")] * 2)
        self.assertEqual(calls[0][2]["response_format"], {"type": "json_object"})
        self.assertEqual([call[2]["chat_template_kwargs"] for call in calls], [{"enable_thinking": False}] * 2)
        self.assertEqual(decision.usage, TokenUsage(40, 10, 50))
        self.assertEqual([m["role"] for m in calls[0][2]["messages"]], ["system", "user"])
        self.assertEqual(client.stats()["retries"], 1)

    def test_permanent_http_error_redacts_and_refuses_redirect(self):
        for status, headers, category in [
            (401, {}, "authentication"), (404, {}, "endpoint_or_model"),
            (302, {"Location": "/v1/unexpected"}, "request_rejected"),
        ]:
            with self.subTest(status=status), mock_http([(status, headers, {"error": "do-not-log"}, 0)]) as (url, calls):
                client = ChatClient(LLMConfig("m", url, "test-key", backoff_s=0))
                with self.assertRaises(ModelRequestError) as failure:
                    client.complete("private-digest")
                error = failure.exception
                self.assertEqual((error.category, error.attempts, len(calls)), (category, 1, 1))
                self.assertNotIn("do-not-log", json.dumps(error.diagnostic()))
                self.assertNotIn("test-key", json.dumps(error.diagnostic()))
                self.assertNotIn("private-digest", json.dumps(error.diagnostic()))

    def test_gateway_retry_removes_only_a_rejected_template_field(self):
        for status, body in (
            (400, {"error": {"param": "chat_template_kwargs", "message": "Unrecognized request argument"}}),
            (422, {"detail": [{"loc": ["body", "chat_template_kwargs"], "msg": "Extra inputs are not permitted"}]}),
        ):
            with self.subTest(status=status), mock_http([(status, {}, body, 0), (200, {}, model_response(), 0)]) as (url, calls):
                client = ChatClient(LLMConfig("Qwen3-8B-AWQ", url, max_attempts=1))
                with self.assertLogs("b01.models.llm_client", level="WARNING") as log:
                    decision = client.complete("digest")
                original, repaired = (call[2] for call in calls)
                self.assertEqual(original.pop("chat_template_kwargs"), {"enable_thinking": False})
                self.assertEqual(repaired, original)
                self.assertEqual((decision.choice, decision.attempts, client.stats()["retries"]), ("B", 2, 1))
                self.assertIn("retrying once without it", "\n".join(log.output))

        refused = {"error": {"message": "Extra field chat_template_kwargs is not permitted"}}
        with mock_http([(422, {}, refused, 0)] * 2) as (url, calls):
            client = ChatClient(LLMConfig("Qwen3-8B-AWQ", url))
            with self.assertLogs("b01.models.llm_client", level="WARNING"), self.assertRaises(ModelRequestError) as failure:
                client.complete("digest")
            self.assertEqual((failure.exception.attempts, len(calls)), (2, 2))
            self.assertNotIn("chat_template_kwargs", calls[-1][2])

        other = {"error": {"message": "Invalid response_format, received chat_template_kwargs and test-key"}}
        with mock_http([(400, {}, other, 0)]) as (url, calls):
            client = ChatClient(LLMConfig("Qwen3-8B-AWQ", url, "test-key"))
            with self.assertLogs("b01.models.llm_client", level="ERROR") as log, self.assertRaises(ModelRequestError) as failure:
                client.complete("digest")
            self.assertEqual((failure.exception.category, failure.exception.attempts, len(calls)), ("request_rejected", 1, 1))
            self.assertIn("Invalid response_format", failure.exception.diagnostic()["response_body"])
            self.assertNotIn("test-key", "\n".join(log.output))
            self.assertIn("Invalid response_format", "\n".join(log.output))

    def test_timeout_and_configuration(self):
        with mock_http([(200, {}, model_response(), 0.10)]) as (url, _):
            client = ChatClient(LLMConfig("m", url, timeout_s=0.025, max_attempts=1))
            with self.assertRaises(ModelRequestError) as failure:
                client.complete("timeout")
            self.assertEqual((failure.exception.category, failure.exception.attempts), ("timeout", 1))
        for env in ({}, {"LLM_MODEL": "m", "LLM_BASE_URL": "http://user:pass@localhost:8000/v1"},
                    {"LLM_MODEL": "m", "LLM_BASE_URL": "http://localhost", "LLM_API_KEY": "x\nother: y"}):
            with self.assertRaises(ModelRequestError) as failure:
                LLMConfig.from_env(env)
            self.assertEqual(failure.exception.category, "config")

    def test_retries_response_validation_without_fallback(self):
        config = LLMConfig("m", "http://mock.invalid", max_attempts=2, backoff_s=0)
        invalid = {"choices": [{"message": {"content": '{"choice":"B","choice":"A","reason":"dup"}'}}]}
        answers = iter([invalid, model_response("C")])
        self.assertEqual(ChatClient(config, transport=lambda _: next(answers)).complete("digest").choice, "C")
        with self.assertRaises(ModelRequestError) as failure:
            ChatClient(config, transport=lambda _: model_response("Z")).complete("digest")
        self.assertEqual((failure.exception.category, failure.exception.attempts), ("invalid_response", 2))
        with_think = model_response()
        message = with_think["choices"][0]["message"]
        message["content"] = "<think></think>" + message["content"]
        with self.assertLogs("b01.models.llm_client", "WARNING"):
            decision = ChatClient(config, transport=lambda _: with_think).complete("digest")
        self.assertEqual((decision.choice, decision.attempts), ("B", 1))

    def test_client_caps_requests_across_independent_callers(self):
        def slow(_):
            time.sleep(0.015)
            return model_response()
        client = ChatClient(LLMConfig("m", "http://mock.invalid", concurrency=2), transport=slow)
        with ThreadPoolExecutor(max_workers=12) as pool:
            responses = list(pool.map(client.complete, ["fake evidence"] * 8))
        self.assertTrue(all(r.choice == "B" for r in responses))
        self.assertEqual(client.stats(), {"requests": 8, "retries": 0, "peak_in_flight": 2})

    def test_reason_limit_is_enforced_in_plain_json_mode(self):
        config = LLMConfig("Qwen3-4B-AWQ", "http://mock.invalid", max_attempts=1)
        valid = ChatClient(config, transport=lambda _: model_response(reason="高" * 80))
        self.assertEqual(len(valid.complete("digest").reason), 80)
        invalid = ChatClient(config, transport=lambda _: model_response(reason="高" * 81))
        with self.assertRaises(ModelRequestError) as error:
            invalid.complete("digest")
        self.assertEqual(error.exception.category, "invalid_response")

    def test_overlong_reason_retries_with_shorter_instruction_and_counts_usage(self):
        prompts = []
        responses = iter((model_response(reason="高" * 81), model_response(reason="A1：实测高度1100米")))

        def transport(body):
            prompts.append(body["messages"][0]["content"])
            response = next(responses)
            response["usage"] = {"prompt_tokens": 40, "completion_tokens": 10, "total_tokens": 50}
            return response

        config = LLMConfig("Qwen3-4B-AWQ", "http://mock.invalid", max_attempts=2, backoff_s=0)
        decision = ChatClient(config, transport=transport).complete("digest")
        self.assertEqual(decision.attempts, 2)
        self.assertEqual(decision.usage, TokenUsage(80, 20, 100))
        self.assertNotIn("上一次回复", prompts[0])
        self.assertIn("20字内", prompts[1])


class DigestAndCheckpointTests(unittest.TestCase):
    def test_digest_preserves_choices_and_is_invariant_to_choice_permutation(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            example_release(path, n=1)
            context = make_context("stage2", task1_input_manifest(path))
            question, = iter_questions(path, context, "segment")
            stem, options = split_choices(question.instruction)
            permuted = replace(question, instruction=stem+"\n"+"\n".join(
                f"{letter}. {text}" for (letter, _), (_, text) in zip(options, reversed(options))))
            a, b = build_digest(question), build_digest(permuted)
            self.assertEqual(a.options, options)
            self.assertEqual((a.timeline, a.observations), (b.timeline, b.observations))
            self.assertTrue(a.timeline)
            self.assertIn("速", a.text)
            self.assertNotIn(question.identifier, a.text)
            tiny = build_digest(question, max_tokens=2)
            self.assertEqual(tiny.options, options)
            self.assertTrue(tiny.over_target)

    def test_assertion_prompt_binds_evidence_and_preserves_the_models_choice(self):
        with tempfile.TemporaryDirectory() as temp:
            root, evidence, out = (Path(temp) / name for name in ("input", "p2", "run"))
            example_release(root, n=1)
            evidence.mkdir()
            (evidence / "run_phase.json").write_text(
                json.dumps({"source_manifest": task1_input_manifest(root)}), encoding="utf-8")
            records = {
                "A": [{"kind": "height", "status": "contradicted", "claim": "230米",
                       "actual": [1100], "scope": {"start": 40, "end": 40}}],
                "B": [{"kind": "height", "status": "unknown", "claim": "近似高度",
                       "unknown_reason": "sample_gap"}],
                "C": [{"kind": "speed", "status": "supported", "claim": "持续加速", "actual": [75, 91]}],
                "D": [{"kind": "time_point", "status": "supported", "claim": "120秒", "actual": [0, 160]}],
            }
            assertions = evidence / "phase_assertions.jsonl"
            row = {"sample_id": "toy-0", "options": [{"option": k, "assertions": v} for k, v in records.items()]}
            raw = json.dumps(row, ensure_ascii=False) + "\n"
            assertions.write_text(raw, encoding="utf-8")

            def model(body):
                prompt = body["messages"][-1]["content"]
                self.assertIn("A1【矛盾】230米 | t=40 | 观测=[1100]m", prompt)
                self.assertIn("B1【未知】近似高度 | 观测未取得（采样缺口）", prompt)
                self.assertIn("C1【支持】持续加速", prompt)
                self.assertIn("公共观测", prompt)
                return model_response("A", "引用 A1 的 1100 米。")

            config = LLMConfig(MOCK_MODEL, "http://mock.invalid/v1")
            result = run(root, out, ChatClient(config, transport=model), mock=True, phase_evidence=evidence,
                         shuffle_options=False)
            self.assertEqual(result["policy"]["phase_evidence_sha256"], sha256(assertions.read_bytes()).hexdigest())
            choice = json.loads(Path(result["submission"]).read_text(encoding="utf-8"))["结果"]
            self.assertEqual(choice, "A")
            assertions.write_text(" " + raw, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "checkpoint identity changed"):
                run(root, out, ChatClient(config, transport=model), mock=True, phase_evidence=evidence,
                    shuffle_options=False)

    def test_local_mock_resume_does_not_read_environment_or_open_network(self):
        with tempfile.TemporaryDirectory() as temp:
            root, out = Path(temp) / "input", Path(temp) / "run"
            example_release(root, n=4)
            with patch("b01.models.llm_client.build_opener", side_effect=AssertionError("unexpected HTTP")):
                partial = run(root, out, mock=True, max_new=2, concurrency=2)
                self.assertEqual((partial["completed"], partial["pending"], partial["chat"]["retries"]), (2, 2, 1))
                self.assertFalse((out / "MOCK_ONLY_DO_NOT_UPLOAD").exists())
                complete = run(root, out, mock=True, concurrency=2)
                replay = run(root, out, mock=True, concurrency=2)
            self.assertEqual((complete["cached_before"], complete["completed"], complete["new_attempted"]), (2, 4, 2))
            self.assertEqual(replay["chat"]["requests"], 0)
            manifest = json.loads(Path(complete["submission_manifest"]).read_text(encoding="utf-8"))
            self.assertEqual(manifest["record_count"], 4)
            self.assertEqual(manifest["provenance"]["model_identity"], MOCK_MODEL)
            result = Path(complete["submission"]).read_bytes()
            self.assertEqual(sha256(result).hexdigest(), complete["submission_sha256"])
            self.assertEqual([json.loads(row)["样本编号"] for row in result.splitlines()], [f"toy-{i}" for i in range(4)])
            with self.assertRaisesRegex(ValueError, "checkpoint identity changed"):
                run(root, out, mock=True, concurrency=3)

    def test_exhausted_retry_preserves_other_results_and_resumes_only_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            root, out = Path(temp) / "input", Path(temp) / "run"
            example_release(root)
            config = LLMConfig(MOCK_MODEL, "http://mock.invalid/v1", concurrency=2, backoff_s=0)

            def fail_one(body):
                if "题面记号-1" in body["messages"][-1]["content"]:
                    raise ModelRequestError("upstream", "planned failure", retryable=True, status_code=503)
                return model_response()

            with self.assertRaises(Task1BatchError) as failure:
                run(root, out, ChatClient(config, transport=fail_one), mock=True)
            report = failure.exception.report
            self.assertEqual((report["completed"], report["pending"]), (2, 1))
            self.assertEqual([(i["sample_id"], i["attempts"]) for i in report["failures"]], [("toy-1", 3)])
            self.assertFalse((out / "MOCK_ONLY_DO_NOT_UPLOAD").exists())
            complete = run(root, out, ChatClient(config, transport=lambda _: model_response()), mock=True)
            self.assertEqual((complete["cached_before"], complete["new_attempted"], complete["completed"]), (2, 1, 3))


if __name__ == "__main__":
    unittest.main()
