"""End-to-end tests for deleting historical tasks (store, TaskHub, REST API)."""

from __future__ import annotations

from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from research_assistant.runtime import PlatformStore  # noqa: E402
from research_assistant.runtime.task_hub import (  # noqa: E402
    BackgroundTaskHub,
    TaskHandle,
    UnsafeOutputPathError,
)
from research_assistant.web.routes import router as api_router  # noqa: E402


def _make_app(tmp_path: Path) -> tuple[FastAPI, PlatformStore, BackgroundTaskHub, dict]:
    out = tmp_path / "writing_outputs"
    out.mkdir(parents=True, exist_ok=True)
    store = PlatformStore(tmp_path / ".ra" / "platform.db")
    project = store.ensure_project(tmp_path, name="test-proj")
    hub = BackgroundTaskHub(store)

    app = FastAPI()
    app.include_router(api_router, prefix="/api")
    app.state.cwd = tmp_path
    app.state.model = "test-model"
    app.state.output_folder = out
    app.state.platform_store = store
    app.state.project = project
    app.state.task_hub = hub
    app.state.active_tasks = {}
    return app, store, hub, project


def _seed_task_with_relations(
    store: PlatformStore,
    project_id: str,
    *,
    task_id: str,
    status: str = "complete",
    output_dir: str | None = None,
    query: str = "测试删除任务",
) -> None:
    store.create_task(
        task_id=task_id,
        project_id=project_id,
        query=query,
        mode="pipeline",
        output_dir=output_dir,
        metadata={"workflow_id": "paper"},
    )
    store.update_task(task_id, status=status)
    store.create_steps(task_id, [{"id": "plan", "title": "规划", "role": "planner"}])
    store.append_event(task_id, {"type": "status", "message": "done"})
    store.create_agent_approval(
        project_id=project_id,
        task_id=task_id,
        agent_id="plan",
        tool_name="write_file",
        summary="approval",
    )
    store.create_notification(
        project_id=project_id,
        kind="task_complete",
        title="完成",
        object_type="task",
        object_id=task_id,
    )
    job = store.enqueue_job(
        project_id=project_id,
        workflow_id="paper",
        task_id=task_id,
        payload={"query": query},
    )
    with store._lock, store._connect() as conn:
        conn.execute(
            "INSERT INTO resource_leases(id, resource_key, worker_id, job_id, lease_until, created_at, updated_at) "
            "VALUES(?, 'llm', 'w-1', ?, 9999999999, 1.0, 1.0)",
            (f"lease-{task_id}", job["id"]),
        )
    store.create_thread(project_id=project_id, title="讨论", source_task_id=task_id)
    store.create_research_run(project_id=project_id, task_id=task_id, workflow_id="paper")
    store.create_analysis_run(project_id=project_id, task_id=task_id, script_path="run.py")
    store.review_artifact(
        project_id=project_id,
        artifact_path="writing_outputs/run_1/paper.md",
        status="pending",
        task_id=task_id,
    )


def test_delete_completed_and_failed_task_cleans_relations_without_fk_errors(tmp_path: Path):
    app, store, _hub, project = _make_app(tmp_path)
    run_dir = tmp_path / "writing_outputs" / "run_done"
    run_dir.mkdir(parents=True)
    (run_dir / "paper.md").write_text("# Done", encoding="utf-8")

    _seed_task_with_relations(
        store,
        project["id"],
        task_id="task-done",
        status="complete",
        output_dir=str(run_dir),
    )
    _seed_task_with_relations(
        store,
        project["id"],
        task_id="task-failed",
        status="failed",
        output_dir=None,
    )

    with TestClient(app) as client:
        # Delete completed task (default delete_output=False keeps directory)
        resp = client.delete("/api/tasks/task-done")
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "task_id": "task-done", "output_deleted": False}
        assert run_dir.is_dir()

        # Verify task, detail, and scheduler jobs no longer return task-done
        assert all(t["id"] != "task-done" for t in client.get("/api/tasks").json())
        assert client.get("/api/tasks/task-done").status_code == 404
        assert all(j.get("task_id") != "task-done" for j in client.get("/api/scheduler/jobs").json())

        # Delete failed task too
        resp2 = client.delete("/api/tasks/task-failed")
        assert resp2.status_code == 200
        assert resp2.json()["ok"] is True
        assert client.get("/api/tasks").json() == []
        assert client.get("/api/scheduler/jobs").json() == []

    # Verify DB integrity and no orphan child rows
    with store._lock, store._connect() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        for table in (
            "task_steps",
            "task_events",
            "agent_runs",
            "agent_approvals",
            "job_queue",
            "resource_leases",
        ):
            assert conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM notifications WHERE object_type = 'task'"
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM provenance_edges WHERE from_type = 'task' OR to_type = 'task'"
            ).fetchone()[0]
            == 0
        )
        assert conn.execute("SELECT task_id FROM research_runs").fetchone()[0] is None
        assert conn.execute("SELECT task_id FROM analysis_runs").fetchone()[0] is None
        assert conn.execute("SELECT task_id FROM artifact_reviews").fetchone()[0] is None
        assert conn.execute("SELECT source_task_id FROM threads").fetchone()[0] is None


def test_delete_active_task_returns_409_and_nonexistent_returns_404(tmp_path: Path):
    app, store, hub, project = _make_app(tmp_path)
    out_dir = tmp_path / "writing_outputs" / "active_run"
    out_dir.mkdir(parents=True)

    store.create_task(
        task_id="task-running",
        project_id=project["id"],
        query="正在运行",
        mode="pipeline",
        output_dir=str(out_dir),
    )
    store.update_task("task-running", status="running")

    store.create_task(
        task_id="task-handle-live",
        project_id=project["id"],
        query="内存活跃",
        mode="pipeline",
        output_dir=str(out_dir),
    )
    store.update_task("task-handle-live", status="complete")
    hub.handles["task-handle-live"] = TaskHandle(
        task_id="task-handle-live",
        query="内存活跃",
        project_id=project["id"],
        status="running",
    )

    # Another project's task should return 404
    other_dir = tmp_path / "other_ws"
    other_dir.mkdir()
    other_proj = store.ensure_project(other_dir, name="other")
    store.create_task(
        task_id="task-other-proj",
        project_id=other_proj["id"],
        query="跨项目",
        mode="pipeline",
    )
    store.update_task("task-other-proj", status="complete")

    with TestClient(app) as client:
        assert client.delete("/api/tasks/does-not-exist").status_code == 404
        assert client.delete("/api/tasks/task-other-proj").status_code == 404

        r1 = client.delete("/api/tasks/task-running?delete_output=true")
        assert r1.status_code == 409
        assert "运行中" in r1.json()["detail"]
        assert store.get_task("task-running") is not None
        assert out_dir.is_dir()

        r2 = client.delete("/api/tasks/task-handle-live")
        assert r2.status_code == 409
        assert store.get_task("task-handle-live") is not None


def test_delete_output_true_removes_fenced_dir_and_rejects_escape_paths(tmp_path: Path):
    app, store, hub, project = _make_app(tmp_path)

    # 1. Valid directory inside writing_outputs/
    valid_dir = tmp_path / "writing_outputs" / "20261212_paper"
    valid_dir.mkdir(parents=True)
    (valid_dir / "draft.md").write_text("hello", encoding="utf-8")
    store.upsert_artifact("sess-1", valid_dir / "draft.md", workspace=tmp_path, project_id=project["id"])

    store.create_task(
        task_id="task-valid-out",
        project_id=project["id"],
        query="可删目录",
        mode="pipeline",
        output_dir=str(valid_dir),
    )
    store.update_task("task-valid-out", status="complete")

    # 2. Valid directory inside outputs/ (relative path)
    outputs_sub = tmp_path / "outputs" / "20261212_sprint"
    outputs_sub.mkdir(parents=True)
    (outputs_sub / "report.md").write_text("report", encoding="utf-8")
    store.create_task(
        task_id="task-outputs-rel",
        project_id=project["id"],
        query="相对路径输出",
        mode="workflow:research_sprint",
        output_dir="outputs/20261212_sprint",
    )
    store.update_task("task-outputs-rel", status="complete")

    # 3. Escape path outside workspace
    outside_dir = tmp_path.parent / f"{tmp_path.name}_outside_evil"
    outside_dir.mkdir(exist_ok=True)
    (outside_dir / "keep.txt").write_text("do not delete", encoding="utf-8")
    store.create_task(
        task_id="task-escape",
        project_id=project["id"],
        query="越界路径",
        mode="pipeline",
        output_dir=str(outside_dir),
    )
    store.update_task("task-escape", status="complete")

    # 4. Forbidden root path (writing_outputs itself)
    store.create_task(
        task_id="task-root-out",
        project_id=project["id"],
        query="根目录本身",
        mode="pipeline",
        output_dir=str(tmp_path / "writing_outputs"),
    )
    store.update_task("task-root-out", status="complete")

    # 5. Non-output directory inside workspace (src/)
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "main.py").write_text("print(1)", encoding="utf-8")
    store.create_task(
        task_id="task-src-dir",
        project_id=project["id"],
        query="源码目录",
        mode="pipeline",
        output_dir=str(src_dir),
    )
    store.update_task("task-src-dir", status="complete")

    with TestClient(app) as client:
        ok1 = client.delete("/api/tasks/task-valid-out?delete_output=true")
        assert ok1.status_code == 200
        assert ok1.json() == {"ok": True, "task_id": "task-valid-out", "output_deleted": True}
        assert not valid_dir.exists()
        assert store.search_artifacts("draft.md", project_id=project["id"]) == []

        ok2 = client.delete("/api/tasks/task-outputs-rel?delete_output=true")
        assert ok2.status_code == 200
        assert ok2.json()["output_deleted"] is True
        assert not outputs_sub.exists()

        for bad_id in ("task-escape", "task-root-out", "task-src-dir"):
            bad = client.delete(f"/api/tasks/{bad_id}?delete_output=true")
            assert bad.status_code == 403
            assert store.get_task(bad_id) is not None

        assert outside_dir.is_dir()
        assert (outside_dir / "keep.txt").is_file()
        assert (tmp_path / "writing_outputs").is_dir()
        assert (src_dir / "main.py").is_file()

    # Direct TaskHub unit check for UnsafeOutputPathError and active-dir occupation
    with pytest.raises(UnsafeOutputPathError):
        hub.delete_task("task-escape", delete_output=True, workspace=tmp_path)


def test_delete_output_rejects_dir_occupied_by_another_active_task(tmp_path: Path):
    app, store, hub, project = _make_app(tmp_path)
    shared_dir = tmp_path / "writing_outputs" / "shared_run"
    shared_dir.mkdir(parents=True)
    (shared_dir / "paper.md").write_text("keep", encoding="utf-8")

    store.create_task(
        task_id="task-old",
        project_id=project["id"],
        query="旧任务",
        mode="pipeline",
        output_dir=str(shared_dir),
    )
    store.update_task("task-old", status="failed")

    store.create_task(
        task_id="task-new-active",
        project_id=project["id"],
        query="新活跃任务",
        mode="pipeline",
        output_dir=str(shared_dir),
    )
    store.update_task("task-new-active", status="running")

    with TestClient(app) as client:
        resp = client.delete("/api/tasks/task-old?delete_output=true")
        assert resp.status_code == 409
        assert shared_dir.is_dir()
        assert store.get_task("task-old") is not None

    # Clean up handles if any
    assert hub.delete_task("task-old", delete_output=False) is not None
