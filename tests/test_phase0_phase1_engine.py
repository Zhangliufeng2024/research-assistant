"""Regression tests for Phase 0 / Phase 1 engine hardening fixes."""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from research_assistant.agent import AgentResult, RunConfig, run_agent
from research_assistant.gates import DocGate, GateResult
from research_assistant.kernel.context import externalize_tool_result
from research_assistant.llm.base import LLMClient, LLMResponse, ToolCall
from research_assistant.pipeline import runner as pipeline_runner
from research_assistant.session.store import SessionStore
from research_assistant.tools.registry import ToolExtension, ToolRegistry
from research_assistant.workflows import WorkflowContext, execute_dynamic_workflow

# ---------------------------------------------------------------------------
# 1. dynamic_runner sandbox & closure hardening
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dynamic_runner_blocks_format_loop_attrs_and_base_exception(tmp_path: Path) -> None:
    ctx = WorkflowContext(
        work_dir=tmp_path,
        output_dir=tmp_path / "out",
        model="test-model",
        api_key="sk-secret-value-123",
    )

    # .format / .format_map blocked in AST
    res_fmt = await execute_dynamic_workflow(
        'result = "{0.__closure__}".format(agent)\n', ctx,
    )
    assert not res_fmt.success
    assert "安全校验拒绝" in (res_fmt.error or "")

    res_fmt_map = await execute_dynamic_workflow(
        'result = "{x}".format_map({"x": 1})\n', ctx,
    )
    assert not res_fmt_map.success
    assert "安全校验拒绝" in (res_fmt_map.error or "")

    # Loop escape attributes blocked in AST
    for attr_call in (
        "asyncio.create_task(asyncio.sleep(0)).get_loop()",
        "x.subprocess_exec()",
        "x.subprocess_shell()",
        "x.connect_read_pipe()",
        "x.connect_write_pipe()",
        "x.create_unix_server()",
        "x.call_soon_threadsafe(log)",
        "x.stop()",
        "x.close()",
    ):
        res_attr = await execute_dynamic_workflow(f"result = {attr_call}\n", ctx)
        assert not res_attr.success, f"Expected failure for {attr_call}"
        assert "安全校验拒绝" in (res_attr.error or "")

    # BaseException removed from _SAFE_BUILTINS: evaluating except BaseException raises NameError
    res_base = await execute_dynamic_workflow(
        "try:\n    1 / 0\nexcept BaseException:\n    pass\nresult = 'bad'\n", ctx,
    )
    assert not res_base.success
    assert "NameError" in (res_base.error or "")

    # And a script cannot swallow asyncio.CancelledError via except BaseException
    cancel = asyncio.Event()
    cancel_ctx = WorkflowContext(work_dir=tmp_path, cancel_event=cancel)

    async def _trigger_cancel() -> None:
        await asyncio.sleep(0.02)
        cancel.set()

    asyncio.create_task(_trigger_cancel())
    res_cancel = await execute_dynamic_workflow(
        "try:\n    await asyncio.sleep(5)\nexcept BaseException:\n    result = 'swallowed'\n",
        cancel_ctx,
    )
    assert not res_cancel.success
    assert "NameError" in (res_cancel.error or "")
    assert res_cancel.result != "swallowed"


@pytest.mark.asyncio
async def test_dynamic_runner_strips_api_key_from_agent_closure_and_preserves_runtime_call(
    tmp_path: Path,
) -> None:
    import research_assistant.workflows.dynamic_runner as dr_mod

    seen_api_keys: list[str | None] = []
    closure_api_keys: list[str | None] = []

    class _FakeLLM(LLMClient):
        async def chat(self, messages, **kwargs) -> LLMResponse:
            return LLMResponse(content="agent-done", stop_reason="end_turn")

        async def close(self) -> None:
            return None

    def _factory(*, api_key: str | None = None, **kwargs: Any) -> _FakeLLM:
        seen_api_keys.append(api_key)
        return _FakeLLM()

    orig_run_typed_agent = dr_mod.run_typed_agent

    async def _spy_run_typed_agent(runtime_ctx: WorkflowContext, **kwargs: Any) -> AgentResult:
        # Even inside run_typed_agent, WorkflowContext.api_key is stripped (None);
        # the scoped factory resolves the secret privately.
        closure_api_keys.append(runtime_ctx.api_key)
        return await orig_run_typed_agent(runtime_ctx, **kwargs)

    dr_mod.run_typed_agent = _spy_run_typed_agent  # type: ignore[assignment]
    try:
        ctx = WorkflowContext(
            work_dir=tmp_path,
            output_dir=tmp_path / "out",
            model="test-model",
            api_key="sk-private-token-999",
            llm_client_factory=_factory,
        )
        res = await execute_dynamic_workflow(
            "result = await agent('hello', role='checker')\n",
            ctx,
        )
        assert res.success, res.error
        assert res.result == "agent-done"
        assert closure_api_keys == [None]
        assert seen_api_keys == ["sk-private-token-999"]
        assert ctx.api_key == "sk-private-token-999"
        assert dr_mod._WORKFLOW_API_KEYS == {}
    finally:
        dr_mod.run_typed_agent = orig_run_typed_agent  # type: ignore[assignment]


@pytest.mark.asyncio
async def test_dynamic_runner_safe_task_proxy_supports_task_ops(tmp_path: Path) -> None:
    ctx = WorkflowContext(work_dir=tmp_path, output_dir=tmp_path / "out", model="m")
    script = """
async def worker(val):
    await asyncio.sleep(0.01)
    return val * 2

t1 = asyncio.create_task(worker(21))
t2 = asyncio.create_task(asyncio.sleep(10))
t2.cancel()
await asyncio.gather(t2, return_exceptions=True)
res1 = await t1
done, _ = await asyncio.wait([t1])
result = {"val": res1, "t1_done": t1.done(), "t2_done": t2.done(), "wait_len": len(done)}
"""
    res = await execute_dynamic_workflow(script, ctx)
    assert res.success, res.error
    assert res.result == {"val": 42, "t1_done": True, "t2_done": True, "wait_len": 1}


# ---------------------------------------------------------------------------
# 2. pipeline/runner.py: gate exception resilience, MCP attach, cleanup
# ---------------------------------------------------------------------------


def _minimal_plan_json() -> str:
    return json.dumps({
        "paper_title": "Hardening Test Paper",
        "paper_type": "research_paper",
        "venue": "TestConf",
        "sections": [
            {
                "name": "intro",
                "title": "Introduction",
                "description": "intro",
                "estimated_words": 50,
                "search_queries": ["test"],
            },
        ],
        "figures": [],
        "total_estimated_words": 50,
        "citation_target": 1,
    })


@pytest.mark.asyncio
async def test_pipeline_run_gates_survives_gate_exception_and_reraises_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_assistant.gates as gates_pkg

    class ExplodingCitationGate(gates_pkg.CitationGate):
        async def run(self, context: dict[str, Any]) -> GateResult:
            raise RuntimeError("citation service crashed")

    class PassingDocGate(gates_pkg.DocGate):
        async def run(self, context: dict[str, Any]) -> GateResult:
            return GateResult(name="document", passed=True)

    monkeypatch.setattr(gates_pkg, "CitationGate", ExplodingCitationGate)
    monkeypatch.setattr(gates_pkg, "DocGate", PassingDocGate)

    async def fake_agent(stage_name: str, prompt: str, system_prompt: str, **kwargs: Any) -> AgentResult:
        if stage_name == "plan":
            return AgentResult(text_output=_minimal_plan_json(), stop_reason="completed")
        if stage_name.startswith("research_"):
            out_dir = tmp_path / "run_gate_exc"
            (out_dir / "sources").mkdir(parents=True, exist_ok=True)
            (out_dir / "sources" / "bib_intro.bib").write_text(
                "@article{k1, title={T}, year={2024}}\n", encoding="utf-8",
            )
            (out_dir / "sources" / "summary_intro.md").write_text("summary", encoding="utf-8")
            return AgentResult(stop_reason="completed")
        if stage_name == "assemble":
            out_dir = tmp_path / "run_gate_exc"
            (out_dir / "drafts").mkdir(parents=True, exist_ok=True)
            from docx import Document
            doc = Document()
            doc.add_heading("Introduction", level=1)
            doc.add_paragraph("body")
            doc.save(str(out_dir / "drafts" / "v1_draft.docx"))
            (out_dir / "references").mkdir(parents=True, exist_ok=True)
            (out_dir / "references" / "references.bib").write_text(
                "@article{k1, title={T}, year={2024}}\n", encoding="utf-8",
            )
            return AgentResult(stop_reason="completed")
        if stage_name.startswith("revision_"):
            return AgentResult(stop_reason="completed")
        raise AssertionError(f"unexpected stage {stage_name}")

    monkeypatch.setattr(pipeline_runner, "_run_stage_agent", fake_agent)

    out_dir = tmp_path / "run_gate_exc"
    frames = [
        f async for f in pipeline_runner.run_pipeline(
            "q", "m", tmp_path, out_dir, max_revision_rounds=0, run_review=False,
        )
    ]
    result = next(f for f in frames if f.get("type") == "result")
    assert result["status"] == "failed"
    assert any("门禁执行异常: RuntimeError: citation service crashed" in e for e in result["errors"])
    report = json.loads((out_dir / "gates_report.json").read_text(encoding="utf-8"))
    assert report["passed"] is False
    assert report["results"][0]["name"] == "citations"
    assert "门禁执行异常" in report["results"][0]["failures"][0]

    # CancelledError inside a gate must propagate and mark session cancelled
    class CancellingDocGate(gates_pkg.DocGate):
        async def run(self, context: dict[str, Any]) -> GateResult:
            raise asyncio.CancelledError()

    monkeypatch.setattr(gates_pkg, "DocGate", CancellingDocGate)
    out_cancel = tmp_path / "run_gate_cancel"

    async def fake_agent_cancel(stage_name: str, prompt: str, system_prompt: str, **kwargs: Any) -> AgentResult:
        if stage_name == "plan":
            return AgentResult(text_output=_minimal_plan_json(), stop_reason="completed")
        if stage_name.startswith("research_"):
            (out_cancel / "sources").mkdir(parents=True, exist_ok=True)
            (out_cancel / "sources" / "bib_intro.bib").write_text(
                "@article{k1, title={T}, year={2024}}\n", encoding="utf-8",
            )
            (out_cancel / "sources" / "summary_intro.md").write_text("summary", encoding="utf-8")
            return AgentResult(stop_reason="completed")
        if stage_name == "assemble":
            (out_cancel / "drafts").mkdir(parents=True, exist_ok=True)
            from docx import Document
            doc = Document()
            doc.add_heading("Introduction", level=1)
            doc.save(str(out_cancel / "drafts" / "v1_draft.docx"))
            (out_cancel / "references").mkdir(parents=True, exist_ok=True)
            (out_cancel / "references" / "references.bib").write_text(
                "@article{k1, title={T}, year={2024}}\n", encoding="utf-8",
            )
            return AgentResult(stop_reason="completed")
        raise AssertionError(stage_name)

    monkeypatch.setattr(pipeline_runner, "_run_stage_agent", fake_agent_cancel)
    with pytest.raises(asyncio.CancelledError):
        async for _ in pipeline_runner.run_pipeline(
            "q", "m", tmp_path, out_cancel, max_revision_rounds=0, run_review=False,
        ):
            pass
    assert SessionStore(out_cancel).state.status == "cancelled"


@pytest.mark.asyncio
async def test_pipeline_keeps_mcp_extensions_when_playwright_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_assistant.mcp_client as mcp_mod

    real_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name: None if name == "playwright" else real_find_spec(name),
    )

    async def fake_attach_mcp(registry: ToolRegistry) -> list[Any]:
        registry.register_extension(ToolExtension(
            name="mcp_demo_ping",
            description="Ping MCP tool",
            schema={"type": "object", "properties": {}},
            handler=lambda: "pong",
        ))
        return []

    monkeypatch.setattr(mcp_mod, "attach_configured_mcp", fake_attach_mcp)

    seen_tools: dict[str, Any] = {}

    async def fake_run_agent(**kwargs: Any) -> AgentResult:
        tools: ToolRegistry = kwargs["tools"]
        seen_tools["schemas"] = [s["name"] for s in tools.get_schemas()]
        seen_tools["exec"] = await tools.execute("mcp_demo_ping", {})
        return AgentResult(text_output="ok", stop_reason="completed")

    class _StubClient:
        async def close(self) -> None:
            return None

    monkeypatch.setattr(pipeline_runner, "run_agent", fake_run_agent)
    monkeypatch.setattr(pipeline_runner, "create_llm_client", lambda **kw: _StubClient())

    from research_assistant.kernel.budget import BudgetGuard, BudgetLimits
    from research_assistant.kernel.events import HookBus

    await pipeline_runner._run_stage_agent(
        "research_intro",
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
    assert "mcp_demo_ping" in seen_tools["schemas"]
    assert "browser" not in seen_tools["schemas"]
    assert seen_tools["exec"] == "pong"


@pytest.mark.asyncio
async def test_pipeline_assemble_and_revision_uncaught_exceptions_fail_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_assistant.gates as gates_pkg

    class FailingDocGate(gates_pkg.DocGate):
        async def run(self, context: dict[str, Any]) -> GateResult:
            return GateResult(name="document", passed=False, failures=["broken doc"])

    class PassingCitationGate(gates_pkg.CitationGate):
        async def run(self, context: dict[str, Any]) -> GateResult:
            return GateResult(name="citations", passed=True)

    monkeypatch.setattr(gates_pkg, "DocGate", FailingDocGate)
    monkeypatch.setattr(gates_pkg, "CitationGate", PassingCitationGate)

    # Case 1: assemble raises uncaught RuntimeError
    out_asm = tmp_path / "run_asm_boom"

    async def boom_assemble(stage_name: str, prompt: str, system_prompt: str, **kwargs: Any) -> AgentResult:
        if stage_name == "plan":
            return AgentResult(text_output=_minimal_plan_json(), stop_reason="completed")
        if stage_name.startswith("research_"):
            (out_asm / "sources").mkdir(parents=True, exist_ok=True)
            (out_asm / "sources" / "bib_intro.bib").write_text(
                "@article{k1, title={T}, year={2024}}\n", encoding="utf-8",
            )
            (out_asm / "sources" / "summary_intro.md").write_text("summary", encoding="utf-8")
            return AgentResult(stop_reason="completed")
        if stage_name == "assemble":
            raise RuntimeError("assemble crash")
        raise AssertionError(stage_name)

    monkeypatch.setattr(pipeline_runner, "_run_stage_agent", boom_assemble)
    asm_frames = [
        f async for f in pipeline_runner.run_pipeline(
            "q", "m", tmp_path, out_asm, run_review=False,
        )
    ]
    asm_result = next(f for f in asm_frames if f.get("type") == "result")
    assert asm_result["status"] == "failed"
    assert "assemble crash" in asm_result["error"]
    asm_session = SessionStore(out_asm)
    assert asm_session.state.status == "failed"
    assert asm_session.stage_status("assemble") == "failed"

    # Case 2: revision raises uncaught RuntimeError
    out_rev = tmp_path / "run_rev_boom"

    async def boom_revision(stage_name: str, prompt: str, system_prompt: str, **kwargs: Any) -> AgentResult:
        if stage_name == "plan":
            return AgentResult(text_output=_minimal_plan_json(), stop_reason="completed")
        if stage_name.startswith("research_"):
            (out_rev / "sources").mkdir(parents=True, exist_ok=True)
            (out_rev / "sources" / "bib_intro.bib").write_text(
                "@article{k1, title={T}, year={2024}}\n", encoding="utf-8",
            )
            (out_rev / "sources" / "summary_intro.md").write_text("summary", encoding="utf-8")
            return AgentResult(stop_reason="completed")
        if stage_name == "assemble":
            (out_rev / "drafts").mkdir(parents=True, exist_ok=True)
            from docx import Document
            doc = Document()
            doc.add_heading("Introduction", level=1)
            doc.save(str(out_rev / "drafts" / "v1_draft.docx"))
            (out_rev / "references").mkdir(parents=True, exist_ok=True)
            (out_rev / "references" / "references.bib").write_text(
                "@article{k1, title={T}, year={2024}}\n", encoding="utf-8",
            )
            return AgentResult(stop_reason="completed")
        if stage_name.startswith("revision_"):
            raise RuntimeError("revision crash")
        raise AssertionError(stage_name)

    monkeypatch.setattr(pipeline_runner, "_run_stage_agent", boom_revision)
    rev_frames = [
        f async for f in pipeline_runner.run_pipeline(
            "q", "m", tmp_path, out_rev, max_revision_rounds=1, run_review=False,
        )
    ]
    rev_result = next(f for f in rev_frames if f.get("type") == "result")
    assert rev_result["status"] == "failed"
    assert "revision crash" in rev_result["error"]
    rev_session = SessionStore(out_rev)
    assert rev_session.state.status == "failed"
    assert rev_session.stage_status("gates") == "failed"


@pytest.mark.asyncio
async def test_pipeline_phase2_cancelled_error_cancels_tasks_and_marks_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = asyncio.Event()
    child_cancelled = asyncio.Event()

    async def hanging_agent(stage_name: str, prompt: str, system_prompt: str, **kwargs: Any) -> AgentResult:
        if stage_name == "plan":
            return AgentResult(text_output=_minimal_plan_json(), stop_reason="completed")
        if stage_name.startswith("research_"):
            started.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                child_cancelled.set()
                raise
        raise AssertionError(stage_name)

    monkeypatch.setattr(pipeline_runner, "_run_stage_agent", hanging_agent)

    out_dir = tmp_path / "run_p2_cancel"

    async def _drive() -> None:
        async for _frame in pipeline_runner.run_pipeline(
            "q", "m", tmp_path, out_dir, run_review=False,
        ):
            pass

    driver = asyncio.create_task(_drive())
    await asyncio.wait_for(started.wait(), timeout=3.0)
    driver.cancel()
    with pytest.raises(asyncio.CancelledError):
        await driver

    assert child_cancelled.is_set()
    session = SessionStore(out_dir)
    assert session.state.status == "cancelled"
    assert session.stage_status("research_figures") == "cancelled"


# ---------------------------------------------------------------------------
# 3. DocGate _TABLE_REF_NUM_RE false-positive fix
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_doc_gate_ignores_tubiao_and_suitable_word_false_positives(tmp_path: Path) -> None:
    from docx import Document

    ok_docx = tmp_path / "ok.docx"
    doc_ok = Document()
    doc_ok.add_heading("Introduction", level=1)
    doc_ok.add_paragraph("如图表 1 和图表2 所示，采用 suitable 1 以及 portable 3 方案效果更好。")
    doc_ok.save(str(ok_docx))

    ok_res = await DocGate(ok_docx, expected_sections=["Introduction"]).run({})
    assert ok_res.passed, ok_res.failures

    bad_docx = tmp_path / "bad.docx"
    doc_bad = Document()
    doc_bad.add_heading("Introduction", level=1)
    doc_bad.add_paragraph("如图表 1 所示，具体参数见表 2 或 Table 3。")
    doc_bad.save(str(bad_docx))

    bad_res = await DocGate(bad_docx, expected_sections=["Introduction"]).run({})
    assert not bad_res.passed
    assert any("[2, 3]" in f for f in bad_res.failures), bad_res.failures


# ---------------------------------------------------------------------------
# 4. agent.py read-only batching does not absorb argument_error calls
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_read_only_batch_does_not_absorb_malformed_json_tool_call(tmp_path: Path) -> None:
    target_file = tmp_path / "note.txt"
    target_file.write_text("hello world", encoding="utf-8")

    executed_calls: list[tuple[str, dict[str, Any]]] = []

    class _RecordingTools:
        def get_schemas(self) -> list[dict[str, Any]]:
            return [
                {"name": "read_file", "description": "read", "parameters": {"type": "object"}},
                {"name": "grep_search", "description": "grep", "parameters": {"type": "object"}},
            ]

        async def execute(self, name: str, arguments: dict[str, Any]) -> str:
            executed_calls.append((name, dict(arguments)))
            return f"ok:{name}"

    class _TwoTurnLLM(LLMClient):
        def __init__(self) -> None:
            super().__init__()
            self._turn = 0

        async def chat(self, messages, **kwargs) -> LLMResponse:
            self._turn += 1
            if self._turn == 1:
                return LLMResponse(
                    tool_calls=[
                        ToolCall(id="tc_1", name="read_file", arguments={"file_path": str(target_file)}),
                        ToolCall(
                            id="tc_2",
                            name="grep_search",
                            arguments={},
                            argument_error="Expecting property name enclosed in double quotes",
                        ),
                    ],
                    stop_reason="tool_use",
                )
            return LLMResponse(content="done", stop_reason="end_turn")

        async def close(self) -> None:
            return None

    res = await run_agent(
        prompt="read",
        system_prompt="sys",
        llm_client=_TwoTurnLLM(),
        tools=_RecordingTools(),
        config=RunConfig(auto_budget=False, auto_continue=False, externalize_outputs=False),
    )
    assert res.success
    assert executed_calls == [("read_file", {"file_path": str(target_file)})]


# ---------------------------------------------------------------------------
# 5. context.py externalize_tool_result sanitizes tool_name
# ---------------------------------------------------------------------------


def test_externalize_tool_result_sanitizes_tool_name(tmp_path: Path) -> None:
    artifacts = tmp_path / "artifacts"
    payload = "z" * 4500

    out_trav = externalize_tool_result(payload, "../../evil/path", 3, artifacts)
    saved_trav = Path(out_trav.split('"', 2)[-2])
    assert saved_trav.parent.resolve() == artifacts.resolve()
    assert saved_trav.name == "turn_0003_.._.._evil_path.txt"
    assert saved_trav.read_text(encoding="utf-8") == payload

    out_empty = externalize_tool_result(payload, "", 4, artifacts)
    saved_empty = Path(out_empty.split('"', 2)[-2])
    assert saved_empty.parent.resolve() == artifacts.resolve()
    assert saved_empty.name == "turn_0004_tool.txt"

    out_long = externalize_tool_result(payload, "x" * 120, 5, artifacts)
    saved_long = Path(out_long.split('"', 2)[-2])
    assert saved_long.parent.resolve() == artifacts.resolve()
    assert saved_long.name == f"turn_0005_{'x' * 64}.txt"
