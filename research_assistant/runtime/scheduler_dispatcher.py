"""In-process dispatcher for background research workflows via ``BackgroundTaskHub``.

Replaces the legacy polling queue/lease scheduler with direct ``asyncio`` task
launches bounded by ``BackgroundTaskHub``'s concurrency semaphore.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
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
from .task_hub import BackgroundTaskHub, TaskHandle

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


def _clear_rerun_checkpoints(output_dir: Path, workflow: Any, step_id: str) -> None:
    """Delete checkpoints for *step_id* and all downstream workflow nodes."""
    steps = list(getattr(workflow, "steps", ()) or ())
    known = {str(step.id) for step in steps}
    if step_id not in known:
        raise ValueError(f"未知工作流节点: {step_id}")
    children: dict[str, list[str]] = {sid: [] for sid in known}
    for step in steps:
        for dep in getattr(step, "depends_on", ()) or ():
            if str(dep) in children:
                children[str(dep)].append(str(step.id))
    descendants: set[str] = set()
    stack = [step_id]
    while stack:
        current = stack.pop()
        if current in descendants:
            continue
        descendants.add(current)
        stack.extend(children.get(current, ()))
    checkpoint_root = output_dir / ".ra" / "workflow"
    for current in descendants:
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in current)
        (checkpoint_root / f"{safe}.json").unlink(missing_ok=True)


def build_task_dispatcher(
    *,
    store: PlatformStore,
    hub: BackgroundTaskHub,
    cwd: Path,
    project: dict[str, Any],
    source_store: Any,
    default_model: str,
) -> Callable[[str, dict[str, Any]], TaskHandle]:
    """Return a synchronous dispatcher that launches workflows directly on *hub*."""

    def dispatch(workflow_id: str, raw_payload: dict[str, Any] | None = None) -> TaskHandle:
        payload: dict[str, Any] = dict(raw_payload) if isinstance(raw_payload, dict) else {}
        wf_id = str(workflow_id or payload.get("workflow_id") or "").strip()
        registry = get_workflow_registry()
        if wf_id == "single":
            workflow = None
        else:
            try:
                workflow = registry.get_workflow(wf_id)
            except KeyError:
                raise ValueError(f"未知工作流: {wf_id}") from None

        query = str(
            payload.get("query")
            or f"后台执行：{workflow.title if workflow is not None else '单 Agent 任务'}"
        ).strip()
        if not query:
            raise ValueError("后台任务缺少 query")
        output_dir = _safe_output_dir(cwd, payload.get("output_dir"))
        if output_dir is None:
            dir_seed = str(payload.get("title") or "").strip() or query
            output_dir = _allocate_output_dir(cwd, dir_seed)
            payload["output_dir"] = str(output_dir)
        if hasattr(hub, "has_active_output_dir") and hub.has_active_output_dir(output_dir):
            raise RuntimeError("该论文输出目录已有正在运行的任务，请先停止后再启动新任务")
        rerun_step = str(payload.get("rerun_step") or "").strip()
        if rerun_step:
            if workflow is None or wf_id in {"single", "paper"}:
                raise ValueError("当前工作流不支持节点级重跑")
            _clear_rerun_checkpoints(output_dir, workflow, rerun_step)
        model = resolve_model(payload.get("model") or default_model or None)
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

        async def runner(handle: TaskHandle):
            def _push_approval(request: Any) -> None:
                task_record = store.get_task(handle.task_id) or {}
                push_platform_approval(
                    store=store,
                    hub=hub,
                    handle=handle,
                    project_id=handle.project_id,
                    task_metadata=task_record.get("metadata"),
                    request=request,
                )

            approver = QueueApprover(
                handle.approvals,
                timeout=120.0,
                on_request=_push_approval,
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
            from ..tools.permissions import policy_from_env
            task_policy = policy_from_env(
                mode_override=payload.get("permission_mode"),
                work_dir=cwd,
                session_allowed_tools=handle.session_allowed_tools,
            )
            idea_spec: IdeaSpec | None = None
            if handoff_mode == "plan" or source_session_id is not None:
                idea_spec = IdeaSpec(
                    title=str(payload.get("title") or "").strip()[:120] or query.splitlines()[0][:60],
                    goal=query,
                    approved_plan=query if handoff_mode == "plan" else "",
                    workflow_id=wf_id,
                    data_files=list(data_files or []),
                    source_session_id=source_session_id,
                    prior_sources_index="sources/prior_chat/INDEX.md" if prior_block else "",
                )
            if wf_id == "paper":
                generation = generate_paper(
                    query=query,
                    cwd=str(cwd),
                    model=payload.get("model"),
                    provider=provider,
                    multi_agent=True,
                    data_files=data_files,
                    cancel_event=handle.cancel_event,
                    budget_limits=budget_limits,
                    approver=approver,
                    track_token_usage=True,
                    steer_queue=handle.steers,
                    output_dir=str(output_dir),
                    project_instructions=instructions,
                    retrieval_block=retrieval_block,
                    start_from_stage=payload.get("start_from_stage"),
                    rerun_targets=payload.get("rerun_targets"),
                    stage_instructions=payload.get("stage_instructions"),
                    source_store=source_store,
                    idea_spec=idea_spec,
                    permission_policy=task_policy,
                )
            elif wf_id == "single":
                generation = generate_paper(
                    query=query,
                    cwd=str(cwd),
                    model=payload.get("model"),
                    provider=provider,
                    multi_agent=False,
                    data_files=data_files,
                    cancel_event=handle.cancel_event,
                    budget_limits=budget_limits,
                    approver=approver,
                    track_token_usage=True,
                    steer_queue=handle.steers,
                    output_dir=str(output_dir),
                    project_instructions=instructions,
                    retrieval_block=retrieval_block,
                    source_store=source_store,
                    idea_spec=idea_spec,
                    permission_policy=task_policy,
                )
            else:
                if workflow is None:
                    raise ValueError(f"未知工作流: {wf_id}")
                generation = run_registered_workflow(
                    workflow=workflow,
                    query=query,
                    model=model,
                    work_dir=cwd,
                    output_dir=output_dir,
                    provider=provider,
                    data_files=data_files,
                    cancel_event=handle.cancel_event,
                    budget_limits=budget_limits,
                    approver=approver,
                    steer_queue=handle.steers,
                    project_instructions=instructions,
                    retrieval_block=retrieval_block,
                    permission_policy=task_policy,
                )
            try:
                async for update in generation:
                    yield update
            finally:
                await generation.aclose()

        task_title = str(payload.get("title") or "").strip()[:120]
        task_meta: dict[str, Any] = {
            "workflow_id": wf_id,
            "background": True,
            "handoff_mode": handoff_mode,
        }
        if task_title:
            task_meta["title"] = task_title
        return hub.start(
            project_id=project["id"],
            query=query,
            mode="pipeline" if wf_id == "paper" else ("single" if wf_id == "single" else f"workflow:{wf_id}"),
            runner_factory=runner,
            output_dir=str(output_dir),
            metadata=task_meta,
            steps=[step.to_task_step() for step in workflow.steps] if workflow is not None else [],
            source_session_id=source_session_id,
        )

    return dispatch
