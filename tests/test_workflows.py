"""Tests for the declarative Agent Role / Workflow runtime."""

import asyncio
import json

import pytest

from research_assistant.agent import AgentResult
from research_assistant.workflows import (
    AgentRole,
    WorkflowDefinition,
    WorkflowRegistry,
    WorkflowStep,
    get_workflow_registry,
)


def test_default_registry_exposes_paper_and_generic_workflows():
    registry = get_workflow_registry()
    workflows = {item["id"]: item for item in registry.list_workflows()}
    assert {"paper", "research_sprint", "data_analysis"} <= workflows.keys()
    assert workflows["paper"]["specialized_executor"] == "paper_pipeline"
    assert workflows["research_sprint"]["steps"][1]["depends_on"] == ["scope"]


def test_role_model_routing_is_optional(monkeypatch):
    from research_assistant.workflows import resolve_role_model

    monkeypatch.setenv("RA_MODEL_FAST", "fast-model")
    assert resolve_role_model("base-model", "fast") == "fast-model"
    assert resolve_role_model("base-model", "default") == "base-model"
    monkeypatch.delenv("RA_MODEL_FAST")
    assert resolve_role_model("base-model", "fast") == "base-model"


def test_registry_rejects_unknown_roles_and_cycles():
    registry = WorkflowRegistry()
    registry.register_role(AgentRole("role", "Role", "system"))
    with pytest.raises(ValueError, match="unknown role"):
        registry.register_workflow(WorkflowDefinition(
            "bad-role", "Bad", "", (WorkflowStep("x", "X", "missing"),),
        ))
    with pytest.raises(ValueError, match="dependency cycle"):
        registry.register_workflow(WorkflowDefinition(
            "cycle", "Cycle", "", (
                WorkflowStep("a", "A", "role", ("b",)),
                WorkflowStep("b", "B", "role", ("a",)),
            ),
        ))


def test_generic_workflow_writes_and_restores_node_checkpoints(tmp_path, monkeypatch):
    import research_assistant.workflows.runner as runner

    class FakeClient:
        async def close(self):
            return None

    async def fake_run_agent(**kwargs):
        return AgentResult(text_output=f"done:{kwargs['prompt'].splitlines()[2]}")

    monkeypatch.setattr(runner, "create_llm_client", lambda **kwargs: FakeClient())
    monkeypatch.setattr(runner, "run_agent", fake_run_agent)
    workflow = WorkflowDefinition(
        "mini", "Mini", "", (
            WorkflowStep("a", "A", "planner", prompt="first"),
            WorkflowStep("b", "B", "reviewer", ("a",), prompt="second"),
        ),
    )
    registry = get_workflow_registry()
    workflow.validate(registry.roles)

    async def collect():
        return [frame async for frame in runner.run_registered_workflow(
            workflow, "q", "test-model", tmp_path, tmp_path / "out",
        )]

    first = asyncio.run(collect())
    assert first[-1]["status"] == "success"
    assert (tmp_path / "out" / ".ra" / "workflow" / "a.json").is_file()
    second = asyncio.run(collect())
    assert any(frame["details"]["status"] == "resumed" for frame in second if frame.get("details"))
    assert json.loads((tmp_path / "out" / ".ra" / "workflow" / "b.json").read_text())["status"] == "complete"


def test_workflow_budget_exceeded_fails_without_complete_checkpoint_and_injects_context(tmp_path, monkeypatch):
    import research_assistant.workflows.runner as runner

    class FakeClient:
        async def close(self):
            return None

    seen_prompts: list[str] = []

    async def fake_run_agent(**kwargs):
        seen_prompts.append(kwargs["prompt"])
        return AgentResult(text_output="partial", stop_reason="budget_exceeded")

    monkeypatch.setattr(runner, "create_llm_client", lambda **kwargs: FakeClient())
    monkeypatch.setattr(runner, "run_agent", fake_run_agent)
    data_file = tmp_path / "data.csv"
    data_file.write_text("a,b\n1,2\n", encoding="utf-8")

    workflow = WorkflowDefinition(
        "mini_budget", "Mini", "", (
            WorkflowStep("root_step", "Root", "planner", prompt="start"),
        ),
    )
    registry = get_workflow_registry()
    workflow.validate(registry.roles)

    async def collect():
        return [frame async for frame in runner.run_registered_workflow(
            workflow, "q", "test-model", tmp_path, tmp_path / "out",
            data_files=[str(data_file)],
            retrieval_block="# 检索片段\n- anchor snippet",
        )]

    frames = asyncio.run(collect())
    assert frames[-1]["status"] == "failed"
    assert not (tmp_path / "out" / ".ra" / "workflow" / "root_step.json").exists()
    assert seen_prompts and "anchor snippet" in seen_prompts[0] and "data.csv" in seen_prompts[0]


@pytest.mark.asyncio
async def test_workflow_primitives_phase_parallel_pipeline(tmp_path):
    from research_assistant.workflows import WorkflowContext, parallel, phase, pipeline

    ctx = WorkflowContext(work_dir=tmp_path, max_concurrency=2)

    async with phase(ctx, "setup"):
        ctx.artifacts["seed"] = 2

    res = await phase(ctx, "compute", lambda c: c.artifacts["seed"] * 5)
    assert res == 10

    active = 0
    peak = 0

    async def worker(_ctx, spec):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02)
        active -= 1
        return f"{spec.id}:ok"

    results = await parallel(ctx, {
        "a": worker,
        "b": worker,
        "c": worker,
    })
    assert peak <= 2
    assert [r.value for r in results] == ["a:ok", "b:ok", "c:ok"]

    final = await pipeline(
        ctx,
        [
            ("double", lambda x: x * 2),
            ("add_one", lambda x: x + 1),
        ],
        initial=res,
    )
    assert final == 21
    phase_events = [e for e in ctx.events if e.get("type") == "phase"]
    assert any(e["phase"] == "setup" and e["status"] == "complete" for e in phase_events)
    assert any(e["phase"] == "double" and e["status"] == "complete" for e in phase_events)


@pytest.mark.asyncio
async def test_workflow_primitives_run_typed_agent_and_cancellation(tmp_path):
    from research_assistant.llm.base import LLMClient, LLMResponse
    from research_assistant.tools.registry import ToolRegistry
    from research_assistant.workflows import WorkflowContext, phase, run_typed_agent

    class _FakeLLM(LLMClient):
        def __init__(self, responses):
            self._responses = list(responses)
            self._i = 0

        async def chat(self, messages, **kwargs):
            r = self._responses[self._i]
            self._i += 1
            return r

        async def close(self):
            return None

    ctx = WorkflowContext(
        work_dir=tmp_path,
        model="fake-model",
        llm_client_factory=lambda **kw: _FakeLLM([
            LLMResponse(content="bad json", stop_reason="end_turn"),
            LLMResponse(content='{"summary": "verified", "score": 95}', stop_reason="end_turn"),
        ]),
        tools_factory=lambda c: ToolRegistry(work_dir=str(c.work_dir)),
    )
    result = await run_typed_agent(
        ctx,
        prompt="Summarize",
        system_prompt="Return JSON.",
        output_schema={
            "type": "object",
            "required": ["summary", "score"],
            "properties": {"summary": {"type": "string"}, "score": {"type": "integer"}},
        },
        agent_id="synth",
        agent_role="synthesizer",
    )
    assert result.success
    assert result.structured_output == {"summary": "verified", "score": 95}
    assert result.agent_id == "synth"
    assert any(e.get("type") == "agent_result" and e["agent_id"] == "synth" for e in ctx.events)

    cancel = asyncio.Event()
    cancel.set()
    cancelled_ctx = WorkflowContext(work_dir=tmp_path, cancel_event=cancel)
    with pytest.raises(asyncio.CancelledError):
        async with phase(cancelled_ctx, "blocked"):
            pass
