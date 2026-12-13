"""Tests for agent-loop kernel integration: hooks, budget, cancel, heartbeat."""

import asyncio
import threading
import time

import pytest

from research_assistant.agent import RunConfig, run_agent
from research_assistant.kernel.budget import BudgetGuard, BudgetLimits
from research_assistant.kernel.events import EventKind, HookBus, HookVerdict
from research_assistant.llm.base import LLMClient, LLMResponse
from research_assistant.llm.errors import HeartbeatTimeoutError, NetworkError
from research_assistant.models import TokenUsage
from research_assistant.tools.registry import ToolRegistry


class ScriptedClient(LLMClient):
    """Returns scripted responses in order, then a final plain response."""

    def __init__(self, responses):
        self._responses = list(responses)
        self._i = 0

    async def chat(self, messages, *, system="", tools=None, temperature=0.7,
                   max_tokens=16384, on_chunk=None, **kw):
        if self._i < len(self._responses):
            r = self._responses[self._i]
        else:
            r = LLMResponse(content=f"[TASK_COMPLETE] done {self._i}")
        self._i += 1
        return r

    async def close(self):
        pass


def _tool_call_response(name="bash", arguments=None, cid="c1"):
    return LLMResponse(
        content="",
        tool_calls=[type("TC", (), {"id": cid, "name": name,
                                    "arguments": arguments or {}})()],
        stop_reason="tool_use",
    )


# ---------------------------------------------------------------------------
# Hooks
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_pre_tool_use_hook_denies_execution(tmp_path):
    canary = tmp_path / "canary.txt"
    bus = HookBus()

    async def deny_bash(event):
        if event.tool_name == "bash":
            return HookVerdict(allowed=False, reason="bash disabled in test")
        return None

    bus.on(EventKind.PRE_TOOL_USE, deny_bash)
    client = ScriptedClient([
        _tool_call_response("bash", {"command": f"echo hi > {canary}"}),
    ])

    seen_results = []

    async def on_tool_use(name, args, result):
        seen_results.append((name, result))

    result = await run_agent(
        prompt="go", system_prompt="s", llm_client=client,
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(hooks=bus, auto_continue=False),
        on_tool_use=on_tool_use,
    )

    assert result.stop_reason == "completed"
    assert seen_results[0][0] == "bash"
    assert "[DENIED by policy] bash disabled in test" in seen_results[0][1]
    assert not canary.exists(), "denied tool must not execute"


@pytest.mark.asyncio
async def test_lifecycle_events_emitted(tmp_path):
    bus = HookBus()
    kinds = []

    def recorder(event):
        kinds.append(event.kind)

    for k in (EventKind.RUN_START, EventKind.TURN_START,
              EventKind.LLM_REQUEST, EventKind.LLM_RESPONSE, EventKind.RUN_END):
        bus.on(k, recorder)

    client = ScriptedClient([LLMResponse(content="[TASK_COMPLETE] ok")])
    await run_agent(
        prompt="p", system_prompt="s", llm_client=client,
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(hooks=bus, auto_continue=False),
    )

    assert EventKind.RUN_START in kinds
    assert EventKind.TURN_START in kinds
    assert EventKind.LLM_REQUEST in kinds
    assert EventKind.LLM_RESPONSE in kinds
    assert EventKind.RUN_END in kinds


@pytest.mark.asyncio
async def test_reused_hook_bus_does_not_accumulate_per_run_handlers(tmp_path):
    bus = HookBus()
    observed: list[EventKind] = []
    bus.on(EventKind.RUN_START, lambda event: observed.append(event.kind))
    original_counts = {k: len(v) for k, v in bus._handlers.items()}

    for _ in range(2):
        await run_agent(
            prompt="p", system_prompt="s",
            llm_client=ScriptedClient([
                LLMResponse(content="[TASK_COMPLETE] ok"),
            ]),
            tools=ToolRegistry(work_dir=str(tmp_path)),
            config=RunConfig(hooks=bus, auto_continue=False),
        )

    assert observed == [EventKind.RUN_START, EventKind.RUN_START]
    assert {k: len(v) for k, v in bus._handlers.items()} == original_counts
    assert EventKind.PRE_TOOL_USE not in bus._handlers


@pytest.mark.asyncio
async def test_restored_history_is_model_visible_and_audited(tmp_path):
    class Log:
        def __init__(self):
            self.events = []

        def log(self, kind, data=None):
            self.events.append({"kind": kind, "data": data or {}})

    log = Log()
    captured: list[list[dict]] = []

    class CaptureClient(ScriptedClient):
        async def chat(self, messages, **kwargs):
            captured.append([dict(m) for m in messages])
            return await super().chat(messages, **kwargs)

    await run_agent(
        prompt="new question", system_prompt="s",
        llm_client=CaptureClient([
            LLMResponse(content="[TASK_COMPLETE] answer"),
        ]),
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(
            auto_continue=False,
            initial_messages=[
                {"role": "user", "content": "old question"},
                {"role": "assistant", "content": "old answer"},
            ],
            session_log=log,
        ),
    )

    assert [m["content"] for m in captured[0]] == [
        "old question", "old answer", "new question",
    ]
    additions = [e["data"] for e in log.events if e["kind"] == "msg_add"]
    assert [e["origin"] for e in additions[:3]] == [
        "history", "history", "current",
    ]


# ---------------------------------------------------------------------------
# Budget
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_budget_exceeded_stops_gracefully(tmp_path):
    guard = BudgetGuard(BudgetLimits(max_turns=1), model="claude-sonnet-5")
    client = ScriptedClient([
        LLMResponse(content="turn one"),
        LLMResponse(content="turn two"),  # would need turn 2 -> blocked by budget
    ])
    # auto_continue would normally keep going forever; budget must stop it.
    result = await run_agent(
        prompt="p", system_prompt="s", llm_client=client,
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(
            budget=guard, auto_continue=True, max_continuations=50,
        ),
    )
    assert result.stop_reason == "budget_exceeded"
    assert "[BUDGET EXCEEDED]" in result.text_output
    # P0-3：预算耗尽属非成功终止，上层不得据此推进后续阶段
    assert result.success is False


# ---------------------------------------------------------------------------
# Cancellation
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_cancel_event_before_run(tmp_path):
    cancel = asyncio.Event()
    cancel.set()
    client = ScriptedClient([LLMResponse(content="hello")])

    result = await run_agent(
        prompt="p", system_prompt="s", llm_client=client,
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(cancel_event=cancel, auto_continue=False),
    )
    assert result.stop_reason == "cancelled"
    assert result.turns == 0


@pytest.mark.asyncio
async def test_cancel_event_between_tools(tmp_path):
    cancel = asyncio.Event()
    client = ScriptedClient([
        _tool_call_response("write_file",
                            {"file_path": str(tmp_path / "a.txt"), "content": "x"},
                            cid="c1"),
    ])

    async def flip_on_first_tool(name, args, result):
        cancel.set()

    result = await run_agent(
        prompt="p", system_prompt="s", llm_client=client,
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(cancel_event=cancel, auto_continue=False),
        on_tool_use=flip_on_first_tool,
    )
    assert result.stop_reason == "cancelled"


# ---------------------------------------------------------------------------
# Externalization
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_large_tool_result_externalized(tmp_path):
    big_file = tmp_path / "big.txt"
    big_file.write_text("y" * 40_000, encoding="utf-8")

    client = ScriptedClient([
        _tool_call_response("read_file", {"file_path": str(big_file)}),
    ])
    captured = []

    async def on_tool_use(name, args, result):
        captured.append(result)

    await run_agent(
        prompt="p", system_prompt="s", llm_client=client,
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(externalize_outputs=True, auto_continue=False),
        on_tool_use=on_tool_use,
    )

    out_dir = tmp_path / ".ra" / "tool_outputs"
    files = list(out_dir.glob("turn_*_read_file.txt"))
    assert len(files) == 1
    # read_file output includes line-number prefixes, so >= the raw size.
    assert files[0].stat().st_size >= 40_000
    assert "[OUTPUT TRUNCATED" in captured[0]
    assert str(files[0]) in captured[0]


# ---------------------------------------------------------------------------
# Heartbeat watchdog
# ---------------------------------------------------------------------------

class SlowStreamingClient(LLMClient):
    """Streams several chunks with real sleeps, feeding on_activity."""

    def __init__(self, chunk_sleep: float, chunks: int = 4, silent: bool = False):
        self.chunk_sleep = chunk_sleep
        self.chunks = chunks
        self.silent = silent

    async def chat(self, messages, *, system="", tools=None, temperature=0.7,
                   max_tokens=16384, on_chunk=None, on_activity=None, **kw):
        text = ""
        for _ in range(self.chunks):
            await asyncio.sleep(self.chunk_sleep)
            if not self.silent and on_activity is not None:
                on_activity()
            text += "chunk "
        return LLMResponse(content=text.strip())

    async def close(self):
        pass


class SilentSlowClient(LLMClient):
    """Sleeps longer than any reasonable heartbeat without any activity."""

    def __init__(self, sleep: float):
        self.sleep = sleep

    async def chat(self, messages, **kw):
        await asyncio.sleep(self.sleep)
        return LLMResponse(content="too late")

    async def close(self):
        pass


class PartialThenSuccessfulClient(LLMClient):
    """Fails after a visible chunk, then succeeds on the retry."""

    def __init__(self):
        self.calls = 0

    async def chat(self, messages, *, on_chunk=None, **kw):
        self.calls += 1
        if self.calls == 1:
            if on_chunk:
                result = on_chunk("discarded partial ")
                if hasattr(result, "__await__"):
                    await result
            raise NetworkError("temporary disconnect")
        if on_chunk:
            result = on_chunk("final text")
            if hasattr(result, "__await__"):
                await result
        return LLMResponse(content="final text", stop_reason="end_turn")

    async def close(self):
        pass


@pytest.mark.asyncio
async def test_stream_retry_passes_through_without_injecting_marker(
        tmp_path, monkeypatch):
    """流式重试不再向 on_chunk 注入中断提示文本，而是通过 session_log/日志通知。"""
    monkeypatch.setenv("RA_MAX_RETRIES", "1")
    monkeypatch.setenv("RA_RETRY_BASE_DELAY", "0")
    client = PartialThenSuccessfulClient()
    emitted: list[str] = []
    log_records: list[tuple[str, dict]] = []

    class _MemLog:
        def log(self, kind: str, data: dict) -> None:
            log_records.append((kind, data))

    result = await run_agent(
        prompt="p", system_prompt="s", llm_client=client,
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(auto_continue=False, session_log=_MemLog()),
        on_text=emitted.append,
    )

    assert client.calls == 2
    assert emitted == ["discarded partial ", "final text"]
    assert not any("生成中断" in c for c in emitted)
    assert result.text_output == "final text"
    retry_logs = [d for k, d in log_records if k == "llm_retry"]
    assert len(retry_logs) == 1
    assert retry_logs[0]["published"] is True


class FailBeforeFirstChunkClient(LLMClient):
    """首块之前就失败（连接/429 等最常见场景），重试后成功。"""

    def __init__(self):
        self.calls = 0

    async def chat(self, messages, *, on_chunk=None, **kw):
        self.calls += 1
        if self.calls == 1:
            raise NetworkError("connection reset by peer")
        if on_chunk:
            result = on_chunk("hello")
            if hasattr(result, "__await__"):
                await result
        return LLMResponse(content="hello", stop_reason="end_turn")

    async def close(self):
        pass


@pytest.mark.asyncio
async def test_stream_retry_before_first_chunk_is_silent(tmp_path, monkeypatch):
    """首块之前的失败依旧无痕重试：不插入中断标注、不重复内容。"""
    monkeypatch.setenv("RA_MAX_RETRIES", "1")
    monkeypatch.setenv("RA_RETRY_BASE_DELAY", "0")
    client = FailBeforeFirstChunkClient()
    emitted: list[str] = []

    await run_agent(
        prompt="p", system_prompt="s", llm_client=client,
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(auto_continue=False),
        on_text=emitted.append,
    )

    assert client.calls == 2
    assert emitted == ["hello"]


class HangingStreamClient(LLMClient):
    """挂死在 LLM 调用中：供硬取消测试打断。"""

    async def chat(self, messages, **kw):
        await asyncio.Event().wait()

    async def close(self):
        pass


@pytest.mark.asyncio
async def test_hard_cancel_releases_reservation_and_emits_run_end(tmp_path):
    """硬取消（task.cancel()）必须归还预算预留并尽力补发 RUN_END。

    （缺陷 A：CancelledError 是 BaseException 直接穿堂——预留永久滞留
    BudgetGuard、RUN_END 缺失。）
    """
    guard = BudgetGuard(BudgetLimits(), model="m")
    bus = HookBus()
    ended: list[dict] = []
    request_started = asyncio.Event()

    bus.on(EventKind.RUN_END, lambda e: ended.append(dict(e.payload)))
    bus.on(EventKind.LLM_REQUEST, lambda e: request_started.set())

    task = asyncio.create_task(run_agent(
        prompt="p", system_prompt="s", llm_client=HangingStreamClient(),
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(budget=guard, hooks=bus, auto_continue=False),
    ))
    try:
        await asyncio.wait_for(request_started.wait(), timeout=2.0)
        # 预留在途（LLM 调用挂死期间）
        assert guard.snapshot()["in_flight"] == 1

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        if not task.done():
            task.cancel()

    # 预留已归还，不再滞留共享预算
    snap = guard.snapshot()
    assert snap["in_flight"] == 0
    assert snap["reserved_tokens"] == 0
    # RUN_END 尽力补发，前端才能收尾
    assert len(ended) == 1
    assert ended[0]["stop_reason"] == "cancelled"


@pytest.mark.asyncio
async def test_healthy_slow_stream_survives_short_heartbeat(tmp_path, monkeypatch):
    monkeypatch.setenv("RA_MAX_RETRIES", "0")
    # Total duration (~0.6s) exceeds the 0.25s window, but beats keep it alive.
    client = SlowStreamingClient(chunk_sleep=0.15, chunks=4)
    result = await run_agent(
        prompt="p", system_prompt="s", llm_client=client,
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(auto_continue=False, heartbeat_timeout=0.25),
    )
    assert result.stop_reason == "completed"
    assert "chunk" in result.text_output


class _EventBlockedSilentClient(LLMClient):
    """Blocks on an asyncio.Event until cancelled or closed, emitting no activity."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = False

    async def chat(self, messages, **kw):
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return LLMResponse(content="should not complete")

    async def close(self):
        self.release.set()


@pytest.mark.asyncio
async def test_silence_raises_heartbeat_quickly(tmp_path, monkeypatch):
    monkeypatch.setenv("RA_MAX_RETRIES", "0")
    monkeypatch.setenv("RA_RETRY_BASE_DELAY", "0.01")
    client = _EventBlockedSilentClient()
    with pytest.raises(HeartbeatTimeoutError):
        await asyncio.wait_for(
            run_agent(
                prompt="p", system_prompt="s", llm_client=client,
                tools=ToolRegistry(work_dir=str(tmp_path)),
                config=RunConfig(auto_continue=False, heartbeat_timeout=0.08),
            ),
            timeout=5.0,
        )
    assert client.started.is_set()
    assert client.cancelled is True


@pytest.mark.asyncio
async def test_cancel_event_interrupts_inflight_tool_execution(tmp_path):
    """cancel_event set while a slow tool executes aborts immediately without waiting."""
    class _SlowToolRegistry:
        def get_schemas(self):
            return [{"name": "slow_tool", "description": "slow", "parameters": {"type": "object", "properties": {}}}]

        async def execute(self, name, arguments):
            await asyncio.sleep(30)
            return "finished"

    cancel = asyncio.Event()
    client = ScriptedClient([_tool_call_response("slow_tool", {})])

    async def _cancel_soon():
        await asyncio.sleep(0.15)
        cancel.set()

    stopper = asyncio.create_task(_cancel_soon())
    t0 = time.monotonic()
    result = await asyncio.wait_for(
        run_agent(
            prompt="p",
            system_prompt="s",
            llm_client=client,
            tools=_SlowToolRegistry(),
            config=RunConfig(auto_continue=False, cancel_event=cancel),
        ),
        timeout=5.0,
    )
    await stopper
    assert result.stop_reason == "cancelled"
    assert time.monotonic() - t0 < 3.0


@pytest.mark.asyncio
async def test_write_reminder_turn_injects_notice_when_no_files_written(tmp_path):
    """write_reminder_turn injects a System Notice if no file has been written yet."""
    observed_messages: list[list[dict]] = []

    class _InspectClient:
        async def chat(self, messages, *, system="", tools=None, temperature=0.5, max_tokens=1024, on_chunk=None):
            observed_messages.append([dict(m) for m in messages])
            turn_idx = len(observed_messages)
            if turn_idx <= 2:
                return _tool_call_response("noop", {}, cid=f"tc_{turn_idx}")
            return LLMResponse(content="done", tool_calls=[], stop_reason="end_turn")

    class _NoopTools:
        def get_schemas(self):
            return [{"name": "noop", "description": "noop", "parameters": {"type": "object", "properties": {}}}]

        async def execute(self, name, arguments):
            return "ok"

    result = await run_agent(
        prompt="p",
        system_prompt="s",
        llm_client=_InspectClient(),
        tools=_NoopTools(),
        config=RunConfig(auto_continue=False, write_reminder_turn=2),
    )
    assert result.stop_reason == "completed"
    # By turn 3 (after turn 2 tool batch), the write reminder notice must be present once.
    third_turn_texts = [str(m.get("content", "")) for m in observed_messages[2]]
    reminders = [t for t in third_turn_texts if "have not written any output file yet" in t]
    assert len(reminders) == 1


@pytest.mark.asyncio
async def test_near_turn_limit_notice_allows_tools_when_write_reminder_enabled(tmp_path):
    """Stages with write_reminder_turn get an action-oriented save notice at max_turns - 2."""
    observed_messages: list[list[dict]] = []

    class _LoopClient:
        async def chat(self, messages, *, system="", tools=None, temperature=0.5, max_tokens=1024, on_chunk=None):
            observed_messages.append([dict(m) for m in messages])
            turn_idx = len(observed_messages)
            return _tool_call_response("noop", {"i": turn_idx}, cid=f"tc_{turn_idx}")

    class _NoopTools:
        def get_schemas(self):
            return [{"name": "noop", "description": "noop", "parameters": {"type": "object", "properties": {"i": {"type": "integer"}}}}]

        async def execute(self, name, arguments):
            return "ok"

    result = await run_agent(
        prompt="p",
        system_prompt="s",
        llm_client=_LoopClient(),
        tools=_NoopTools(),
        config=RunConfig(auto_continue=False, max_turns=6, write_reminder_turn=2),
    )
    assert result.stop_reason == "max_turns"
    # turn == max_turns - 3 (turn index 3 -> before turn 4 LLM call, observed_messages[-2]),
    # leaving 2 full turns (turns 4 and 5) after the notice arrives.
    notices_at_minus2 = [
        str(m.get("content", ""))
        for m in observed_messages[-2]
        if "[System Notice]" in str(m.get("content", ""))
    ]
    assert any("Immediately invoke write_file or run_python" in n for n in notices_at_minus2)
    notices = [str(m.get("content", "")) for m in observed_messages[-1] if "[System Notice]" in str(m.get("content", ""))]
    assert any("Immediately invoke write_file or run_python" in n for n in notices)
    assert not any("Stop calling tools now" in n for n in notices)


@pytest.mark.asyncio
async def test_output_schema_valid_json_populates_structured_output(tmp_path):
    schema = {
        "type": "object",
        "required": ["title", "count"],
        "properties": {
            "title": {"type": "string"},
            "count": {"type": "integer"},
        },
    }
    client = ScriptedClient([
        LLMResponse(content='```json\n{"title": "Study", "count": 3}\n```', stop_reason="end_turn"),
    ])
    result = await run_agent(
        prompt="p",
        system_prompt="s",
        llm_client=client,
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(auto_continue=True, max_continuations=5, output_schema=schema),
    )
    assert result.success
    assert result.error is None
    assert result.turns == 1
    assert result.structured_output == {"title": "Study", "count": 3}


@pytest.mark.asyncio
async def test_output_schema_triggers_one_json_fix_turn_then_succeeds(tmp_path):
    schema = {
        "type": "object",
        "required": ["status", "score"],
        "properties": {
            "status": {"type": "string"},
            "score": {"type": "integer"},
        },
    }
    captured_messages: list[list[dict]] = []

    class _FixClient(ScriptedClient):
        async def chat(self, messages, **kwargs):
            captured_messages.append([dict(m) for m in messages])
            return await super().chat(messages, **kwargs)

    client = _FixClient([
        LLMResponse(content="not valid json at all", stop_reason="end_turn"),
        LLMResponse(content='{"status": "ok", "score": 9}', stop_reason="end_turn"),
    ])
    result = await run_agent(
        prompt="p",
        system_prompt="s",
        llm_client=client,
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(auto_continue=False, output_schema=schema),
    )
    assert result.success
    assert result.error is None
    assert result.turns == 2
    assert result.structured_output == {"status": "ok", "score": 9}
    assert any("did not match the required JSON schema" in str(m.get("content", "")) for m in captured_messages[1])


@pytest.mark.asyncio
async def test_output_schema_fails_after_one_unsuccessful_fix_turn(tmp_path):
    schema = {
        "type": "object",
        "required": ["items"],
        "properties": {"items": {"type": "array"}},
    }
    client = ScriptedClient([
        LLMResponse(content='{"wrong_key": 1}', stop_reason="end_turn"),
        LLMResponse(content='{"items": "not_a_list"}', stop_reason="end_turn"),
        LLMResponse(content='{"items": [1]}', stop_reason="end_turn"),  # must not be reached
    ])
    result = await run_agent(
        prompt="p",
        system_prompt="s",
        llm_client=client,
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(auto_continue=True, output_schema=schema),
    )
    assert not result.success
    assert result.structured_output is None
    assert result.error and "Output schema validation failed" in result.error
    assert result.turns == 2


@pytest.mark.asyncio
async def test_llm_timing_logs_cache_tokens(tmp_path):
    from research_assistant.models import TokenUsage

    class _Log:
        def __init__(self):
            self.events = []

        def log(self, kind, data=None):
            self.events.append({"kind": kind, "data": data or {}})

    log = _Log()
    client = ScriptedClient([
        LLMResponse(
            content="[TASK_COMPLETE] done",
            usage=TokenUsage(
                input_tokens=120,
                output_tokens=30,
                cache_creation_input_tokens=15,
                cache_read_input_tokens=80,
            ),
        ),
    ])
    await run_agent(
        prompt="p",
        system_prompt="s",
        llm_client=client,
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(auto_continue=False, session_log=log),
    )
    timing = next(e["data"] for e in log.events if e["kind"] == "llm_timing")
    assert timing["cache_read_tokens"] == 80
    assert timing["cache_creation_tokens"] == 15


@pytest.mark.asyncio
async def test_read_only_tool_batch_runs_concurrently_preserving_order(tmp_path):
    for name in ("a.txt", "b.txt", "c.txt"):
        (tmp_path / name).write_text(f"content-{name}", encoding="utf-8")

    active = 0
    max_active = 0
    captured_messages: list[list[dict]] = []

    class _ConcurrentRegistry(ToolRegistry):
        async def execute(self, name: str, arguments: dict) -> str:
            nonlocal active, max_active
            if name in ("read_file", "grep_search", "glob_files"):
                active += 1
                max_active = max(max_active, active)
                try:
                    await asyncio.sleep(0.05)
                    return await super().execute(name, arguments)
                finally:
                    active -= 1
            return await super().execute(name, arguments)

    class _InspectClient(ScriptedClient):
        async def chat(self, messages, **kwargs):
            captured_messages.append([dict(m) for m in messages])
            return await super().chat(messages, **kwargs)

    def _tc(cid, name, args):
        return type("TC", (), {"id": cid, "name": name, "arguments": args})()

    client = _InspectClient([
        LLMResponse(
            content="",
            stop_reason="tool_use",
            tool_calls=[
                _tc("id-1", "read_file", {"file_path": str(tmp_path / "a.txt")}),
                _tc("id-2", "read_file", {"file_path": str(tmp_path / "b.txt")}),
                _tc("id-3", "glob_files", {"pattern": "*.txt"}),
                _tc("id-4", "write_file", {"file_path": str(tmp_path / "out.txt"), "content": "ok"}),
                _tc("id-5", "grep_search", {"pattern": "content-c"}),
            ],
        ),
        LLMResponse(content="[TASK_COMPLETE] done"),
    ])

    result = await run_agent(
        prompt="go",
        system_prompt="s",
        llm_client=client,
        tools=_ConcurrentRegistry(work_dir=str(tmp_path)),
        config=RunConfig(auto_continue=False),
    )

    assert result.success
    assert max_active >= 2, "contiguous read-only tools should execute concurrently"
    tool_msgs = [m for m in captured_messages[1] if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["id-1", "id-2", "id-3", "id-4", "id-5"]
    assert "content-a.txt" in tool_msgs[0]["content"]
    assert "content-b.txt" in tool_msgs[1]["content"]
    assert "c.txt" in tool_msgs[2]["content"]
    assert "Successfully" in tool_msgs[3]["content"]
    assert "content-c.txt" in tool_msgs[4]["content"]


@pytest.mark.asyncio
async def test_read_only_batch_fallback_on_denial_never_double_fires_pre_hook(tmp_path):
    (tmp_path / "a.txt").write_text("alpha", encoding="utf-8")
    (tmp_path / "b.txt").write_text("beta", encoding="utf-8")

    pre_calls: list[str] = []
    bus = HookBus()

    async def gate_hook(event):
        fp = str(event.payload.get("arguments", {}).get("file_path", ""))
        pre_calls.append(fp)
        if fp.endswith("b.txt"):
            return HookVerdict(allowed=False, reason="blocked b")
        return None

    bus.on(EventKind.PRE_TOOL_USE, gate_hook)

    def _tc(cid, name, args):
        return type("TC", (), {"id": cid, "name": name, "arguments": args})()

    seen_tools: list[tuple[str, str]] = []

    async def on_tool(name, args, res):
        seen_tools.append((args["file_path"], res))

    client = ScriptedClient([
        LLMResponse(
            content="",
            stop_reason="tool_use",
            tool_calls=[
                _tc("id-1", "read_file", {"file_path": str(tmp_path / "a.txt")}),
                _tc("id-2", "read_file", {"file_path": str(tmp_path / "b.txt")}),
            ],
        ),
        LLMResponse(content="[TASK_COMPLETE] done"),
    ])

    result = await run_agent(
        prompt="go",
        system_prompt="s",
        llm_client=client,
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(hooks=bus, auto_continue=False),
        on_tool_use=on_tool,
    )

    assert result.success
    assert len(pre_calls) == 2
    assert "alpha" in seen_tools[0][1]
    assert "[DENIED by policy] blocked b" in seen_tools[1][1]


@pytest.mark.asyncio
async def test_read_only_batch_respects_cancel_event(tmp_path):
    cancel = asyncio.Event()

    class _SlowRegistry(ToolRegistry):
        async def execute(self, name: str, arguments: dict) -> str:
            cancel.set()
            await asyncio.sleep(5)
            return "never"

    def _tc(cid, name, args):
        return type("TC", (), {"id": cid, "name": name, "arguments": args})()

    client = ScriptedClient([
        LLMResponse(
            content="",
            stop_reason="tool_use",
            tool_calls=[
                _tc("id-1", "read_file", {"file_path": str(tmp_path / "a.txt")}),
                _tc("id-2", "read_file", {"file_path": str(tmp_path / "b.txt")}),
            ],
        ),
    ])

    result = await run_agent(
        prompt="go",
        system_prompt="s",
        llm_client=client,
        tools=_SlowRegistry(work_dir=str(tmp_path)),
        config=RunConfig(cancel_event=cancel, auto_continue=False),
    )
    assert result.stop_reason == "cancelled"


def test_budget_guard_concurrent_multi_model_reservations_do_not_race():
    """Concurrent threads calling reserve/commit/set_model preserve per-reservation pricing."""
    from research_assistant.kernel.budget import price_for

    guard = BudgetGuard(BudgetLimits(max_cost_usd=100.0), model="claude-sonnet-4-6")
    n_haiku = 4
    n_opus = 4
    n_set_model = 2
    iters = 10
    total_threads = n_haiku + n_opus + n_set_model
    barrier = threading.Barrier(total_threads)
    errors: list[BaseException] = []

    def run_reservations(model_name: str, marker: str) -> None:
        try:
            barrier.wait(timeout=5.0)
            for _ in range(iters):
                res = guard.reserve(
                    max_output_tokens=1000,
                    estimated_input_tokens=500,
                    model=model_name,
                )
                assert res.model == model_name
                guard.commit(
                    res,
                    LLMResponse(
                        content=marker,
                        usage=TokenUsage(input_tokens=100_000, output_tokens=0),
                    ),
                )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def run_set_model() -> None:
        try:
            barrier.wait(timeout=5.0)
            for i in range(iters * 2):
                guard.set_model("claude-sonnet-4-6" if i % 2 == 0 else "gpt-4o")
                snap = guard.snapshot()
                assert snap["in_flight"] >= 0
                assert snap["reserved_tokens"] >= 0
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = (
        [threading.Thread(target=run_reservations, args=("claude-haiku-4-5", "h")) for _ in range(n_haiku)]
        + [threading.Thread(target=run_reservations, args=("claude-opus-4-6", "o")) for _ in range(n_opus)]
        + [threading.Thread(target=run_set_model) for _ in range(n_set_model)]
    )
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)

    assert not errors, f"Concurrent BudgetGuard operations raised: {errors!r}"
    assert guard.state.turns == (n_haiku + n_opus) * iters
    snap = guard.snapshot()
    assert snap["in_flight"] == 0
    assert snap["reserved_tokens"] == 0
    assert snap["reserved_cost_usd"] == 0.0
    expected = (
        n_haiku * iters * 0.1 * price_for("claude-haiku-4-5")["input"]
        + n_opus * iters * 0.1 * price_for("claude-opus-4-6")["input"]
    )
    assert guard.state.cost_usd == pytest.approx(expected)


def test_conservative_token_estimate_avoids_cjk_byte_inflation():
    from research_assistant.agent import _conservative_request_token_estimate

    cjk_text = "科研助手预算估算测试" * 100  # 1000 CJK chars = 3000 UTF-8 bytes
    est = _conservative_request_token_estimate(
        [{"role": "user", "content": cjk_text}],
        system="系统提示",
        tools=[{"name": "read_file", "description": "Read a file"}],
    )
    # Previously ~3000+ bytes; now ~1000/1.5 * 1.15 ≈ 770 tokens.
    assert est < 1200


@pytest.mark.asyncio
async def test_budget_soft_landing_injects_once_at_85_percent(tmp_path):
    """When token/cost reaches 85% of limit, next turn gets a one-time wrap-up notice."""
    seen_messages: list[list[dict]] = []

    guard = BudgetGuard(BudgetLimits(max_total_tokens=100_000), model="claude-sonnet-4-6")

    class _MinTools:
        def get_schemas(self):
            return []

        async def execute(self, name, arguments):
            return ""

    class _TrackingClient2(LLMClient):
        model = "claude-sonnet-4-6"

        def __init__(self) -> None:
            self.calls = 0

        async def chat(self, messages, **kwargs) -> LLMResponse:
            self.calls += 1
            seen_messages.append([dict(m) for m in messages])
            if self.calls == 1:
                return LLMResponse(
                    content="working",
                    stop_reason="end_turn",
                    usage=TokenUsage(input_tokens=85_000, output_tokens=1_000),
                )
            if self.calls == 2:
                return LLMResponse(
                    content="wrapping up",
                    stop_reason="end_turn",
                    usage=TokenUsage(input_tokens=100, output_tokens=100),
                )
            return LLMResponse(
                content="[TASK_COMPLETE] done",
                stop_reason="end_turn",
                usage=TokenUsage(input_tokens=50, output_tokens=50),
            )

        async def close(self) -> None:
            return None

    res = await run_agent(
        prompt="go",
        system_prompt="s",
        llm_client=_TrackingClient2(),
        tools=_MinTools(),
        config=RunConfig(budget=guard, auto_continue=True, compaction=False, max_tokens=50),
    )
    assert res.success
    turn2_notices = [
        m for m in seen_messages[1]
        if "Budget usage has reached" in str(m.get("content", ""))
    ]
    assert len(turn2_notices) == 1
    turn3_notices = [
        m for m in seen_messages[2]
        if "Budget usage has reached" in str(m.get("content", ""))
    ]
    assert len(turn3_notices) == 1  # injected once, not duplicated


@pytest.mark.asyncio
async def test_output_schema_empty_output_fails_validation(tmp_path):
    client = ScriptedClient([LLMResponse(content="   ", stop_reason="end_turn")])
    res = await run_agent(
        prompt="go",
        system_prompt="s",
        llm_client=client,
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(
            auto_continue=False,
            output_schema={"type": "object", "required": ["ok"]},
        ),
    )
    assert not res.success
    assert res.error == "Empty output; expected JSON matching schema"


@pytest.mark.asyncio
async def test_watchdog_wall_timeout_uses_monotonic(monkeypatch):
    from research_assistant.agent import _ActivityWatchdog
    from research_assistant.llm.errors import HeartbeatTimeoutError

    # Freeze time.time() at 0.0 to prove wall_timeout relies on time.monotonic()
    monkeypatch.setattr("research_assistant.agent.time.time", lambda: 0.0)

    wd = _ActivityWatchdog(timeout=0.02, first_byte_timeout=0.02, wall_timeout=0.05)

    async def _slow():
        for _ in range(20):
            wd.beat()
            await asyncio.sleep(0.015)
        return LLMResponse(content="late")

    with pytest.raises(HeartbeatTimeoutError) as exc_info:
        await wd.call(_slow)
    assert "总时长" in str(exc_info.value)


@pytest.mark.asyncio
async def test_repeat_guard_search_limit_uses_per_run_wording():
    from research_assistant.kernel.events import AgentEvent, EventKind
    from research_assistant.kernel.guards import RepeatToolCallGuard

    guard = RepeatToolCallGuard(limit=5, max_search_calls=1)
    ev1 = AgentEvent(EventKind.PRE_TOOL_USE, tool_name="academic_search", payload={"arguments": {"q": "a"}})
    ev2 = AgentEvent(EventKind.PRE_TOOL_USE, tool_name="academic_search", payload={"arguments": {"q": "b"}})
    assert await guard(ev1) is None
    verdict = await guard(ev2)
    assert verdict is not None
    assert not verdict.allowed
    assert "Per-run" in verdict.reason
