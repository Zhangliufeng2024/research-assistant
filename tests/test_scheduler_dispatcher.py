"""In-process BackgroundTaskHub & task_dispatcher integration tests."""

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from research_assistant.runtime import (
    BackgroundTaskHub,
    PlatformStore,
    build_task_dispatcher,
    start_janitor_loop,
)
from research_assistant.runtime import scheduler_dispatcher as dispatcher_module
from research_assistant.runtime.scheduler_dispatcher import _clear_rerun_checkpoints
from research_assistant.web.app import create_app
from research_assistant.workflows import get_workflow_registry


def test_task_dispatcher_launches_and_completes_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_generate_paper(**_kwargs):
        yield {"type": "progress", "stage": "initialization", "message": "ok"}
        yield {"type": "result", "status": "success", "output_dir": str(tmp_path / "writing_outputs")}

    monkeypatch.setattr(dispatcher_module, "generate_paper", fake_generate_paper)
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)
    dispatch = build_task_dispatcher(
        store=store, hub=hub, cwd=tmp_path, project=project,
        source_store=None, default_model="test-model",
    )

    async def _run():
        handle = dispatch("single", {"query": "验证后台任务"})
        await asyncio.wait_for(handle.task, timeout=3.0)
        return handle.task_id

    task_id = asyncio.run(_run())
    task = store.get_task(task_id)
    assert task and task["status"] == "complete"
    assert store.read_events(task_id)


def test_rerun_clears_target_and_downstream_checkpoints(tmp_path: Path) -> None:
    workflow = get_workflow_registry().get_workflow("research_sprint")
    root = tmp_path / "out" / ".ra" / "workflow"
    root.mkdir(parents=True)
    for step in workflow.steps:
        (root / f"{step.id}.json").write_text("{}", encoding="utf-8")
    _clear_rerun_checkpoints(tmp_path / "out", workflow, "evidence")
    assert (root / "scope.json").is_file()
    assert not (root / "evidence.json").exists()
    assert not (root / "action.json").exists()


def test_dispatcher_stages_prior_chat_sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src_dir = tmp_path / ".ra" / "outputs" / "sess_promote" / "sources"
    src_dir.mkdir(parents=True)
    (src_dir / "lit_review.md").write_text("# Wind Load Synthesis\nKey finding\n", encoding="utf-8")

    captured: dict[str, object] = {}

    async def fake_generate_paper(**kwargs):
        captured.update(kwargs)
        yield {"type": "progress", "stage": "initialization", "message": "ok"}
        yield {"type": "result", "status": "success", "output_dir": kwargs.get("output_dir")}

    monkeypatch.setattr(dispatcher_module, "generate_paper", fake_generate_paper)
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)
    dispatch = build_task_dispatcher(
        store=store, hub=hub, cwd=tmp_path, project=project,
        source_store=None, default_model="test-model",
    )

    async def _run():
        handle = dispatch("paper", {"query": "Promote idea", "source_session_id": "sess_promote"})
        await asyncio.wait_for(handle.task, timeout=3.0)

    asyncio.run(_run())
    out_dir = tmp_path / str(captured["output_dir"])
    index_file = out_dir / "sources" / "prior_chat" / "INDEX.md"
    assert index_file.is_file()
    assert "lit_review.md" in index_file.read_text(encoding="utf-8")
    assert "sources/prior_chat/INDEX.md" in str(captured.get("retrieval_block") or "")


def test_dispatcher_inherits_env_budget_and_allows_payload_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RA_MAX_COST_USD", "12.5")
    monkeypatch.setenv("RA_MAX_TOKENS", "50000")
    monkeypatch.setenv("RA_MAX_TURNS", "30")
    monkeypatch.setenv("RA_MAX_WALL_SECONDS", "600")

    captured: dict[str, object] = {}

    async def fake_generate_paper(**kwargs):
        captured.update(kwargs)
        yield {"type": "progress", "stage": "initialization", "message": "ok"}
        yield {"type": "result", "status": "success", "output_dir": kwargs.get("output_dir")}

    monkeypatch.setattr(dispatcher_module, "generate_paper", fake_generate_paper)
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)
    dispatch = build_task_dispatcher(
        store=store, hub=hub, cwd=tmp_path, project=project,
        source_store=None, default_model="test-model",
    )

    async def _run():
        handle = dispatch("single", {"query": "budget baseline", "max_cost_usd": 3.5})
        await asyncio.wait_for(handle.task, timeout=3.0)

    asyncio.run(_run())
    limits = captured["budget_limits"]
    assert limits.max_cost_usd == 3.5  # type: ignore[attr-defined]
    assert limits.max_total_tokens == 50000  # type: ignore[attr-defined]
    assert limits.max_turns == 30  # type: ignore[attr-defined]
    assert limits.max_wall_seconds == 600.0  # type: ignore[attr-defined]


def test_dispatcher_rejects_active_output_dir_conflict(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)
    out_dir = tmp_path / "writing_outputs" / "shared_paper"
    out_dir.mkdir(parents=True)
    store.create_task(
        task_id="active-other", project_id=project["id"],
        query="other", mode="pipeline", output_dir=str(out_dir),
    )
    store.update_task("active-other", status="running")

    dispatch = build_task_dispatcher(
        store=store, hub=hub, cwd=tmp_path, project=project,
        source_store=None, default_model="test-model",
    )

    async def _run():
        with pytest.raises(RuntimeError, match="已有正在运行的任务"):
            dispatch("single", {"query": "conflicting run", "output_dir": str(out_dir)})

    asyncio.run(_run())


def test_task_hub_enforces_max_concurrency(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store, max_concurrency=1)
    active = 0
    peak = 0

    async def worker(_ctx):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.05)
        active -= 1
        yield {"type": "result", "status": "success"}

    async def _run():
        h1 = hub.start(
            project_id=project["id"], query="one", mode="workflow", runner_factory=worker,
        )
        h2 = hub.start(
            project_id=project["id"], query="two", mode="workflow", runner_factory=worker,
        )
        await asyncio.gather(h1.task, h2.task)

    asyncio.run(_run())
    assert peak == 1


def test_reconcile_startup_state_marks_stale_tasks_interrupted(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    for tid, st in (("t_run", "running"), ("t_queue", "queued"), ("t_stop", "stopping"), ("t_done", "complete")):
        store.create_task(task_id=tid, project_id=project["id"], query=tid, mode="pipeline")
        store.update_task(tid, status=st)

    summary = store.reconcile_startup_state()
    assert summary["tasks"] == 3
    assert store.get_task("t_run")["status"] == "interrupted"  # type: ignore[index]
    assert store.get_task("t_queue")["status"] == "interrupted"  # type: ignore[index]
    assert store.get_task("t_stop")["status"] == "interrupted"  # type: ignore[index]
    assert store.get_task("t_done")["status"] == "complete"  # type: ignore[index]


def test_janitor_loop_cancels_cleanly(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    store.ensure_project(tmp_path)

    async def _run():
        task = start_janitor_loop(tmp_path, store, interval_seconds=0.02)
        assert task is not None
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert task.done()

    asyncio.run(_run())


def test_rebuttal_run_endpoint_dispatches_via_task_hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dispatched: list[tuple[str, dict]] = []

    class _DummyHandle:
        task_id = "reb-task-1"

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RA_DISABLE_API_TOKEN", "1")
    app = create_app()
    with TestClient(app) as client:
        monkeypatch.setattr(
            app.state,
            "task_dispatcher",
            lambda wf_id, payload: (dispatched.append((wf_id, payload)), _DummyHandle())[1],
        )
        empty_res = client.post("/api/research/rebuttal/run", json={"query": "  "})
        assert empty_res.status_code == 422

        ok_res = client.post("/api/research/rebuttal/run", json={"query": "Revise section 2"})
        assert ok_res.status_code == 200
        assert ok_res.json() == {"ok": True, "task_id": "reb-task-1", "workflow_id": "rebuttal"}
        assert dispatched == [("rebuttal", {"query": "Revise section 2"})]
