"""Regression tests for Audit 2 engine, sandbox, budget, staging, and eval fixes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from research_assistant.agent import AgentResult, RunConfig, run_agent
from research_assistant.eval.metrics import check_thresholds, compute_metrics
from research_assistant.kernel.budget import BudgetGuard, BudgetLimits
from research_assistant.kernel.context import COMPACTION_TRIGGER_FRACTION, window_for
from research_assistant.llm.base import LLMClient, LLMResponse
from research_assistant.llm.fallback import FallbackLLMClient
from research_assistant.models import TokenUsage
from research_assistant.pipeline import runner as pipeline_runner
from research_assistant.pipeline.context_staging import stage_prior_chat_sources
from research_assistant.session.store import SessionStore
from research_assistant.tools.registry import ToolRegistry
from research_assistant.workflows import (
    WorkflowContext,
    execute_dynamic_workflow,
    get_workflow_registry,
)

# ---------------------------------------------------------------------------
# 1. dynamic_runner sandbox hardening
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dynamic_runner_blocks_string_module_frame_and_private_attrs(
    tmp_path: Path,
) -> None:
    ctx = WorkflowContext(
        work_dir=tmp_path,
        output_dir=tmp_path / "out",
        model="test-model",
        api_key="sk-secret-value",
    )

    blocked_scripts = [
        "import string\nresult = string.Formatter().get_field('0', [agent], {})",
        "from string import Formatter\nresult = Formatter()",
        "async def f():\n    return 1\nc = f()\nresult = c.cr_frame",
        "result = (x for x in [1]).gi_frame",
        "result = obj.ag_frame",
        "result = frame.f_globals",
        "result = frame.f_locals",
        "result = frame.f_builtins",
        "result = frame.f_back",
        "result = frame.f_code",
        "result = tb.tb_frame",
        "result = tb.tb_next",
        "result = task._task",
        "result = call._runner",
        "result = loop._loop",
        "result = fmt.get_field('0', [], {})",
        "result = fmt.vformat('{0}', [], {})",
        "result = fmt.Formatter()",
        "result = agent._anything_private",
    ]
    for script in blocked_scripts:
        res = await execute_dynamic_workflow(script, ctx)
        assert not res.success, f"Expected AST sandbox rejection for: {script}"
        assert "安全校验拒绝" in (res.error or ""), f"Unexpected error for {script}: {res.error}"

    # Single-underscore throwaway identifier in assignments/loops must still work
    ok_res = await execute_dynamic_workflow(
        "total = 0\nfor _ in range(3):\n    total += 1\na, _ = (10, 20)\nresult = total + a\n",
        ctx,
    )
    assert ok_res.success, ok_res.error
    assert ok_res.result == 13


# ---------------------------------------------------------------------------
# 2. agent.py: Anthropic cache-aware compaction + FallbackLLMClient budget sync
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_agent_compaction_counts_cached_input_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_assistant.agent as agent_mod

    seen_last_input: list[int] = []

    async def fake_maybe_compact(
        messages: list[dict],
        *,
        last_input_tokens: int = 0,
        **kwargs: Any,
    ) -> tuple[list[dict], bool, dict[str, int] | None]:
        seen_last_input.append(last_input_tokens)
        return messages, False, None

    monkeypatch.setattr(agent_mod, "maybe_compact", fake_maybe_compact)

    class _CachedLLM(LLMClient):
        model = "claude-sonnet-4-6"

        async def chat(self, messages, **kwargs) -> LLMResponse:
            return LLMResponse(
                content="done",
                stop_reason="end_turn",
                usage=TokenUsage(
                    input_tokens=400,
                    output_tokens=50,
                    cache_read_input_tokens=150_000,
                    cache_creation_input_tokens=20_000,
                ),
            )

        async def close(self) -> None:
            return None

    res = await run_agent(
        prompt="hello",
        system_prompt="sys",
        llm_client=_CachedLLM(),
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(
            compaction=True,
            auto_continue=False,
            auto_budget=False,
        ),
    )
    assert res.stop_reason == "completed"
    expected_total = 400 + 150_000 + 20_000
    assert seen_last_input == [expected_total]
    assert expected_total > int(window_for("claude-sonnet-4-6") * COMPACTION_TRIGGER_FRACTION)


@pytest.mark.asyncio
async def test_agent_syncs_budget_model_after_fallback_failover(tmp_path: Path) -> None:
    class _FailingPrimary(LLMClient):
        model = "claude-haiku-4-5"

        async def chat(self, messages, **kwargs) -> LLMResponse:
            raise RuntimeError("primary overloaded")

        async def close(self) -> None:
            return None

    class _BackupClient(LLMClient):
        model = "claude-opus-4-6"

        async def chat(self, messages, **kwargs) -> LLMResponse:
            return LLMResponse(
                content="ok from backup",
                stop_reason="end_turn",
                usage=TokenUsage(input_tokens=1_000_000, output_tokens=0),
            )

        async def close(self) -> None:
            return None

    chain = FallbackLLMClient([_FailingPrimary(), _BackupClient()])
    guard = BudgetGuard(BudgetLimits(), model="claude-haiku-4-5")

    res = await run_agent(
        prompt="hello",
        system_prompt="sys",
        llm_client=chain,
        tools=ToolRegistry(work_dir=str(tmp_path)),
        config=RunConfig(
            budget=guard,
            auto_continue=False,
            compaction=False,
        ),
    )
    assert res.text_output == "ok from backup"
    assert guard.model == "claude-opus-4-6"
    # claude-haiku-4-5 input is $1.00/M; claude-opus-4-6 input is $5.00/M (or $15/M).
    # Pricing must reflect backup model, not primary ($1.00).
    assert guard.state.cost_usd > 1.0
    assert guard.state.cost_usd == pytest.approx(guard.prices["input"])


# ---------------------------------------------------------------------------
# 3. registry.py: rebuttal workflow roles and DAG dependencies
# ---------------------------------------------------------------------------


def test_rebuttal_workflow_roles_tools_and_dependencies() -> None:
    registry = get_workflow_registry()
    wf = registry.get_workflow("rebuttal")
    wf.validate(registry.roles)

    steps = {s.id: s for s in wf.steps}
    assert set(steps) == {"triage_comments", "revise_manuscript", "draft_response"}
    assert steps["triage_comments"].depends_on == ()
    assert steps["revise_manuscript"].depends_on == ("triage_comments",)
    assert steps["draft_response"].depends_on == ("triage_comments", "revise_manuscript")

    triage_role = registry.get_role(steps["triage_comments"].role)
    revise_role = registry.get_role(steps["revise_manuscript"].role)
    response_role = registry.get_role(steps["draft_response"].role)

    assert "read_document" in triage_role.tool_allowlist
    assert {
        "read_document",
        "write_file",
        "edit_file",
        "run_python",
        "verify_citations",
    } <= set(revise_role.tool_allowlist)
    assert {
        "write_file",
        "edit_file",
        "read_document",
        "verify_citations",
    } <= set(response_role.tool_allowlist)

    # Reviewer role can write PEER_REVIEW.md while staying non-exec
    reviewer_role = registry.get_role("reviewer")
    assert "write_file" in reviewer_role.tool_allowlist
    assert "run_python" not in reviewer_role.tool_allowlist


# ---------------------------------------------------------------------------
# 4. context_staging.py: symlink traversal protection
# ---------------------------------------------------------------------------


def test_stage_prior_chat_sources_skips_symlinks_and_outside_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    outside = tmp_path / "outside_secret.md"
    outside.write_text("# TOP SECRET\n", encoding="utf-8")

    src_dir = tmp_path / ".ra" / "outputs" / "sess_sym" / "sources"
    src_dir.mkdir(parents=True)
    safe_file = src_dir / "valid_paper.md"
    safe_file.write_text("# Valid Paper\nSummary text.\n", encoding="utf-8")

    out_dir = tmp_path / "run_out"
    out_dir.mkdir(parents=True)

    symlink_link = src_dir / "escaped.md"
    try:
        symlink_link.symlink_to(outside)
    except (OSError, NotImplementedError):
        # Windows without Developer Mode / SeCreateSymbolicLinkPrivilege:
        # simulate symlink detection via Path.is_symlink for the target file.
        orig_is_symlink = Path.is_symlink
        symlink_link.write_text("# FAKE SYMLINK\n", encoding="utf-8")
        monkeypatch.setattr(
            Path,
            "is_symlink",
            lambda self: True if self.name == "escaped.md" else orig_is_symlink(self),
        )

    block = stage_prior_chat_sources(tmp_path, out_dir, "sess_sym")
    staged_dir = out_dir / "sources" / "prior_chat"
    assert (staged_dir / "valid_paper.md").is_file()
    assert not (staged_dir / "escaped.md").exists()
    assert "1 prior literature files" in block

    # Also verify safe_resolve failure skips copy even if is_symlink returns False
    out_dir2 = tmp_path / "run_out_2"
    out_dir2.mkdir(parents=True)
    bad_rel = src_dir / "traversed.md"
    bad_rel.write_text("# Traversed\n", encoding="utf-8")

    import research_assistant.pipeline.context_staging as staging_mod

    orig_safe_resolve = staging_mod.safe_resolve

    def _reject_traversed(p: Path, sandbox: Path) -> Path:
        if p.name == "traversed.md":
            raise ValueError("Path escapes sandbox")
        return orig_safe_resolve(p, sandbox)

    monkeypatch.setattr(staging_mod, "safe_resolve", _reject_traversed)
    stage_prior_chat_sources(tmp_path, out_dir2, "sess_sym")
    staged_dir2 = out_dir2 / "sources" / "prior_chat"
    assert (staged_dir2 / "valid_paper.md").is_file()
    assert not (staged_dir2 / "traversed.md").exists()


# ---------------------------------------------------------------------------
# 5. pipeline/runner.py: planner exception returns failed result cleanly
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_pipeline_handles_planner_exception_without_crashing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def boom_stage_agent(stage_name: str, prompt: str, system_prompt: str, **kw: Any) -> AgentResult:
        raise RuntimeError("planner network timeout")

    monkeypatch.setattr(pipeline_runner, "_run_stage_agent", boom_stage_agent)

    out_dir = tmp_path / "paper_out"
    frames = [
        frame
        async for frame in pipeline_runner.run_pipeline(
            "test query", "test-model", tmp_path, out_dir,
        )
    ]

    result_frames = [f for f in frames if f.get("type") == "result"]
    assert len(result_frames) == 1
    res = result_frames[0]
    assert res["status"] == "failed"
    assert "planner network timeout" in res["error"]
    assert any("planner network timeout" in e for e in res["errors"])

    store = SessionStore(out_dir)
    assert store.state.status == "failed"
    assert store.stage_status("plan") == "failed"


# ---------------------------------------------------------------------------
# 6. eval/metrics.py: expect_sections always checked against _docx_text
# ---------------------------------------------------------------------------


def test_check_thresholds_always_enforces_expect_sections_against_docx_text(
    tmp_path: Path,
) -> None:
    from docx import Document

    run_dir = tmp_path / "eval_run"
    (run_dir / "final").mkdir(parents=True)
    doc = Document()
    for heading in ("Introduction", "Methods", "Results"):
        doc.add_heading(heading, level=1)
        doc.add_paragraph("Some body text for the section.")
    doc.save(str(run_dir / "final" / "manuscript.docx"))

    # Case A: gates_report.json says passed=True (built from a smaller plan.sections)
    # — benchmark expect_sections=["Introduction", "Limitations"] must still fail!
    (run_dir / "gates_report.json").write_text(
        json.dumps({
            "passed": True,
            "results": [{"name": "document", "passed": True, "failures": []}],
        }),
        encoding="utf-8",
    )
    metrics_a = compute_metrics(run_dir)
    failures_a = check_thresholds(metrics_a, {"expect_sections": ["Introduction", "Limitations"]})
    assert failures_a == ["missing sections: Limitations"]

    # Case B: DocGate already reported "Discussion", while docx is missing both
    # "Discussion" (actually present? no, not in docx above) and "Limitations" —
    # "Discussion" must not be duplicated, while "Limitations" must still be reported.
    (run_dir / "gates_report.json").write_text(
        json.dumps({
            "passed": False,
            "results": [
                {
                    "name": "document",
                    "passed": False,
                    "failures": ["missing sections: Discussion"],
                }
            ],
        }),
        encoding="utf-8",
    )
    metrics_b = compute_metrics(run_dir)
    failures_b = check_thresholds(
        metrics_b, {"expect_sections": ["Introduction", "Discussion", "Limitations"]},
    )
    assert failures_b == [
        "missing sections: Discussion",
        "missing sections: Limitations",
        "gates_passed is False",
    ]
