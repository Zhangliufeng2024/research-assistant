"""Durable queue -> BackgroundTaskHub integration tests."""

import asyncio

from research_assistant.runtime import BackgroundTaskHub, PlatformStore
from research_assistant.runtime import scheduler_dispatcher as dispatcher_module
from research_assistant.runtime.scheduler_dispatcher import (
    _clear_rerun_checkpoints,
    build_scheduler_dispatcher,
)
from research_assistant.workflows import get_workflow_registry


def test_scheduler_dispatcher_launches_and_attaches_task(tmp_path, monkeypatch):
    async def fake_generate_paper(**_kwargs):
        yield {"type": "progress", "stage": "initialization", "message": "ok"}
        yield {"type": "result", "status": "success", "output_dir": str(tmp_path / "writing_outputs")}

    monkeypatch.setattr(dispatcher_module, "generate_paper", fake_generate_paper)
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)
    _dispatchers, dispatch = build_scheduler_dispatcher(
        store=store, hub=hub, cwd=tmp_path, project=project,
        source_store=None, default_model="test-model",
    )
    job = store.enqueue_job(
        project_id=project["id"], workflow_id="single",
        payload={"query": "验证后台任务"},
    )
    claimed = store.claim_job(worker_id="test")
    assert claimed and claimed["id"] == job["id"]

    asyncio.run(dispatch(claimed))
    row = store.list_jobs(project["id"])[0]
    assert row["task_id"]
    task = store.get_task(row["task_id"])
    assert task and task["status"] == "complete"
    assert store.read_events(row["task_id"])


def test_rerun_clears_target_and_downstream_checkpoints(tmp_path):
    workflow = get_workflow_registry().get_workflow("research_sprint")
    root = tmp_path / "out" / ".ra" / "workflow"
    root.mkdir(parents=True)
    for step in workflow.steps:
        (root / f"{step.id}.json").write_text("{}", encoding="utf-8")
    _clear_rerun_checkpoints(tmp_path / "out", workflow, "evidence")
    assert (root / "scope.json").is_file()
    assert not (root / "evidence.json").exists()
    assert not (root / "action.json").exists()


def test_resource_backpressure_defers_without_consuming_attempt(tmp_path):
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    job = store.enqueue_job(
        project_id=project["id"], workflow_id="single", payload={"model": "shared"},
    )
    claimed = store.claim_job(worker_id="test")
    assert claimed and claimed["attempts"] == 1
    deferred = store.defer_job(job["id"], delay=0.25, reason="provider busy")
    assert deferred and deferred["status"] == "queued"
    assert deferred["attempts"] == 0
    assert deferred["last_error"] == "provider busy"


def test_resource_lease_is_shared_between_store_processes(tmp_path):
    path = tmp_path / ".ra" / "platform.sqlite3"
    first = PlatformStore(path)
    second = PlatformStore(path)
    project = first.ensure_project(tmp_path)
    job = first.enqueue_job(project_id=project["id"], workflow_id="single")
    other = first.enqueue_job(project_id=project["id"], workflow_id="single")
    lease = first.acquire_resource_lease(
        resource_key="provider:model", worker_id="one", job_id=job["id"], max_slots=1,
    )
    assert lease
    assert second.acquire_resource_lease(
        resource_key="provider:model", worker_id="two", job_id=other["id"], max_slots=1,
    ) is None
    assert second.release_resource_lease(lease["id"])
    assert second.acquire_resource_lease(
        resource_key="provider:model", worker_id="two", job_id=other["id"], max_slots=1,
    )


def test_persisted_custom_workflow_gets_generic_dispatcher(tmp_path):
    """项目内持久化的自定义工作流必须能被后台队列执行。

    此前 dispatchers 只含内置 id，引用自定义 id 的作业一律
    「未注册工作流执行器」失败。构建函数应补注册通用 dispatch；
    内置 id 优先，用户把定义存成内置 id 也不会顶掉内置版。
    """
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)
    store.save_workflow_definition(
        project_id=project["id"], workflow_id="custom_flow",
        definition={
            "title": "自定义流程", "description": "",
            "steps": [{"id": "s1", "title": "第一步", "role": "planner", "prompt": "p"}],
        },
    )
    # 禁用的定义不注册
    store.save_workflow_definition(
        project_id=project["id"], workflow_id="disabled_flow",
        definition={"steps": []}, enabled=False,
    )
    dispatchers, dispatch = build_scheduler_dispatcher(
        store=store, hub=hub, cwd=tmp_path, project=project,
        source_store=None, default_model="test-model",
    )
    builtin = {"single", *dispatcher_module.registry_ids(get_workflow_registry())}
    assert builtin.issubset(dispatchers.keys())
    assert "custom_flow" in dispatchers  # 自定义 id 可查得
    assert callable(dispatchers["custom_flow"])
    # 注册的是通用执行器：dispatch 的持久化回退能解码该定义（不必真跑 LLM）
    workflow = dispatcher_module._persisted_workflow(store, project["id"], "custom_flow")
    assert workflow is not None
    assert [step.id for step in workflow.steps] == ["s1"]
    assert "disabled_flow" not in dispatchers
    # 内置优先：即便把定义存成内置 id，注册表仍只含内置 + 自定义，不覆盖内置项
    store.save_workflow_definition(
        project_id=project["id"], workflow_id="research_sprint",
        definition={"steps": [{"id": "x", "role": "nonexistent_role"}]},
    )
    rebuilt, _ = build_scheduler_dispatcher(
        store=store, hub=hub, cwd=tmp_path, project=project,
        source_store=None, default_model="test-model",
    )
    assert set(rebuilt) == builtin | {"custom_flow"}


def test_cancelled_background_job_marks_cancelled_and_picks_fresh_instructions(tmp_path, monkeypatch):
    captured_instructions: list[str] = []

    async def fake_cancelled_paper(**kwargs):
        captured_instructions.append(str(kwargs.get("project_instructions") or ""))
        if kwargs.get("cancel_event") is not None:
            kwargs["cancel_event"].set()
        yield {"type": "progress", "stage": "cancelled", "message": "cancelled"}
        yield {"type": "result", "status": "cancelled"}

    monkeypatch.setattr(dispatcher_module, "generate_paper", fake_cancelled_paper)
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    store.update_project_instructions(project["id"], instructions="updated live instructions")
    hub = BackgroundTaskHub(store)
    _dispatchers, dispatch = build_scheduler_dispatcher(
        store=store, hub=hub, cwd=tmp_path, project=project,
        source_store=None, default_model="test-model",
    )
    store.enqueue_job(
        project_id=project["id"], workflow_id="single",
        payload={"query": "cancel test"},
    )
    claimed = store.claim_job(worker_id="test")
    assert claimed
    asyncio.run(dispatch(claimed))
    row = store.list_jobs(project["id"])[0]
    assert row["status"] == "cancelled"
    assert captured_instructions == ["updated live instructions"]


def test_scheduler_dispatcher_stages_prior_chat_sources(tmp_path, monkeypatch):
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
    _dispatchers, dispatch = build_scheduler_dispatcher(
        store=store, hub=hub, cwd=tmp_path, project=project,
        source_store=None, default_model="test-model",
    )
    job = store.enqueue_job(
        project_id=project["id"],
        workflow_id="paper",
        payload={"query": "Promote idea", "source_session_id": "sess_promote"},
    )
    claimed = store.claim_job(worker_id="test")
    assert claimed and claimed["id"] == job["id"]

    asyncio.run(dispatch(claimed))
    out_dir = tmp_path / str(captured["output_dir"])
    index_file = out_dir / "sources" / "prior_chat" / "INDEX.md"
    assert index_file.is_file()
    assert "lit_review.md" in index_file.read_text(encoding="utf-8")
    assert "sources/prior_chat/INDEX.md" in str(captured.get("retrieval_block") or "")


def test_scheduler_dispatcher_inherits_env_budget_and_allows_payload_override(tmp_path, monkeypatch):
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
    _dispatchers, dispatch = build_scheduler_dispatcher(
        store=store, hub=hub, cwd=tmp_path, project=project,
        source_store=None, default_model="test-model",
    )
    job = store.enqueue_job(
        project_id=project["id"],
        workflow_id="single",
        payload={"query": "budget baseline", "max_cost_usd": 3.5},
    )
    claimed = store.claim_job(worker_id="test")
    assert claimed and claimed["id"] == job["id"]

    asyncio.run(dispatch(claimed))
    limits = captured["budget_limits"]
    assert limits.max_cost_usd == 3.5
    assert limits.max_total_tokens == 50000
    assert limits.max_turns == 30
    assert limits.max_wall_seconds == 600.0


def test_dispatcher_persists_allocated_output_dir_for_crash_recovery(tmp_path, monkeypatch):
    seen_dirs: list[str] = []

    async def fake_generate_paper(**kwargs):
        seen_dirs.append(str(kwargs.get("output_dir")))
        yield {"type": "progress", "stage": "initialization", "message": "ok"}
        yield {"type": "result", "status": "success", "output_dir": kwargs.get("output_dir")}

    monkeypatch.setattr(dispatcher_module, "generate_paper", fake_generate_paper)
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)
    _dispatchers, dispatch = build_scheduler_dispatcher(
        store=store, hub=hub, cwd=tmp_path, project=project,
        source_store=None, default_model="test-model",
    )
    store.enqueue_job(
        project_id=project["id"], workflow_id="single",
        payload={"query": "crash recovery output dir"},
    )
    claimed = store.claim_job(worker_id="w1")
    assert claimed
    asyncio.run(dispatch(claimed))

    row = store.list_jobs(project["id"])[0]
    assert row["payload"]["output_dir"] == seen_dirs[0]

    # Simulate crash recovery / re-claim with persisted payload: must reuse same output_dir.
    asyncio.run(dispatch(row))
    assert seen_dirs[1] == seen_dirs[0]


def test_dispatcher_defers_job_on_active_output_dir_conflict(tmp_path):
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

    _dispatchers, dispatch = build_scheduler_dispatcher(
        store=store, hub=hub, cwd=tmp_path, project=project,
        source_store=None, default_model="test-model",
    )
    job = store.enqueue_job(
        project_id=project["id"], workflow_id="single",
        payload={"query": "conflicting run", "output_dir": str(out_dir)},
    )
    claimed = store.claim_job(worker_id="w1")
    assert claimed and claimed["attempts"] == 1

    asyncio.run(dispatch(claimed))
    row = store.list_jobs(project["id"])[0]
    assert row["id"] == job["id"]
    assert row["status"] == "queued"
    assert row["attempts"] == 0
    assert "已有正在运行的任务" in row["last_error"]


def test_dispatcher_waits_for_hub_stop_on_lease_loss_cancellation(tmp_path, monkeypatch):
    import pytest

    task_exited = False
    started = asyncio.Event()

    async def slow_generate_paper(**kwargs):
        nonlocal task_exited
        try:
            started.set()
            yield {"type": "progress", "stage": "initialization", "message": "running"}
            await asyncio.sleep(10)
        finally:
            await asyncio.sleep(0.05)
            task_exited = True

    monkeypatch.setattr(dispatcher_module, "generate_paper", slow_generate_paper)
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)
    _dispatchers, dispatch = build_scheduler_dispatcher(
        store=store, hub=hub, cwd=tmp_path, project=project,
        source_store=None, default_model="test-model",
    )
    store.enqueue_job(
        project_id=project["id"], workflow_id="single",
        payload={"query": "lease lost stop wait"},
    )
    claimed = store.claim_job(worker_id="w1")
    assert claimed

    async def _run():
        runner = asyncio.create_task(dispatch(claimed))
        await asyncio.wait_for(started.wait(), timeout=2.0)
        assert hub.handles
        runner.cancel()
        with pytest.raises(asyncio.CancelledError):
            await runner
        assert task_exited is True

    asyncio.run(_run())


