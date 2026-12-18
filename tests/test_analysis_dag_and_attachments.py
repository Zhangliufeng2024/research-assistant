"""T2 回归：analysis 阶段入任务 DAG + paper 任务附件挂载与实证分析快照。"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from research_assistant.agent import AgentResult
from research_assistant.pipeline import runner
from research_assistant.pipeline.artifacts import (
    PIPELINE_STAGE_ORDER,
    ArtifactStore,
    normalize_pipeline_stage,
)
from research_assistant.pipeline.stages import (
    _discover_data_files,
    run_analysis_stage,
)
from research_assistant.runtime import BackgroundTaskHub, PlatformStore, build_task_dispatcher
from research_assistant.runtime import scheduler_dispatcher as dispatcher_module
from research_assistant.runtime import task_hub as task_hub_module
from research_assistant.workflows import get_workflow_registry


def _plan() -> Any:
    return runner._parse_plan(json.dumps({
        "paper_title": "Attachment Study",
        "paper_type": "research_paper",
        "venue": "TestConf",
        "sections": [
            {
                "name": "results",
                "title": "Results",
                "description": "Empirical findings",
                "estimated_words": 200,
                "search_queries": ["empirical"],
            },
        ],
        "figures": [],
        "total_estimated_words": 400,
        "citation_target": 1,
    }))


class _SessionStub:
    def finish(self, *_args: Any, **_kwargs: Any) -> None:
        return None


class _BudgetStub:
    def snapshot(self) -> dict[str, Any]:
        return {}


def test_paper_workflow_includes_analysis_node() -> None:
    registry = get_workflow_registry()
    wf = registry.get_workflow("paper")
    wf.validate(registry.roles)
    assert [s.id for s in wf.steps] == [
        "plan",
        "analysis",
        "research",
        "figures",
        "assemble",
        "gates",
        "finalize",
    ]
    analysis = next(s for s in wf.steps if s.id == "analysis")
    assert analysis.role == "data_analyst"
    assert analysis.depends_on == ("plan",)
    assert "analysis" in {step["id"] for step in task_hub_module.PAPER_WORKFLOW}


def test_task_hub_analysis_step_transitions_without_drop(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)
    task_id = "t" + "a" * 11
    store.create_task(task_id=task_id, project_id=project["id"], query="q", mode="pipeline")
    store.create_steps(task_id, list(task_hub_module.PAPER_WORKFLOW))

    hub._persist_frame(task_id, {
        "type": "progress", "stage": "planning", "details": {"step_id": "plan"},
    })
    statuses = {s["id"]: s["status"] for s in store.list_steps(task_id)}
    assert statuses["plan"] == "running"

    hub._persist_frame(task_id, {
        "type": "progress", "stage": "research", "details": {"step_id": "analysis"},
    })
    statuses = {s["id"]: s["status"] for s in store.list_steps(task_id)}
    assert statuses["plan"] == "done"
    assert statuses["analysis"] == "running"

    hub._persist_frame(task_id, {
        "type": "progress",
        "stage": "research",
        "details": {"step_id": "analysis", "status": "done"},
    })
    statuses = {s["id"]: s["status"] for s in store.list_steps(task_id)}
    assert statuses["analysis"] == "done"

    hub._persist_frame(task_id, {
        "type": "progress", "stage": "research", "details": {"step_id": "research"},
    })
    hub._persist_frame(task_id, {
        "type": "progress", "stage": "writing", "details": {"step_id": "assemble"},
    })
    statuses = {s["id"]: s["status"] for s in store.list_steps(task_id)}
    assert statuses["analysis"] == "done"
    assert statuses["research"] == "done"
    assert statuses["figures"] == "done"
    assert statuses["assemble"] == "running"
    assert task_hub_module._step_for_frame({"stage": "analysis"}) == "analysis"


def test_reset_steps_from_analysis_resets_analysis_and_downstream(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    task_id = "t" + "b" * 11
    store.create_task(task_id=task_id, project_id=project["id"], query="q", mode="pipeline")
    store.create_steps(task_id, list(task_hub_module.PAPER_WORKFLOW))
    for sid in ("plan", "analysis", "research", "figures", "assemble", "gates", "finalize"):
        store.update_step(task_id, sid, status="done")

    reset_ids = task_hub_module.reset_steps_from(store, task_id, "analysis")
    assert reset_ids == ["analysis", "research", "figures", "assemble", "gates", "finalize"]
    statuses = {s["id"]: s["status"] for s in store.list_steps(task_id)}
    assert statuses["plan"] == "done"
    assert statuses["analysis"] == "pending"


def test_artifacts_stage_order_includes_analysis_and_invalidates_downstream(tmp_path: Path) -> None:
    assert normalize_pipeline_stage("analysis") == "analysis"
    assert PIPELINE_STAGE_ORDER.index("analysis") < PIPELINE_STAGE_ORDER.index("research_figures")

    out_dir = tmp_path / "out"
    (out_dir / "sources").mkdir(parents=True)
    (out_dir / "references").mkdir(parents=True)
    files = {
        "plan.json": out_dir / ".ra" / "artifacts" / "plan.json",
        "analysis_metrics": out_dir / "sources" / "metrics.json",
        "analysis_summary": out_dir / "sources" / "analysis_summary.md",
        "analysis_snapshot": out_dir / "sources" / "analysis_snapshot.json",
        "summary_results": out_dir / "sources" / "summary_results.md",
        "bib_results": out_dir / "sources" / "bib_results.bib",
    }
    files["plan.json"].parent.mkdir(parents=True, exist_ok=True)
    for key, path in files.items():
        path.write_text(f"{key}\n", encoding="utf-8")

    store = ArtifactStore(out_dir)
    store.register("plan.json", files["plan.json"], stage="plan")
    store.register("analysis_metrics", files["analysis_metrics"], stage="analysis")
    store.register("analysis_summary", files["analysis_summary"], stage="analysis")
    store.register("analysis_snapshot", files["analysis_snapshot"], stage="analysis")
    store.register("summary_results", files["summary_results"], stage="research_figures")
    store.register("bib_results", files["bib_results"], stage="research_figures")

    removed = store.invalidate_from_stage("analysis")
    assert "plan.json" not in removed
    assert {"analysis_metrics", "analysis_summary", "analysis_snapshot"} <= set(removed)
    assert {"summary_results", "bib_results"} <= set(removed)
    assert store.get("plan.json") is not None
    assert not (out_dir / "sources" / "metrics.json").exists()
    assert not (out_dir / "sources" / "analysis_snapshot.json").exists()
    assert (out_dir / ".ra" / "artifacts" / "plan.json").is_file()


@pytest.mark.asyncio
async def test_run_analysis_stage_writes_snapshot_scripts_hashes_metrics(tmp_path: Path) -> None:
    work_dir = tmp_path / "ws"
    work_dir.mkdir()
    out_dir = tmp_path / "out"
    sources_dir = out_dir / "sources"
    sources_dir.mkdir(parents=True)
    task_data_dir = out_dir / "data"
    task_data_dir.mkdir(parents=True)
    data_file = task_data_dir / "experiment.csv"
    data_file.write_text("group,score\nA,10\nB,20\n", encoding="utf-8")

    async def fake_agent_runner(
        stage_name: str,
        prompt: str,
        system_prompt: str,
        box: list[Any],
        **kwargs: Any,
    ):
        assert stage_name == "analysis"
        assert str(data_file.resolve()) in prompt
        scripts_dir = out_dir / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        (scripts_dir / "analysis_deadbeef.py").write_text(
            "import pandas as pd\nprint('analysis')\n", encoding="utf-8",
        )
        (sources_dir / "metrics.json").write_text(
            json.dumps({
                "datasets": [{"path": "data/experiment.csv", "rows": 2}],
                "metrics": {"mean_diff": 10.0, "p_value": 0.002},
                "tables": [],
            }),
            encoding="utf-8",
        )
        (sources_dir / "analysis_summary.md").write_text(
            "| group | mean |\n|---|---|\n| A | 10 |\n", encoding="utf-8",
        )
        box.append(AgentResult(text_output="analysis ok", stop_reason="end_turn"))
        yield {"type": "progress", "message": "stub-analysis"}

    store = ArtifactStore(out_dir)
    out_state: dict[str, Any] = {}
    frames = [
        frame async for frame in run_analysis_stage(
            plan=_plan(),
            work_dir=work_dir,
            sources_dir=sources_dir,
            data_files=None,
            store=store,
            session=_SessionStub(),
            budget=_BudgetStub(),
            idea_block="",
            data_text="",
            instructions_for=lambda _key: "",
            agent_runner=fake_agent_runner,
            cancelled_fn=lambda: False,
            out_state=out_state,
        )
    ]

    assert any(
        f.get("type") == "progress"
        and isinstance(f.get("details"), dict)
        and f["details"].get("step_id") == "analysis"
        and f["details"].get("status") == "done"
        for f in frames
    )
    snapshot_path = sources_dir / "analysis_snapshot.json"
    assert snapshot_path.is_file()
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    expected_sha = hashlib.sha256(data_file.read_bytes()).hexdigest()
    assert snapshot["inputs"] == [
        {"path": "data/experiment.csv", "sha256": expected_sha, "size": data_file.stat().st_size},
    ]
    assert snapshot["inputs_hash"]
    assert snapshot["scripts"][0]["path"] == "scripts/analysis_deadbeef.py"
    assert "import pandas as pd" in snapshot["scripts"][0]["content"]
    assert snapshot["metrics"]["metrics"]["mean_diff"] == 10.0
    assert snapshot["metrics"]["metrics"]["p_value"] == 0.002

    assert store.get("analysis_metrics") is not None
    assert store.get("analysis_metrics").stage == "analysis"
    assert store.get("analysis_summary") is not None
    assert store.get("analysis_summary").stage == "analysis"
    snapshot_entry = store.get("analysis_snapshot")
    assert snapshot_entry is not None
    assert snapshot_entry.stage == "analysis"
    assert snapshot_entry.inputs_hash == snapshot["inputs_hash"]
    assert "analysis_metrics" in out_state["analysis_dep_keys"]
    assert "analysis_summary" in out_state["analysis_dep_keys"]


@pytest.mark.asyncio
async def test_run_analysis_stage_skips_when_no_data_files(tmp_path: Path) -> None:
    work_dir = tmp_path / "ws"
    work_dir.mkdir()
    out_dir = tmp_path / "out"
    sources_dir = out_dir / "sources"
    sources_dir.mkdir(parents=True)

    async def should_not_run(*_args: Any, **_kwargs: Any):
        raise AssertionError("analysis agent must not run without data files")
        yield {}

    out_state: dict[str, Any] = {}
    frames = [
        frame async for frame in run_analysis_stage(
            plan=_plan(),
            work_dir=work_dir,
            sources_dir=sources_dir,
            data_files=None,
            store=ArtifactStore(out_dir),
            session=_SessionStub(),
            budget=_BudgetStub(),
            idea_block="",
            data_text="",
            instructions_for=lambda _key: "",
            agent_runner=should_not_run,
            cancelled_fn=lambda: False,
            out_state=out_state,
        )
    ]
    assert frames[-1]["details"] == {"step_id": "analysis", "status": "skipped"}
    assert out_state["analysis_block"] == ""
    assert out_state["cancelled"] is False


def test_discover_data_files_prefers_task_output_dir_attachments(tmp_path: Path) -> None:
    work_dir = tmp_path / "ws"
    (work_dir / "data").mkdir(parents=True)
    (work_dir / "data" / "experiment.csv").write_text("orig\n", encoding="utf-8")
    out_dir = tmp_path / "out"
    (out_dir / "data").mkdir(parents=True)
    task_copy = out_dir / "data" / "experiment.csv"
    task_copy.write_text("copy\n", encoding="utf-8")

    found = _discover_data_files(work_dir, None, output_dir=out_dir)
    assert found == [task_copy.resolve()]


def test_paper_attachments_csv_xlsx_docx_pdf_land_in_task_directory(tmp_path: Path) -> None:
    from research_assistant.core import process_data_files

    work_dir = tmp_path / "ws"
    work_dir.mkdir()
    attachments = {
        "exp.csv": b"group,score\nA,10\nB,20\n",
        "table.xlsx": b"PK\x03\x04placeholder",
        "manuscript.docx": b"PK\x03\x04placeholder",
        "reference.pdf": b"%PDF-1.4\n",
    }
    paths: list[Path] = []
    for name, payload in attachments.items():
        path = work_dir / name
        path.write_bytes(payload)
        paths.append(path)

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    processed = process_data_files(work_dir, paths, str(out_dir), delete_originals=False)
    assert processed is not None
    assert (out_dir / "data" / "exp.csv").is_file()
    assert (out_dir / "data" / "table.xlsx").is_file()
    assert (out_dir / "drafts" / "manuscript.docx").is_file()
    assert (out_dir / "sources" / "reference.pdf").is_file()

    discovered = _discover_data_files(work_dir, None, output_dir=out_dir)
    assert {p.name for p in discovered} == {"exp.csv", "table.xlsx"}


def test_dispatcher_passes_fenced_data_files_to_paper_generate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    data_file = workspace / "data" / "experiment.csv"
    data_file.parent.mkdir(parents=True)
    data_file.write_text("x,y\n1,2\n", encoding="utf-8")

    captured: list[Any] = []

    async def fake_generate_paper(**kwargs: Any):
        captured.append(kwargs.get("data_files"))
        yield {"type": "progress", "stage": "initialization", "message": "ok"}
        yield {"type": "result", "status": "success", "output_dir": kwargs.get("output_dir")}

    monkeypatch.setattr(dispatcher_module, "generate_paper", fake_generate_paper)
    store = PlatformStore(workspace / ".ra" / "platform.sqlite3")
    project = store.ensure_project(workspace)
    hub = BackgroundTaskHub(store)
    dispatch = build_task_dispatcher(
        store=store,
        hub=hub,
        cwd=workspace,
        project=project,
        source_store=None,
        default_model="test-model",
    )

    async def _run() -> None:
        handle = dispatch("paper", {
            "query": "analyze experiment.csv",
            "data_files": ["data/experiment.csv", "../outside/secret.csv"],
        })
        await asyncio.wait_for(handle.task, timeout=3.0)

    asyncio.run(_run())
    assert captured == [[str(data_file.resolve())]]
