"""Regression tests for Phase 5 residual hardening fixes."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from research_assistant.agent import AgentResult
from research_assistant.eval.metrics import check_thresholds, compute_metrics
from research_assistant.llm.errors import HeartbeatTimeoutError
from research_assistant.models import TokenUsage
from research_assistant.pipeline import runner as pipeline_runner
from research_assistant.steer import SteerReader
from research_assistant.tools.registry import ToolExtension, ToolRegistry

# ---------------------------------------------------------------------------
# 1. api.py: single-agent mode prefers deterministic paper_output_dir
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_single_agent_prefers_deterministic_paper_output_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_assistant.api as api_mod

    monkeypatch.setattr(api_mod, "setup_claude_skills", lambda *a, **k: None)
    monkeypatch.setattr(
        api_mod, "generate_session_dir_name", lambda _q: "20260101_000001_target",
    )

    # Create a newer concurrent session directory in writing_outputs/ that would
    # win an mtime race if _find_most_recent_output were called instead.
    concurrent_dir = tmp_path / "writing_outputs" / "20260101_000002_concurrent"
    (concurrent_dir / "final").mkdir(parents=True)
    (concurrent_dir / "final" / "manuscript.docx").write_bytes(b"other")
    future_ts = time.time() + 120
    os.utime(concurrent_dir, (future_ts, future_ts))

    async def fake_run_agent(**kwargs: Any) -> AgentResult:
        tools: ToolRegistry = kwargs["tools"]
        anchor = Path(tools.write_anchor)
        (anchor / "final").mkdir(parents=True, exist_ok=True)
        (anchor / "final" / "manuscript.docx").write_bytes(b"target")
        return AgentResult(text_output="done", token_usage=TokenUsage(10, 5))

    class _DummyClient:
        async def close(self) -> None:
            return None

    monkeypatch.setattr(api_mod, "build_llm_client", lambda **kw: _DummyClient())
    monkeypatch.setattr(api_mod, "run_agent", fake_run_agent)
    monkeypatch.setattr(
        api_mod,
        "_find_most_recent_output",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            AssertionError("_find_most_recent_output should not be called when paper_output_dir exists"),
        ),
    )

    updates = [
        u async for u in api_mod.generate_paper(
            query="write target paper",
            cwd=str(tmp_path),
            api_key="test-key",
            multi_agent=False,
        )
    ]
    result = next(u for u in updates if u.get("type") == "result")
    expected_dir = tmp_path / "writing_outputs" / "20260101_000001_target"
    assert Path(result["paper_directory"]).resolve() == expected_dir.resolve()


@pytest.mark.asyncio
async def test_single_agent_falls_back_to_most_recent_when_paper_dir_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_assistant.api as api_mod
    from research_assistant.session.store import SessionStore

    monkeypatch.setattr(api_mod, "setup_claude_skills", lambda *a, **k: None)
    monkeypatch.setattr(
        api_mod, "generate_session_dir_name", lambda _q: "missing_session_dir",
    )

    class _NoopSession:
        def log_event(self, *_a: Any, **_kw: Any) -> None:
            return None

        def log(self, *_a: Any, **_kw: Any) -> None:
            return None

        def finish(self, *_a: Any, **_kw: Any) -> None:
            return None

    monkeypatch.setattr(SessionStore, "create", classmethod(lambda cls, *a, **k: _NoopSession()))

    fallback_dir = tmp_path / "writing_outputs" / "fallback_paper"
    fallback_dir.mkdir(parents=True)

    async def fake_run_agent(**_kwargs: Any) -> AgentResult:
        return AgentResult(text_output="done", token_usage=TokenUsage(1, 1))

    class _DummyClient:
        async def close(self) -> None:
            return None

    monkeypatch.setattr(api_mod, "build_llm_client", lambda **kw: _DummyClient())
    monkeypatch.setattr(api_mod, "run_agent", fake_run_agent)

    called_fallback = False

    def _fake_find(folder: Path, start: float) -> Path:
        nonlocal called_fallback
        called_fallback = True
        return fallback_dir

    monkeypatch.setattr(api_mod, "_find_most_recent_output", _fake_find)

    updates = [
        u async for u in api_mod.generate_paper(
            query="q",
            cwd=str(tmp_path),
            api_key="test-key",
            multi_agent=False,
        )
    ]
    result = next(u for u in updates if u.get("type") == "result")
    assert called_fallback is True
    assert Path(result["paper_directory"]).resolve() == fallback_dir.resolve()


# ---------------------------------------------------------------------------
# 2. steer.py & cli.py: SteerReader.stop joins thread; CLI stops & closes
# ---------------------------------------------------------------------------


def test_steer_reader_stop_joins_thread_and_handles_edge_cases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_assistant.steer as steer_mod

    started = threading.Event()
    exited = threading.Event()

    def _fake_reader(_put: Any, stop_event: threading.Event) -> None:
        started.set()
        stop_event.wait(timeout=5.0)
        time.sleep(0.05)
        exited.set()

    monkeypatch.setattr(steer_mod, "_win_reader", _fake_reader)
    monkeypatch.setattr(steer_mod, "_unix_reader", _fake_reader)

    reader = SteerReader()
    loop = asyncio.new_event_loop()
    try:
        queue: asyncio.Queue[str] = asyncio.Queue()
        reader.start(queue, loop)
        assert started.wait(timeout=2.0)
        thread = reader._thread
        assert thread is not None and thread.is_alive()

        reader.stop(timeout=2.0)
        assert exited.is_set()
        assert not thread.is_alive()
        assert reader._thread is None

        # Idempotent second stop
        reader.stop(timeout=0.1)
        assert reader._thread is None

        # Calling stop() from within the reader thread itself must not raise
        self_reader = SteerReader()

        def _self_stopping_reader(_put: Any, _stop_event: threading.Event) -> None:
            self_reader.stop(timeout=0.5)

        monkeypatch.setattr(steer_mod, "_win_reader", _self_stopping_reader)
        monkeypatch.setattr(steer_mod, "_unix_reader", _self_stopping_reader)
        self_reader.start(queue, loop)
        # Wait briefly for the self-stopping thread to finish
        deadline = time.time() + 2.0
        while self_reader._thread is not None and time.time() < deadline:
            time.sleep(0.01)
        assert self_reader._thread is None
    finally:
        loop.close()


@pytest.mark.asyncio
async def test_cli_heartbeat_timeout_stops_steer_before_input_and_closes_before_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_assistant.cli as cli_mod

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli_mod, "get_api_key", lambda: "k")
    monkeypatch.setattr(cli_mod, "setup_claude_skills", lambda *a: None)
    monkeypatch.setattr(cli_mod, "resolve_model", lambda *a: "test-model")
    monkeypatch.setattr(cli_mod, "get_max_retries", lambda: 2)
    monkeypatch.setattr(cli_mod, "_classify_intent", lambda *a: asyncio.sleep(0, result="writing"))
    monkeypatch.setattr(cli_mod.sys.stdin, "isatty", lambda: True)

    events: list[str] = []
    attempt = 0

    class _FakeSteerReader:
        def start(self, queue: Any, loop: Any) -> None:
            events.append("steer_start")

        def stop(self, timeout: float = 0.5) -> None:
            events.append("steer_stop")

    class _FakeLLMClient:
        def __init__(self, idx: int) -> None:
            self.idx = idx

        async def close(self) -> None:
            events.append(f"client_close_{self.idx}")

    client_seq = 0

    def _fake_build_client(**_kw: Any) -> _FakeLLMClient:
        nonlocal client_seq
        client_seq += 1
        return _FakeLLMClient(client_seq)

    registry_seq = 0
    orig_close = ToolRegistry.close

    async def _tracked_registry_close(self: ToolRegistry) -> None:
        nonlocal registry_seq
        registry_seq += 1
        events.append(f"registry_close_{registry_seq}")
        await orig_close(self)

    async def _fake_run_agent(**kw: Any) -> AgentResult:
        nonlocal attempt
        attempt += 1
        client_idx = kw["llm_client"].idx
        events.append(f"run_agent_{attempt}_client_{client_idx}")
        if attempt == 1:
            raise HeartbeatTimeoutError(30.0)
        return AgentResult(text_output="ok", token_usage=TokenUsage(1, 2))

    prompts_iter = iter(["write a paper", "r", "exit"])

    def _fake_input(prompt: str = "") -> str:
        if "Choice [r/c/q]" in prompt:
            events.append("input_choice")
        return next(prompts_iter)

    monkeypatch.setattr(cli_mod, "SteerReader", _FakeSteerReader)
    monkeypatch.setattr(cli_mod, "build_llm_client", _fake_build_client)
    monkeypatch.setattr(ToolRegistry, "close", _tracked_registry_close)
    monkeypatch.setattr(cli_mod, "run_agent", _fake_run_agent)
    monkeypatch.setattr("builtins.input", _fake_input)

    await cli_mod.main(track_token_usage=False)

    assert attempt == 2
    run_1_idx = events.index("run_agent_1_client_2")
    stop_before_choice = events.index("steer_stop", run_1_idx)
    choice_idx = events.index("input_choice")
    assert run_1_idx < stop_before_choice < choice_idx, events

    close_outer_idx = events.index("client_close_2")
    reg_close_1_idx = events.index("registry_close_1")
    run_2_idx = events.index("run_agent_2_client_3")
    assert choice_idx < close_outer_idx < run_2_idx, events
    assert choice_idx < reg_close_1_idx < run_2_idx, events


# ---------------------------------------------------------------------------
# 3. eval/metrics.py: max_wall_seconds & expect_sections fallback
# ---------------------------------------------------------------------------


def test_eval_metrics_enforces_max_wall_seconds() -> None:
    metrics_over = {"duration_seconds": 125.5}
    failures = check_thresholds(metrics_over, {"max_wall_seconds": 120})
    assert any("max_wall_seconds" in f and "125.5" in f for f in failures)

    metrics_ok = {"duration_seconds": 120.0, "gates_passed": True}
    assert check_thresholds(metrics_ok, {"max_wall_seconds": 120}) == []

    metrics_none = {"duration_seconds": None, "gates_passed": True}
    assert check_thresholds(metrics_none, {"max_wall_seconds": 120}) == []


def test_eval_metrics_expect_sections_checks_docx_when_gate_report_absent(
    tmp_path: Path,
) -> None:
    from docx import Document

    run_dir = tmp_path / "single_run"
    (run_dir / "final").mkdir(parents=True)
    doc = Document()
    doc.add_heading("Introduction", level=1)
    doc.add_paragraph("intro body text")
    doc.add_heading("Methods", level=1)
    doc.add_paragraph("methods body text")
    doc.save(str(run_dir / "final" / "manuscript.docx"))

    m = compute_metrics(run_dir)
    assert m["_gates_raw"] is None
    assert "Introduction" in m["_docx_text"]

    # Case-insensitive match passes when all expected sections are present
    assert check_thresholds(m, {"expect_sections": ["introduction", "METHODS"], "require_gates_passed": False}) == []

    # Missing section is reported when _gates_raw is None
    failures = check_thresholds(
        m, {"expect_sections": ["introduction", "Discussion", "Conclusion"], "require_gates_passed": False},
    )
    assert failures == ["missing sections: Discussion, Conclusion"]

    # When both _gates_raw and _docx_text are absent, expect_sections is not skipped
    no_doc_failures = check_thresholds({}, {"expect_sections": ["Introduction"], "require_gates_passed": False})
    assert no_doc_failures == ["missing sections: Introduction"]


# ---------------------------------------------------------------------------
# 4. pipeline/runner.py: read-only plan & review exclude bash & run_python
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pipeline_readonly_plan_and_review_exclude_bash_and_run_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Pretend Playwright is installed so the old code path would leave allowed_tools=None.
    real_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name: object() if name == "playwright" else real_find_spec(name),
    )

    for stage in ("plan", "review"):
        reg = pipeline_runner._tools_for(tmp_path, str(tmp_path), stage_name=stage)
        names = {s["name"] for s in reg.get_schemas()}
        assert "bash" not in names, f"{stage} should exclude bash"
        assert "run_python" not in names, f"{stage} should exclude run_python"
        assert {"read_file", "read_document", "write_file", "grep_search"} <= names
        assert "不在当前 Agent 的允许列表中" in await reg.execute("bash", {"command": "echo hi"})
        assert "不在当前 Agent 的允许列表中" in await reg.execute("run_python", {"code": "print(1)"})

    for stage in ("research_intro", "figure_fig1", "assemble", "revision_1"):
        reg = pipeline_runner._tools_for(tmp_path, str(tmp_path), stage_name=stage)
        names = {s["name"] for s in reg.get_schemas()}
        assert {"bash", "run_python"} <= names, f"{stage} should keep bash and run_python"


@pytest.mark.asyncio
async def test_run_stage_agent_syncs_stage_tools_and_keeps_mcp_extensions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_assistant.mcp_client as mcp_mod
    from research_assistant.kernel.budget import BudgetGuard, BudgetLimits
    from research_assistant.kernel.events import HookBus

    monkeypatch.setattr(importlib.util, "find_spec", lambda _name: object())

    async def fake_attach_mcp(registry: ToolRegistry) -> list[Any]:
        registry.register_extension(ToolExtension(
            name="mcp_readonly_lookup",
            description="MCP tool",
            schema={"type": "object", "properties": {}},
            handler=lambda: "ok",
        ))
        return []

    monkeypatch.setattr(mcp_mod, "attach_configured_mcp", fake_attach_mcp)

    seen_schemas: dict[str, set[str]] = {}

    async def fake_run_agent(**kwargs: Any) -> AgentResult:
        tools: ToolRegistry = kwargs["tools"]
        seen_schemas["names"] = {s["name"] for s in tools.get_schemas()}
        return AgentResult(text_output=json.dumps({}), stop_reason="completed")

    class _StubClient:
        async def close(self) -> None:
            return None

    monkeypatch.setattr(pipeline_runner, "run_agent", fake_run_agent)
    monkeypatch.setattr(pipeline_runner, "create_llm_client", lambda **kw: _StubClient())

    await pipeline_runner._run_stage_agent(
        "plan",
        "prompt",
        "system",
        model="m",
        work_dir=tmp_path,
        api_key=None,
        base_url=None,
        provider=None,
        budget=BudgetGuard(limits=BudgetLimits(), model="m"),
        hooks=HookBus(),
        cancel_event=None,
    )
    assert "bash" not in seen_schemas["names"]
    assert "run_python" not in seen_schemas["names"]
    assert "mcp_readonly_lookup" in seen_schemas["names"]
