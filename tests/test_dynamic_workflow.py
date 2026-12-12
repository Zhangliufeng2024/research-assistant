"""Tests for runtime dynamic workflow orchestration (``run_workflow`` + UI events)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from research_assistant.agent import AgentResult
from research_assistant.kernel.budget import BudgetGuard, BudgetLimits
from research_assistant.llm.base import LLMClient, LLMResponse
from research_assistant.models import TokenUsage
from research_assistant.tools.permissions import PermissionPolicy
from research_assistant.tools.registry import ToolRegistry
from research_assistant.tools.workflow_tool import build_workflow_extension
from research_assistant.workflows import (
    WorkflowContext,
    execute_dynamic_workflow,
    get_workflow_registry,
)


class _ScriptedLLM(LLMClient):
    """Minimal mock LLM client returning deterministic responses per model/prompt."""

    def __init__(
        self,
        responder: Any,
        seen_models: list[str] | None = None,
        delay: float = 0.0,
    ) -> None:
        super().__init__()
        self._responder = responder
        self._seen_models = seen_models
        self._delay = delay
        self.model_name = ""

    async def chat(self, messages, **kwargs) -> LLMResponse:
        if self._delay > 0:
            await asyncio.sleep(self._delay)
        if self._seen_models is not None:
            self._seen_models.append(self.model_name)
        prompt_text = "\n".join(str(m.get("content", "")) if isinstance(m, dict) else str(m) for m in messages)
        text = self._responder(prompt_text, self.model_name)
        return LLMResponse(
            content=text,
            stop_reason="end_turn",
            usage=TokenUsage(input_tokens=12, output_tokens=8),
        )

    async def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_dynamic_workflow_phases_agents_parallel_and_pipeline(tmp_path, monkeypatch):
    monkeypatch.setenv("RA_FAST_MODEL", "fast-tier-model")
    monkeypatch.setenv("RA_WRITING_MODEL", "writing-tier-model")

    events: list[dict[str, Any]] = []
    seen_models: list[str] = []
    seen_tool_schemas: list[list[str]] = []

    def _factory(*, model: str = "", **kwargs) -> _ScriptedLLM:
        client = _ScriptedLLM(
            responder=lambda prompt, mdl: (
                json.dumps({"topic": "battery", "score": 9})
                if "JSON_TASK" in prompt
                else f"ack:{mdl}:{prompt.strip()}"
            ),
            seen_models=seen_models,
            delay=0.01,
        )
        client.model_name = model
        return client

    def _tools_factory(ctx: WorkflowContext) -> ToolRegistry:
        reg = ToolRegistry(work_dir=str(ctx.work_dir))
        seen_tool_schemas.append([s["name"] for s in reg.get_schemas()])
        return reg

    ctx = WorkflowContext(
        work_dir=tmp_path,
        output_dir=tmp_path / "out",
        model="default-model",
        budget=BudgetGuard(limits=BudgetLimits(max_total_tokens=200_000), model="default-model"),
        max_concurrency=2,
        event_sink=events.append,
        llm_client_factory=_factory,
        tools_factory=_tools_factory,
    )

    script = """
phase("Discover")
print("starting discovery")
meta = await agent("JSON_TASK extract topic", role="data_analyst", model="fast", schema={
    "type": "object",
    "required": ["topic", "score"],
    "properties": {"topic": {"type": "string"}, "score": {"type": "integer"}},
})
log("extracted", meta["topic"])

async with phase("Analyze"):
    fan = await parallel([
        agent("branch_a", role="literature_researcher", model="inherit"),
        agent("branch_b", role="literature_researcher", model="writing"),
        agent("branch_c", role="literature_researcher", model="fast"),
    ], max_concurrency=2)

final = await pipeline([
    ("Synthesize", lambda prev: f"{prev['topic']}|count={len(prev['fan'])}"),
], initial={"topic": meta["topic"], "fan": fan})

result = {"final": final, "fan": fan}
"""
    res = await execute_dynamic_workflow(
        script,
        ctx,
        description="Dynamic parallel synthesis test",
    )

    assert res.success, res.error
    assert res.phases == ["Discover", "Analyze", "Synthesize"]
    assert res.result["final"] == "battery|count=3"
    assert len(res.result["fan"]) == 3
    assert "starting discovery" in res.logs
    assert "extracted battery" in res.logs
    assert "fast-tier-model" in seen_models
    assert "writing-tier-model" in seen_models
    assert "default-model" in seen_models
    # Recursion guard: child ToolRegistry does NOT include run_workflow
    assert seen_tool_schemas and all("run_workflow" not in names for names in seen_tool_schemas)
    # Shared budget updated across child agents (4 agents * 20 tokens = 80)
    assert res.budget_snapshot.get("total_tokens", 0) >= 80

    ev_types = [e["type"] for e in events]
    assert ev_types[0] == "workflow_meta"
    assert ev_types[-1] == "workflow_meta"
    assert events[-1]["status"] == "done"
    assert any(e.get("type") == "workflow_log" and e.get("message") == "extracted battery" for e in events)
    # Phase events include Discover (closed before Analyze), Analyze, and Synthesize
    discover_done_idx = next(
        i for i, e in enumerate(events)
        if e.get("type") == "phase" and e.get("phase") == "Discover" and e.get("status") == "done"
    )
    analyze_start_idx = next(
        i for i, e in enumerate(events)
        if e.get("type") == "phase" and e.get("phase") == "Analyze" and e.get("status") == "running"
    )
    assert discover_done_idx < analyze_start_idx


@pytest.mark.asyncio
async def test_dynamic_workflow_bounded_concurrency_and_fail_fast(tmp_path):
    ctx = WorkflowContext(work_dir=tmp_path, max_concurrency=2)
    script_ok = """
active = 0
peak = 0
async def task(i):
    global active, peak
    active += 1
    peak = max(peak, active)
    await asyncio.sleep(0.02)
    active -= 1
    return i * 10

vals = await parallel([task(i) for i in range(5)], max_concurrency=2)
result = {"vals": vals, "peak": peak}
"""
    res = await execute_dynamic_workflow(script_ok, ctx)
    assert res.success
    assert res.result == {"vals": [0, 10, 20, 30, 40], "peak": 2}

    script_fail_fast = """
async def work(i):
    if i == 1:
        raise ValueError("boom-1")
    await asyncio.sleep(0.05)
    return i

result = await parallel([work(0), work(1), work(2)], fail_fast=True)
"""
    res_fail = await execute_dynamic_workflow(script_fail_fast, ctx)
    assert not res_fail.success
    assert "ValueError" in (res_fail.error or "")
    assert "boom-1" in (res_fail.error or "")


@pytest.mark.asyncio
async def test_dynamic_workflow_errors_cancel_and_recursion_guard(tmp_path):
    events: list[dict[str, Any]] = []
    ctx = WorkflowContext(work_dir=tmp_path, event_sink=events.append)

    syntax_res = await execute_dynamic_workflow("x = (1 + ", ctx)
    assert not syntax_res.success
    assert "SyntaxError" in (syntax_res.error or "")
    assert "line 1" in (syntax_res.error or "")

    runtime_res = await execute_dynamic_workflow("a = 1\nb = 1 / 0\n", ctx)
    assert not runtime_res.success
    assert "ZeroDivisionError" in (runtime_res.error or "")
    assert "line 2" in (runtime_res.error or "")

    # Cancellation
    cancel = asyncio.Event()
    cancel_ctx = WorkflowContext(work_dir=tmp_path, cancel_event=cancel, event_sink=events.append)

    async def trigger_cancel():
        await asyncio.sleep(0.03)
        cancel.set()

    asyncio.create_task(trigger_cancel())
    cancel_res = await execute_dynamic_workflow("await asyncio.sleep(2)\nresult = 'never'", cancel_ctx)
    assert not cancel_res.success
    assert cancel_res.cancelled
    assert events[-1]["status"] == "cancelled"

    # Child agent built with default ToolRegistry does not expose run_workflow
    seen_child_tools: list[str] = []

    def _capture_tools(prompt, mdl):
        return "child_ok"

    def _llm_factory(*, model: str = "", **kwargs):
        c = _ScriptedLLM(_capture_tools)
        c.model_name = model
        return c

    child_ctx = WorkflowContext(work_dir=tmp_path, model="m", llm_client_factory=_llm_factory)
    child_res = await execute_dynamic_workflow(
        """
r = await agent("simple check", role="reviewer")
result = r
""",
        child_ctx,
    )
    assert child_res.success
    assert child_res.result == "child_ok"
    plain_registry = ToolRegistry(work_dir=str(tmp_path))
    assert "run_workflow" not in [s["name"] for s in plain_registry.get_schemas()]
    seen_child_tools.extend(s["name"] for s in plain_registry.get_schemas())
    assert "read_file" in seen_child_tools


@pytest.mark.asyncio
async def test_workflow_extension_and_permission_policy(tmp_path):
    policy = PermissionPolicy()
    verdict_ok = policy.check("run_workflow", {"script": "phase('A')\nresult = 1"})
    assert verdict_ok.allowed
    verdict_dangerous = policy.check("run_workflow", {"script": "import os; os.system('rm -rf /etc/passwd')"})
    assert not verdict_dangerous.allowed

    reg = ToolRegistry(work_dir=str(tmp_path))
    ext = build_workflow_extension(lambda: WorkflowContext(work_dir=tmp_path))
    reg.register_extension(ext)
    assert "run_workflow" in [s["name"] for s in reg.get_schemas()]

    empty_err = await reg.execute("run_workflow", {"script": ""})
    assert empty_err.startswith("Error:")

    summary = await reg.execute(
        "run_workflow",
        {
            "description": "Quick calc",
            "script": "phase('Compute')\nprint('done')\nresult = {'answer': 42}",
        },
    )
    assert "Dynamic workflow success" in summary
    assert "Phases: Compute" in summary
    assert "42" in summary


def test_dynamic_workflow_registered_and_streams_events(tmp_path, monkeypatch):
    import research_assistant.workflows.runner as runner

    monkeypatch.delenv("RA_ENABLE_DYNAMIC_WORKFLOW", raising=False)
    default_registry = get_workflow_registry()
    assert "dynamic" not in {w["id"] for w in default_registry.list_workflows()}
    with pytest.raises(KeyError):
        default_registry.get_workflow("dynamic")

    monkeypatch.setenv("RA_ENABLE_DYNAMIC_WORKFLOW", "1")
    registry = get_workflow_registry()
    assert "dynamic" in {w["id"] for w in registry.list_workflows()}
    wf = registry.get_workflow("dynamic")
    assert wf.steps[0].role == "coordinator"

    class FakeClient:
        async def close(self):
            return None

    async def fake_run_agent(**kwargs):
        tools = kwargs["tools"]
        assert "run_workflow" in [s["name"] for s in tools.get_schemas()]
        out = await tools.execute(
            "run_workflow",
            {
                "description": "Live dynamic stream",
                "script": "phase('Scan')\nlog('live log line')\nresult = 'streamed'",
            },
        )
        assert "Dynamic workflow success" in out
        return AgentResult(text_output="Coordinator completed: streamed")

    monkeypatch.setattr(runner, "create_llm_client", lambda **kwargs: FakeClient())
    monkeypatch.setattr(runner, "run_agent", fake_run_agent)

    async def collect():
        return [
            frame async for frame in runner.run_registered_workflow(
                wf, "Investigate battery", "test-model", tmp_path, tmp_path / "out",
            )
        ]

    frames = asyncio.run(collect())
    wf_events = [f["event"] for f in frames if f.get("type") == "workflow_event"]
    assert any(e.get("type") == "phase" and e.get("phase") == "Scan" for e in wf_events)
    assert any(e.get("type") == "workflow_log" and e.get("message") == "live log line" for e in wf_events)
    assert any(e.get("type") == "workflow_meta" and e.get("status") == "done" for e in wf_events)
    assert frames[-1]["status"] == "success"


@pytest.mark.asyncio
async def test_dynamic_workflow_security_sandbox_blocks_dangerous_code(tmp_path):
    ctx = WorkflowContext(
        work_dir=tmp_path,
        output_dir=tmp_path / "out",
        model="safe-model",
        api_key="sk-secret-must-not-leak",
    )

    # 1. Disallowed module import (os)
    res_import = await execute_dynamic_workflow("import os\nresult = dict(os.environ)", ctx)
    assert not res_import.success
    assert "安全校验拒绝" in (res_import.error or "")

    # 2. Forbidden builtin open(...)
    res_open = await execute_dynamic_workflow("result = open('/etc/passwd').read()", ctx)
    assert not res_open.success
    assert "安全校验拒绝" in (res_open.error or "")

    # 3. Dunder attribute access (__subclasses__)
    res_dunder = await execute_dynamic_workflow("result = ().__class__.__base__.__subclasses__()", ctx)
    assert not res_dunder.success
    assert "安全校验拒绝" in (res_dunder.error or "")

    # 4. Accessing sensitive attributes on ctx (ctx.api_key)
    res_ctx = await execute_dynamic_workflow("result = ctx.api_key", ctx)
    assert not res_ctx.success
    assert "AttributeError" in (res_ctx.error or "")
    assert "sk-secret-must-not-leak" not in (res_ctx.error or "")

    # 5. Whitelisted stdlib import and read-only safe ctx fields still work
    res_ok = await execute_dynamic_workflow(
        "import math\nresult = {'root': math.sqrt(9), 'model': ctx.model}",
        ctx,
    )
    assert res_ok.success, res_ok.error
    assert res_ok.result == {"root": 3.0, "model": "safe-model"}


def test_workflow_tool_description_documents_import_whitelist_and_forbidden_modules():
    from research_assistant.tools.workflow_tool import WORKFLOW_TOOL_DESCRIPTION
    from research_assistant.workflows.dynamic_runner import _ALLOWED_IMPORT_MODULES

    # Every whitelisted module in _ALLOWED_IMPORT_MODULES is documented
    for mod in _ALLOWED_IMPORT_MODULES:
        assert mod in WORKFLOW_TOOL_DESCRIPTION, f"Missing whitelisted module {mod!r} in description"

    # Pre-injected globals are documented
    for g in ("args", "work_dir", "output_dir", "json", "asyncio", "Path"):
        assert g in WORKFLOW_TOOL_DESCRIPTION, f"Missing pre-injected global {g!r} in description"

    # Explicit warning about forbidden modules
    for forbidden in ("os", "sys", "subprocess", "shutil"):
        assert forbidden in WORKFLOW_TOOL_DESCRIPTION

    ext = build_workflow_extension(lambda: WorkflowContext())
    script_desc = ext.schema["properties"]["script"]["description"]
    assert "os/sys/subprocess/shutil" in script_desc
    assert "Path/work_dir/output_dir" in script_desc


@pytest.mark.asyncio
async def test_run_workflow_failure_returns_error_prefixed_summary(tmp_path):
    reg = ToolRegistry(work_dir=str(tmp_path))
    ext = build_workflow_extension(
        lambda: WorkflowContext(work_dir=tmp_path, output_dir=tmp_path / "out"),
    )
    reg.register_extension(ext)

    # Disallowed import -> workflow fails -> tool result must start with "Error:"
    failed_out = await reg.execute(
        "run_workflow",
        {"script": "import os\nresult = 1"},
    )
    assert failed_out.startswith("Error:")
    assert "Dynamic workflow failed" in failed_out
    assert "安全校验拒绝" in failed_out

    # Runtime exception -> workflow fails -> tool result must start with "Error:"
    runtime_err_out = await reg.execute(
        "run_workflow",
        {"script": "phase('Boom')\nraise ValueError('bad input')"},
    )
    assert runtime_err_out.startswith("Error:")
    assert "Dynamic workflow failed" in runtime_err_out
    assert "ValueError: bad input" in runtime_err_out


@pytest.mark.asyncio
async def test_dynamic_child_agents_use_unified_tool_registry_and_role_policies(
    tmp_path, monkeypatch,
):
    import research_assistant.workflows.dynamic_runner as dr_mod
    from research_assistant.agent import AgentResult

    captured_calls: list[dict[str, object]] = []
    orig_builder = dr_mod.build_tool_registry_async

    async def _spy_builder(*args, **kwargs):
        reg = await orig_builder(*args, **kwargs)
        captured_calls.append({
            "allowed_tools": set(reg.allowed_tools or ()),
            "approval_tools": set(reg.approval_tools or ()),
            "has_search_sources": "search_project_sources" in reg.extensions,
            "source_store": kwargs.get("source_store"),
            "analysis_project_id": kwargs.get("analysis_project_id"),
        })
        return reg

    async def _fake_run_typed_agent(ctx, **kwargs):
        captured_calls[-1]["max_turns"] = kwargs["max_turns"]
        captured_calls[-1]["hooks"] = ctx.hooks
        return AgentResult(text_output="child done", success=True)

    monkeypatch.setattr(dr_mod, "build_tool_registry_async", _spy_builder)
    monkeypatch.setattr(dr_mod, "run_typed_agent", _fake_run_typed_agent)

    class _FakeSourceStore:
        def search(self, query: str, limit: int = 6, mode: str = "hybrid"):
            return []

    fake_store = _FakeSourceStore()
    ctx = WorkflowContext(
        work_dir=tmp_path,
        output_dir=tmp_path / "out",
        model="m",
        source_store=fake_store,
        analysis_project_id="proj-dyn",
        enable_mcp=False,
    )
    # Planner role allowlist excludes bash; asking for tools=["read_file", "bash", "run_workflow"]
    # must intersect to {"read_file"} and strip run_workflow.
    res = await execute_dynamic_workflow(
        'result = await agent("plan", role="planner", tools=["read_file", "bash", "run_workflow"], max_turns=99)',
        ctx,
    )
    assert res.success, res.error
    assert res.result == "child done"
    assert len(captured_calls) == 1
    info = captured_calls[0]
    assert info["allowed_tools"] == {"read_file"}
    assert "run_workflow" not in info["allowed_tools"]
    assert info["source_store"] is fake_store
    assert info["analysis_project_id"] == "proj-dyn"
    assert info["max_turns"] <= 12  # clamped by planner.max_turns=12


@pytest.mark.asyncio
async def test_dynamic_workflow_preserves_budget_gate_and_caps_fanout(tmp_path, monkeypatch):
    from research_assistant.kernel.budget import BudgetGuard, BudgetLimits

    budget = BudgetGuard(limits=BudgetLimits(max_turns=1), model="m")
    budget.state.turns = 1
    ctx = WorkflowContext(
        work_dir=tmp_path,
        output_dir=tmp_path / "out",
        model="m",
        budget=budget,
        enable_mcp=False,
    )
    res = await execute_dynamic_workflow('result = await agent("x")', ctx)
    assert not res.success
    assert "全局预算超限" in (res.error or "")

    monkeypatch.setenv("RA_DYNAMIC_MAX_AGENTS", "2")
    ctx_ok = WorkflowContext(work_dir=tmp_path, output_dir=tmp_path / "out", model="m", enable_mcp=False)
    res_cap = await execute_dynamic_workflow(
        'a1 = agent("1")\na2 = agent("2")\na3 = agent("3")\nresult = 1',
        ctx_ok,
    )
    assert not res_cap.success
    assert "上限" in (res_cap.error or "")

