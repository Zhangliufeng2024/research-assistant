"""Tests for pipeline: artifacts, session store, and the state-machine runner.

The runner tests monkeypatch the sub-agent entry point so no LLM or network
is involved; the citation gate is stubbed to an all-verified report.
"""

import json
import re
from pathlib import Path

import pytest

from research_assistant.pipeline.artifacts import ArtifactStore
from research_assistant.session.store import SessionStore

# ---------------------------------------------------------------------------
# ArtifactStore
# ---------------------------------------------------------------------------

class TestArtifactStore:
    def test_register_and_valid(self, tmp_path):
        store = ArtifactStore(tmp_path)
        f = tmp_path / "plan.json"
        f.write_text('{"a": 1}')
        store.register("plan.json", f, stage="plan")
        assert store.is_valid("plan.json")

    def test_content_change_invalidates(self, tmp_path):
        store = ArtifactStore(tmp_path)
        f = tmp_path / "plan.json"
        f.write_text("v1")
        store.register("k", f, stage="plan")
        f.write_text("v2")
        assert not store.is_valid("k")

    def test_missing_file_invalid(self, tmp_path):
        store = ArtifactStore(tmp_path)
        f = tmp_path / "gone.txt"
        f.write_text("x")
        store.register("k", f, stage="s")
        f.unlink()
        assert not store.is_valid("k")

    def test_manifest_persists_across_instances(self, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("data")
        ArtifactStore(tmp_path).register("a", f, stage="s")
        again = ArtifactStore(tmp_path)
        assert again.is_valid("a")
        assert again.get("a").stage == "s"

    def test_all_valid(self, tmp_path):
        store = ArtifactStore(tmp_path)
        a, b = tmp_path / "a", tmp_path / "b"
        a.write_text("1")
        b.write_text("2")
        store.register("a", a, stage="s")
        store.register("b", b, stage="s")
        assert store.all_valid("a", "b")
        b.write_text("changed")
        assert not store.all_valid("a", "b")

    def test_manifest_replace_failure_preserves_previous_json(
            self, tmp_path, monkeypatch):
        first = tmp_path / "first.txt"
        first.write_text("one")
        store = ArtifactStore(tmp_path)
        store.register("first", first, stage="s")
        manifest = tmp_path / ".ra" / "artifacts" / "manifest.json"
        previous = manifest.read_text(encoding="utf-8")

        second = tmp_path / "second.txt"
        second.write_text("two")
        monkeypatch.setattr(
            "research_assistant.core.os.replace",
            lambda *args: (_ for _ in ()).throw(OSError("replace failed")),
        )
        with pytest.raises(OSError, match="replace failed"):
            store.register("second", second, stage="s")

        assert manifest.read_text(encoding="utf-8") == previous
        assert not list(manifest.parent.glob(".manifest.json.*.tmp"))


# ---------------------------------------------------------------------------
# SessionStore
# ---------------------------------------------------------------------------

class TestSessionStore:
    def test_create_and_reload(self, tmp_path):
        SessionStore.create(tmp_path, query="q", model="m")
        reloaded = SessionStore(tmp_path)
        assert reloaded.state.query == "q"
        assert reloaded.state.model == "m"
        assert reloaded.state.status == "running"

    def test_mark_stage_lifecycle(self, tmp_path):
        store = SessionStore.create(tmp_path, query="q", model="m")
        store.mark_stage("plan", "running")
        store.mark_stage("plan", "done", artifacts=["plan.json"])
        assert store.stage_status("plan") == "done"
        assert store.done_stages() == ["plan"]
        rec = store.state.stages["plan"]
        assert rec["finished_at"] > 0
        assert rec["artifacts"] == ["plan.json"]

    def test_events_append_and_read(self, tmp_path):
        store = SessionStore.create(tmp_path, query="q", model="m")
        store.log_event("stage_plan", {"n": 1})
        store.log_event("gates", {"passed": True})
        events = SessionStore(tmp_path).read_events()
        assert [e["kind"] for e in events] == ["stage_plan", "gates"]
        assert events[0]["data"]["n"] == 1

    def test_finish(self, tmp_path):
        store = SessionStore.create(tmp_path, query="q", model="m")
        store.finish("complete", budget.snapshot() if (budget := None) else {"cost_usd": 0.5})
        reloaded = SessionStore(tmp_path)
        assert reloaded.state.status == "complete"
        assert reloaded.state.budget["cost_usd"] == 0.5

    def test_corrupt_run_json_tolerated(self, tmp_path):
        tmp_path.mkdir(exist_ok=True)
        (tmp_path / "run.json").write_text("{not json", encoding="utf-8")
        store = SessionStore(tmp_path)
        assert store.state.status == "running"  # fresh state, no crash

    def test_save_replace_failure_preserves_previous_json(
            self, tmp_path, monkeypatch):
        store = SessionStore.create(tmp_path, query="original", model="m")
        run_file = tmp_path / "run.json"
        previous = run_file.read_text(encoding="utf-8")
        store.state.query = "changed"
        monkeypatch.setattr(
            "research_assistant.core.os.replace",
            lambda *args: (_ for _ in ()).throw(OSError("replace failed")),
        )
        with pytest.raises(OSError, match="replace failed"):
            store.save()

        assert run_file.read_text(encoding="utf-8") == previous
        assert not list(tmp_path.glob(".run.json.*.tmp"))


# ---------------------------------------------------------------------------
# Runner (sub-agents faked)
# ---------------------------------------------------------------------------

PLAN_JSON = {
    "paper_title": "Test Paper on FEM",
    "paper_type": "research_paper",
    "venue": "ASCE",
    "sections": [
        {"name": "introduction", "title": "Introduction",
         "description": "intro", "estimated_words": 100,
         "search_queries": ["fem"]},
        {"name": "methods", "title": "Methods",
         "description": "methods", "estimated_words": 100,
         "search_queries": ["fem"]},
    ],
    "figures": [],
    "total_estimated_words": 200,
    "citation_target": 4,
}


def _extract(prompt: str, pattern: str) -> str:
    m = re.search(pattern, prompt)
    return m.group(1).strip() if m else ""


def _make_minimal_png(width: int = 120, height: int = 120) -> bytes:
    import struct
    import zlib

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(
        b"\x00" + (b"\xff\x00\x00" if r % 2 == 0 else b"\x00\x00\xff") * width
        for r in range(height)
    )
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def _resolve_figure_filename(out_dir: Path, fig_name: str) -> str:
    """Resolve figure output filename from persisted plan.json when available."""
    for candidate in (out_dir / ".ra" / "artifacts" / "plan.json", out_dir / "plan.json"):
        if candidate.is_file():
            try:
                plan_data = json.loads(candidate.read_text(encoding="utf-8"))
                for fg in plan_data.get("figures", []):
                    if fg.get("name") == fig_name:
                        return str(fg.get("filename") or f"{fig_name}.png")
            except (OSError, ValueError):
                pass
    return f"{fig_name}.png"


def _make_fake_agent(calls: list, workdir_holder: dict):
    """Build a fake _run_stage_agent that creates the files each stage promises."""

    async def fake_agent(stage_name, prompt, system_prompt, *, model, work_dir,
                         api_key, base_url, provider, budget, hooks, cancel_event,
                         auto_continue=True, max_continuations=10,
                         approver=None, session_log=None, steer_queue=None,
                         write_anchor=None):
        calls.append(stage_name)
        from research_assistant.agent import AgentResult

        if write_anchor:
            out_dir = Path(write_anchor)
            workdir_holder["output_dir"] = out_dir
        else:
            out_dir = Path(workdir_holder.get("output_dir") or work_dir)

        if stage_name == "plan":
            return AgentResult(text_output=json.dumps(PLAN_JSON), stop_reason="completed")

        if stage_name.startswith("research_"):
            section_key = stage_name[len("research_"):]
            if write_anchor:
                bib = out_dir / "sources" / f"bib_{section_key}.bib"
                summary = out_dir / "sources" / f"summary_{section_key}.md"
            else:
                bib = Path(_extract(prompt, r"Write BibTeX entries to: (.+)"))
                summary = Path(_extract(prompt, r"Write a summary to: (.+)"))
            bib.parent.mkdir(parents=True, exist_ok=True)
            bib.write_text(
                "@article{real2024, author={A}, title={Real Paper},\n"
                " journal={J}, year={2024}}\n"
            )
            summary.write_text(f"Summary for {stage_name}\nkey findings here")
            return AgentResult(stop_reason="completed")

        if stage_name.startswith("figure_"):
            fig_name = stage_name[len("figure_"):]
            if write_anchor:
                out = out_dir / "figures" / _resolve_figure_filename(out_dir, fig_name)
            else:
                out = Path(_extract(prompt, r"The output file MUST be exactly ([^;]+);"))
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(_make_minimal_png())
            return AgentResult(stop_reason="completed")

        if stage_name == "assemble":
            if write_anchor:
                docx = out_dir / "drafts" / "v1_draft.docx"
                bib_file = out_dir / "references" / "references.bib"
            else:
                docx = Path(_extract(prompt, r"Then create the \.docx at: (.+)"))
                bib_file = Path(_extract(prompt, r"ONE file: (.+)"))
            docx.parent.mkdir(parents=True, exist_ok=True)
            from docx import Document
            doc = Document()
            for s in PLAN_JSON["sections"]:
                doc.add_heading(s["title"], level=1)
                doc.add_paragraph(" ".join(["data"] * 150) + " [1].")
            doc.add_heading("References", level=1)
            doc.add_paragraph("[1] A, Real Paper, J, 2024.")
            doc.save(str(docx))
            # merge bib as the real agent would
            bib_file.parent.mkdir(parents=True, exist_ok=True)
            if not bib_file.exists():
                srcs = sorted(bib_file.parent.parent.glob("sources/bib_*.bib"))
                bib_file.write_text("\n".join(
                    p.read_text(encoding="utf-8") for p in srcs))
            return AgentResult(stop_reason="completed")

        if stage_name.startswith("revision_"):
            raise AssertionError("gates should pass; revision must not run")

        if stage_name == "review":
            review_dir = out_dir if write_anchor else Path(_extract(prompt, r"Write (.+)/PEER_REVIEW\.md"))
            (review_dir / "PEER_REVIEW.md").write_text("# review")
            (review_dir / "SUMMARY.md").write_text("# summary")
            return AgentResult(stop_reason="completed")

        raise AssertionError(f"unexpected stage {stage_name}")

    return fake_agent


@pytest.fixture
def gate_stub(monkeypatch):
    """CitationGate that always passes without network."""
    import research_assistant.gates as gates_pkg
    from research_assistant.gates import GateResult

    class StubCitationGate(gates_pkg.CitationGate):
        async def run(self, context):
            return GateResult(name="citations", passed=True,
                              details={"stubbed": True})

    monkeypatch.setattr(gates_pkg, "CitationGate", StubCitationGate)


async def _collect(agen):
    outs = []
    async for u in agen:
        outs.append(u)
    return outs


@pytest.mark.asyncio
async def test_full_pipeline_happy_path(tmp_path, monkeypatch, gate_stub):
    calls: list = []
    monkeypatch.setattr(
        "research_assistant.pipeline.runner._run_stage_agent",
        _make_fake_agent(calls, {}),
    )
    from research_assistant.pipeline.runner import run_pipeline

    out_dir = tmp_path / "writing_outputs" / "run1"
    updates = await _collect(run_pipeline(
        query="write a fem paper", model="test-model",
        work_dir=tmp_path, output_dir=out_dir,
    ))

    types = [u.get("type") for u in updates]
    assert "result" in types
    final = next(u for u in updates if u["type"] == "result")
    assert final["status"] == "success"
    assert (out_dir / "final" / "manuscript.docx").exists()
    assert (out_dir / "gates_report.json").exists()

    session = SessionStore(out_dir)
    assert session.state.status == "complete"
    assert session.stage_status("assemble") == "done"
    kinds = [e["kind"] for e in session.read_events()]
    assert "run_end" in kinds

    report = json.loads((out_dir / "gates_report.json").read_text(encoding="utf-8"))
    assert report["passed"] is True
    assert "revision_1" not in calls


@pytest.mark.asyncio
async def test_blocking_gate_failure_does_not_publish_final(
        tmp_path, monkeypatch, gate_stub):
    """Exhausted blocking gates must leave only drafts, never a final file."""
    import research_assistant.gates as gates_pkg
    from research_assistant.agent import AgentResult
    from research_assistant.gates import GateResult

    calls: list = []
    base_agent = _make_fake_agent(calls, {})

    async def fake_agent(stage_name, prompt, system_prompt, **kwargs):
        if stage_name.startswith("revision_"):
            calls.append(stage_name)
            return AgentResult(stop_reason="completed")
        return await base_agent(stage_name, prompt, system_prompt, **kwargs)

    class FailingDocGate(gates_pkg.DocGate):
        async def run(self, context):
            return GateResult(
                name="document", passed=False,
                failures=["document remains incomplete"],
            )

    monkeypatch.setattr(
        "research_assistant.pipeline.runner._run_stage_agent", fake_agent,
    )
    monkeypatch.setattr(gates_pkg, "DocGate", FailingDocGate)

    from research_assistant.pipeline.runner import run_pipeline

    out_dir = tmp_path / "run"
    stale_final = out_dir / "final" / "manuscript.docx"
    stale_final.parent.mkdir(parents=True)
    stale_final.write_bytes(b"stale")

    updates = await _collect(run_pipeline(
        "q", "m", tmp_path, out_dir, max_revision_rounds=1,
    ))

    result = next(u for u in updates if u.get("type") == "result")
    assert result["status"] == "failed"
    assert result["compilation_success"] is False
    assert "[document] document remains incomplete" in result["errors"]
    assert not stale_final.exists()
    assert (out_dir / "drafts" / "v1_draft.docx").exists()
    assert "review" not in calls

    session = SessionStore(out_dir)
    assert session.state.status == "failed"
    assert session.stage_status("gates") == "failed"


@pytest.mark.asyncio
async def test_pipeline_resume_skips_completed_stages(tmp_path, monkeypatch, gate_stub):
    calls: list = []
    monkeypatch.setattr(
        "research_assistant.pipeline.runner._run_stage_agent",
        _make_fake_agent(calls, {}),
    )
    from research_assistant.pipeline.runner import run_pipeline

    out_dir = tmp_path / "run"
    await _collect(run_pipeline("q", "m", tmp_path, out_dir))
    first_run_calls = list(calls)
    assert any(c.startswith("research_") for c in first_run_calls)

    # Simulate crash after assembly: wipe drafts + final but keep artifacts.
    import shutil
    shutil.rmtree(out_dir / "drafts")
    shutil.rmtree(out_dir / "final")

    calls.clear()
    await _collect(run_pipeline("q", "m", tmp_path, out_dir))

    # Research/figure/plan stages must NOT rerun — artifacts were valid.
    assert not any(c.startswith("research_") for c in calls)
    assert not any(c.startswith("figure_") for c in calls)
    assert "plan" not in calls
    assert "assemble" in calls  # its artifact was deleted -> must regenerate
    assert (out_dir / "final" / "manuscript.docx").exists()


@pytest.mark.asyncio
async def test_pipeline_cancel_before_start(tmp_path, monkeypatch, gate_stub):
    import asyncio
    cancel = asyncio.Event()
    cancel.set()
    calls: list = []
    monkeypatch.setattr(
        "research_assistant.pipeline.runner._run_stage_agent",
        _make_fake_agent(calls, {}),
    )
    from research_assistant.pipeline.runner import run_pipeline

    out_dir = tmp_path / "run"
    await _collect(run_pipeline(
        "q", "m", tmp_path, out_dir, cancel_event=cancel,
    ))
    assert calls == []
    session = SessionStore(out_dir)
    assert session.state.status == "cancelled"


@pytest.mark.asyncio
async def test_pipeline_records_budget_snapshot(tmp_path, monkeypatch, gate_stub):
    from research_assistant.kernel.budget import BudgetLimits
    calls: list = []
    monkeypatch.setattr(
        "research_assistant.pipeline.runner._run_stage_agent",
        _make_fake_agent(calls, {}),
    )
    from research_assistant.pipeline.runner import run_pipeline

    out_dir = tmp_path / "run"
    await _collect(run_pipeline(
        "q", "claude-sonnet-5", tmp_path, out_dir,
        budget_limits=BudgetLimits(max_turns=100),
    ))
    state = SessionStore(out_dir).state
    assert state.budget["model"] == "claude-sonnet-5"
    assert state.budget["limits"]["max_turns"] == 100


# ---------------------------------------------------------------------------
# R12 P1：执行契约注入（阶段子代理 system_prompt 收口处）
# ---------------------------------------------------------------------------

class TestStageContractInjection:
    async def test_stage_system_prompt_carries_frozen_contract(self, monkeypatch):
        import sys

        from research_assistant.pipeline import runner

        captured: dict = {}

        async def fake_run_agent(**kwargs):
            captured["system_prompt"] = kwargs["system_prompt"]
            return object()  # runner 原样返回，占位即可

        class _FakeClient:
            async def close(self):
                pass

        monkeypatch.setattr(runner, "run_agent", fake_run_agent)
        monkeypatch.setattr(runner, "create_llm_client", lambda **kw: _FakeClient())
        monkeypatch.setattr(sys, "frozen", True, raising=False)

        await runner._run_stage_agent(
            "plan",
            "do the plan",
            "BASE STAGE PROMPT",
            model="m",
            work_dir=Path("."),
            api_key=None,
            base_url=None,
            provider=None,
            budget=None,
            hooks=None,
            cancel_event=None,
        )
        # 原阶段提示词保留在前，契约追加在后
        assert captured["system_prompt"].startswith("BASE STAGE PROMPT")
        assert "run_script" in captured["system_prompt"]
        assert "sys.executable" in captured["system_prompt"]


# ---------------------------------------------------------------------------
# R12 P2/B1：SessionState.outputs_dir 字段（chat 模式产物目录落盘）
# ---------------------------------------------------------------------------

class TestSessionStateOutputsDir:
    def test_field_roundtrip(self, tmp_path):
        store = SessionStore.create(tmp_path / "run", "q", "m")
        store.state.outputs_dir = "outputs/20260823_100000_demo"
        store.save()
        reloaded = SessionStore(tmp_path / "run")
        assert reloaded.state.outputs_dir == "outputs/20260823_100000_demo"

    def test_old_run_json_without_field_loads(self, tmp_path):
        run_dir = tmp_path / "run"
        run_dir.mkdir()
        (run_dir / "run.json").write_text(json.dumps({
            "schema_version": 1, "session_id": "run", "query": "q",
            "model": "m", "mode": "chat", "status": "complete",
        }), encoding="utf-8")
        assert SessionStore(run_dir).state.outputs_dir == ""


# ---------------------------------------------------------------------------
# R12 P2/B5：任务侧写入归巢——write_anchor=paper 目录，exec_cwd 语义不变
# ---------------------------------------------------------------------------


class TestStageWriteAnchor:
    async def _run_stage(self, monkeypatch, tmp_path, **extra):
        from research_assistant.pipeline import runner

        captured: dict = {}

        async def fake_run_agent(**kwargs):
            captured["tools"] = kwargs["tools"]
            return object()

        class _FakeClient:
            async def close(self):
                pass

        monkeypatch.setattr(runner, "run_agent", fake_run_agent)
        monkeypatch.setattr(runner, "create_llm_client", lambda **kw: _FakeClient())

        await runner._run_stage_agent(
            "plan", "p", "sp", model="m",
            work_dir=tmp_path, api_key=None, base_url=None, provider=None,
            budget=None, hooks=None, cancel_event=None, **extra)
        return captured

    async def test_write_anchor_threads_paper_dir(self, monkeypatch, tmp_path):
        paper_dir = tmp_path / "writing_outputs" / "20260823_paper"
        tools = (await self._run_stage(
            monkeypatch, tmp_path, write_anchor=str(paper_dir)))["tools"]
        # 相对写入与命令执行统一归巢论文目录（避免临时脚本/缓存散落工作区根）。
        assert tools.write_anchor == str(paper_dir)
        assert tools.exec_cwd == str(paper_dir)

    async def test_default_keeps_legacy_no_anchor(self, monkeypatch, tmp_path):
        tools = (await self._run_stage(monkeypatch, tmp_path))["tools"]
        assert tools.write_anchor is None

    async def test_run_pipeline_anchors_all_stages_to_output_dir(
            self, tmp_path, monkeypatch, gate_stub):
        """端到端：流水线每个阶段的 write_anchor 都指向论文输出目录。"""
        calls: list = []
        anchors: list = []
        inner = _make_fake_agent(calls, {})

        async def spy(stage_name, prompt, system_prompt, *, write_anchor=None, **kw):
            anchors.append(write_anchor)
            return await inner(stage_name, prompt, system_prompt, write_anchor=write_anchor, **kw)

        monkeypatch.setattr(
            "research_assistant.pipeline.runner._run_stage_agent", spy)
        from research_assistant.pipeline.runner import run_pipeline

        out_dir = tmp_path / "writing_outputs" / "run1"
        await _collect(run_pipeline(
            query="write a fem paper", model="test-model",
            work_dir=tmp_path, output_dir=out_dir,
        ))

        assert calls  # 各阶段确实运行
        assert set(anchors) == {str(out_dir)}


@pytest.mark.asyncio
async def test_pipeline_plan_failure_emits_failed_result_and_hub_marks_failed(tmp_path, monkeypatch):
    from research_assistant.pipeline.runner import run_pipeline
    from research_assistant.runtime import BackgroundTaskHub, PlatformStore

    async def fail_stage(stage_name, prompt, system_prompt, **kw):
        from research_assistant.agent import AgentResult
        return AgentResult(success=False, error="planner exploded")

    monkeypatch.setattr("research_assistant.pipeline.runner._run_stage_agent", fail_stage)
    out_dir = tmp_path / "writing_outputs" / "fail_plan"
    frames = await _collect(run_pipeline(
        query="bad plan", model="m", work_dir=tmp_path, output_dir=out_dir,
    ))
    assert any(f.get("type") == "result" and f.get("status") == "failed" for f in frames)

    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    proj = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)
    handle = hub.start(
        project_id=proj["id"],
        query="bad plan",
        mode="pipeline",
        runner_factory=lambda _h: run_pipeline(
            query="bad plan", model="m", work_dir=tmp_path, output_dir=tmp_path / "writing_outputs" / "fail_plan_2",
        ),
        output_dir=str(tmp_path / "writing_outputs" / "fail_plan_2"),
    )
    assert handle.task is not None
    await handle.task
    assert handle.status == "failed"
    assert store.get_task(handle.task_id)["status"] == "failed"


def test_stage_max_turns_and_browser_filtering(tmp_path, monkeypatch):
    import importlib.util

    from research_assistant.pipeline import runner

    assert runner._stage_max_turns("plan") == 15
    assert runner._stage_max_turns("research_intro") == 24
    assert runner._stage_max_turns("figure_fig1") == 20
    assert runner._stage_max_turns("assemble") == 45
    assert runner._stage_max_turns("review") == 10
    assert runner._stage_write_reminder_turn("research_intro") == 8
    assert runner._stage_write_reminder_turn("figure_fig1") == 7
    assert runner._stage_write_reminder_turn("assemble") == 6
    assert runner._stage_write_reminder_turn("plan") is None
    assert "add_references_from_bibtex" in runner._ASSEMBLE_PROMPT
    assert "add_table" in runner._ASSEMBLE_PROMPT

    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None if name == "playwright" else object())
    tools = runner._tools_for(tmp_path, str(tmp_path))
    names = {s["name"] for s in tools.get_schemas()}
    assert "browser" not in names
    assert "read_file" in names


@pytest.mark.asyncio
async def test_phase2_preserves_valid_deliverables_on_max_turns_and_rejects_cancelled(tmp_path):
    from types import SimpleNamespace

    from research_assistant.agent import AgentResult
    from research_assistant.kernel.budget import BudgetGuard
    from research_assistant.pipeline.artifacts import ArtifactStore
    from research_assistant.pipeline.stages import run_research_figures_stage
    from research_assistant.session.store import SessionStore

    def _make_ctx(name: str, stop_reason: str, write_files: bool):
        out_dir = tmp_path / name
        sources_dir = out_dir / "sources"
        figures_dir = out_dir / "figures"
        sources_dir.mkdir(parents=True, exist_ok=True)
        figures_dir.mkdir(parents=True, exist_ok=True)
        store = ArtifactStore(out_dir)
        session = SessionStore.create(out_dir, query="q", model="m", mode="pipeline")
        plan = SimpleNamespace(
            paper_title="Test Paper",
            venue="Journal",
            sections=[SimpleNamespace(name="intro", title="Intro", description="desc", search_queries=["q1"])],
            figures=[SimpleNamespace(name="fig1", filename="fig1.png", type="matplotlib", description="fig")],
        )

        async def _fake_stage(stage_name, prompt, system_prompt, **kw):
            if write_files:
                if stage_name.startswith("research_"):
                    (sources_dir / "summary_intro.md").write_text("# Intro\n" + "x" * 80, encoding="utf-8")
                    (sources_dir / "bib_intro.bib").write_text("@article{k1,\n  title={T}\n}\n", encoding="utf-8")
                elif stage_name.startswith("figure_"):
                    (figures_dir / "fig1.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
            return SimpleNamespace(
                text_output="done",
                stop_reason=stop_reason,
                success=(stop_reason == "completed"),
                error=None,
                duration_seconds=0.1,
            )

        return out_dir, sources_dir, figures_dir, store, session, plan, _fake_stage

    # 1. max_turns / max_continuations with valid files -> preserved & registered
    out_dir, sources_dir, figures_dir, store, session, plan, fake_stage = _make_ctx(
        "ok_on_cap", "max_turns", True,
    )
    out_state = {}
    frames = [
        f async for f in run_research_figures_stage(
            plan=plan, work_dir=tmp_path, sources_dir=sources_dir, figures_dir=figures_dir,
            store=store, session=session, budget=BudgetGuard(model="m"),
            max_parallel_sections=2, max_parallel_figures=2,
            run_stage_fn=fake_stage, cancelled_fn=lambda: False,
            idea_block="", retrieval_text="", data_text="", analysis_block="",
            instructions_for=lambda _: "",
            phase2_tasks=[], out_state=out_state,
        )
    ]
    assert out_state["cancelled"] is False
    assert (sources_dir / "summary_intro.md").is_file()
    assert (sources_dir / "bib_intro.bib").is_file()
    assert (figures_dir / "fig1.png").is_file()
    assert store.is_valid("summary_intro")
    assert store.is_valid("bib_intro")
    assert store.is_valid("figure_fig1.png")
    assert any("saved before max_turns" in str(f.get("content", "")) for f in frames)

    # 2. budget_exceeded / cancelled -> rejected & cleaned up
    _, sources_dir2, figures_dir2, store2, session2, plan2, fake_stage2 = _make_ctx(
        "reject_budget", "budget_exceeded", True,
    )
    out_state2 = {}
    _ = [
        f async for f in run_research_figures_stage(
            plan=plan2, work_dir=tmp_path, sources_dir=sources_dir2, figures_dir=figures_dir2,
            store=store2, session=session2, budget=BudgetGuard(model="m"),
            max_parallel_sections=2, max_parallel_figures=2,
            run_stage_fn=fake_stage2, cancelled_fn=lambda: False,
            idea_block="", retrieval_text="", data_text="", analysis_block="",
            instructions_for=lambda _: "",
            phase2_tasks=[], out_state=out_state2,
        )
    ]
    assert not (sources_dir2 / "summary_intro.md").exists()
    assert not (figures_dir2 / "fig1.png").exists()

    # 3. max_turns without files -> reports max_turns clearly
    _, sources_dir3, figures_dir3, store3, session3, plan3, fake_stage3 = _make_ctx(
        "missing_on_cap", "max_turns", False,
    )
    frames3 = [
        f async for f in run_research_figures_stage(
            plan=plan3, work_dir=tmp_path, sources_dir=sources_dir3, figures_dir=figures_dir3,
            store=store3, session=session3, budget=BudgetGuard(model="m"),
            max_parallel_sections=2, max_parallel_figures=2,
            run_stage_fn=fake_stage3, cancelled_fn=lambda: False,
            idea_block="", retrieval_text="", data_text="", analysis_block="",
            instructions_for=lambda _: "",
            phase2_tasks=[], out_state={},
        )
    ]
    assert any("max_turns (files missing)" in str(f.get("content", "")) for f in frames3)


@pytest.mark.asyncio
async def test_phase3_preflight_aborts_when_zero_summaries_produced(tmp_path, monkeypatch, gate_stub):
    from research_assistant.agent import AgentResult
    from research_assistant.pipeline.runner import run_pipeline

    calls: list = []

    async def fake_agent(stage_name, prompt, system_prompt, **kwargs):
        calls.append(stage_name)
        if stage_name == "plan":
            return AgentResult(text_output=json.dumps(PLAN_JSON), stop_reason="completed")
        if stage_name.startswith("research_"):
            return AgentResult(success=False, stop_reason="budget_exceeded", error="budget exceeded")
        raise AssertionError(f"stage {stage_name} should not run after 0 summaries")

    monkeypatch.setattr("research_assistant.pipeline.runner._run_stage_agent", fake_agent)

    out_dir = tmp_path / "writing_outputs" / "abort_run"
    updates = await _collect(run_pipeline(
        query="write a fem paper", model="test-model",
        work_dir=tmp_path, output_dir=out_dir,
    ))
    result = next(u for u in updates if u.get("type") == "result")
    assert result["status"] == "failed"
    assert "0/2 section summaries" in result["error"]
    assert "assemble" not in calls
    session = SessionStore(out_dir)
    assert session.state.status == "failed"
    assert session.stage_status("assemble") == "failed"


class TestArtifactInvalidation:
    def test_backwards_compatible_manifest_without_new_fields(self, tmp_path):
        f = tmp_path / "plan.json"
        f.write_text('{"a": 1}', encoding="utf-8")
        from research_assistant.pipeline.artifacts import sha256_of
        manifest = tmp_path / ".ra" / "artifacts" / "manifest.json"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps({
            "artifacts": [
                {"key": "plan.json", "path": str(f), "sha256": sha256_of(f), "stage": "plan", "created_at": 1.0},
            ],
        }), encoding="utf-8")
        store = ArtifactStore(tmp_path)
        entry = store.get("plan.json")
        assert entry is not None
        assert entry.inputs_hash == ""
        assert entry.depends_on == []
        assert store.is_valid("plan.json")

    def _seed_full_artifacts(self, tmp_path: Path) -> ArtifactStore:
        store = ArtifactStore(tmp_path)
        for sub in ("sources", "figures", "drafts", "references", "final", ".ra/artifacts"):
            (tmp_path / sub).mkdir(parents=True, exist_ok=True)
        plan_p = tmp_path / ".ra" / "artifacts" / "plan.json"
        plan_p.write_text("{}", encoding="utf-8")
        store.register("plan.json", plan_p, stage="plan")

        for sec in ("intro", "contact_ndt"):
            sp = tmp_path / "sources" / f"summary_{sec}.md"
            bp = tmp_path / "sources" / f"bib_{sec}.bib"
            sp.write_text(f"summary {sec}", encoding="utf-8")
            bp.write_text(f"@article{{{sec}2024}}", encoding="utf-8")
            store.register(f"summary_{sec}", sp, stage="research")
            store.register(f"bib_{sec}", bp, stage="research")

        for fname in ("fig01_overview.png", "fig02_mesh.png"):
            fp = tmp_path / "figures" / fname
            fp.write_bytes(b"png")
            store.register(f"figure_{fname}", fp, stage="figures")

        draft1 = tmp_path / "drafts" / "v1_draft.docx"
        draft2 = tmp_path / "drafts" / "v2_draft.docx"
        ref_bib = tmp_path / "references" / "references.bib"
        draft1.write_bytes(b"docx1")
        draft2.write_bytes(b"docx2")
        ref_bib.write_text("bib", encoding="utf-8")
        store.register("draft_docx", draft1, stage="assemble")
        store.register("references_bib", ref_bib, stage="assemble")

        gates_p = tmp_path / "gates_report.json"
        gates_p.write_text('{"passed": true}', encoding="utf-8")
        store.register("gates_report.json", gates_p, stage="gates")

        final_p = tmp_path / "final" / "manuscript.docx"
        final_p.write_bytes(b"final")
        store.register("manuscript.docx", final_p, stage="finalize")
        (tmp_path / "PEER_REVIEW.md").write_text("# review", encoding="utf-8")
        (tmp_path / "SUMMARY.md").write_text("# summary", encoding="utf-8")
        return store

    def test_invalidate_from_stage_aliases_and_downstream_files(self, tmp_path):
        store = self._seed_full_artifacts(tmp_path)
        removed = store.invalidate_from_stage("writing")  # alias for assemble
        assert set(removed) == {"draft_docx", "references_bib", "gates_report.json", "manuscript.docx"}
        assert not (tmp_path / "drafts" / "v1_draft.docx").exists()
        assert not (tmp_path / "drafts" / "v2_draft.docx").exists()
        assert not (tmp_path / "references" / "references.bib").exists()
        assert not (tmp_path / "gates_report.json").exists()
        assert not (tmp_path / "final" / "manuscript.docx").exists()
        assert not (tmp_path / "PEER_REVIEW.md").exists()
        assert not (tmp_path / "SUMMARY.md").exists()

        reloaded = ArtifactStore(tmp_path)
        assert reloaded.is_valid("plan.json")
        assert reloaded.is_valid("summary_intro")
        assert reloaded.is_valid("figure_fig01_overview.png")
        assert reloaded.get("draft_docx") is None

        with pytest.raises(ValueError, match="Unknown pipeline stage"):
            store.invalidate_from_stage("nonexistent_stage")

    def test_invalidate_scoped_figure_target_keeps_siblings_intact(self, tmp_path):
        store = self._seed_full_artifacts(tmp_path)
        removed = store.invalidate_from_stage("research_figures", targets=["figure_fig02"])
        assert "figure_fig02_mesh.png" in removed
        assert "draft_docx" in removed
        assert "references_bib" in removed
        assert "gates_report.json" in removed
        assert "manuscript.docx" in removed
        assert "figure_fig01_overview.png" not in removed
        assert "summary_intro" not in removed
        assert "summary_contact_ndt" not in removed

        assert not (tmp_path / "figures" / "fig02_mesh.png").exists()
        assert (tmp_path / "figures" / "fig01_overview.png").exists()
        assert (tmp_path / "sources" / "summary_contact_ndt.md").exists()
        assert not (tmp_path / "drafts" / "v1_draft.docx").exists()
        assert not (tmp_path / "final" / "manuscript.docx").exists()

    def test_invalidate_scoped_section_target_and_remove_files_false(self, tmp_path):
        store = self._seed_full_artifacts(tmp_path)
        removed = store.invalidate_from_stage(
            "research", targets=["research_contact_ndt"], remove_files=False,
        )
        assert {"summary_contact_ndt", "bib_contact_ndt", "draft_docx", "references_bib"}.issubset(set(removed))
        assert "summary_intro" not in removed
        assert "figure_fig01_overview.png" not in removed
        # remove_files=False leaves files untouched on disk
        assert (tmp_path / "sources" / "summary_contact_ndt.md").exists()
        assert (tmp_path / "drafts" / "v1_draft.docx").exists()
        reloaded = ArtifactStore(tmp_path)
        assert reloaded.get("summary_contact_ndt") is None
        assert reloaded.is_valid("summary_intro")


@pytest.mark.asyncio
async def test_pipeline_single_target_figure_and_section_rerun(tmp_path, monkeypatch, gate_stub):
    from research_assistant.agent import AgentResult
    from research_assistant.pipeline.runner import run_pipeline

    custom_plan = {
        "paper_title": "NDT Paper",
        "paper_type": "research_paper",
        "venue": "NDT&E",
        "sections": [
            {"name": "intro", "title": "Introduction", "description": "intro", "estimated_words": 100, "search_queries": ["ndt"]},
            {"name": "contact_ndt", "title": "Contact NDT", "description": "ndt", "estimated_words": 100, "search_queries": ["contact ndt"]},
        ],
        "figures": [
            {"name": "fig01", "description": "overview", "type": "diagram", "filename": "fig01_overview.png"},
            {"name": "fig02", "description": "mesh", "type": "plot", "filename": "fig02_mesh.png"},
        ],
        "total_estimated_words": 200,
        "citation_target": 2,
    }
    calls: list[str] = []
    prompts: dict[str, str] = {}

    async def fake_agent(stage_name, prompt, system_prompt, **kwargs):
        calls.append(stage_name)
        prompts[stage_name] = prompt
        if stage_name == "plan":
            return AgentResult(text_output=json.dumps(custom_plan), stop_reason="completed")
        if stage_name.startswith("research_"):
            bib = Path(_extract(prompt, r"Write BibTeX entries to: (.+)"))
            summary = Path(_extract(prompt, r"Write a summary to: (.+)"))
            bib.parent.mkdir(parents=True, exist_ok=True)
            bib.write_text("@article{real2024, author={A}, title={Real}, journal={J}, year={2024}}\n")
            summary.write_text(f"Summary for {stage_name}")
            return AgentResult(stop_reason="completed")
        if stage_name.startswith("figure_"):
            out = Path(_extract(prompt, r"The output file MUST be exactly ([^;]+);"))
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(_make_minimal_png())
            return AgentResult(stop_reason="completed")
        if stage_name == "assemble":
            docx = Path(_extract(prompt, r"Then create the \.docx at: (.+)"))
            docx.parent.mkdir(parents=True, exist_ok=True)
            from docx import Document
            doc = Document()
            for s in custom_plan["sections"]:
                doc.add_heading(s["title"], level=1)
                doc.add_paragraph(" ".join(["data"] * 150) + " [1].")
            doc.add_heading("References", level=1)
            doc.add_paragraph("[1] A, Real Paper, J, 2024.")
            doc.save(str(docx))
            bib_file = Path(_extract(prompt, r"ONE file: (.+)"))
            bib_file.parent.mkdir(parents=True, exist_ok=True)
            bib_file.write_text("@article{real2024, author={A}, title={Real}, journal={J}, year={2024}}\n")
            return AgentResult(stop_reason="completed")
        if stage_name == "review":
            out_dir = Path(_extract(prompt, r"Write (.+)/PEER_REVIEW\.md"))
            (out_dir / "PEER_REVIEW.md").write_text("# review")
            (out_dir / "SUMMARY.md").write_text("# summary")
            return AgentResult(stop_reason="completed")
        raise AssertionError(f"unexpected stage {stage_name}")

    monkeypatch.setattr("research_assistant.pipeline.runner._run_stage_agent", fake_agent)

    out_dir = tmp_path / "writing_outputs" / "rerun_test"
    await _collect(run_pipeline("write ndt paper", "test-model", tmp_path, out_dir))
    assert set(calls) >= {"plan", "research_intro", "research_contact_ndt", "figure_fig01", "figure_fig02", "assemble", "review"}

    # Single-figure rerun with stage_instructions
    calls.clear()
    prompts.clear()
    updates = await _collect(run_pipeline(
        "write ndt paper", "test-model", tmp_path, out_dir,
        start_from_stage="research_figures",
        rerun_targets=["figure_fig02"],
        stage_instructions={"figure_fig02": "Use viridis palette and larger axis labels"},
    ))
    assert calls == ["figure_fig02", "assemble", "review"]
    assert "## User Revision Instructions (MUST FOLLOW)\nUse viridis palette and larger axis labels" in prompts["figure_fig02"]
    assert "User Revision Instructions" not in prompts["assemble"]
    assert any("[rerun] Invalidated from stage 'research_figures'" in str(u.get("message", "")) for u in updates)
    events = SessionStore(out_dir).read_events()
    inv = [e for e in events if e["kind"] == "stage_invalidated"]
    assert inv and inv[-1]["data"]["stage"] == "research_figures"
    assert "figure_fig02_mesh.png" in inv[-1]["data"]["keys"]

    # Single-section rerun with global string stage_instructions
    calls.clear()
    prompts.clear()
    await _collect(run_pipeline(
        "write ndt paper", "test-model", tmp_path, out_dir,
        start_from_stage="research",
        rerun_targets=["contact_ndt"],
        stage_instructions="Cite ISO 16810 standard",
    ))
    assert calls == ["research_contact_ndt", "assemble", "review"]
    assert "## User Revision Instructions (MUST FOLLOW)\nCite ISO 16810 standard" in prompts["research_contact_ndt"]
    assert "## User Revision Instructions (MUST FOLLOW)\nCite ISO 16810 standard" in prompts["assemble"]


@pytest.mark.asyncio
async def test_pipeline_stage_instructions_on_plan_and_revision(tmp_path, monkeypatch, gate_stub):
    import research_assistant.gates as gates_pkg
    from research_assistant.agent import AgentResult
    from research_assistant.gates import GateResult
    from research_assistant.pipeline.runner import _format_stage_instructions, run_pipeline

    assert _format_stage_instructions(None, "plan") == ""
    assert _format_stage_instructions("Go", "plan") == "\n\n## User Revision Instructions (MUST FOLLOW)\nGo"
    assert _format_stage_instructions({"research": "Deepen"}, "research_intro").endswith("Deepen")
    assert _format_stage_instructions({"research": "Deepen"}, "assemble") == ""

    gate_calls = {"n": 0}

    class FlakyDocGate(gates_pkg.DocGate):
        async def run(self, context):
            gate_calls["n"] += 1
            if gate_calls["n"] == 1:
                return GateResult(name="document", passed=False, failures=["missing table 1"])
            return GateResult(name="document", passed=True)

    monkeypatch.setattr(gates_pkg, "DocGate", FlakyDocGate)

    prompts: dict[str, str] = {}
    base_agent = _make_fake_agent([], {})

    async def fake_agent(stage_name, prompt, system_prompt, **kwargs):
        prompts[stage_name] = prompt
        if stage_name.startswith("revision_"):
            return AgentResult(stop_reason="completed")
        return await base_agent(stage_name, prompt, system_prompt, **kwargs)

    monkeypatch.setattr("research_assistant.pipeline.runner._run_stage_agent", fake_agent)

    out_dir = tmp_path / "writing_outputs" / "inst_run"
    await _collect(run_pipeline(
        "write fem paper", "test-model", tmp_path, out_dir,
        stage_instructions={
            "plan": "Include validation section",
            "revision": "Fix table 1 caption formatting",
        },
    ))
    assert "## User Revision Instructions (MUST FOLLOW)\nInclude validation section" in prompts["plan"]
    assert "## User Revision Instructions (MUST FOLLOW)\nFix table 1 caption formatting" in prompts["revision_1"]


@pytest.mark.asyncio
async def test_pipeline_filters_abstract_sections_and_injects_coherence(tmp_path, monkeypatch, gate_stub):
    from research_assistant.agent import AgentResult
    from research_assistant.pipeline.plan import _parse_plan
    from research_assistant.pipeline.runner import _check_section_coherence, run_pipeline

    plan_with_abstract = {
        "paper_title": "Coherence Paper",
        "paper_type": "research_paper",
        "venue": "J. Struct",
        "sections": [
            {"name": "abstract", "title": "Abstract", "description": "dup abstract", "estimated_words": 200, "search_queries": ["abs"]},
            {"name": "abstract_assembly", "title": "Abstract Assembly", "description": "dup", "estimated_words": 150, "search_queries": ["abs"]},
            {"name": "intro", "title": "Introduction", "description": "intro", "estimated_words": 300, "search_queries": ["q1"]},
        ],
        "figures": [{"name": "fig1", "description": "arch", "type": "schematic", "filename": "fig1.png"}],
        "total_estimated_words": 300,
        "citation_target": 2,
    }
    calls: list[str] = []
    prompts: dict[str, str] = {}

    async def fake_agent(stage_name, prompt, system_prompt, **kwargs):
        calls.append(stage_name)
        prompts[stage_name] = prompt
        if stage_name == "plan":
            return AgentResult(text_output=json.dumps(plan_with_abstract), stop_reason="completed")
        if stage_name.startswith("research_"):
            bib = Path(_extract(prompt, r"Write BibTeX entries to: (.+)"))
            summary = Path(_extract(prompt, r"Write a summary to: (.+)"))
            bib.parent.mkdir(parents=True, exist_ok=True)
            bib.write_text("@article{k1, title={Real}, year={2024}}\n", encoding="utf-8")
            summary.write_text("See Figure 1 and Table 1 for details.", encoding="utf-8")
            return AgentResult(stop_reason="completed")
        if stage_name.startswith("figure_"):
            out = Path(_extract(prompt, r"The output file MUST be exactly ([^;]+);"))
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(_make_minimal_png())
            return AgentResult(stop_reason="completed")
        if stage_name == "assemble":
            docx = Path(_extract(prompt, r"Then create the \.docx at: (.+)"))
            docx.parent.mkdir(parents=True, exist_ok=True)
            from docx import Document
            doc = Document()
            doc.add_heading("Introduction", level=1)
            doc.add_paragraph(" ".join(["word"] * 300) + " [1].")
            doc.add_heading("References", level=1)
            doc.add_paragraph("[1] A, Real Paper, J, 2024.")
            doc.save(str(docx))
            bib_file = Path(_extract(prompt, r"ONE file: (.+)"))
            bib_file.parent.mkdir(parents=True, exist_ok=True)
            bib_file.write_text("@article{k1, title={Real}, year={2024}}\n", encoding="utf-8")
            return AgentResult(stop_reason="completed")
        if stage_name == "review":
            out_dir = Path(_extract(prompt, r"Write (.+)/PEER_REVIEW\.md"))
            (out_dir / "PEER_REVIEW.md").write_text("# review")
            (out_dir / "SUMMARY.md").write_text("# summary")
            return AgentResult(stop_reason="completed")
        raise AssertionError(f"unexpected stage {stage_name}")

    monkeypatch.setattr("research_assistant.pipeline.runner._run_stage_agent", fake_agent)

    out_dir = tmp_path / "run_abs"
    updates = await _collect(run_pipeline("q", "m", tmp_path, out_dir))
    assert any(u.get("type") == "result" and u["status"] == "success" for u in updates)
    assert "research_abstract" not in calls
    assert "research_abstract_assembly" not in calls
    assert "research_intro" in calls

    saved_plan = json.loads((out_dir / ".ra" / "artifacts" / "plan.json").read_text(encoding="utf-8"))
    assert [s["name"] for s in saved_plan["sections"]] == ["intro"]
    assert "Pre-assembly coherence check:" in prompts["assemble"]
    assert "Sections ready: 1/1" in prompts["assemble"]

    coherence = _check_section_coherence(_parse_plan(json.dumps(saved_plan)), out_dir / "sources")
    assert "figure numbers referenced in summaries: [1]" in coherence
    assert "Table numbers referenced in summaries: [1]" in coherence


@pytest.mark.asyncio
async def test_pipeline_runs_figure_gate_and_citation_blame_routing(tmp_path, monkeypatch):
    import research_assistant.gates as gates_pkg
    from research_assistant.agent import AgentResult
    from research_assistant.tools.citation_verify import CitationResult, VerificationReport

    custom_plan = {
        "paper_title": "Blame & Figure Gate Paper",
        "paper_type": "research_paper",
        "venue": "ASCE",
        "sections": [
            {"name": "intro", "title": "Introduction", "description": "intro", "estimated_words": 100, "search_queries": ["q"]},
            {"name": "methods", "title": "Methods", "description": "methods", "estimated_words": 100, "search_queries": ["q"]},
        ],
        "figures": [{"name": "fig1", "description": "plot", "type": "plot", "filename": "fig1.png"}],
        "total_estimated_words": 200,
        "citation_target": 2,
    }

    class BlameCitationGate(gates_pkg.CitationGate):
        async def run(self, context):
            async def _stub_verify(_p):
                rep = VerificationReport(total=2, verified=1, unverified=1)
                rep.results = [
                    CitationResult(key="real2024", title="Real", status="verified", confidence=0.95, doi="", year=2024, authors="A"),
                    CitationResult(key="fake2025", title="Bogus Paper", status="unverified", confidence=0.0, doi="", year=2025, authors="B"),
                ]
                return rep
            self._verify_fn = _stub_verify
            return await super().run(context)

    monkeypatch.setattr(gates_pkg, "CitationGate", BlameCitationGate)

    prompts: dict[str, str] = {}

    async def fake_agent(stage_name, prompt, system_prompt, **kwargs):
        prompts[stage_name] = prompt
        if stage_name == "plan":
            return AgentResult(text_output=json.dumps(custom_plan), stop_reason="completed")
        if stage_name.startswith("research_"):
            bib = Path(_extract(prompt, r"Write BibTeX entries to: (.+)"))
            summary = Path(_extract(prompt, r"Write a summary to: (.+)"))
            bib.parent.mkdir(parents=True, exist_ok=True)
            if stage_name == "research_methods":
                bib.write_text("@article{fake2025, author={B}, title={Bogus Paper}, year={2025}}\n", encoding="utf-8")
            else:
                bib.write_text("@article{real2024, author={A}, title={Real}, year={2024}}\n", encoding="utf-8")
            summary.write_text(f"Summary {stage_name}", encoding="utf-8")
            return AgentResult(stop_reason="completed")
        if stage_name.startswith("figure_"):
            out = Path(_extract(prompt, r"The output file MUST be exactly ([^;]+);"))
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"corrupt")  # intentionally invalid PNG to trigger FigureGate
            return AgentResult(stop_reason="completed")
        if stage_name == "assemble":
            docx = Path(_extract(prompt, r"Then create the \.docx at: (.+)"))
            docx.parent.mkdir(parents=True, exist_ok=True)
            from docx import Document
            doc = Document()
            for s in custom_plan["sections"]:
                doc.add_heading(s["title"], level=1)
                doc.add_paragraph(" ".join(["data"] * 120) + " [1].")
            doc.add_heading("References", level=1)
            doc.add_paragraph("[1] A, Real Paper, J, 2024.")
            doc.save(str(docx))
            bib_file = Path(_extract(prompt, r"ONE file: (.+)"))
            bib_file.parent.mkdir(parents=True, exist_ok=True)
            bib_file.write_text(
                "@article{real2024, title={Real}, year={2024}}\n"
                "@article{fake2025, title={Bogus Paper}, year={2025}}\n",
                encoding="utf-8",
            )
            return AgentResult(stop_reason="completed")
        if stage_name.startswith("revision_"):
            return AgentResult(stop_reason="completed")
        raise AssertionError(f"unexpected stage {stage_name}")

    monkeypatch.setattr("research_assistant.pipeline.runner._run_stage_agent", fake_agent)

    from research_assistant.pipeline.runner import run_pipeline

    out_dir = tmp_path / "run_blame"
    updates = await _collect(run_pipeline("q", "m", tmp_path, out_dir, max_revision_rounds=1))
    res = next(u for u in updates if u.get("type") == "result")
    assert res["status"] == "failed"

    rev_prompt = prompts["revision_1"]
    assert "Owner section bib: sources/bib_methods.bib" in rev_prompt
    assert "UNVERIFIED [fake2025]" in rev_prompt
    assert "## figures — FAIL" in rev_prompt

    saved_report = json.loads((out_dir / "gates_report.json").read_text(encoding="utf-8"))
    cit_entry = next(r for r in saved_report["results"] if r["name"] == "citations")
    assert cit_entry["details"]["blame_routing"] == {"fake2025": ["sources/bib_methods.bib"]}
    assert any("Owner section bib: sources/bib_methods.bib" in f for f in cit_entry["failures"])


@pytest.mark.asyncio
async def test_pipeline_pause_after_plan_hitl_approval_and_rejection(tmp_path, monkeypatch, gate_stub):
    from research_assistant.kernel.approval import ApprovalDecision
    from research_assistant.pipeline.runner import run_pipeline

    calls: list[str] = []
    monkeypatch.setattr("research_assistant.pipeline.runner._run_stage_agent", _make_fake_agent(calls, {}))

    seen_requests = []

    async def reject_plan(req):
        seen_requests.append(req)
        return ApprovalDecision(False, "need more experiments")

    out_reject = tmp_path / "run_reject"
    updates_reject = await _collect(run_pipeline(
        "q", "m", tmp_path, out_reject, approver=reject_plan, pause_after_plan=True,
    ))
    assert seen_requests and seen_requests[0].tool_name == "plan_approval"
    assert calls == ["plan"]
    assert SessionStore(out_reject).state.status == "cancelled"
    assert any("not approved" in str(u.get("content", "")) for u in updates_reject)

    calls.clear()
    out_approve = tmp_path / "run_approve"
    updates_approve = await _collect(run_pipeline(
        "q", "m", tmp_path, out_approve,
        approver=lambda _req: ApprovalDecision(True, "looks good"),
        pause_after_plan=True,
    ))
    assert any(u.get("type") == "result" and u["status"] == "success" for u in updates_approve)
    assert "assemble" in calls


def test_stage_model_routing_helpers(monkeypatch):
    from research_assistant.pipeline import runner

    monkeypatch.delenv("RA_FAST_MODEL", raising=False)
    monkeypatch.delenv("RA_WRITING_MODEL", raising=False)
    assert runner._stage_model("plan", "primary-m") == "primary-m"
    assert runner._stage_model("review", "primary-m") == "primary-m"
    assert runner._stage_model("assemble", "primary-m") == "primary-m"

    monkeypatch.setenv("RA_FAST_MODEL", "fast-m")
    monkeypatch.setenv("RA_WRITING_MODEL", "writing-m")
    assert runner._stage_model("plan", "primary-m") == "fast-m"
    assert runner._stage_model("review", "primary-m") == "fast-m"
    assert runner._stage_model("assemble", "primary-m") == "writing-m"
    assert runner._stage_model("research_intro", "primary-m") == "writing-m"


@pytest.mark.asyncio
async def test_pipeline_pools_and_closes_llm_clients_and_skips_review(tmp_path, monkeypatch, gate_stub):
    from research_assistant.agent import AgentResult
    from research_assistant.pipeline import runner

    monkeypatch.setenv("RA_FAST_MODEL", "fast-tier")
    monkeypatch.setenv("RA_WRITING_MODEL", "write-tier")

    created_clients: list = []
    closed_clients: list[str] = []
    stage_models_seen: dict[str, str] = {}

    class _TrackedClient:
        def __init__(self, model: str):
            self.model = model

        async def close(self):
            closed_clients.append(self.model)

    def fake_create_client(**kw):
        c = _TrackedClient(kw.get("model") or "")
        created_clients.append(c)
        return c

    plan_with_fig = {
        **PLAN_JSON,
        "figures": [{"name": "fig1", "description": "d", "type": "plot", "filename": "fig1.png"}],
    }

    async def fake_run_agent(*, prompt, system_prompt, llm_client, tools, config, steer_queue=None):
        if "You are a planning agent." in system_prompt:
            stage_models_seen["plan"] = llm_client.model
            return AgentResult(text_output=json.dumps(plan_with_fig), stop_reason="completed")
        if "You are a research agent." in system_prompt:
            stage_models_seen["research"] = llm_client.model
            bib = Path(_extract(prompt, r"Write BibTeX entries to: (.+)"))
            summary = Path(_extract(prompt, r"Write a summary to: (.+)"))
            bib.parent.mkdir(parents=True, exist_ok=True)
            bib.write_text("@article{real2024, author={A}, title={Real}, journal={J}, year={2024}}\n")
            summary.write_text("Summary text")
            return AgentResult(stop_reason="completed")
        if "You are a figure generation agent." in system_prompt:
            stage_models_seen["figure"] = llm_client.model
            out = Path(_extract(prompt, r"The output file MUST be exactly ([^;]+);"))
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(_make_minimal_png())
            return AgentResult(stop_reason="completed")
        if "Write a complete paper using PaperBuilder" in system_prompt:
            stage_models_seen["assemble"] = llm_client.model
            docx = Path(_extract(prompt, r"Then create the \.docx at: (.+)"))
            docx.parent.mkdir(parents=True, exist_ok=True)
            from docx import Document
            doc = Document()
            for s in PLAN_JSON["sections"]:
                doc.add_heading(s["title"], level=1)
                doc.add_paragraph(" ".join(["data"] * 150) + " [1].")
            doc.add_heading("References", level=1)
            doc.add_paragraph("[1] A, Real Paper, J, 2024.")
            doc.save(str(docx))
            bib_file = Path(_extract(prompt, r"ONE file: (.+)"))
            bib_file.parent.mkdir(parents=True, exist_ok=True)
            bib_file.write_text("@article{real2024, title={Real}, year={2024}}\n")
            return AgentResult(stop_reason="completed")
        raise AssertionError(f"unexpected stage system prompt: {system_prompt[:60]}")

    monkeypatch.setattr(runner, "create_llm_client", fake_create_client)
    monkeypatch.setattr(runner, "run_agent", fake_run_agent)

    out_dir = tmp_path / "pooled_run"
    updates = await _collect(runner.run_pipeline(
        "q", "primary-m", tmp_path, out_dir, run_review=False,
    ))
    assert any(u.get("type") == "result" and u["status"] == "success" for u in updates)
    assert stage_models_seen["plan"] == "fast-tier"
    assert stage_models_seen["research"] == "write-tier"
    assert stage_models_seen["figure"] == "write-tier"
    assert stage_models_seen["assemble"] == "write-tier"
    # Only 2 pooled clients created (fast-tier + write-tier), not 1 per stage!
    assert len(created_clients) == 2
    assert set(closed_clients) == {"fast-tier", "write-tier"}
    assert not (out_dir / "PEER_REVIEW.md").exists()


@pytest.mark.asyncio
async def test_run_gates_executes_concurrently(tmp_path, monkeypatch):
    import asyncio

    import research_assistant.gates as gates_pkg
    from research_assistant.gates import GateResult
    from research_assistant.pipeline import runner

    active = 0
    max_active = 0

    class _ConcurrentGate:
        def __init__(self, name: str):
            self.name = name

        async def run(self, _ctx):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            try:
                await asyncio.sleep(0.05)
                return GateResult(name=self.name, passed=True)
            finally:
                active -= 1

    monkeypatch.setattr(gates_pkg, "CitationGate", lambda *a, **kw: _ConcurrentGate("citations"))
    monkeypatch.setattr(gates_pkg, "DocGate", lambda *a, **kw: _ConcurrentGate("doc"))
    monkeypatch.setattr(gates_pkg, "FigureGate", lambda *a, **kw: _ConcurrentGate("figures"))

    plan_with_fig = {
        **PLAN_JSON,
        "figures": [{"name": "fig1", "description": "d", "type": "plot", "filename": "fig1.png"}],
    }
    calls: list[str] = []
    inner_fake = _make_fake_agent(calls, {})

    async def fake_with_fig(stage_name, prompt, system_prompt, **kw):
        if stage_name == "plan":
            calls.append(stage_name)
            from research_assistant.agent import AgentResult
            return AgentResult(text_output=json.dumps(plan_with_fig), stop_reason="completed")
        return await inner_fake(stage_name, prompt, system_prompt, **kw)

    monkeypatch.setattr(runner, "_run_stage_agent", fake_with_fig)

    updates = await _collect(runner.run_pipeline(
        "q", "m", tmp_path, tmp_path / "gate_conc", run_review=False,
    ))
    assert any(u.get("type") == "result" and u["status"] == "success" for u in updates)
    assert max_active == 3


async def test_run_pipeline_reuses_session_store_when_checkpoints_exist(
    tmp_path, monkeypatch, gate_stub,
):
    from research_assistant.pipeline import runner

    out_dir = tmp_path / "resume_out"
    out_dir.mkdir(parents=True)
    plan_file = out_dir / "plan.json"
    plan_file.write_text(json.dumps(PLAN_JSON), encoding="utf-8")

    artifacts = ArtifactStore(out_dir)
    artifacts.register("plan.json", plan_file, "plan")

    prior_session = SessionStore.create(out_dir, "q", "m", mode="pipeline")
    prior_session.state.stages["plan"] = {"status": "done", "artifacts": ["plan.json"]}
    prior_session.state.status = "failed"
    prior_session.save()
    original_created_at = prior_session.state.created_at

    calls: list[str] = []
    monkeypatch.setattr(runner, "_run_stage_agent", _make_fake_agent(calls, {}))

    updates = await _collect(runner.run_pipeline(
        "q", "m", tmp_path, out_dir, start_from_stage=None, run_review=False,
    ))
    assert any(u.get("type") == "result" and u["status"] == "success" for u in updates)
    reloaded = SessionStore(out_dir)
    assert reloaded.state.created_at == original_created_at
    assert "plan" not in calls
