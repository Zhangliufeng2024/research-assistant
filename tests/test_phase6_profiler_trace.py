"""Phase 6 tests: dataset profiler, evidence tool relation/source_id, and evidence trace."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pandas as pd
import pytest

from research_assistant.runtime import PlatformStore
from research_assistant.runtime.analysis import (
    format_dataset_profile_markdown,
    profile_dataset,
)
from research_assistant.runtime.evidence_trace import generate_evidence_trace
from research_assistant.tools.registry import TOOL_DEFINITIONS, ToolRegistry


def _make_workspace(tmp_path: Path) -> tuple[Path, PlatformStore, str]:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    return tmp_path, store, str(project["id"])


class TestDatasetProfiler:
    def test_profile_csv_numeric_missing_bool_and_string(self, tmp_path: Path) -> None:
        csv_path = tmp_path / "sample.csv"
        csv_path.write_text(
            "id,score,flag,label\n"
            "1,10.0,true,alpha\n"
            "2,,false,beta\n"
            "3,20.0,true,\n"
            "4,30.0,false,delta\n",
            encoding="utf-8",
        )

        profile = profile_dataset(csv_path)
        assert profile["path"] == str(csv_path)
        assert profile["format"] == "csv"
        assert profile["row_count"] == 4
        assert profile["column_count"] == 4

        by_name = {col["name"]: col for col in profile["columns"]}
        assert by_name["id"]["missing_count"] == 0
        assert by_name["id"]["missing_pct"] == 0.0
        assert by_name["id"]["min"] == 1.0
        assert by_name["id"]["max"] == 4.0
        assert by_name["id"]["mean"] == pytest.approx(2.5)

        assert by_name["score"]["missing_count"] == 1
        assert by_name["score"]["missing_pct"] == 25.0
        assert by_name["score"]["min"] == 10.0
        assert by_name["score"]["max"] == 30.0
        assert by_name["score"]["mean"] == pytest.approx(20.0)
        assert by_name["score"]["std"] == pytest.approx(10.0)

        assert "min" not in by_name["flag"]
        assert "mean" not in by_name["flag"]
        assert by_name["label"]["missing_count"] == 1
        assert "min" not in by_name["label"]
        assert "std" not in by_name["label"]

        md = format_dataset_profile_markdown(profile)
        assert "## Dataset Profile:" in md
        assert "`csv`" in md
        assert "| score |" in md
        assert "1 (25.00%)" in md
        assert "| label |" in md

    def test_profile_tsv_and_xlsx(self, tmp_path: Path) -> None:
        tsv_path = tmp_path / "data.tsv"
        tsv_path.write_text("x\tname\n5.0\tone\n", encoding="utf-8")
        tsv_prof = profile_dataset(tsv_path)
        assert tsv_prof["format"] == "tsv"
        assert tsv_prof["row_count"] == 1
        col_x = tsv_prof["columns"][0]
        assert col_x["min"] == 5.0
        assert col_x["max"] == 5.0
        assert col_x["mean"] == 5.0
        assert col_x["std"] == 0.0

        xlsx_path = tmp_path / "sheet.xlsx"
        pd.DataFrame({"a": [2, 4, 6], "b": ["u", "v", "w"]}).to_excel(
            xlsx_path, index=False,
        )
        xlsx_prof = profile_dataset(xlsx_path)
        assert xlsx_prof["format"] == "xlsx"
        assert xlsx_prof["row_count"] == 3
        assert xlsx_prof["column_count"] == 2
        assert xlsx_prof["columns"][0]["mean"] == pytest.approx(4.0)

    def test_profile_xls_and_parquet_dispatch(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        xls_path = tmp_path / "legacy.xls"
        xls_path.write_bytes(b"stub")
        parquet_path = tmp_path / "table.parquet"
        parquet_path.write_bytes(b"stub")

        sample_df = pd.DataFrame({"val": [1.0, 3.0], "empty_num": [float("nan"), float("nan")]})
        monkeypatch.setattr(pd, "read_excel", lambda p: sample_df)
        monkeypatch.setattr(pd, "read_parquet", lambda p: sample_df)

        xls_prof = profile_dataset(xls_path)
        assert xls_prof["format"] == "xls"
        assert xls_prof["columns"][0]["mean"] == pytest.approx(2.0)
        assert "min" not in xls_prof["columns"][1]

        pq_prof = profile_dataset(parquet_path)
        assert pq_prof["format"] == "parquet"
        assert pq_prof["row_count"] == 2

    def test_profile_errors_and_empty_dataframe(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            profile_dataset(tmp_path / "missing.csv")

        bad_path = tmp_path / "notes.json"
        bad_path.write_text("{}", encoding="utf-8")
        with pytest.raises(ValueError, match="Unsupported dataset format"):
            profile_dataset(bad_path)

        empty_csv = tmp_path / "empty.csv"
        empty_csv.write_text("col_a,col_b\n", encoding="utf-8")
        empty_prof = profile_dataset(empty_csv)
        assert empty_prof["row_count"] == 0
        assert empty_prof["columns"][0]["missing_pct"] == 0.0

        md = format_dataset_profile_markdown({
            "path": "x.csv",
            "format": "csv",
            "row_count": 0,
            "column_count": 0,
            "columns": [],
        })
        assert "_No columns found._" in md

        pipe_md = format_dataset_profile_markdown({
            "path": "p.csv",
            "format": "csv",
            "row_count": 1,
            "column_count": 1,
            "columns": [{"name": "a|b", "dtype": "int64", "missing_count": 0, "missing_pct": 0.0}],
        })
        assert "a\\|b" in pipe_md


class TestEvidenceToolRelationAndSourceId:
    def test_schema_exposes_relation_and_source_id(self) -> None:
        schema = next(td for td in TOOL_DEFINITIONS if td["name"] == "record_research_evidence")
        props = schema["parameters"]["properties"]
        assert props["relation"]["enum"] == ["supports", "contradicts", "context"]
        assert props["relation"]["default"] == "supports"
        assert props["source_id"]["type"] == "string"
        assert props["source_id"]["default"] == ""

    async def test_handler_forwards_relation_and_source_id(self, tmp_path: Path) -> None:
        ws, store, pid = _make_workspace(tmp_path)
        registry = ToolRegistry(work_dir=str(ws))

        claim_res = await registry.execute(
            "record_research_claim", {"statement": "Method X reduces latency by 30%"},
        )
        claim_id = claim_res.split("claim_id=")[1].split("（")[0]

        contra_res = await registry.execute(
            "record_research_evidence",
            {
                "claim_id": claim_id,
                "source_title": "Benchmark Study 2025",
                "source_url": "https://example.org/bench",
                "note": "Observed 5% increase on sparse inputs",
                "relation": "contradicts",
                "source_id": "src-bench-2025",
            },
        )
        assert not contra_res.startswith("Error"), contra_res
        assert "relation=contradicts" in contra_res

        ctx_res = await registry.execute(
            "record_research_evidence",
            {
                "claim_id": claim_id,
                "source_title": "Protocol Spec",
                "note": "Evaluated with batch size 1",
                "relation": "context",
                "source_id": "src-spec",
            },
        )
        assert not ctx_res.startswith("Error"), ctx_res
        assert "relation=context" in ctx_res

        claims = store.list_claims(pid)
        links_by_rel = {link["relation"]: link for link in claims[0]["evidence_links"]}
        assert set(links_by_rel) == {"contradicts", "context"}

        evidences = {ev["id"]: ev for ev in store.list_evidence(pid)}
        contra_ev = evidences[links_by_rel["contradicts"]["evidence_id"]]
        assert contra_ev["source_id"] == "src-bench-2025"
        assert contra_ev["metadata"]["relation"] == "contradicts"
        ctx_ev = evidences[links_by_rel["context"]["evidence_id"]]
        assert ctx_ev["source_id"] == "src-spec"

    async def test_invalid_relation_rejected_without_orphan(self, tmp_path: Path) -> None:
        ws, store, pid = _make_workspace(tmp_path)
        registry = ToolRegistry(work_dir=str(ws))
        claim_res = await registry.execute("record_research_claim", {"statement": "Claim 1"})
        claim_id = claim_res.split("claim_id=")[1].split("（")[0]

        bad = await registry.execute(
            "record_research_evidence",
            {
                "claim_id": claim_id,
                "source_title": "Paper",
                "relation": "invalid_rel",
            },
        )
        assert bad.startswith("Error")
        assert store.list_evidence(pid) == []


class TestGenerateEvidenceTrace:
    def test_empty_store_returns_none(self, tmp_path: Path) -> None:
        _ws, store, pid = _make_workspace(tmp_path)
        out_dir = tmp_path / "output"
        assert generate_evidence_trace(store, pid, out_dir) is None
        assert not (out_dir / "EVIDENCE_TRACE.md").exists()

    def test_generates_trace_with_claims_evidence_and_analysis_scripts(
        self, tmp_path: Path,
    ) -> None:
        ws, store, pid = _make_workspace(tmp_path)
        task_a = store.create_task(task_id="task-a", project_id=pid, query="q1", mode="pipeline")
        task_b = store.create_task(task_id="task-b", project_id=pid, query="q2", mode="pipeline")

        c1 = store.create_claim(project_id=pid, text="Fiber improves flexural strength", status="confirmed")
        c2 = store.create_claim(project_id=pid, text="Shrinkage increases linearly", status="proposed")

        ev_sup = store.create_evidence(
            project_id=pid,
            source_id="src-001",
            source_anchor="Smith 2024",
            excerpt="Table 2 shows +22% flexural gain",
            metadata={
                "source_title": "Smith et al. (2024)",
                "source_url": "https://doi.org/10.1000/smith2024",
                "note": "Table 2 shows +22% flexural gain",
            },
        )
        ev_con = store.create_evidence(
            project_id=pid,
            source_id="src-002",
            source_anchor="Lee 2025",
            excerpt="No gain at low dosage",
            metadata={
                "source_title": "Lee (2025)",
                "source_url": "https://doi.org/10.1000/lee2025",
            },
        )
        ev_orphan = store.create_evidence(
            project_id=pid,
            source_id="src-999",
            source_anchor="Background Dataset",
            excerpt="Raw sensor logs",
        )

        store.link_evidence(project_id=pid, claim_id=c1["id"], evidence_id=ev_sup["id"], relation="supports")
        store.link_evidence(project_id=pid, claim_id=c1["id"], evidence_id=ev_con["id"], relation="contradicts")

        script_a = ws / "scripts" / "analysis_aaa11111.py"
        script_a.parent.mkdir(parents=True, exist_ok=True)
        script_a.write_text("print('a')\n", encoding="utf-8")
        run_a = store.create_analysis_run(
            project_id=pid,
            script_path=str(script_a),
            task_id=task_a["id"],
        )
        store.finish_analysis_run(run_a["id"], status="complete", exit_code=0)

        script_b = ws / "scripts" / "analysis_bbb22222.py"
        script_b.write_text("print('b')\n", encoding="utf-8")
        run_b = store.create_analysis_run(
            project_id=pid,
            script_path=str(script_b),
            task_id=task_b["id"],
        )
        store.finish_analysis_run(run_b["id"], status="complete", exit_code=0)

        store.add_provenance_edge(
            project_id=pid,
            from_type="analysis_run",
            from_id=run_a["id"],
            to_type="evidence",
            to_id=ev_sup["id"],
            relation="produced",
        )
        store.add_provenance_edge(
            project_id=pid,
            from_type="analysis_run",
            from_id=run_a["id"],
            to_type="claim",
            to_id=c2["id"],
            relation="supports_analysis",
        )

        out_dir = tmp_path / "run_out"
        trace_path = generate_evidence_trace(
            store, pid, out_dir, task_id="task-a", include_untagged=True,
        )
        assert trace_path == out_dir / "EVIDENCE_TRACE.md"
        assert trace_path.is_file()

        content = trace_path.read_text(encoding="utf-8")
        assert "# Evidence Traceability Matrix" in content
        assert "Task ID" in content and "task-a" in content
        assert "Fiber improves flexural strength" in content
        assert "Shrinkage increases linearly" in content
        assert "supports" in content
        assert "contradicts" in content
        assert "uncovered" in content
        assert "src-001" in content
        assert "Smith et al. (2024)" in content
        assert "https://doi.org/10.1000/smith2024" in content
        assert "Table 2 shows +22% flexural gain" in content
        assert "src-002" in content
        assert "Lee (2025)" in content
        assert str(script_a) in content
        assert "Unlinked Evidence" in content
        assert "src-999" in content
        assert "Background Dataset" in content
        # task_id="task-a" excludes run_b from the Analysis Runs table
        assert run_a["id"] in content
        assert run_b["id"] not in content
        assert ev_orphan["id"] in content


def _stub_pipeline_stage_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    plan_json = {
        "paper_title": "Test Paper",
        "paper_type": "research_paper",
        "venue": "Journal",
        "sections": [
            {
                "name": "intro",
                "title": "Introduction",
                "description": "intro",
                "estimated_words": 80,
                "search_queries": ["test"],
            },
        ],
        "figures": [],
        "total_estimated_words": 80,
        "citation_target": 1,
    }

    async def fake_agent(
        stage_name,
        prompt,
        system_prompt,
        *,
        model,
        work_dir,
        api_key,
        base_url,
        provider,
        budget,
        hooks,
        cancel_event,
        auto_continue=True,
        max_continuations=10,
        approver=None,
        session_log=None,
        steer_queue=None,
        write_anchor=None,
    ):
        from research_assistant.agent import AgentResult

        out_root = Path(write_anchor)
        if stage_name == "plan":
            return AgentResult(text_output=json.dumps(plan_json), stop_reason="completed")
        if stage_name.startswith("research_"):
            bib = out_root / "sources" / "bib_intro.bib"
            summary = out_root / "sources" / "summary_intro.md"
            bib.parent.mkdir(parents=True, exist_ok=True)
            bib.write_text(
                "@article{demo2025, author={A}, title={Demo}, journal={J}, year={2025}}\n",
                encoding="utf-8",
            )
            summary.write_text("Intro summary", encoding="utf-8")
            return AgentResult(stop_reason="completed")
        if stage_name == "assemble":
            from docx import Document

            docx = out_root / "drafts" / "v1_draft.docx"
            docx.parent.mkdir(parents=True, exist_ok=True)
            doc = Document()
            doc.add_heading("Introduction", level=1)
            doc.add_paragraph(" ".join(["word"] * 120) + " [1].")
            doc.add_heading("References", level=1)
            doc.add_paragraph("[1] A, Demo, J, 2025.")
            doc.save(str(docx))
            bib_file = out_root / "references" / "references.bib"
            bib_file.parent.mkdir(parents=True, exist_ok=True)
            bib_file.write_text(
                "@article{demo2025, author={A}, title={Demo}, journal={J}, year={2025}}\n",
                encoding="utf-8",
            )
            return AgentResult(stop_reason="completed")
        raise AssertionError(f"Unexpected stage: {stage_name}")

    import research_assistant.gates as gates_pkg
    from research_assistant.gates import GateResult

    class PassCitationGate(gates_pkg.CitationGate):
        async def run(self, context):
            return GateResult(name="citations", passed=True, details={"stubbed": True})

    monkeypatch.setattr(gates_pkg, "CitationGate", PassCitationGate)
    monkeypatch.setattr("research_assistant.pipeline.runner._run_stage_agent", fake_agent)


class TestPipelineFinalizeEvidenceTrace:
    async def test_finalize_writes_evidence_trace_when_platform_db_exists(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        ws, store, pid = _make_workspace(tmp_path)
        claim = store.create_claim(project_id=pid, text="Pipeline claim")
        ev = store.create_evidence(
            project_id=pid,
            source_id="src-pipe",
            source_anchor="Pipe Paper",
            excerpt="Verified result",
        )
        store.link_evidence(project_id=pid, claim_id=claim["id"], evidence_id=ev["id"], relation="supports")

        _stub_pipeline_stage_agent(monkeypatch)
        from research_assistant.pipeline.runner import run_pipeline

        out_dir = ws / "writing_outputs" / "run_ok"
        frames = []
        async for frame in run_pipeline(
            query="write paper",
            model="test-model",
            work_dir=ws,
            output_dir=out_dir,
            run_review=False,
        ):
            frames.append(frame)

        final = next(f for f in frames if f.get("type") == "result")
        assert final["status"] == "success"
        trace_file = out_dir / "EVIDENCE_TRACE.md"
        assert trace_file.is_file()
        text = trace_file.read_text(encoding="utf-8")
        assert "Pipeline claim" in text
        assert "src-pipe" in text

    async def test_finalize_is_fail_open_on_trace_error(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        ws, store, pid = _make_workspace(tmp_path)
        store.create_claim(project_id=pid, text="Claim before failure")

        _stub_pipeline_stage_agent(monkeypatch)
        monkeypatch.setattr(
            "research_assistant.runtime.evidence_trace.generate_evidence_trace",
            lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("trace exploded")),
        )
        from research_assistant.pipeline.runner import run_pipeline

        out_dir = ws / "writing_outputs" / "run_failopen"
        with caplog.at_level(logging.WARNING, logger="research_assistant.pipeline.runner"):
            frames = []
            async for frame in run_pipeline(
                query="write paper",
                model="test-model",
                work_dir=ws,
                output_dir=out_dir,
                run_review=False,
            ):
                frames.append(frame)

        final = next(f for f in frames if f.get("type") == "result")
        assert final["status"] == "success"
        assert (out_dir / "final" / "manuscript.docx").is_file()
        assert not (out_dir / "EVIDENCE_TRACE.md").exists()
        assert any("EVIDENCE_TRACE.md" in rec.message for rec in caplog.records)
