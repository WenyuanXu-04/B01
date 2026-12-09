"""Regressions for the official gateway compatibility paths and wall deadline."""
from contextlib import contextmanager
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from b01.models.llm_client import ChatClient, GatewaySession, LLMConfig, ModelRequestError
from b01.pipeline import _model_rows, run
from p5_retrieval import RankingChatClient


def answer(content, *, finish="stop", **message):
    return {"choices": [{"finish_reason": finish, "message": {"content": content, **message}}]}


@contextmanager
def gateway(respond):
    calls = []
    guard = Lock()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            with guard:
                number = len(calls)
                calls.append(request)
            try:
                response = respond(self, request, number)
                if response is not None:
                    payload = json.dumps(response).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", calls
        finally:
            server.shutdown()
            thread.join()


def config(url):
    return LLMConfig("Qwen3-4B-AWQ", url, max_attempts=3, backoff_s=0)


class ThinkingGatewayTests(unittest.TestCase):
    def test_closed_think_is_removed_and_gateway_state_is_shared_with_ranking(self):
        replies = [
            answer('<think>私有过程</think>{"choice":"D","reason":"观测支持"}'),
            answer('自带的过程</think>{"ids":[2,1],"reason":"观测支持"}'),
            answer('{"choice":"B","reason":"观测支持"}', reasoning_content="独立字段"),
        ]
        with gateway(lambda _handler, _body, i: replies[i]) as (url, calls):
            session = GatewaySession()
            chat = ChatClient(config(url), session=session)
            ranker = RankingChatClient(config(url), session=session)
            with self.assertLogs("b01.models.llm_client", "WARNING") as logs:
                first = chat.complete("question")
                ranked = ranker.rank(SimpleNamespace(top_k=2), {"candidates": [{"id": "x"}, {"id": "y"}]}, "rank")
                last = chat.complete("next")
        self.assertEqual((first.choice, first.attempts, ranked["ids"], last.choice), ("D", 1, ["y", "x"], "B"))
        self.assertEqual(len(logs.records), 1)
        self.assertEqual([r["max_tokens"] for r in calls], [192, 1024, 1024])
        self.assertNotIn("不要展示推理过程", calls[0]["messages"][1]["content"])
        self.assertTrue(all("不要展示推理过程" in r["messages"][1]["content"] for r in calls[1:]))
        self.assertTrue(all(r["chat_template_kwargs"] == {"enable_thinking": False} for r in calls))
        self.assertEqual(session.stats(), {"responses": 3, "adapted_requests": 2})

    def test_truncated_think_uses_one_strict_retry(self):
        cut = answer('<think>{"choice":"A","reason":"这个字母只在思考中出现"}', finish="length")
        valid = answer('<think>过程</think>{"choice":"C","reason":"观测支持"}', finish="length")
        for second in (valid, cut):
            with self.subTest(second=second), gateway(lambda _, _r, i: (cut, second)[i]) as (url, calls):
                client = ChatClient(config(url))
                with self.assertLogs("b01.models.llm_client", "WARNING"):
                    if second is cut:
                        with self.assertRaises(ModelRequestError) as caught:
                            client.complete("question")
                        self.assertEqual((caught.exception.category, caught.exception.attempts), ("invalid_response", 2))
                    else:
                        choice = client.complete("question")
                        self.assertEqual((choice.choice, choice.attempts), ("C", 2))
                self.assertEqual([r["max_tokens"] for r in calls], [192, 1024])
                self.assertIn("只输出含 choice 和 reason 的 JSON", calls[1]["messages"][0]["content"])

    def test_ranking_strict_retry_still_validates_numbers(self):
        replies = [answer("<think>还在思考", finish="length"),
                   answer('<think>过程</think>{"ids":[2,2],"reason":"观测支持"}')]
        with gateway(lambda _, _r, i: replies[i]) as (url, calls):
            client = RankingChatClient(config(url))
            with self.assertLogs("b01.models.llm_client", "WARNING"):
                result = client.rank(SimpleNamespace(top_k=2), {"candidates": [{"id": "x"}, {"id": "y"}]}, "rank")
        self.assertEqual((result["status"], result["ids"], result["attempts"]), ("fallback", ["x", "y"], 2))
        self.assertEqual([r["max_tokens"] for r in calls], [420, 1024])
        self.assertIn("2 个不同整数", calls[1]["messages"][0]["content"])

    def test_normal_gateway_preserves_payload_and_reason_text(self):
        normal = answer('{"choice":"A","reason":"文本中的字面 <think> 标签"}')
        with gateway(lambda *_: normal) as (url, calls):
            client = ChatClient(config(url))
            one, two = client.complete("same"), client.complete("same")
        self.assertEqual((one.choice, one.reason, two.choice), ("A", "文本中的字面 <think> 标签", "A"))
        self.assertEqual(calls[0], calls[1])
        self.assertEqual(calls[0]["max_tokens"], 192)
        self.assertEqual(calls[0]["messages"][1]["content"], "same")
        self.assertEqual(client.session.stats(), {"responses": 0, "adapted_requests": 0})

    def test_plain_invalid_json_still_retries_and_enforces_allowed_letters(self):
        duplicate = answer('{"choice":"B","choice":"A","reason":"重复字段"}')
        good = answer('{"choice":"C","reason":"观测支持"}')
        invalid_letter = answer('{"choice":"Z","reason":"越界"}')
        replies = [duplicate, good, invalid_letter, invalid_letter, invalid_letter]
        with gateway(lambda _, _r, i: replies[i]) as (url, calls):
            client = ChatClient(config(url))
            self.assertEqual(client.complete("question").choice, "C")
            with self.assertRaises(ModelRequestError) as caught:
                client.complete("next")
        self.assertEqual((caught.exception.category, caught.exception.attempts), ("invalid_response", 3))
        self.assertTrue(all(request["max_tokens"] == 192 for request in calls))
        self.assertEqual(client.session.stats(), {"responses": 0, "adapted_requests": 0})


class WallBudgetTests(unittest.TestCase):
    def test_preserves_completed_rows_in_input_order(self):
        release = Event()
        cutoff = monotonic() + .25

        def solve(index):
            if index == 1:
                return "model-two"
            release.wait(3)
            return "late"

        try:
            rows = _model_rows(["facts-one", "facts-two", "facts-three"], solve, cutoff, 2)
            self.assertEqual(rows, ["facts-one", "model-two", "facts-three"])
        finally:
            release.set()

    def test_slow_http_does_not_delay_complete_300_row_fallback(self):
        # Keep returning bytes inside the socket's idle timeout. The wall-clock
        # timer must win even though the networking thread is still in read().
        release_gateway = Event()
        model_requests = Event()
        output_existed = Event()

        def slow(handler, _body, _index):
            model_requests.set()
            if len((output / "submission.jsonl").read_bytes().splitlines()) == 300:
                output_existed.set()
            handler.send_response(200)
            handler.send_header("Content-Length", "5000")
            handler.end_headers()
            while not release_gateway.is_set():
                handler.wfile.write(b" ")
                handler.wfile.flush()
                sleep(.02)

        first = [SimpleNamespace(identifier=f"s{i}", instruction="", has_answer_field=False) for i in range(200)]
        second = [SimpleNamespace(identifier=f"r{i}", top_k=10, has_answer_field=False) for i in range(100)]
        groups = {"segment": first[:100], "region": first[100:], "retrieval": second}
        evidence = {"options": [{"option": letter, "assertions": [{"status": status}]}
                                for letter, status in zip("ABCD", ["supported"] + ["contradicted"] * 3, strict=True)]}
        ids = [f"track{i}" for i in range(10)]
        candidate = [{"id": item} for item in ids]
        candidates = {q.identifier: candidate for q in second}

        def solve(client, *_args, **_kwargs):
            return asdict(client.complete("question"))

        with TemporaryDirectory() as directory, gateway(slow) as (url, calls):
            root, output = Path(directory) / "input", Path(directory) / "output"
            budget = 1.0
            try:
                with patch("b01.pipeline.read_manifest", return_value=[]), \
                        patch("b01.pipeline.iter_questions", side_effect=lambda _1, _2, kind: groups[kind]), \
                        patch("b01.pipeline._task1_evidence", return_value=evidence), \
                        patch("b01.pipeline.compile_graph"), patch("b01.pipeline.prepare"), \
                        patch("b01.pipeline.scan", return_value=(candidates, {}, ids)), \
                        patch("b01.pipeline.split_choices", return_value=("", [(x, x) for x in "ABCD"])), \
                        patch("b01.pipeline._solve", side_effect=solve), \
                        patch.dict("os.environ", {"LLM_MODEL": "Qwen3-4B-AWQ", "LLM_BASE_URL": url}):
                    started = monotonic()
                    manifest = run(root, output, budget_seconds=budget)
                    elapsed = monotonic() - started
                self.assertTrue(model_requests.is_set() and output_existed.is_set())
                self.assertLess(elapsed, budget + .1)
                self.assertEqual(len(calls), 4)
                self.assertEqual(manifest["wall_budget"]["fallbacks"], {"task1": 200, "task2": 100, "total": 300})
                self.assertEqual(manifest["task1_gateway"]["requests"], 4)
                self.assertEqual(manifest["task2_gateway"]["requests"], 0)
                rows = [json.loads(line) for line in (output / "submission.jsonl").read_bytes().splitlines()]
                self.assertEqual((manifest["status"], len(rows), manifest["task2_predictions"]), ("validated", 300, 1000))
                self.assertTrue(all(row["结果"] == "A" for row in rows[:200]))
                self.assertEqual([item["航迹编号"] for item in rows[-1]["结果"]], ids)
            finally:
                release_gateway.set()


if __name__ == "__main__":
    unittest.main()
