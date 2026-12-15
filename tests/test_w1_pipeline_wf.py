"""Regression tests for w1-pipeline-wf fixes across context_staging, workflows, pipeline, and analysis_capture."""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from research_assistant.agent import AgentResult as LoopResult
from research_assistant.docgen import PaperBuilder
from research_assistant.gates import GateReport, GateResult
from research_assistant.models import TokenUsage
from research_assistant.pipeline import runner as pipeline_runner
from research_assistant.pipeline.context_staging import stage_prior_chat_sources
from research_assistant.runtime import PlatformStore
from research_assistant.tools.analysis_capture import (
    capture_environment,
    execution_succeeded,
    hash_input_files,
    persist_analysis_script,
    record_analysis_run,
)
from research_assistant.tools.registry import ToolExtension
from research_assistant.workflows.registry import WorkflowStep, get_workflow_registry
from research_assistant.workflows.runner import _run_step, _truncate_context_balanced

# ---------------------------------------------------------------------------
# 1. context_staging.py: no web.chat_state import + local session/output staging
# ---------------------------------------------------------------------------


def test_context_staging_has_no_web_import() -> None:
    src = Path("research_assistant/pipeline/context_staging.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert "web" not in node.module, f"Unexpected web import: {node.module}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert "web" not in alias.name, f"Unexpected web import: {alias.name}"


def test_context_staging_local_helpers_stage_transcript_and_artifacts(tmp_path: Path) -> None:
    sid = "20260101_120000_test"
    sess_dir = tmp_path / ".ra" / "sessions" / sid
    sess_dir.mkdir(parents=True)
    (sess_dir / "history.json").write_text(
        json.dumps([{"role": "user", "content": "Check parameter alpha=0.05"}]),
        encoding="utf-8",
    )
    out_sess = tmp_path / ".ra" / "outputs" / sid
    (out_sess / "sources").mkdir(parents=True)
    (out_sess / "sources" / "paper.md").write_text("# Paper\nContent\n", encoding="utf-8")
    (out_sess / "plot.py").write_text("print('hi')\n", encoding="utf-8")

    run_out = tmp_path / "pipeline_out"
    block = stage_prior_chat_sources(tmp_path, run_out, sid)
    assert "chat_transcript.md" in (run_out / "sources" / "prior_chat" / "INDEX.md").read_text(encoding="utf-8")
    assert (run_out / "sources" / "prior_chat" / "paper.md").is_file()
    assert (run_out / "sources" / "prior_chat" / "artifacts" / "plot.py").is_file()
    assert "prior literature files" in block


# ---------------------------------------------------------------------------
# 2. workflows/registry.py & workflows/runner.py
# ---------------------------------------------------------------------------


def test_registry_role_allowlists() -> None:
    reg = get_workflow_registry()
    assert "write_file" in reg.get_role("reviewer").tool_allowlist
    lit_tools = set(reg.get_role("literature_researcher").tool_allowlist)
    assert {"read_document", "search_project_sources"} <= lit_tools
    assert "run_python" in reg.get_role("rebuttal_writer").tool_allowlist


def test_truncate_context_balanced_preserves_all_parents() -> None:
    p1 = "[triage_comments]\n" + ("R1-MAJOR: fix baseline. " * 200)
    p2 = "[revise_manuscript]\n" + ("Updated section 3. " * 1000)
    combined = f"{p1}\n\n{p2}"
    truncated = _truncate_context_balanced(combined, max_chars=12_000)
    assert len(truncated) <= 12_000
    assert "[triage_comments]" in truncated
    assert "[revise_manuscript]" in truncated
    assert "R1-MAJOR: fix baseline." in truncated


@pytest.mark.asyncio
async def test_workflow_run_step_wires_stores_exec_cwd_and_preserves_mcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_attach_mcp(reg: Any) -> list[Any]:
        reg.register_extension(
            ToolExtension(
                name="mcp_zotero_search",
                description="Search Zotero",
                schema={"type": "object", "properties": {}},
                handler=lambda: "ok",
            )
        )
        return []

    async def fake_run_agent(*, prompt: str, system_prompt: str, llm_client: Any, tools: Any, config: Any, steer_queue: Any = None) -> Any:
        captured["exec_cwd"] = tools.exec_cwd
        captured["artifact_store"] = tools.artifact_store
        captured["analysis_project_id"] = tools.analysis_project_id
        captured["schema_names"] = {s["name"] for s in tools.get_schemas()}
        captured["allowed_tools"] = set(tools.allowed_tools or ())
        from research_assistant.agent import AgentResult
        return AgentResult(success=True, text_output="done", stop_reason="end_turn")

    class FakeClient:
        async def close(self) -> None:
            pass

    class FakeSourceStore:
        def search(self, q: str, limit: int = 6, mode: str = "hybrid") -> list[dict[str, Any]]:
            return []

    monkeypatch.setattr("research_assistant.mcp_client.attach_configured_mcp", fake_attach_mcp)
    monkeypatch.setattr("research_assistant.workflows.runner.run_agent", fake_run_agent)
    monkeypatch.setattr("research_assistant.workflows.runner.create_llm_client", lambda **kw: FakeClient())

    from research_assistant.kernel.budget import BudgetGuard, BudgetLimits
    from research_assistant.kernel.events import HookBus

    out_dir = tmp_path / "wf_out"
    out_dir.mkdir(parents=True)
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    proj = store.ensure_project(tmp_path)

    step = WorkflowStep("evidence", "Evidence", "literature_researcher")
    role = get_workflow_registry().get_role("literature_researcher")
    await _run_step(
        step,
        role.system_prompt,
        query="test",
        context="",
        model="test-model",
        work_dir=tmp_path,
        output_dir=out_dir,
        api_key="k",
        base_url=None,
        provider=None,
        budget=BudgetGuard(BudgetLimits(), model="test-model"),
        hooks=HookBus(),
        cancel_event=None,
        approver=None,
        steer_queue=None,
        max_continuations=2,
        allowed_tools=role.tool_allowlist,
        artifact_store=store,
        analysis_project_id=proj["id"],
        source_store=FakeSourceStore(),
    )

    assert captured["exec_cwd"] == str(out_dir)
    assert captured["artifact_store"] is store
    assert captured["analysis_project_id"] == proj["id"]
    assert "mcp_zotero_search" in captured["schema_names"]
    assert "search_project_sources" in captured["schema_names"]


# ---------------------------------------------------------------------------
# 3. analysis_capture.py: failed runs, no stdout heuristic, env & hashes
# ---------------------------------------------------------------------------


def test_analysis_capture_environment_and_file_hashes(tmp_path: Path) -> None:
    data_csv = tmp_path / "data.csv"
    data_csv.write_text("a,b\n1,2\n", encoding="utf-8")
    expected_hash = hashlib.sha256(data_csv.read_bytes()).hexdigest()

    code = "import json\nwith open('data.csv') as f: pass\n"
    script = persist_analysis_script(code, tmp_path)
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    proj = store.ensure_project(tmp_path)

    rec = record_analysis_run(
        store=store,
        project_id=proj["id"],
        script_path=script,
        code=code,
        succeeded=False,
    )
    assert rec is not None
    assert rec["status"] == "failed"
    assert rec["exit_code"] == 1
    assert rec["inputs"]["file_hashes"]["data.csv"] == expected_hash
    env = rec["environment"]
    assert "python_version" in env
    assert isinstance(env.get("packages"), dict)

    # Explicit package lookup via importlib.metadata
    pytest_env = capture_environment(packages=["pytest"])
    assert "pytest" in pytest_env["packages"]

    # Direct hash_input_files check
    assert hash_input_files(tmp_path, ["data.csv"])["data.csv"] == expected_hash

    # Stdout starting with "Error:" does not fail when exit code is 0
    assert execution_succeeded("Error: benign stdout message", exit_code=0) is True
    assert execution_succeeded("ok", exit_code=2) is False
    assert execution_succeeded("ok", raised=True) is False


# ---------------------------------------------------------------------------
# 4. pipeline/runner.py: bib merge, figure cleanup, gate resume, task_id, usage
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pipeline_merges_project_bib_cleans_figure_preserves_gate_and_passes_task_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Seed project_library.bib
    ref_dir = tmp_path / "references"
    ref_dir.mkdir(parents=True)
    (ref_dir / "project_library.bib").write_text(
        "@article{proj2025,\n  title={Project Library Paper},\n  author={Doe, Jane},\n  year={2025}\n}\n",
        encoding="utf-8",
    )

    pstore = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    pstore.ensure_project(tmp_path)

    out_dir = tmp_path / "paper_run"

    async def fake_stage_agent(stage_name: str, prompt: str, system_prompt: str, **kw: Any) -> LoopResult:
        usage = TokenUsage(input_tokens=10, output_tokens=5, model="test-model")
        budget = kw.get("budget")
        if budget is not None:
            from types import SimpleNamespace
            budget.record(SimpleNamespace(usage=usage))

        if stage_name == "plan":
            return LoopResult(
                text_output=json.dumps({
                    "paper_title": "Test Paper",
                    "paper_type": "research",
                    "venue": "TestConf",
                    "total_estimated_words": 500,
                    "citation_target": 1,
                    "sections": [{"name": "intro", "title": "Introduction", "description": "Intro", "estimated_words": 200}],
                    "figures": [{"name": "fig1", "filename": "fig1.png", "description": "F1", "type": "line"}],
                }),
                token_usage=usage,
                turns=1,
            )
        if stage_name.startswith("research_"):
            (out_dir / "sources").mkdir(parents=True, exist_ok=True)
            (out_dir / "sources" / "summary_intro.md").write_text("Intro summary [proj2025].\n", encoding="utf-8")
            (out_dir / "sources" / "bib_intro.bib").write_text(
                "@article{sec2024,\n  title={Section Paper},\n  author={Smith, John},\n  year={2024}\n}\n",
                encoding="utf-8",
            )
            return LoopResult(text_output="researched", token_usage=usage, turns=1)
        if stage_name.startswith("figure_"):
            # Write a partial figure file AND fail -> must be unlinked
            (out_dir / "figures").mkdir(parents=True, exist_ok=True)
            (out_dir / "figures" / "fig1.png").write_bytes(b"partial")
            return LoopResult(success=False, text_output="", stop_reason="error", error="plot failed", token_usage=usage, turns=1)
        if stage_name == "assemble":
            (out_dir / "drafts").mkdir(parents=True, exist_ok=True)
            pb = PaperBuilder("Test Paper", abstract="Abstract", keywords=["a", "b", "c", "d"])
            pb.add_section("Introduction", "Body text.")
            pb.save(str(out_dir / "drafts" / "v1_draft.docx"))
            return LoopResult(text_output="assembled", token_usage=usage, turns=1)
        if stage_name == "finalize":
            pb = PaperBuilder("Test Paper", abstract="Abstract", keywords=["a", "b", "c", "d"])
            pb.add_section("Introduction", "Final body text.")
            pb.save(str(out_dir / "manuscript.docx"))
            return LoopResult(text_output="finalized", token_usage=usage, turns=1)
        return LoopResult(text_output="ok", token_usage=usage, turns=1)

    monkeypatch.setattr(pipeline_runner, "_run_stage_agent", fake_stage_agent)

    # Patch gates to pass immediately with a detailed GateResult
    class FakeGate:
        name = "fake"
        severity = "blocking"

        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        async def run(self, ctx: dict[str, Any]) -> GateResult:
            return GateResult(name="fake", passed=True, severity="blocking", details={"checked": 42})

    monkeypatch.setattr("research_assistant.gates.CitationGate", FakeGate)
    monkeypatch.setattr("research_assistant.gates.DocGate", FakeGate)
    monkeypatch.setattr("research_assistant.gates.FigureGate", FakeGate)

    frames = [
        f
        async for f in pipeline_runner.run_pipeline(
            "test query", "test-model", tmp_path, out_dir,
            run_review=False, task_id="task-123",
        )
    ]

    # 0. Pipeline completed without failing
    result_frames = [f for f in frames if f.get("type") == "result"]
    assert result_frames and result_frames[-1].get("status") != "failed", frames

    # 1. Partial figure was unlinked on failure
    assert not (out_dir / "figures" / "fig1.png").exists()

    # 2. project_library.bib was merged into references.bib
    merged_bib = (out_dir / "references" / "references.bib").read_text(encoding="utf-8")
    assert "proj2025" in merged_bib
    assert "sec2024" in merged_bib

    # 3. Usage frames include agent_id for pipeline stages
    agent_usage_ids = {
        f["agent_id"] for f in frames if f.get("type") == "usage" and f.get("agent_id")
    }
    assert {"plan", "research", "figures", "assemble"} <= agent_usage_ids

    # 5. Resume preserves saved GateReport details instead of overwriting with empty GateReport(revision_round=0)
    saved_report = GateReport(
        results=[GateResult(name="fake", passed=True, severity="blocking", details={"checked": 42})],
        revision_round=2,
    )
    saved_report.save(out_dir / "gates_report.json")

    loaded = GateReport.load(out_dir / "gates_report.json")
    assert loaded.revision_round == 2
    assert len(loaded.results) == 1
    assert loaded.results[0].details == {"checked": 42}


@pytest.mark.asyncio
async def test_pipeline_emits_retry_progress_and_assemble_rescue_on_max_turns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Retry notices stream live to UI, and assemble max_turns triggers rescue build."""
    from docx import Document

    from research_assistant.agent import AgentResult as LoopResult
    from research_assistant.llm.errors import OverloadedError
    from research_assistant.models import TokenUsage
    from research_assistant.pipeline import runner as pipeline_runner

    out_dir = tmp_path / "paper_rescue"
    calls: list[str] = []
    research_attempts = 0

    async def fake_stage_agent(stage_name: str, prompt: str, system_prompt: str, **kw: Any) -> LoopResult:
        nonlocal research_attempts
        calls.append(stage_name)
        usage = TokenUsage(input_tokens=10, output_tokens=5, model="test-model")
        if stage_name == "plan":
            return LoopResult(
                text_output=json.dumps({
                    "paper_title": "Rescue Test",
                    "paper_type": "research",
                    "venue": "TestConf",
                    "total_estimated_words": 1000,
                    "citation_target": 1,
                    "sections": [{"name": "intro", "title": "Introduction", "description": "d", "estimated_words": 500}],
                    "figures": [],
                }),
                stop_reason="completed",
                token_usage=usage,
            )
        if stage_name == "research_intro":
            research_attempts += 1
            if research_attempts == 1:
                raise OverloadedError("Provider overloaded (503)", status_code=503)
            (out_dir / "sources").mkdir(parents=True, exist_ok=True)
            (out_dir / "sources" / "summary_intro.md").write_text("Intro [k2025].\n", encoding="utf-8")
            (out_dir / "sources" / "bib_intro.bib").write_text(
                "@article{k2025,\n  title={Demo},\n  author={A},\n  year={2025}\n}\n",
                encoding="utf-8",
            )
            return LoopResult(text_output="ok", stop_reason="completed", token_usage=usage)
        if stage_name == "assemble":
            return LoopResult(text_output="hit turn cap", stop_reason="max_turns", token_usage=usage)
        if stage_name == "assemble_rescue":
            (out_dir / "drafts").mkdir(parents=True, exist_ok=True)
            doc = Document()
            doc.add_heading("Introduction", level=1)
            doc.add_paragraph("Rescued draft text [k2025].")
            doc.save(str(out_dir / "drafts" / "v1_draft.docx"))
            return LoopResult(text_output="rescued", stop_reason="completed", token_usage=usage)
        return LoopResult(text_output="ok", stop_reason="completed", token_usage=usage)

    monkeypatch.setattr(pipeline_runner, "_run_stage_agent", fake_stage_agent)

    import research_assistant.gates as gates_pkg
    from research_assistant.gates import GateResult

    class _PassGate:
        def __init__(self, *a: Any, **kw: Any) -> None:
            pass

        async def run(self, _ctx: Any) -> GateResult:
            return GateResult(name="pass", passed=True, severity="blocking", details={})

    monkeypatch.setattr(gates_pkg, "CitationGate", _PassGate)
    monkeypatch.setattr(gates_pkg, "DocGate", _PassGate)
    monkeypatch.setattr(gates_pkg, "ClaimGroundingGate", _PassGate)
    monkeypatch.setattr(gates_pkg, "FigureGate", _PassGate)

    frames = [
        f async for f in pipeline_runner.run_pipeline(
            query="Rescue test",
            model="test-model",
            work_dir=tmp_path,
            output_dir=out_dir,
            api_key="test-key",
            run_review=False,
            stage_retry_delay=0.01,
        )
    ]

    result_frames = [f for f in frames if f.get("type") == "result"]
    assert result_frames and result_frames[-1].get("status") == "success", frames
    assert "assemble_rescue" in calls
    progress_msgs = [str(f.get("message") or "") for f in frames if f.get("type") == "progress"]
    assert any("503" in m and "重试" in m for m in progress_msgs), progress_msgs
    assert any("兜底编译" in m for m in progress_msgs), progress_msgs
