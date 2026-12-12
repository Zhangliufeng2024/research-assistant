"""Regression tests for phase0/phase1 runtime hardening."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import pytest

from research_assistant.runtime import (
    BackgroundTaskHub,
    DurableScheduler,
    PlatformStore,
)
from research_assistant.runtime import scheduler_dispatcher as dispatcher_module
from research_assistant.runtime.scheduler import _DETACHED_TASKS
from research_assistant.runtime.scheduler_dispatcher import build_scheduler_dispatcher
from research_assistant.runtime.task_hub import TaskHandle


def test_defer_job_preserves_retry_budget_across_repeated_defers(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    job = store.enqueue_job(
        project_id=project["id"],
        workflow_id="single",
        payload={"query": "backpressure"},
        max_attempts=1,
    )

    # Repeated claim + defer cycles must not exhaust max_attempts=1.
    for round_idx in range(3):
        claimed = store.claim_job(worker_id=f"w-{round_idx}")
        assert claimed is not None
        assert claimed["attempts"] == 1
        deferred = store.defer_job(
            job["id"],
            delay=0.25,
            reason=f"busy-{round_idx}",
        )
        assert deferred is not None
        assert deferred["status"] == "queued"
        assert deferred["attempts"] == 0
        assert deferred["last_error"] == f"busy-{round_idx}"
        # Make run_after immediately eligible for the next claim check.
        with store._connect() as conn:
            conn.execute("UPDATE job_queue SET run_after = 0 WHERE id = ?", (job["id"],))

    final_claim = store.claim_job(worker_id="w-final")
    assert final_claim is not None
    assert final_claim["attempts"] == 1
    store.complete_job(job["id"])
    row = store.list_jobs(project["id"])[0]
    assert row["status"] == "complete"

    # Calling defer_job on a non-running job must not touch attempts.
    late = store.defer_job(job["id"], reason="late")
    assert late is not None
    assert late["status"] == "complete"
    assert late["attempts"] == 1


def test_dispatcher_fences_data_files_for_paper_and_workflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_file = outside_dir / "secret.csv"
    outside_file.write_text("secret\n", encoding="utf-8")

    inside_rel = workspace / "data" / "sample.csv"
    inside_rel.parent.mkdir(parents=True)
    inside_rel.write_text("x,y\n1,2\n", encoding="utf-8")
    inside_abs = workspace / "extra.txt"
    inside_abs.write_text("notes\n", encoding="utf-8")

    captured: list[list[str] | None] = []

    async def fake_generate_paper(**kwargs):
        captured.append(kwargs.get("data_files"))
        yield {"type": "progress", "stage": "initialization", "message": "ok"}
        yield {"type": "result", "status": "success", "output_dir": kwargs.get("output_dir")}

    async def fake_run_workflow(**kwargs):
        captured.append(kwargs.get("data_files"))
        yield {"type": "progress", "stage": "scope", "message": "ok"}
        yield {"type": "result", "status": "success", "output_dir": str(kwargs.get("output_dir"))}

    monkeypatch.setattr(dispatcher_module, "generate_paper", fake_generate_paper)
    monkeypatch.setattr(dispatcher_module, "run_registered_workflow", fake_run_workflow)

    store = PlatformStore(workspace / ".ra" / "platform.sqlite3")
    project = store.ensure_project(workspace)
    hub = BackgroundTaskHub(store)
    _dispatchers, dispatch = build_scheduler_dispatcher(
        store=store,
        hub=hub,
        cwd=workspace,
        project=project,
        source_store=None,
        default_model="test-model",
    )

    mixed_files = [
        "data/sample.csv",
        str(inside_abs),
        "../outside/secret.csv",
        str(outside_file),
        "data/missing.csv",
        "data/sample.csv",  # duplicate
    ]

    job_single = store.enqueue_job(
        project_id=project["id"],
        workflow_id="single",
        payload={"query": "single fenced", "data_files": mixed_files},
    )
    claimed_single = store.claim_job(worker_id="w1")
    assert claimed_single and claimed_single["id"] == job_single["id"]
    asyncio.run(dispatch(claimed_single))

    job_wf = store.enqueue_job(
        project_id=project["id"],
        workflow_id="research_sprint",
        payload={"query": "wf fenced", "data_files": ["../outside/secret.csv"]},
    )
    claimed_wf = store.claim_job(worker_id="w1")
    assert claimed_wf and claimed_wf["id"] == job_wf["id"]
    asyncio.run(dispatch(claimed_wf))

    assert captured[0] == [str(inside_rel.resolve()), str(inside_abs.resolve())]
    assert captured[1] is None


def test_task_hub_has_active_output_dir_and_dispatcher_mutex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)
    shared_out = tmp_path / "writing_outputs" / "shared_run"
    shared_out.mkdir(parents=True)

    async def main() -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        async def blocking_generate(**kwargs):
            started.set()
            await release.wait()
            yield {"type": "result", "status": "success", "output_dir": kwargs.get("output_dir")}

        monkeypatch.setattr(dispatcher_module, "generate_paper", blocking_generate)
        _dispatchers, dispatch = build_scheduler_dispatcher(
            store=store,
            hub=hub,
            cwd=tmp_path,
            project=project,
            source_store=None,
            default_model="test-model",
        )

        job1 = store.enqueue_job(
            project_id=project["id"],
            workflow_id="single",
            payload={"query": "first", "output_dir": "writing_outputs/shared_run"},
        )
        claimed1 = store.claim_job(worker_id="w1")
        assert claimed1 and claimed1["id"] == job1["id"]

        task1 = asyncio.create_task(dispatch(claimed1))
        await asyncio.wait_for(started.wait(), timeout=2.0)

        active_id = hub.has_active_output_dir(shared_out / "." / ".." / "shared_run")
        assert active_id is not None

        job2 = store.enqueue_job(
            project_id=project["id"],
            workflow_id="single",
            payload={"query": "second", "output_dir": str(shared_out)},
        )
        claimed2 = store.claim_job(worker_id="w2")
        assert claimed2 and claimed2["id"] == job2["id"]

        await dispatch(claimed2)
        deferred = next(r for r in store.list_jobs(project["id"]) if r["id"] == job2["id"])
        assert deferred["status"] == "queued"
        assert deferred["attempts"] == 0
        assert "已有正在运行的任务" in deferred["last_error"]

        with pytest.raises(RuntimeError, match="已有正在运行的任务"):
            await dispatch({"workflow_id": "single", "payload": {"query": "synthetic", "output_dir": str(shared_out)}})

        release.set()
        await asyncio.wait_for(task1, timeout=2.0)
        assert hub.has_active_output_dir(shared_out) is None

    asyncio.run(main())


def test_lease_loss_cascades_to_hub_stop_without_writeback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)

    async def main() -> None:
        started = asyncio.Event()
        halted = asyncio.Event()
        ran_to_end = asyncio.Event()

        async def slow_generate(**kwargs):
            cancel_event = kwargs["cancel_event"]
            started.set()
            yield {"type": "progress", "stage": "initialization", "message": "working"}
            try:
                try:
                    await asyncio.wait_for(cancel_event.wait(), timeout=5.0)
                except TimeoutError:
                    ran_to_end.set()
                    yield {"type": "result", "status": "completed"}
                    return
                halted.set()
                yield {"type": "result", "status": "cancelled"}
            except asyncio.CancelledError:
                halted.set()
                raise

        monkeypatch.setattr(dispatcher_module, "generate_paper", slow_generate)
        dispatchers, _dispatch = build_scheduler_dispatcher(
            store=store,
            hub=hub,
            cwd=tmp_path,
            project=project,
            source_store=None,
            default_model="test-model",
        )

        job = store.enqueue_job(
            project_id=project["id"],
            workflow_id="single",
            payload={"query": "lease loss cascade"},
        )
        claimed = store.claim_job(worker_id="w1", lease_seconds=0.6)
        assert claimed and claimed["id"] == job["id"]
        # Force payload lease seconds to 0.6s for fast renewal heartbeat.
        claimed["payload"]["_lease_seconds"] = 0.6

        # Simulate lease loss on the very first renewal attempt.
        monkeypatch.setattr(store, "renew_job_lease", lambda *a, **k: False)

        sched = DurableScheduler(store, worker_id="w1")
        for wf_id, fn in dispatchers.items():
            sched.register(wf_id, fn)

        run_task = asyncio.create_task(sched._run_claimed(claimed))
        await asyncio.wait_for(started.wait(), timeout=2.0)
        await asyncio.wait_for(halted.wait(), timeout=3.0)
        await asyncio.wait_for(run_task, timeout=3.0)
        assert not ran_to_end.is_set()

        # Job row must not be marked complete or failed by the lost worker.
        row = store.list_jobs(project["id"])[0]
        assert row["status"] == "running"
        assert row["task_id"]
        # Wait briefly for BackgroundTaskHub._drive to finalize cancellation.
        for _ in range(30):
            task_rec = store.get_task(row["task_id"])
            if task_rec and task_rec["status"] == "cancelled":
                break
            await asyncio.sleep(0.02)
        assert store.get_task(row["task_id"])["status"] == "cancelled"
        assert hub.live_task(row["task_id"]) is None

    asyncio.run(main())


def test_scheduler_stop_drain_true_cancels_detached_tasks(tmp_path: Path) -> None:
    async def main() -> None:
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        project = store.ensure_project(tmp_path)
        store.enqueue_job(project_id=project["id"], workflow_id="fake")

        sched1 = DurableScheduler(store, poll_seconds=0.25)
        entered = asyncio.Event()
        cancelled = asyncio.Event()

        async def fake_dispatcher(_job):
            entered.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        sched1.register("fake", fake_dispatcher)
        sched1.start()
        await asyncio.wait_for(entered.wait(), timeout=3.0)

        await asyncio.wait_for(sched1.stop(drain=False), timeout=2.0)
        assert not cancelled.is_set()
        assert any(not t.done() for t in _DETACHED_TASKS)

        sched2 = DurableScheduler(store, poll_seconds=0.25)
        await asyncio.wait_for(sched2.stop(drain=True), timeout=3.0)
        assert cancelled.is_set()
        assert not [t for t in _DETACHED_TASKS if not t.done()]

    asyncio.run(main())


def test_task_hub_drive_logs_sqlite_error_on_failure_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)

    async def failing_runner(_handle: TaskHandle):
        yield {"type": "progress", "stage": "work", "message": "ok"}
        raise RuntimeError("runner exploded")

    async def main() -> None:
        handle = hub.start(
            project_id=project["id"],
            query="sql error logging",
            mode="single",
            runner_factory=failing_runner,
        )
        # Break _persist_frame right after start so error/done frame writes fail.
        monkeypatch.setattr(
            hub,
            "_persist_frame",
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("sqlite locked")),
        )
        with caplog.at_level(logging.WARNING, logger="research_assistant.runtime.task_hub"):
            assert handle.task is not None
            await handle.task
        assert handle.status == "failed"
        assert handle.task_id not in hub.handles
        assert any("持久化或推送任务" in rec.message for rec in caplog.records)

    asyncio.run(main())
