"""Regression tests for phase0/phase1 runtime hardening."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import pytest

from research_assistant.runtime import (
    BackgroundTaskHub,
    PlatformStore,
    build_task_dispatcher,
)
from research_assistant.runtime import scheduler_dispatcher as dispatcher_module
from research_assistant.runtime.task_hub import TaskHandle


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
    dispatch = build_task_dispatcher(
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

    async def _run():
        h1 = dispatch("single", {"query": "single fenced", "data_files": mixed_files})
        await asyncio.wait_for(h1.task, timeout=3.0)
        h2 = dispatch("research_sprint", {"query": "wf fenced", "data_files": ["../outside/secret.csv"]})
        await asyncio.wait_for(h2.task, timeout=3.0)

    asyncio.run(_run())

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
        dispatch = build_task_dispatcher(
            store=store,
            hub=hub,
            cwd=tmp_path,
            project=project,
            source_store=None,
            default_model="test-model",
        )

        h1 = dispatch("single", {"query": "first", "output_dir": "writing_outputs/shared_run"})
        await asyncio.wait_for(started.wait(), timeout=2.0)

        active_id = hub.has_active_output_dir(shared_out / "." / ".." / "shared_run")
        assert active_id is not None

        with pytest.raises(RuntimeError, match="已有正在运行的任务"):
            dispatch("single", {"query": "second", "output_dir": str(shared_out)})

        release.set()
        await asyncio.wait_for(h1.task, timeout=2.0)
        assert hub.has_active_output_dir(shared_out) is None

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
