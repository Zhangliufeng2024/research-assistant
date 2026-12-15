"""Tests for eval harness — metrics and thresholds (fully offline)."""

import json
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

from research_assistant.eval.metrics import (
    check_thresholds,
    compute_metrics,
)
from research_assistant.eval.runner import load_task


def _build_run_dir(tmp_path: Path) -> Path:
    """Synthesize a finished run directory with docx, gates report, run.json."""
    from docx import Document

    run_dir = tmp_path / "run"
    (run_dir / "final").mkdir(parents=True)
    (run_dir / "figures").mkdir()
    (run_dir / "drafts").mkdir()

    doc = Document()
    for s in ("Introduction", "Methods", "Results", "Discussion", "Conclusion"):
        doc.add_heading(s, level=1)
        doc.add_paragraph(" ".join(["word"] * 300))
    doc.save(str(run_dir / "final" / "manuscript.docx"))

    (run_dir / "figures" / "fig1.png").write_bytes(b"png")
    (run_dir / "figures" / "fig2.png").write_bytes(b"png")

    (run_dir / "gates_report.json").write_text(json.dumps({
        "passed": True,
        "revision_round": 0,
        "results": [
            {"name": "citations", "passed": True, "severity": "blocking",
             "failures": [],
             "details": {"total": 12, "verified": 11, "uncertain": 1,
                         "unverified": 0, "pass_rate": 1.0}},
            {"name": "document", "passed": True, "severity": "blocking",
             "failures": [], "details": {"word_count": 1503}},
        ],
    }), encoding="utf-8")

    (run_dir / "run.json").write_text(json.dumps({
        "status": "complete",
        "budget": {"cost_usd": 0.42, "total_tokens": 91_000, "turns": 37},
    }), encoding="utf-8")
    return run_dir


@pytest.fixture
def run_dir(tmp_path):
    return _build_run_dir(tmp_path)


class TestComputeMetrics:
    def test_all_metrics_present(self, run_dir):
        m = compute_metrics(run_dir)
        assert m["status"] == "complete"
        assert m["gates_passed"] is True
        assert m["has_final_docx"] is True
        assert m["figures_count"] == 2
        assert m["citations_count"] == 12
        assert m["citation_pass_rate"] == 1.0
        assert m["unverified"] == 0
        assert m["cost_usd"] == 0.42
        assert m["total_tokens"] == 91_000
        assert m["word_count"] > 1000

    def test_missing_run_dir_is_safe(self, tmp_path):
        m = compute_metrics(tmp_path / "nothing")
        assert m["gates_passed"] is None
        assert m["cost_usd"] is None
        assert m["duration_seconds"] is None
        assert m["claim_grounding_pass_rate"] is None

    def test_duration_seconds_computed_from_budget_or_timestamps(self, tmp_path):
        run_dir = _build_run_dir(tmp_path / "budget_dur")
        state = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
        state["budget"]["elapsed_seconds"] = 123.4
        (run_dir / "run.json").write_text(json.dumps(state), encoding="utf-8")
        assert compute_metrics(run_dir)["duration_seconds"] == 123.4

        run_dir2 = _build_run_dir(tmp_path / "ts_dur")
        state2 = json.loads((run_dir2 / "run.json").read_text(encoding="utf-8"))
        state2["created_at"] = 1000.0
        state2["updated_at"] = 1045.6
        (run_dir2 / "run.json").write_text(json.dumps(state2), encoding="utf-8")
        assert compute_metrics(run_dir2)["duration_seconds"] == 45.6

        wf_run = tmp_path / "wf_dur"
        (wf_run / ".ra" / "workflow").mkdir(parents=True)
        (wf_run / ".ra" / "workflow" / "step1.json").write_text(
            json.dumps({"status": "complete", "seconds": 12.5, "text": "# Summary\nDone."}),
            encoding="utf-8",
        )
        (wf_run / ".ra" / "workflow" / "step2.json").write_text(
            json.dumps({"status": "complete", "seconds": 7.5, "text": "## Details\nMore."}),
            encoding="utf-8",
        )
        m_wf = compute_metrics(wf_run)
        assert m_wf["duration_seconds"] == 20.0
        assert m_wf["word_count"] > 0

    def test_claim_grounding_pass_rate_metric(self, run_dir):
        report = json.loads((run_dir / "gates_report.json").read_text(encoding="utf-8"))
        report["results"].append({
            "name": "claim_grounding",
            "passed": False,
            "severity": "blocking",
            "failures": ["MISMATCHED [k1]"],
            "details": {
                "total_links": 4,
                "counts": {
                    "supported": 2,
                    "weak": 1,
                    "mismatched": 1,
                    "retracted": 0,
                    "undefined_key": 0,
                },
            },
        })
        (run_dir / "gates_report.json").write_text(json.dumps(report), encoding="utf-8")
        m = compute_metrics(run_dir)
        assert m["claim_grounding_pass_rate"] == 0.75


class TestThresholds:
    TASK = {
        "id": "t",
        "min_words": 900,
        "min_citations": 10,
        "citation_pass_rate": 0.9,
        "min_figures": 1,
        "budget_usd": 1.0,
    }

    def test_passing_task(self, run_dir):
        m = compute_metrics(run_dir)
        assert check_thresholds(m, self.TASK) == []

    def test_word_floor_violation(self, run_dir):
        m = compute_metrics(run_dir)
        failures = check_thresholds(m, {**self.TASK, "min_words": 99_999})
        assert any("word_count" in f for f in failures)

    def test_citation_floor_violation(self, run_dir):
        m = compute_metrics(run_dir)
        failures = check_thresholds(m, {**self.TASK, "min_citations": 50})
        assert any("citations_count" in f for f in failures)

    def test_budget_violation(self, run_dir):
        m = compute_metrics(run_dir)
        failures = check_thresholds(m, {**self.TASK, "budget_usd": 0.10})
        assert any("budget_usd" in f for f in failures)

    def test_missing_sections_surfaced_from_gate_report(self, run_dir):
        report = json.loads((run_dir / "gates_report.json").read_text(encoding="utf-8"))
        report["results"][1]["failures"] = ["missing sections: Discussion"]
        (run_dir / "gates_report.json").write_text(json.dumps(report))
        m = compute_metrics(run_dir)
        failures = check_thresholds(m, {**self.TASK,
                                        "expect_sections": ["Discussion"]})
        assert any("missing sections" in f for f in failures)

    def test_expect_sections_does_not_match_prose_substrings_in_docx(self, tmp_path):
        from docx import Document

        run_dir = _build_run_dir(tmp_path)
        doc = Document()
        doc.add_heading("1. Introduction", level=1)
        doc.add_paragraph(
            "In this study we discuss our methods and results in plain prose without headings."
        )
        doc.save(str(run_dir / "final" / "manuscript.docx"))

        m = compute_metrics(run_dir)
        failures = check_thresholds(
            m,
            {
                "id": "t",
                "expect_sections": ["Introduction", "Methods", "Results"],
                "require_gates_passed": False,
            },
        )
        assert any("missing sections: Methods, Results" in f for f in failures)

    def test_expect_sections_matches_markdown_headings_not_body_words(self, tmp_path):
        run_dir = tmp_path / "md_run"
        run_dir.mkdir()
        (run_dir / "response.md").write_text(
            "# Cover Letter\n"
            "We describe our methods and triage matrix in this paragraph.\n\n"
            "## Reviewer 1\n"
            "Detailed point-by-point response.\n",
            encoding="utf-8",
        )
        m = compute_metrics(run_dir)
        failures = check_thresholds(
            m,
            {
                "id": "t",
                "expect_sections": ["Cover Letter", "Triage Matrix", "Reviewer 1"],
                "require_gates_passed": False,
            },
        )
        assert any("missing sections: Triage Matrix" in f for f in failures)
        assert not any("Cover Letter" in f or "Reviewer 1" in f for f in failures)

    def test_claim_grounding_threshold_optional_and_enforced_when_configured(self, run_dir):
        m = compute_metrics(run_dir)
        # Optional when not set in task
        assert check_thresholds(m, self.TASK) == []
        # Enforced when configured in task
        failures_missing = check_thresholds(m, {**self.TASK, "claim_grounding_pass_rate": 0.9})
        assert any("claim_grounding_pass_rate" in f for f in failures_missing)
        m["claim_grounding_pass_rate"] = 0.95
        assert check_thresholds(m, {**self.TASK, "claim_grounding_pass_rate": 0.9}) == []


class TestLoadTask:
    def test_valid_task(self, tmp_path):
        p = tmp_path / "t.yaml"
        p.write_text(yaml.safe_dump({"id": "x", "query": "write", "min_words": 10}))
        task = load_task(p)
        assert task["id"] == "x"

    def test_missing_query_rejected(self, tmp_path):
        p = tmp_path / "t.yaml"
        p.write_text(yaml.safe_dump({"id": "x"}))
        with pytest.raises(ValueError, match="query"):
            load_task(p)

    def test_golden_tasks_in_repo_are_valid(self):
        from research_assistant.workflows import get_workflow_registry

        registry = get_workflow_registry()
        tasks_dir = Path(__file__).parent.parent / "eval" / "golden_tasks"
        files = sorted(tasks_dir.glob("*.yaml"))
        assert len(files) == 7
        by_id: dict[str, dict] = {}
        for f in files:
            raw_text = f.read_text(encoding="utf-8")
            assert ".tex" not in raw_text.lower(), f"{f.name} should not have stale LaTeX assertions"
            assert "latex" not in raw_text.lower(), f"{f.name} should stay Word-first"
            task = load_task(f)
            assert task.get("query", "").strip()
            assert task.get("budget_usd"), f"{f.name} should cap budget_usd"
            wf_id = task.get("workflow_id")
            assert wf_id in registry.workflows, f"{f.name} missing valid workflow_id: {wf_id!r}"
            by_id[task["id"]] = task

        assert by_id["peer_review_rebuttal"]["workflow_id"] == "rebuttal"
        assert by_id["reproducible_data_analysis"]["workflow_id"] == "data_analysis"
        assert by_id["fem_short_paper"]["workflow_id"] == "paper"


def test_eval_run_task_handles_empty_paper_directory_and_expect_sections(tmp_path, monkeypatch):
    import asyncio

    from research_assistant import api as api_mod
    from research_assistant.eval import runner as eval_runner

    async def fake_empty_gen(**_kw):
        yield {"type": "result", "paper_directory": ""}

    monkeypatch.setattr(api_mod, "generate_paper", fake_empty_gen)
    res_empty = asyncio.run(eval_runner.run_task({"id": "t1", "query": "q"}, "m", tmp_path))
    assert res_empty["passed"] is False
    assert "no output directory" in res_empty["threshold_failures"][0]

    run_dir = _build_run_dir(tmp_path)
    (run_dir / "gates_report.json").write_text(json.dumps({
        "passed": False,
        "results": [{"name": "document", "passed": False, "failures": ["missing sections: Discussion"]}],
    }), encoding="utf-8")

    async def fake_ok_gen(**_kw):
        yield {"type": "result", "paper_directory": str(run_dir)}

    monkeypatch.setattr(api_mod, "generate_paper", fake_ok_gen)
    res_sections = asyncio.run(
        eval_runner.run_task({"id": "t2", "query": "q", "expect_sections": ["Discussion"]}, "m", tmp_path)
    )
    assert res_sections["passed"] is False
    assert "_gates_raw" not in res_sections
    assert "_docx_headings" not in res_sections
    assert any("missing sections" in f for f in res_sections["threshold_failures"])


@pytest.mark.parametrize("workflow_id", ["rebuttal", "data_analysis", "research_sprint"])
def test_eval_run_task_routes_declarative_workflows_and_data_files(
    tmp_path, monkeypatch, workflow_id
):
    import asyncio

    from research_assistant.eval import runner as eval_runner
    from research_assistant.workflows import runner as wf_runner

    out_dir = tmp_path / f"out_{workflow_id}"
    out_dir.mkdir()
    (out_dir / "report.md").write_text(
        "# Cover Letter\nResponse content.\n\n## Findings\nVerified findings.\n",
        encoding="utf-8",
    )
    captured: dict = {}

    async def fake_run_workflow(**kwargs):
        captured.update(kwargs)
        yield {"type": "usage", "budget": {"cost_usd": 0.15, "total_tokens": 1200, "turns": 4}}
        yield {"type": "result", "status": "success", "output_dir": str(out_dir)}

    monkeypatch.setattr(wf_runner, "run_registered_workflow", fake_run_workflow)

    task = {
        "id": f"task_{workflow_id}",
        "workflow_id": workflow_id,
        "query": "run declarative workflow",
        "data_files": ["data/sample.csv"],
        "expect_sections": ["Cover Letter", "Findings"],
        "require_gates_passed": False,
        "budget_usd": 1.0,
    }
    report = asyncio.run(eval_runner.run_task(task, "test-model", tmp_path))
    assert captured["workflow"].id == workflow_id
    assert captured["data_files"] == ["data/sample.csv"]
    assert report["workflow_id"] == workflow_id
    assert report["cost_usd"] == 0.15
    assert report["passed"] is True
    assert "_docx_headings" not in report


def test_eval_run_task_passes_data_files_to_paper_and_rejects_unknown_workflow(
    tmp_path, monkeypatch
):
    import asyncio

    from research_assistant import api as api_mod
    from research_assistant.eval import runner as eval_runner

    run_dir = _build_run_dir(tmp_path)
    captured: dict = {}

    async def fake_paper(**kwargs):
        captured.update(kwargs)
        yield {"type": "result", "paper_directory": str(run_dir)}

    monkeypatch.setattr(api_mod, "generate_paper", fake_paper)
    report = asyncio.run(
        eval_runner.run_task(
            {
                "id": "paper_with_data",
                "workflow_id": "paper",
                "query": "paper query",
                "data_files": ["metrics.csv"],
                "min_words": 500,
            },
            "test-model",
            tmp_path,
        )
    )
    assert captured["data_files"] == ["metrics.csv"]
    assert report["workflow_id"] == "paper"
    assert report["passed"] is True

    with pytest.raises(ValueError, match="unknown workflow_id"):
        asyncio.run(
            eval_runner.run_task(
                {"id": "bad", "workflow_id": "nonexistent_wf", "query": "q"},
                "test-model",
                tmp_path,
            )
        )
