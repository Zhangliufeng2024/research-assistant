"""阶段重跑互斥（BUG-WEB-7）回归：同一 output_dir 禁止并发双跑。"""

from __future__ import annotations

import asyncio

import pytest

from research_assistant.runtime.stage_rerun import start_paper_stage_rerun
from research_assistant.runtime.task_hub import BackgroundTaskHub, TaskHandle


class _StubHub(BackgroundTaskHub):
    def __init__(self, handles):  # noqa: D107 - 测试替身
        self.handles = handles
        self.started = 0

    def start(self, **kwargs):  # noqa: D102
        self.started += 1
        return TaskHandle(
            task_id="new", query="q", project_id="p",
            output_dir=kwargs.get("output_dir"),
        )


def _task_record(output_dir):
    return {"id": "t-old", "output_dir": output_dir, "query": "研究问题"}


def test_conflict_blocks_second_rerun(tmp_path):
    paper = tmp_path / "writing_outputs" / "paper_a"
    paper.mkdir(parents=True)
    running = TaskHandle(
        task_id="t-live", query="q", project_id="p",
        output_dir=str(paper), status="running",
    )
    hub = _StubHub({"t-live": running})
    with pytest.raises(RuntimeError, match="已有正在运行的任务"):
        start_paper_stage_rerun(
            hub=hub, store=object(), project={"id": "p"}, cwd=tmp_path,
            task_record=_task_record(str(paper)), start_from_stage="assemble",
            generate_fn=lambda **_: None,
        )
    assert hub.started == 0


def test_finished_task_allows_rerun(tmp_path):
    paper = tmp_path / "writing_outputs" / "paper_b"
    paper.mkdir(parents=True)
    done = TaskHandle(
        task_id="t-done", query="q", project_id="p",
        output_dir=str(paper), status="complete",
    )
    hub = _StubHub({"t-done": done})
    handle = start_paper_stage_rerun(
        hub=hub, store=object(), project={"id": "p"}, cwd=tmp_path,
        task_record=_task_record(str(paper)), start_from_stage="assemble",
        generate_fn=lambda **_: None,
    )
    assert hub.started == 1
    assert handle.output_dir == str(paper)


def test_different_output_dir_not_blocked(tmp_path):
    paper_a = tmp_path / "writing_outputs" / "a"
    paper_b = tmp_path / "writing_outputs" / "b"
    paper_a.mkdir(parents=True)
    paper_b.mkdir(parents=True)
    running = TaskHandle(
        task_id="t-a", query="q", project_id="p",
        output_dir=str(paper_a), status="running",
    )
    hub = _StubHub({"t-a": running})
    start_paper_stage_rerun(
        hub=hub, store=object(), project={"id": "p"}, cwd=tmp_path,
        task_record=_task_record(str(paper_b)), start_from_stage="assemble",
        generate_fn=lambda **_: None,
    )
    assert hub.started == 1


def test_handle_records_output_dir_on_start(tmp_path):
    # 互斥依赖 handle.output_dir；start() 必须把它落到句柄上，否则检查恒失效
    class _Store:
        def create_task(self, **kwargs):
            return {}

        def create_steps(self, task_id, steps):
            return None

        def update_task(self, *a, **k):
            return None

    async def _run():
        hub = BackgroundTaskHub(store=_Store())
        handle = hub.start(
            project_id="p", query="q", mode="pipeline",
            runner_factory=lambda h: None,
            output_dir=str(tmp_path / "out"),
        )
        assert handle.output_dir == str(tmp_path / "out")
        handle.cancel_event.set()
        if handle.task is not None:
            await asyncio.gather(handle.task, return_exceptions=True)

    asyncio.run(_run())


def test_has_active_output_dir_checks_sqlite_tasks_cross_process(tmp_path):
    from research_assistant.runtime import PlatformStore

    db_path = tmp_path / ".ra" / "platform.sqlite3"
    store_proc1 = PlatformStore(db_path)
    store_proc2 = PlatformStore(db_path)
    project = store_proc1.ensure_project(tmp_path)
    paper = tmp_path / "writing_outputs" / "cross_proc"
    paper.mkdir(parents=True)

    store_proc1.create_task(
        task_id="t-proc1", project_id=project["id"],
        query="q", mode="pipeline", output_dir=str(paper),
    )
    store_proc1.update_task("t-proc1", status="running")

    hub_proc2 = BackgroundTaskHub(store_proc2)
    assert hub_proc2.has_active_output_dir(paper) == "t-proc1"

    store_proc1.update_task("t-proc1", status="complete")
    assert hub_proc2.has_active_output_dir(paper) is None
