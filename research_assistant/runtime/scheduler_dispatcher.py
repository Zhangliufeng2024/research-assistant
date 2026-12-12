"""Host-level dispatcher for durable research workflow jobs.

The WebSocket is only an observer/interactive launcher.  This module owns the
same launch contract for durable queue jobs so a browser can disappear without
stopping a scheduled or background run.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
from pathlib import Path
from typing import Any

from ..api import generate_paper
from ..config import resolve_model
from ..core import safe_resolve
from ..kernel.approval import QueueApprover
from ..kernel.budget import BudgetLimits
from ..models import IdeaSpec
from ..pipeline.context_staging import stage_prior_chat_sources
from ..workflows import get_workflow_registry
from ..workflows.runner import run_registered_workflow
from .approval_push import push_platform_approval
from .output_alloc import allocate_output_dir as _allocate_output_dir
from .platform_store import PlatformStore
from .task_hub import BackgroundTaskHub

logger = logging.getLogger(__name__)


def _fence_data_files(cwd: Path, data_files: Any, *, limit: int = 100) -> list[str] | None:
    """Validate and resolve payload ``data_files`` inside workspace *cwd*."""
    if not isinstance(data_files, list):
        return None
    checked: list[str] = []
    seen: set[str] = set()
    for item in data_files[:limit]:
        if not isinstance(item, str):
            continue
        raw_path = item.strip()
        if not raw_path:
            continue
        candidate = Path(raw_path)
        if not candidate.anchor:
            candidate = cwd / candidate
        try:
            resolved = safe_resolve(candidate, cwd)
        except ValueError:
            logger.warning("拒绝越界 data_file: %s（围栏 %s）", raw_path, cwd)
            continue
        if not resolved.is_file():
            logger.warning("拒绝不存在的 data_file: %s", raw_path)
            continue
        key = os.path.normcase(str(resolved))
        if key in seen:
            continue
        seen.add(key)
        checked.append(str(resolved))
    return checked or None


def _safe_output_dir(cwd: Path, value: object) -> Path | None:
    if not value:
        return None
    path = Path(str(value))
    if not path.is_absolute():
        path = cwd / path
    path = path.resolve()
    safe_resolve(path, cwd)
    if path.exists() and not path.is_dir():
        raise ValueError("任务产物目录不是目录")
    path.mkdir(parents=True, exist_ok=True)
    return path


def _persisted_workflow(store: PlatformStore, project_id: str, workflow_id: str) -> Any | None:
    """Decode a project-saved workflow using only registered Agent roles."""
    from ..workflows.registry import WorkflowDefinition, WorkflowStep

    rows = store.list_workflow_definitions(project_id, workflow_id=workflow_id, limit=1)
    if not rows:
        return None
    definition = rows[0].get("definition") or {}
    raw_steps = definition.get("steps") if isinstance(definition, dict) else None
    if not isinstance(raw_steps, list):
        return None
    steps: list[WorkflowStep] = []
    for raw in raw_steps:
        if not isinstance(raw, dict) or not str(raw.get("id") or "").strip():
            return None
        deps = raw.get("depends_on") or raw.get("dependencies") or []
        if not isinstance(deps, (list, tuple)):
            return None
        steps.append(WorkflowStep(
            id=str(raw["id"]), title=str(raw.get("title") or raw["id"]),
            role=str(raw.get("role") or ""), depends_on=tuple(str(x) for x in deps),
            prompt=str(raw.get("prompt") or ""),
        ))
    workflow = WorkflowDefinition(
        id=workflow_id,
        title=str(definition.get("title") or workflow_id),
        description=str(definition.get("description") or ""),
        steps=tuple(steps),
    )
    workflow.validate(get_workflow_registry().roles)
    return workflow


def _clear_rerun_checkpoints(output_dir: Path, workflow: Any, step_id: str) -> None:
    """Invalidate a node and all descendants while retaining upstream results."""
    known = {step.id for step in workflow.steps}
    if step_id not in known:
        raise ValueError(f"工作流节点不存在: {step_id}")
    descendants = {step_id}
    changed = True
    while changed:
        changed = False
        for step in workflow.steps:
            if step.id not in descendants and any(parent in descendants for parent in step.depends_on):
                descendants.add(step.id)
                changed = True
    checkpoint_root = output_dir / ".ra" / "workflow"
    for current in descendants:
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in current)
        (checkpoint_root / f"{safe}.json").unlink(missing_ok=True)


def build_scheduler_dispatcher(*, store: PlatformStore, hub: BackgroundTaskHub,
                               cwd: Path, project: dict[str, Any], source_store: Any,
                               default_model: str) -> tuple[dict[str, Any], Any]:
    """Return built-in workflow dispatchers and the shared dispatch function."""

    async def dispatch(job: dict[str, Any]) -> None:
        raw_payload = job.get("payload")
        payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
        workflow_id = str(job.get("workflow_id") or payload.get("workflow_id") or "").strip()
        registry = get_workflow_registry()
        if workflow_id == "single":
            workflow = None
        else:
            try:
                workflow = registry.get_workflow(workflow_id)
            except KeyError:
                workflow = _persisted_workflow(store, project["id"], workflow_id)
                if workflow is None:
                    raise ValueError(f"未知工作流: {workflow_id}") from None

        query = str(payload.get("query") or f"后台执行：{workflow.title if workflow is not None else '单 Agent 任务'}").strip()
        if not query:
            raise ValueError("后台任务缺少 query")
        output_dir = _safe_output_dir(cwd, payload.get("output_dir"))
        if output_dir is None:
            output_dir = _allocate_output_dir(cwd, query)
            payload["output_dir"] = str(output_dir)
            if job.get("id") and hasattr(store, "update_job_payload_output_dir"):
                await asyncio.to_thread(
                    store.update_job_payload_output_dir,
                    str(job["id"]),
                    str(output_dir),
                )
        if hasattr(hub, "has_active_output_dir") and hub.has_active_output_dir(output_dir):
            if job.get("id") and hasattr(store, "defer_job"):
                await asyncio.to_thread(
                    store.defer_job,
                    str(job["id"]),
                    delay=2.0,
                    reason="该论文输出目录已有正在运行的任务，等待其结束后重试",
                    worker_id=str(payload.get("_worker_id") or "") or None,
                )
                return
            raise RuntimeError(
                "该论文输出目录已有正在运行的任务，请先停止后再启动新任务"
            )
        rerun_step = str(payload.get("rerun_step") or "").strip()
        if rerun_step:
            if workflow is None or workflow_id in {"single", "paper"}:
                raise ValueError("当前工作流不支持节点级重跑")
            _clear_rerun_checkpoints(output_dir, workflow, rerun_step)
        model = resolve_model(payload.get("model") or None)
        provider = payload.get("provider")
        source_session_id = str(payload.get("source_session_id") or "").strip() or None
        include_context = payload.get("include_context", True) is not False
        raw_handoff = str(payload.get("handoff_mode") or "").strip().lower()
        handoff_mode = "plan" if raw_handoff == "plan" else "summary"
        env_limits = BudgetLimits.from_env()
        budget_limits = BudgetLimits(
            max_cost_usd=(
                float(payload["max_cost_usd"])
                if payload.get("max_cost_usd") not in (None, "")
                else env_limits.max_cost_usd
            ),
            max_total_tokens=(
                int(payload["max_total_tokens"])
                if payload.get("max_total_tokens") not in (None, "")
                else env_limits.max_total_tokens
            ),
            max_turns=(
                int(payload["max_turns"])
                if payload.get("max_turns") not in (None, "")
                else env_limits.max_turns
            ),
            max_wall_seconds=(
                float(payload["max_wall_seconds"])
                if payload.get("max_wall_seconds") not in (None, "")
                else env_limits.max_wall_seconds
            ),
        )

        async def runner(handle):
            def _push_approval(request) -> None:
                task_record = store.get_task(handle.task_id) or {}
                push_platform_approval(
                    store=store, hub=hub, handle=handle,
                    project_id=handle.project_id,
                    task_metadata=task_record.get("metadata"), request=request,
                )

            approver = QueueApprover(
                handle.approvals, timeout=120.0, on_request=_push_approval,
                waiters=handle.pending_approvals,
            )
            retrieval_block = ""
            if source_store is not None:
                retrieval_block = await asyncio.to_thread(
                    source_store.export_context_block,
                    [query.strip()] if query.strip() else [],
                )
            prior_block = await asyncio.to_thread(
                stage_prior_chat_sources,
                cwd,
                str(output_dir),
                source_session_id,
                include_context=include_context,
                handoff_mode=handoff_mode,
                locked_plan=query if handoff_mode == "plan" else "",
            )
            if prior_block:
                retrieval_block = (
                    f"{retrieval_block}\n\n{prior_block}".strip()
                    if retrieval_block
                    else prior_block
                )
            live_project = await asyncio.to_thread(store.ensure_project, cwd)
            instructions = str((live_project or project).get("instructions") or "")
            data_files = _fence_data_files(cwd, payload.get("data_files"))
            idea_spec: IdeaSpec | None = None
            if handoff_mode == "plan" or source_session_id is not None:
                idea_spec = IdeaSpec(
                    title=str(payload.get("title") or "").strip()[:120] or query.splitlines()[0][:60],
                    goal=query,
                    approved_plan=query if handoff_mode == "plan" else "",
                    workflow_id=workflow_id,
                    data_files=list(data_files or []),
                    source_session_id=source_session_id,
                    prior_sources_index="sources/prior_chat/INDEX.md" if prior_block else "",
                )
            if workflow_id == "paper":
                generation = generate_paper(
                    query=query, cwd=str(cwd), model=payload.get("model"),
                    provider=provider, multi_agent=True,
                    data_files=data_files,
                    cancel_event=handle.cancel_event, budget_limits=budget_limits,
                    approver=approver, track_token_usage=True, steer_queue=handle.steers,
                    output_dir=str(output_dir), project_instructions=instructions,
                    retrieval_block=retrieval_block,
                    start_from_stage=payload.get("start_from_stage"),
                    rerun_targets=payload.get("rerun_targets"),
                    stage_instructions=payload.get("stage_instructions"),
                    source_store=source_store,
                    idea_spec=idea_spec,
                )
            elif workflow_id == "single":
                generation = generate_paper(
                    query=query, cwd=str(cwd), model=payload.get("model"),
                    provider=provider, multi_agent=False,
                    data_files=data_files,
                    cancel_event=handle.cancel_event, budget_limits=budget_limits,
                    approver=approver, track_token_usage=True, steer_queue=handle.steers,
                    output_dir=str(output_dir), project_instructions=instructions,
                    retrieval_block=retrieval_block,
                    source_store=source_store,
                    idea_spec=idea_spec,
                )
            else:
                if workflow is None:
                    raise ValueError(f"未知工作流: {workflow_id}")
                generation = run_registered_workflow(
                    workflow=workflow, query=query, model=model, work_dir=cwd,
                    output_dir=output_dir, provider=provider,
                    data_files=data_files,
                    cancel_event=handle.cancel_event, budget_limits=budget_limits,
                    approver=approver, steer_queue=handle.steers,
                    project_instructions=instructions, retrieval_block=retrieval_block,
                )
            try:
                async for update in generation:
                    yield update
            finally:
                await generation.aclose()

        task_title = str(payload.get("title") or "").strip()[:120]
        task_meta: dict[str, Any] = {
            "workflow_id": workflow_id,
            "scheduler_job_id": job.get("id"),
            "background": True,
        }
        if task_title:
            task_meta["title"] = task_title
        task_meta["handoff_mode"] = handoff_mode
        handle = hub.start(
            project_id=project["id"], query=query,
            mode="pipeline" if workflow_id == "paper" else ("single" if workflow_id == "single" else f"workflow:{workflow_id}"),
            runner_factory=runner, output_dir=str(output_dir),
            metadata=task_meta,
            steps=[step.to_task_step() for step in workflow.steps] if workflow is not None else [],
            source_session_id=source_session_id,
        )
        try:
            await asyncio.to_thread(store.attach_job_task, str(job["id"]), handle.task_id)
            if handle.task is not None:
                await asyncio.shield(handle.task)
        except asyncio.CancelledError:
            if hasattr(hub, "stop_and_wait"):
                await hub.stop_and_wait(handle.task_id)
            else:
                stop_result = hub.stop(handle.task_id)
                if inspect.isawaitable(stop_result):
                    await stop_result
            raise
        if handle.status == "cancelled":
            await asyncio.to_thread(
                store.cancel_job,
                str(job["id"]),
                reason=f"后台工作流 {workflow_id} 已取消",
            )
            return
        if handle.status != "complete":
            raise RuntimeError(f"后台工作流 {workflow_id} {handle.status}: {store.get_task(handle.task_id) or {}}")

    dispatchers = {workflow_id: dispatch for workflow_id in ["single", *registry_ids(get_workflow_registry())]}
    # 项目内持久化的自定义工作流补注册同一个通用 dispatch：否则后台队列里
    # 引用自定义 id 的作业会因「未注册工作流执行器」直接失败。dispatch 内部
    # 会经 _persisted_workflow 加载最新版本定义并走 run_registered_workflow
    # 执行路径。取舍：内置 id 一律优先 —— 即使用户把定义存成内置 id，仍按
    # 内置版执行，避免「所存非所跑」的静默覆盖；禁用(enabled=0)的定义不注册。
    builtin_ids = set(dispatchers)
    seen: set[str] = set()
    for row in store.list_workflow_definitions(project["id"], limit=1000):
        wf_id = str(row.get("id") or "").strip()
        if not wf_id or wf_id in builtin_ids or wf_id in seen or not row.get("enabled"):
            continue
        seen.add(wf_id)
        dispatchers[wf_id] = dispatch
    return dispatchers, dispatch


def registry_ids(registry: Any) -> list[str]:
    return sorted(str(item["id"]) for item in registry.list_workflows())
