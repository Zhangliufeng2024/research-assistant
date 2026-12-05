"""Tests for research_assistant.retry."""

import asyncio
import random

import pytest

from research_assistant.agent import _ActivityWatchdog, _llm_call_with_retry
from research_assistant.llm.base import LLMResponse
from research_assistant.llm.errors import AuthError, RateLimitError, ServerError
from research_assistant.retry import (
    ContextLimitError,
    HeartbeatTimeoutError,
    ModelConfigError,
    _is_context_limit,
    _is_model_error,
    _is_retryable,
    _safe_float,
    _safe_int,
    get_heartbeat_timeout,
    get_max_retries,
    get_retry_base_delay,
)


class TestErrorClassification:
    def test_connection_error_is_retryable(self):
        assert _is_retryable(ConnectionError("reset"))

    def test_timeout_error_is_retryable(self):
        assert _is_retryable(TimeoutError("timed out"))

    def test_broken_pipe_is_retryable(self):
        assert _is_retryable(BrokenPipeError("broken"))

    def test_permission_error_not_retryable(self):
        assert not _is_retryable(PermissionError("denied"))

    def test_file_not_found_not_retryable(self):
        assert not _is_retryable(FileNotFoundError("missing"))

    def test_value_error_not_retryable(self):
        assert not _is_retryable(ValueError("bad value"))

    def test_message_based_retryable(self):
        assert _is_retryable(RuntimeError("connection reset by peer"))
        assert _is_retryable(RuntimeError("HTTP 502 bad gateway"))
        assert _is_retryable(RuntimeError("HTTP 529 overloaded"))
        assert _is_retryable(RuntimeError("rate limit exceeded"))
        assert _is_retryable(RuntimeError("stream closed unexpectedly"))

    def test_heartbeat_timeout_is_retryable(self):
        assert _is_retryable(HeartbeatTimeoutError(300))

    def test_context_limit_not_retryable(self):
        assert not _is_retryable(RuntimeError("input token limit exceeded"))

    def test_model_error_not_retryable(self):
        assert not _is_retryable(RuntimeError("not supported model"))


class TestRetryableWordBoundaries:
    """缺陷 F：裸子串误判——TypeError 提 networkx、消息含 150290 都不该重试。"""

    def test_substring_lookalikes_not_retryable(self):
        assert not _is_retryable(TypeError(
            "unsupported operand type(s) for +: 'int' and 'networkx.classes.graph.Graph'"))
        assert not _is_retryable(ValueError("row index 150290 out of range"))
        assert not _is_retryable(RuntimeError("failed at step 5031"))  # 503 子串
        assert not _is_retryable(RuntimeError("imported module 'sslyze' missing"))

    def test_real_status_codes_still_retryable(self):
        assert _is_retryable(RuntimeError("HTTP 502 bad gateway"))
        assert _is_retryable(RuntimeError("HTTP/1.1 503 Service Unavailable"))
        assert _is_retryable(RuntimeError("429 too many requests"))
        assert _is_retryable(RuntimeError("529 overloaded_error"))

    def test_network_words_still_retryable(self):
        assert _is_retryable(RuntimeError("connection reset by peer"))
        assert _is_retryable(RuntimeError("read timed out"))
        assert _is_retryable(RuntimeError("[SSL: WRONG_VERSION_NUMBER]"))
        assert _is_retryable(RuntimeError("socket hang up"))
        assert _is_retryable(RuntimeError("peer closed connection (eof occurred)"))

    def test_bare_network_word_no_longer_matches(self):
        # 裸 "network" 已从词表移除：普通异常消息里的 incidental 词不再触发重试。
        assert not _is_retryable(ValueError("network graph is disconnected"))


class TestIsContextLimit:
    def test_positive(self):
        assert _is_context_limit(RuntimeError("input token limit reached"))
        assert _is_context_limit(RuntimeError("context_length_exceeded"))

    def test_superset_markers_from_llm_errors(self):
        """P2-5③ 收敛回归：errors.py 独有的标记在裸异常路径也必须命中。

        旧实现 retry.py 私有表缺这 3 条，第三方 SDK 冒出的裸异常会漏判。
        """
        assert _is_context_limit(RuntimeError("Your prompt is too long for this model"))
        assert _is_context_limit(RuntimeError("request too large"))
        assert _is_context_limit(RuntimeError("This exceeds the maximum context size"))

    def test_negative(self):
        assert not _is_context_limit(RuntimeError("connection error"))


class TestIsModelError:
    def test_positive(self):
        assert _is_model_error(RuntimeError("not supported model: fake-model"))
        assert _is_model_error(RuntimeError("model not found"))

    def test_superset_markers_from_llm_errors(self):
        """P2-5③ 收敛回归：errors.py 独有的标记在裸异常路径也必须命中。"""
        assert _is_model_error(
            RuntimeError("The model `gpt-x` does not exist or you do not have access to it.")
        )

    def test_negative(self):
        assert not _is_model_error(RuntimeError("timeout"))


class TestHeartbeatTimeoutError:
    def test_attributes(self):
        e = HeartbeatTimeoutError(120.0)
        assert e.timeout == 120.0
        assert "120" in str(e)


class TestContextLimitError:
    def test_wraps_original(self):
        orig = RuntimeError("token limit")
        e = ContextLimitError(orig)
        assert e.original is orig
        assert "token limit" in str(e)


class TestModelConfigError:
    def test_wraps_original(self):
        orig = RuntimeError("not supported model")
        e = ModelConfigError(orig)
        assert e.original is orig


class TestSafeEnvParsing:
    def test_safe_int_valid(self):
        assert _safe_int("5", 3) == 5

    def test_safe_int_none(self):
        assert _safe_int(None, 3) == 3

    def test_safe_int_invalid(self):
        assert _safe_int("abc", 3) == 3

    def test_safe_int_empty(self):
        assert _safe_int("", 3) == 3

    def test_safe_float_valid(self):
        assert _safe_float("2.5", 1.0) == 2.5

    def test_safe_float_none(self):
        assert _safe_float(None, 1.0) == 1.0

    def test_safe_float_invalid(self):
        assert _safe_float("xyz", 1.0) == 1.0

    def test_get_max_retries_default(self, monkeypatch):
        monkeypatch.delenv("RA_MAX_RETRIES", raising=False)
        assert get_max_retries() == 3

    def test_get_max_retries_from_env(self, monkeypatch):
        monkeypatch.setenv("RA_MAX_RETRIES", "7")
        assert get_max_retries() == 7

    def test_get_max_retries_bad_env(self, monkeypatch):
        monkeypatch.setenv("RA_MAX_RETRIES", "not_a_number")
        assert get_max_retries() == 3

    def test_get_retry_base_delay_default(self, monkeypatch):
        monkeypatch.delenv("RA_RETRY_BASE_DELAY", raising=False)
        assert get_retry_base_delay() == 5.0

    def test_get_heartbeat_timeout_default(self, monkeypatch):
        monkeypatch.delenv("RA_HEARTBEAT_TIMEOUT", raising=False)
        assert get_heartbeat_timeout() == 300.0


class _FakeClient:
    def __init__(self, outcomes: list[object]) -> None:
        self._outcomes = list(outcomes)
        self.calls = 0

    async def chat(self, *args, **kwargs):
        idx = self.calls
        self.calls += 1
        outcome = self._outcomes[idx]
        if callable(outcome):
            return await outcome()
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class TestLlmCallWithRetry:
    @pytest.mark.asyncio
    async def test_retry_exhaustion_raises_last_error(self, monkeypatch):
        sleeps: list[float] = []

        async def _fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        monkeypatch.setattr(asyncio, "sleep", _fake_sleep)
        monkeypatch.setattr(random, "random", lambda: 0.5)

        err = ServerError("HTTP 502 bad gateway", status_code=502)
        client = _FakeClient([err, err, err])

        with pytest.raises(ServerError, match="502"):
            await _llm_call_with_retry(
                client,
                messages=[{"role": "user", "content": "hi"}],
                system="",
                tools=None,
                temperature=0.0,
                max_tokens=100,
                heartbeat_timeout=10.0,
                max_retries=2,
                base_delay=1.0,
            )

        assert client.calls == 3
        assert sleeps == [1.0, 2.0]

    @pytest.mark.asyncio
    async def test_exponential_backoff_and_jitter(self, monkeypatch):
        sleeps: list[float] = []

        async def _fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        monkeypatch.setattr(asyncio, "sleep", _fake_sleep)
        monkeypatch.setattr(random, "random", lambda: 0.5)  # factor = 0.75 + 0.25 = 1.0

        expected = LLMResponse(content="ok")
        client = _FakeClient([
            ConnectionError("reset 1"),
            TimeoutError("timeout 2"),
            expected,
        ])

        resp = await _llm_call_with_retry(
            client,
            messages=[{"role": "user", "content": "hi"}],
            system="",
            tools=None,
            temperature=0.0,
            max_tokens=100,
            heartbeat_timeout=10.0,
            max_retries=3,
            base_delay=2.5,
        )

        assert resp is expected
        assert client.calls == 3
        assert sleeps == [2.5, 5.0]

    @pytest.mark.asyncio
    async def test_retry_after_overrides_shorter_backoff(self, monkeypatch):
        sleeps: list[float] = []

        async def _fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        monkeypatch.setattr(asyncio, "sleep", _fake_sleep)
        monkeypatch.setattr(random, "random", lambda: 0.5)  # factor = 1.0

        expected = LLMResponse(content="recovered")
        client = _FakeClient([
            RateLimitError("429 too many requests", status_code=429, retry_after=15.0),
            expected,
        ])

        resp = await _llm_call_with_retry(
            client,
            messages=[{"role": "user", "content": "hi"}],
            system="",
            tools=None,
            temperature=0.0,
            max_tokens=100,
            heartbeat_timeout=10.0,
            max_retries=2,
            base_delay=2.0,
        )

        assert resp is expected
        assert client.calls == 2
        assert sleeps == [15.0]

    @pytest.mark.asyncio
    async def test_heartbeat_timeout_error_retried_and_watchdog(self, monkeypatch):
        sleeps: list[float] = []
        real_sleep = asyncio.sleep

        async def _hang() -> LLMResponse:
            await real_sleep(1.0)
            return LLMResponse(content="never")

        async def _ok() -> LLMResponse:
            return LLMResponse(content="after watchdog")

        client = _FakeClient([_hang, _ok])
        watchdog = _ActivityWatchdog(timeout=0.02, first_byte_timeout=0.02)

        monkeypatch.setattr("research_assistant.agent.asyncio.sleep", lambda d: _record_sleep(sleeps, d))

        async def _record_sleep(buf: list[float], d: float) -> None:
            buf.append(d)

        resp = await _llm_call_with_retry(
            client,
            messages=[{"role": "user", "content": "hi"}],
            system="",
            tools=None,
            temperature=0.0,
            max_tokens=100,
            heartbeat_timeout=0.02,
            max_retries=1,
            base_delay=0.5,
            watchdog=watchdog,
        )

        assert resp.content == "after watchdog"
        assert client.calls == 2
        assert len(sleeps) == 1

    @pytest.mark.asyncio
    async def test_heartbeat_timeout_error_exhausted_raises(self, monkeypatch):
        sleeps: list[float] = []

        async def _fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        monkeypatch.setattr(asyncio, "sleep", _fake_sleep)
        monkeypatch.setattr(random, "random", lambda: 0.5)

        client = _FakeClient([HeartbeatTimeoutError(10.0), HeartbeatTimeoutError(10.0)])

        with pytest.raises(HeartbeatTimeoutError):
            await _llm_call_with_retry(
                client,
                messages=[{"role": "user", "content": "hi"}],
                system="",
                tools=None,
                temperature=0.0,
                max_tokens=100,
                heartbeat_timeout=10.0,
                max_retries=1,
                base_delay=1.0,
            )

        assert client.calls == 2
        assert sleeps == [1.0]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "exc,expected_type",
        [
            (AuthError("unauthorized", status_code=401), AuthError),
            (RuntimeError("input token limit exceeded"), ContextLimitError),
            (RuntimeError("not supported model: bad"), ModelConfigError),
            (ValueError("invalid argument"), ValueError),
        ],
    )
    async def test_non_retryable_aborts_without_retry(self, monkeypatch, exc, expected_type):
        sleeps: list[float] = []

        async def _fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        monkeypatch.setattr(asyncio, "sleep", _fake_sleep)

        client = _FakeClient([exc, LLMResponse(content="unreachable")])

        with pytest.raises(expected_type):
            await _llm_call_with_retry(
                client,
                messages=[{"role": "user", "content": "hi"}],
                system="",
                tools=None,
                temperature=0.0,
                max_tokens=100,
                heartbeat_timeout=10.0,
                max_retries=3,
                base_delay=1.0,
            )

        assert client.calls == 1
        assert sleeps == []
