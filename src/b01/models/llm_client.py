"""OpenAI-compatible chat client for task-one choices (@req REQ-51)."""
from __future__ import annotations

import json
import logging
import os
import re
import ssl
from dataclasses import asdict, dataclass, field
from http.client import HTTPException
from math import isfinite
from threading import BoundedSemaphore, Lock
from time import monotonic, sleep
from typing import Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

SYSTEM_PROMPT = (
    "根据航迹观测选一项。若有核验表且存在矛盾数为0的选项，先排除有【矛盾】的选项，"
    "在剩余选项中用支持证据和公共观测判断【未知】。若每项都有矛盾，用同窗的直接证据权衡。"
    "只返回 JSON 对象，choice 是 A/B/C/D 中的单个大写字母。"
    "reason 格式为单条“断言编号：关键观测值”，只写最能区分的一条，目标25字、上限80字。"
    "无可引用的编号时，只写一条公共观测。"
)
MAX_RESPONSE_BYTES = 1_048_576
MAX_ERROR_BYTES = 4096
MAX_REASON_CHARS = 80
CHAT_TEMPLATE_FIELD = "chat_template_kwargs"
THINKING_TOKENS = 1024
NO_REASONING = "直接给出结论，不要展示推理过程。"
LOGGER = logging.getLogger(__name__)
_THINK_TAG = re.compile(r"<(/?)think\s*>", re.IGNORECASE)
_TEMPLATE_REJECTION = re.compile(
    r"(?:unsupported|unrecognized|unknown|unexpected|invalid|extra)\s+"
    r"(?:(?:request|keyword)\s+)?(?:field|parameter|argument|input)(?:\s+supplied)?\s*[:=]?\s*['`\"]?chat_template_kwargs\b"
    r"|(?:does not support|cannot use|extra inputs are not permitted)\s*[:=]?\s*['`\"]?chat_template_kwargs\b"
    r"|\bchat_template_kwargs\b['`\"]?\s*(?:(?:field|parameter|argument)\s+)?(?:is\s+|:\s*)?"
    r"(?:not (?:a )?supported|not allowed|not permitted|not recognized|cannot be used|unsupported|forbidden)",
    re.IGNORECASE,
)


class ModelRequestError(RuntimeError):
    """Stable diagnostics with optional redacted gateway rejection evidence."""

    def __init__(self, category, message, *, retryable=False, attempts=0, status_code=None, retry_after=0,
                 shorten_reason=False, response_body=None, rejects_chat_template=False):
        super().__init__(message)
        self.category = category
        self.retryable = retryable
        self.attempts = attempts
        self.status_code = status_code
        self.retry_after = retry_after
        self.shorten_reason = shorten_reason
        self.response_body = response_body
        self.rejects_chat_template = rejects_chat_template
        self.usage = None
        self.first_response = None

    def diagnostic(self):
        info = {"category": self.category, "message": str(self), "attempts": self.attempts,
                "status_code": self.status_code, "retryable": self.retryable}
        if self.usage is not None:
            info["usage"] = asdict(self.usage)
        if self.response_body is not None:
            info["response_body"] = self.response_body
        return info


def _endpoint(base):
    try:
        parts = urlsplit(base)
        port = parts.port
    except (TypeError, ValueError):
        raise ModelRequestError("config", "LLM_BASE_URL has an invalid URL or port") from None
    if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment or port == 0
            or any(ch.isspace() for ch in base)):
        raise ModelRequestError("config", "LLM_BASE_URL must be an HTTP(S) API URL without credentials, query or fragment")
    path = parts.path.rstrip("/") or "/v1"
    if not path.endswith("/chat/completions"):
        path += "/chat/completions"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


@dataclass(frozen=True, slots=True)
class LLMConfig:
    model: str
    base_url: str
    api_key: str = field(default="", repr=False)
    timeout_s: float = 30.0
    max_attempts: int = 3
    concurrency: int = 4
    backoff_s: float = 0.35

    def __post_init__(self):
        if not self.model.strip() or any(ch in self.model for ch in "\r\n"):
            raise ModelRequestError("config", "LLM_MODEL must name a served model")
        _endpoint(self.base_url)
        if ("\r" in self.api_key or "\n" in self.api_key
                or not self.api_key.isascii()):
            raise ModelRequestError("config", "LLM_API_KEY contains invalid header characters")
        if (not isfinite(self.timeout_s) or self.timeout_s <= 0
                or type(self.max_attempts) is not int or not 1 <= self.max_attempts <= 10
                or type(self.concurrency) is not int or not 1 <= self.concurrency <= 64
                or not isfinite(self.backoff_s) or self.backoff_s < 0):
            raise ModelRequestError("config", "invalid timeout, attempt count, backoff or concurrency")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None, **settings):
        source = os.environ if environ is None else environ
        return cls(source.get("LLM_MODEL", "").strip(), source.get("LLM_BASE_URL", "").strip(),
                   source.get("LLM_API_KEY", "").strip(), **settings)

    @property
    def endpoint(self):
        return _endpoint(self.base_url)


@dataclass(frozen=True, slots=True)
class TokenUsage:
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


@dataclass(frozen=True, slots=True)
class Decision:
    choice: str
    reason: str
    attempts: int
    usage: TokenUsage | None = None


class _NoRedirect(HTTPRedirectHandler):
    """Do not forward credentials or data to a different endpoint."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _rejects_chat_template(body):
    try:
        gateway = json.loads(body)
    except (ValueError, RecursionError):
        gateway = body
    if isinstance(gateway, dict):
        detail = gateway.get("detail")
        if isinstance(detail, list):
            return bool(detail) and all(isinstance(item, dict) and isinstance(item.get("loc"), list)
                                        and CHAT_TEMPLATE_FIELD in item["loc"] for item in detail)
        error = gateway.get("error", gateway)
        if isinstance(error, dict):
            param = error.get("param")
            if isinstance(param, str) and param:
                return CHAT_TEMPLATE_FIELD in re.split(r"[.\[\]]+", param)
            gateway = error.get("message") or detail
        else:
            gateway = error
    return isinstance(gateway, str) and bool(_TEMPLATE_REJECTION.search(gateway))


def _http_failure(code, headers, body=None, api_key=""):
    categories = {401: "authentication", 403: "authorization", 404: "endpoint_or_model",
                  408: "timeout", 429: "rate_limit"}
    category = categories.get(code, "upstream" if 500 <= code <= 599 else "request_rejected")
    retryable = code in {408, 429} or 500 <= code <= 599
    value = headers.get("Retry-After", "") if headers else ""
    retry_after = min(10, int(value)) if value.isascii() and value.isdigit() and len(value) < 8 else 0
    rejects_template = body is not None and _rejects_chat_template(body)
    if body is not None:
        if api_key:
            body = body.replace(api_key, "[redacted]")
        body = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+=*", r"\1[redacted]", body)
    return ModelRequestError(category, f"chat service returned HTTP {code}", retryable=retryable,
                             status_code=code, retry_after=retry_after, response_body=body,
                             rejects_chat_template=rejects_template)


def _unique_fields(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError("nonfinite JSON value")


def _response_usage(response):
    usage = response.get("usage") if isinstance(response, dict) else None
    if not isinstance(usage, dict):
        return None
    fields = tuple(usage.get(key) for key in ("prompt_tokens", "completion_tokens", "total_tokens"))
    if any(type(value) is not int or value < 0 for value in fields) or fields[0] + fields[1] != fields[2]:
        return None
    return TokenUsage(*fields)


def first_response_choice(snapshot, options):
    """Read an exact model choice from a first response with separately invalid metadata."""
    try:
        result = json.loads(snapshot["content"], object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
        choice = result["choice"]
        return choice if type(choice) is str and choice in options else None
    except (KeyError, TypeError, ValueError):
        return None


def _choice_snapshot(response):
    try:
        first, = response["choices"]
        message = first["message"]
        return {"finish_reason": first.get("finish_reason"), "content": message.get("content")}
    except (AttributeError, KeyError, TypeError, ValueError):
        return {"raw_response": response}


def _separate_thinking(response):
    """Remove out-of-band reasoning, including a token-truncated opening block."""
    try:
        first, = response["choices"]
        message = first["message"]
        content = message["content"] if "content" in message else None
        separate = bool(message.get("reasoning_content") or message.get("reasoning"))
    except (AttributeError, KeyError, TypeError, ValueError):
        return response, False
    tags = isinstance(content, str) and _THINK_TAG.search(content)
    if tags and content.lstrip().startswith("{"):
        try:
            json.loads(content)
        except (ValueError, RecursionError):
            pass
        else:
            tags = False  # Literal tags inside a complete JSON answer are content.
    if tags:
        outside, depth, cursor = [], 0, 0
        for tag in _THINK_TAG.finditer(content):
            if depth == 0:
                outside.append(content[cursor:tag.start()])
            if not tag[1]:
                depth += 1
            elif depth:
                depth -= 1
            else:
                # Some gateways omit the opening tag and emit only the closing tag.
                outside.clear()
            cursor = tag.end()
        if depth == 0:
            outside.append(content[cursor:])
        content, separate = "".join(outside), True
    if not separate:
        return response, False
    clean = {key: value for key, value in message.items() if key not in ("reasoning", "reasoning_content")}
    clean["content"] = content
    return {**response, "choices": [{**first, "message": clean}]}, True


class GatewaySession:
    """Share observed gateway behavior and the model deadline across both tasks."""

    def __init__(self, deadline=None):
        self.deadline = deadline
        self._guard = Lock()
        self._thinking_responses = self._adapted_requests = 0

    def remaining(self):
        return float("inf") if self.deadline is None else self.deadline - monotonic()

    def check_budget(self):
        if self.remaining() <= 0:
            raise ModelRequestError("budget_exhausted", "model request exceeded the run budget")

    def request_timeout(self, timeout):
        remaining = self.remaining()
        if remaining <= 0:
            raise ModelRequestError("budget_exhausted", "model request exceeded the run budget")
        return min(timeout, remaining)

    def adapt(self, body):
        with self._guard:
            if not self._thinking_responses:
                return body
            self._adapted_requests += 1
        *previous, last = body["messages"]
        return {**body, "max_tokens": max(body["max_tokens"], THINKING_TOKENS),
                "messages": [*previous, {**last, "content": last["content"] + "\n" + NO_REASONING}]}

    def observe(self, response):
        clean, thinking = _separate_thinking(response)
        if thinking:
            with self._guard:
                first = self._thinking_responses == 0
                self._thinking_responses += 1
            if first:
                LOGGER.warning("gateway returned thinking despite disable flag; adapting subsequent requests")
        return clean, thinking

    def stats(self):
        with self._guard:
            return {"responses": self._thinking_responses, "adapted_requests": self._adapted_requests}


def _decode_decision(response, allowed, *, stripped_thinking=False):
    try:
        items = response["choices"]
        if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
            raise ValueError("expected one completion")
        first = items[0]
        if first.get("finish_reason") == "length" and not stripped_thinking:
            raise ModelRequestError("invalid_response", "chat completion reached its token limit", retryable=True,
                                    shorten_reason=True)
        finish = first.get("finish_reason")
        if finish not in (None, "stop") and not (stripped_thinking and finish == "length"):
            raise ValueError("completion did not finish normally")
        message = first["message"]
        content = message["content"]
        if not isinstance(content, str) or message.get("reasoning_content") or message.get("reasoning"):
            raise ValueError("expected answer content without a reasoning trace")
        result = json.loads(content, object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
        if not isinstance(result, dict) or set(result) != {"choice", "reason"}:
            raise ValueError("unexpected decision fields")
        choice, reason = result["choice"], result["reason"]
        if not isinstance(choice, str) or choice not in allowed:
            raise ValueError("choice is outside the question options")
        if isinstance(reason, str) and len(reason.strip()) > MAX_REASON_CHARS:
            raise ModelRequestError("invalid_response", "chat reason exceeds 80 characters", retryable=True,
                                    shorten_reason=True)
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("reason must be brief and nonempty")
        return choice, reason.strip()
    except (KeyError, IndexError, TypeError, ValueError, RecursionError):
        raise ModelRequestError("invalid_response", "chat response did not contain one valid choice and brief reason",
                                retryable=True) from None


class ChatClient:
    """Limit actual requests per attempt, releasing capacity during retry backoff."""

    def __init__(self, config: LLMConfig, *, transport: Callable[[dict], dict] | None = None,
                 session: GatewaySession | None = None):
        self.config = config
        self.session = session if session is not None else GatewaySession()
        self._slots = BoundedSemaphore(config.concurrency)
        self._guard = Lock()
        self._active = self._peak = self._requests = self._retries = 0
        self._opener = build_opener(ProxyHandler({}), _NoRedirect()) if transport is None else None
        self._transport = transport

    def stats(self):
        with self._guard:
            return {"requests": self._requests, "retries": self._retries, "peak_in_flight": self._peak}

    def _post(self, payload):
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        request = Request(self.config.endpoint, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                          headers=headers, method="POST")
        try:
            with self._opener.open(request, timeout=self.session.request_timeout(self.config.timeout_s)) as stream:
                body = stream.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                raise ModelRequestError("invalid_response", "chat response exceeds size limit")
            return json.loads(body)
        except HTTPError as error:
            try:
                detail = None
                if error.code in (400, 422):
                    try:
                        data = error.read(MAX_ERROR_BYTES + 1)
                        detail = data[:MAX_ERROR_BYTES].decode("utf-8", errors="replace")
                        if len(data) > MAX_ERROR_BYTES:
                            detail += " [truncated]"
                    except (OSError, HTTPException):
                        detail = "[response body unavailable]"
                failure = _http_failure(error.code, error.headers, detail, self.config.api_key)
            finally:
                error.close()
            raise failure from None
        except TimeoutError:
            raise ModelRequestError("timeout", "chat connection or response timed out", retryable=True) from None
        except URLError as error:
            if isinstance(error.reason, TimeoutError):
                category, retryable = "timeout", True
            elif isinstance(error.reason, ssl.SSLError):
                category, retryable = "tls", False
            else:
                category, retryable = "network", True
            raise ModelRequestError(category, "chat connection failed", retryable=retryable) from None
        except ssl.SSLError:
            raise ModelRequestError("tls", "chat TLS negotiation failed") from None
        except (OSError, HTTPException):
            raise ModelRequestError("network", "chat transport failed", retryable=True) from None
        except (ValueError, RecursionError):
            raise ModelRequestError("invalid_response", "chat transport returned invalid JSON",
                                    retryable=True) from None

    def _send(self, body, *, retry):
        with self._slots:
            self.session.check_budget()
            payload = self.session.adapt(body)
            with self._guard:
                self._active += 1
                self._requests += 1
                self._retries += retry
                self._peak = max(self._peak, self._active)
            try:
                response = self._post(payload) if self._transport is None else self._transport(payload)
                self.session.check_budget()
                return self.session.observe(response)
            finally:
                with self._guard:
                    self._active -= 1

    def _request(self, body, *, retry=False):
        attempts = 0
        while True:
            self.session.check_budget()
            attempts += 1
            try:
                response, thinking = self._send(body, retry=retry or attempts > 1)
                return response, attempts, thinking
            except ModelRequestError as error:
                if (attempts == 1 and error.status_code in (400, 422) and error.rejects_chat_template
                        and CHAT_TEMPLATE_FIELD in body):
                    body.pop(CHAT_TEMPLATE_FIELD)
                    LOGGER.warning("gateway HTTP %d rejected chat_template_kwargs; retrying once without it",
                                   error.status_code)
                    continue
                if error.status_code in (400, 422):
                    LOGGER.error("gateway HTTP %d rejected request; response body=%r",
                                 error.status_code, error.response_body)
                error.attempts = attempts
                raise

    def _backoff(self, delay):
        self.session.check_budget()
        sleep(min(delay, max(0, self.session.remaining())))
        self.session.check_budget()

    def complete(self, digest: str, options: tuple[str, ...] = ("A", "B", "C", "D")) -> Decision:
        if not digest.strip() or not options or not set(options) <= {"A", "B", "C", "D"}:
            raise ModelRequestError("input", "task-one digest or option set is invalid")
        body = {"model": self.config.model, "stream": False, "temperature": 0, "max_tokens": 192,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                             {"role": "user", "content": digest}]}
        if self.config.model.rsplit("/", 1)[-1].casefold().startswith("qwen3-"):
            body["chat_template_kwargs"] = {"enable_thinking": False}
        total_usage = None
        first_response = None
        requests = 0
        strict_retry = False
        for attempt in range(1, self.config.max_attempts + 1):
            thinking = False
            try:
                response, sent, thinking = self._request(body, retry=attempt > 1)
                requests += sent
                if attempt == 1:
                    first_response = _choice_snapshot(response)
                if usage := _response_usage(response):
                    total_usage = usage if total_usage is None else TokenUsage(
                        total_usage.prompt_tokens + usage.prompt_tokens,
                        total_usage.completion_tokens + usage.completion_tokens,
                        total_usage.total_tokens + usage.total_tokens)
                choice, reason = _decode_decision(response, set(options), stripped_thinking=thinking)
                return Decision(choice, reason, requests, total_usage)
            except ModelRequestError as error:
                requests += error.attempts
                error.attempts = requests
                error.usage = total_usage
                error.first_response = first_response
                if not error.retryable or strict_retry or attempt == self.config.max_attempts:
                    raise
                if thinking:
                    strict_retry = True
                    body["messages"][0]["content"] = (
                        SYSTEM_PROMPT + " 上次没有可用答案。只输出含 choice 和 reason 的 JSON，choice 必须是一个大写字母。")
                elif error.shorten_reason:
                    body["messages"][0]["content"] = (
                        SYSTEM_PROMPT + " 上一次回复的理由过长。现在请用20字内的短语，只给一个编号和一个实际数值或状态。")
                self._backoff(max(error.retry_after, min(8, self.config.backoff_s * 2 ** (attempt - 1))))
        raise RuntimeError("unreachable chat retry state")
