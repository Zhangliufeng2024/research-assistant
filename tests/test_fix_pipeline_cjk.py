"""Regression tests for BASE-01, PIPE-01..07, ZH-CIT-03, and ZH-CIT-04."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from docx import Document
from docx.oxml.ns import qn

from research_assistant.docgen.docx_diff import export_tracked_changes_docx
from research_assistant.gates.citation_gate import CitationGate
from research_assistant.gates.claim_grounding_gate import (
    ClaimGroundingGate,
    _extract_numeric_categories,
)
from research_assistant.kernel.budget import BudgetGuard
from research_assistant.pipeline.artifacts import ArtifactStore
from research_assistant.pipeline.gates_runner import (
    _read_bib_text,
    run_assemble_stage,
    run_gates_and_revision_loop,
)
from research_assistant.pipeline.prompts import _RESEARCH_PROMPT
from research_assistant.pipeline.stages import _valid_research_files
from research_assistant.session.store import SessionStore
from research_assistant.workflows.registry import get_workflow_registry


def test_base01_valid_research_files_require_bib_flag(tmp_path: Path) -> None:
    summary = tmp_path / "summary.md"
    summary.write_text("Research summary content", encoding="utf-8")
    bib = tmp_path / "bib.bib"
    bib.write_text("", encoding="utf-8")

    assert _valid_research_files(summary, bib, require_bib=True) is False
    assert _valid_research_files(summary, bib, require_bib=False) is True

    bib.unlink()
    assert _valid_research_files(summary, bib, require_bib=False) is False


def test_pipe01_cjk_adjacent_numeric_extraction() -> None:
    cats, _ = _extract_numeric_categories("厚度为10mm的混凝土，准确率达92.5%，样本300个")
    assert cats["percent"] == {"92.5%"}
    assert cats["unit:mm"] == {"10mm"}
    assert cats["integer"] == {"300"}


@pytest.mark.asyncio
async def test_pipe07_numbered_ref_bib_metadata_no_false_contradiction(tmp_path: Path) -> None:
    bib = tmp_path / "refs.bib"
    bib.write_text("", encoding="utf-8")
    docx_path = tmp_path / "draft.docx"
    doc = Document()
    doc.add_paragraph("混凝土抗压强度试验样本300个均满足设计要求[1]。")
    doc.add_heading("参考文献", level=1)
    doc.add_paragraph("[1] 张三, 李四. 混凝土抗压强度试验研究[J]. 建筑材料学报, 2022, 12(3): 45-60. 第12卷第3期 pp. 45-60.")
    doc.save(docx_path)

    res = await ClaimGroundingGate(docx_path, bib).run({})
    assert res.passed, res.failures
    assert res.details["counts"]["mismatched"] == 0


@pytest.mark.asyncio
async def test_pipe02_citation_gate_receives_source_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_assistant.gates as gates_pkg

    out_dir = tmp_path / "out"
    (out_dir / "drafts").mkdir(parents=True)
    (out_dir / "references").mkdir(parents=True)
    (out_dir / "sources").mkdir(parents=True)
    (out_dir / "figures").mkdir(parents=True)
    docx_file = out_dir / "drafts" / "v1_draft.docx"
    Document().save(docx_file)
    bib_file = out_dir / "references" / "references.bib"
    bib_file.write_text("@article{k1, title={Test}, year={2024}}", encoding="utf-8")

    captured: dict[str, object] = {}

    class _FakeCitationGate:
        def __init__(self, bib_path, **kwargs):
            captured["source_store"] = kwargs.get("source_store")

        async def run(self, ctx):
            from research_assistant.gates.base import GateResult
            return GateResult(name="citations", passed=True, failures=[], details={})

    class _PassGate:
        def __init__(self, *args, **kwargs):
            pass

        async def run(self, ctx):
            from research_assistant.gates.base import GateResult
            return GateResult(name="stub", passed=True, failures=[], details={})

    monkeypatch.setattr(gates_pkg, "CitationGate", _FakeCitationGate)
    monkeypatch.setattr(gates_pkg, "DocGate", _PassGate)
    monkeypatch.setattr(gates_pkg, "ClaimGroundingGate", _PassGate)
    monkeypatch.setattr(gates_pkg, "FigureGate", _PassGate)

    sentinel_store = object()
    store = ArtifactStore(out_dir)
    session = SessionStore.create(out_dir, query="q", model="m", mode="pipeline")
    plan = SimpleNamespace(
        paper_title="T",
        paper_type="research_paper",
        venue="V",
        total_estimated_words=100,
        citation_target=1,
        sections=[SimpleNamespace(name="intro", title="Intro", description="desc", estimated_words=100)],
        figures=[],
    )
    out_state: dict[str, object] = {}

    async def _noop_agent(*args, **kwargs):
        if False:
            yield {}

    async for _ in run_gates_and_revision_loop(
        output_dir=out_dir,
        sources_dir=out_dir / "sources",
        figures_dir=out_dir / "figures",
        docx_file=docx_file,
        bib_file=bib_file,
        plan=plan,
        store=store,
        session=session,
        budget=BudgetGuard(),
        source_store=sentinel_store,
        api_key="",
        base_url="",
        assemble_resumed=False,
        assemble_inputs_hash="h0",
        assemble_deps=[],
        max_revision_rounds=2,
        instructions_for=lambda _k: "",
        cancelled_fn=lambda: False,
        agent_runner=_noop_agent,
        out_state=out_state,
    ):
        pass

    assert captured.get("source_store") is sentinel_store


@pytest.mark.asyncio
async def test_pipe03_and_pipe06_assemble_unlinks_stale_and_reads_gb18030(tmp_path: Path) -> None:
    out_dir = tmp_path / "out"
    (out_dir / "drafts").mkdir(parents=True)
    (out_dir / "references").mkdir(parents=True)
    (out_dir / "sources").mkdir(parents=True)
    (out_dir / "figures").mkdir(parents=True)

    sum_file = out_dir / "sources" / "summary_intro.md"
    sum_file.write_text("summary v1", encoding="utf-8")
    bib_sec = out_dir / "sources" / "bib_intro.bib"
    bib_sec.write_bytes(
        "@article{zh1, author={张三}, title={混凝土性能}, year={2024}}\n".encode("gb18030")
    )
    assert "张三" in _read_bib_text(bib_sec)

    docx_file = out_dir / "drafts" / "v1_draft.docx"
    docx_file.write_text("STALE_DOCX", encoding="utf-8")
    bib_file = out_dir / "references" / "references.bib"
    bib_file.write_text("STALE_BIB", encoding="utf-8")

    store = ArtifactStore(out_dir)
    store.register("summary_intro", sum_file, stage="research")
    store.register("bib_intro", bib_sec, stage="research")
    store.register("draft_docx", docx_file, stage="assemble", inputs_hash="old_hash")
    store.register("references_bib", bib_file, stage="assemble", inputs_hash="old_hash")

    session = SessionStore.create(out_dir, query="q", model="m", mode="pipeline")
    plan = SimpleNamespace(
        paper_title="T",
        paper_type="research_paper",
        venue="V",
        total_estimated_words=100,
        citation_target=1,
        sections=[SimpleNamespace(name="intro", title="Intro", description="desc", estimated_words=100)],
        figures=[],
    )

    observed_during_agent: dict[str, bool] = {}

    async def _agent_runner(stage_name, prompt, system, box, **kwargs):
        observed_during_agent["docx_exists"] = docx_file.exists()
        observed_during_agent["bib_exists"] = bib_file.exists()
        Document().save(docx_file)
        box.append(SimpleNamespace(success=True, error=None, stop_reason="completed", text_output="ok"))
        if False:
            yield {}

    out_state: dict[str, object] = {}
    async for _ in run_assemble_stage(
        output_dir=out_dir,
        work_dir=tmp_path,
        sources_dir=out_dir / "sources",
        figures_dir=out_dir / "figures",
        plan=plan,
        store=store,
        session=session,
        budget=BudgetGuard(),
        idea_block="",
        analysis_block="",
        analysis_dep_keys=[],
        instructions_for=lambda _k: "",
        cancelled_fn=lambda: False,
        agent_runner=_agent_runner,
        out_state=out_state,
    ):
        pass

    assert observed_during_agent == {"docx_exists": False, "bib_exists": False}
    assert out_state.get("terminated") is False
    merged_bib = bib_file.read_text(encoding="utf-8")
    assert "张三" in merged_bib


@pytest.mark.asyncio
async def test_pipe04_revision_reregisters_bib_and_figures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_assistant.gates as gates_pkg

    out_dir = tmp_path / "out"
    (out_dir / "drafts").mkdir(parents=True)
    (out_dir / "references").mkdir(parents=True)
    (out_dir / "sources").mkdir(parents=True)
    (out_dir / "figures").mkdir(parents=True)

    docx_file = out_dir / "drafts" / "v1_draft.docx"
    Document().save(docx_file)
    bib_file = out_dir / "references" / "references.bib"
    bib_file.write_text("old_bib", encoding="utf-8")
    fig_file = out_dir / "figures" / "fig1.png"
    fig_file.write_bytes(b"old_png")

    store = ArtifactStore(out_dir)
    store.register("draft_docx", docx_file, stage="assemble")
    store.register("references_bib", bib_file, stage="assemble")
    store.register("figure_fig1.png", fig_file, stage="figures")
    old_bib_sha = store.get("references_bib").sha256
    old_fig_sha = store.get("figure_fig1.png").sha256

    round_calls = {"n": 0}

    class _ToggleGate:
        def __init__(self, *args, **kwargs):
            pass

        async def run(self, ctx):
            from research_assistant.gates.base import GateResult
            passed = round_calls["n"] >= 1
            return GateResult(
                name="stub",
                passed=passed,
                failures=[] if passed else ["fix bib and fig"],
                details={},
            )

    monkeypatch.setattr(gates_pkg, "CitationGate", _ToggleGate)
    monkeypatch.setattr(gates_pkg, "DocGate", _ToggleGate)
    monkeypatch.setattr(gates_pkg, "ClaimGroundingGate", _ToggleGate)
    monkeypatch.setattr(gates_pkg, "FigureGate", _ToggleGate)

    async def _rev_agent(stage_name, prompt, system, box, **kwargs):
        round_calls["n"] += 1
        Document().save(out_dir / "drafts" / "v2_draft.docx")
        bib_file.write_text("new_bib_updated", encoding="utf-8")
        fig_file.write_bytes(b"new_png_updated")
        box.append(SimpleNamespace(success=True, error=None, stop_reason="completed", text_output="ok"))
        if False:
            yield {}

    session = SessionStore.create(out_dir, query="q", model="m", mode="pipeline")
    plan = SimpleNamespace(
        paper_title="T",
        venue="V",
        total_estimated_words=100,
        sections=[SimpleNamespace(name="intro", title="Intro")],
        figures=[SimpleNamespace(name="fig1", filename="fig1.png")],
    )
    out_state: dict[str, object] = {}
    async for _ in run_gates_and_revision_loop(
        output_dir=out_dir,
        sources_dir=out_dir / "sources",
        figures_dir=out_dir / "figures",
        docx_file=docx_file,
        bib_file=bib_file,
        plan=plan,
        store=store,
        session=session,
        budget=BudgetGuard(),
        source_store=None,
        api_key="",
        base_url="",
        assemble_resumed=False,
        assemble_inputs_hash="h0",
        assemble_deps=[],
        max_revision_rounds=2,
        instructions_for=lambda _k: "",
        cancelled_fn=lambda: False,
        agent_runner=_rev_agent,
        out_state=out_state,
    ):
        pass

    assert out_state.get("terminated") is False
    assert store.get("references_bib").sha256 != old_bib_sha
    assert store.get("figure_fig1.png").sha256 != old_fig_sha
    assert store.is_valid("references_bib")


def test_pipe05_docx_diff_preserves_added_table_columns(tmp_path: Path) -> None:
    old_p = tmp_path / "old.docx"
    new_p = tmp_path / "new.docx"
    out_p = tmp_path / "diff.docx"

    d_old = Document()
    t_old = d_old.add_table(rows=2, cols=2)
    t_old.cell(0, 0).text = "A"
    t_old.cell(0, 1).text = "B"
    t_old.cell(1, 0).text = "1"
    t_old.cell(1, 1).text = "2"
    d_old.save(old_p)

    d_new = Document()
    t_new = d_new.add_table(rows=2, cols=3)
    t_new.cell(0, 0).text = "A"
    t_new.cell(0, 1).text = "B"
    t_new.cell(0, 2).text = "AddedCol"
    t_new.cell(1, 0).text = "1"
    t_new.cell(1, 1).text = "2"
    t_new.cell(1, 2).text = "3"
    d_new.save(new_p)

    export_tracked_changes_docx(old_p, new_p, out_p)

    d_out = Document(out_p)
    tbl = d_out.tables[0]
    assert len(tbl.rows[0].cells) == 3
    assert len(tbl.rows[1].cells) == 3
    grid_cols = tbl._tbl.find(qn("w:tblGrid")).findall(qn("w:gridCol"))
    assert len(grid_cols) == 3
    ins_texts = [
        "".join(el.itertext())
        for el in tbl.rows[0].cells[2]._tc.iter(qn("w:ins"))
    ]
    assert "AddedCol" in "".join(ins_texts)


@pytest.mark.asyncio
async def test_zh_cit_03_cjk_no_doi_conditional_exemption(tmp_path: Path) -> None:
    bib = tmp_path / "refs.bib"
    bib.write_text("@article{a1, title={Paper 1}}", encoding="utf-8")

    verified_ref = SimpleNamespace(
        key="a1", title="Verified Paper", year=2024, doi="10.1000/1",
        authors="Author", status="verified", confidence=1.0,
        retracted=False, network_error=False, source="crossref", note="",
    )
    cjk_ref = SimpleNamespace(
        key="zh1", title="某中文核心期刊论文", year=2023, doi="",
        authors="张三", status="uncertain", confidence=0.58,
        retracted=False, network_error=False, source="cjk_no_doi_unindexed", note="",
    )
    std_ref = SimpleNamespace(
        key="gb1", title="GB/T 50010-2010", year=2010, doi="",
        authors="住建部", status="uncertain", confidence=0.6,
        retracted=False, network_error=False, source="standard_pattern_unverified", note="",
    )

    report_pass = SimpleNamespace(
        total=3, verified=1, uncertain=2, unverified=0,
        verification_rate=1 / 3, pass_rate=1 / 3, results=[verified_ref, cjk_ref, std_ref],
    )
    res_pass = await CitationGate(bib, verify_fn=lambda _p: report_pass).run({})
    assert res_pass.passed, res_pass.failures
    assert res_pass.details["cjk_no_doi_exempted"] == 1
    assert res_pass.details["standard_pattern_exempted"] == 1

    report_fail = SimpleNamespace(
        total=2, verified=0, uncertain=2, unverified=0,
        verification_rate=0.0, pass_rate=0.0, results=[cjk_ref, std_ref],
    )
    res_fail = await CitationGate(bib, verify_fn=lambda _p: report_fail).run({})
    assert not res_fail.passed
    assert res_fail.details["cjk_no_doi_exempted"] == 0
    assert any("SourceStore" in msg for msg in res_fail.failures)


def test_zh_cit_04_prompts_include_cjk_no_doi_guidance() -> None:
    assert "NEVER fabricate a DOI" in _RESEARCH_PROMPT
    assert "search_project_sources" in _RESEARCH_PROMPT
    assert "lookup_standard_clause" in _RESEARCH_PROMPT

    reg = get_workflow_registry()
    lit_role = reg.get_role("literature_researcher")
    assert lit_role is not None
    assert "严禁编造 DOI" in lit_role.system_prompt
    assert "verified_local_source" in lit_role.system_prompt

    quick_wf = reg.get_workflow("quick_zh_paper")
    assert quick_wf is not None
    gather_prompt = quick_wf.steps[0].prompt
    assert "严禁编造 DOI" in gather_prompt
    assert "verified_local_source" in gather_prompt
