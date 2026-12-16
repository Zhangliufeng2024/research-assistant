"""Shared helpers for stage-level pipeline reruns across WS, REST, and Chat."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from ..core import safe_resolve
from ..kernel.approval import QueueApprover
from ..kernel.budget import BudgetLimits
from ..pipeline.artifacts import normalize_pipeline_stage
from ..pipeline.context_staging import stage_prior_chat_sources
from ..session.store import load_run_state
from .approval_push import push_platform_approval
from .platform_store import PlatformStore
from .task_hub import PAPER_WORKFLOW, BackgroundTaskHub, TaskHandle


def parse_rerun_options(
    payload: dict[str, Any] | None,
    *,
    require_stage: bool = False,
) -> tuple[str | None, list[str] | None, dict[str, str] | str | None]:
    """Validate and normalize stage-rerun fields from a WS or HTTP payload."""
    data = payload if isinstance(payload, dict) else {}
    raw_stage = str(data.get("start_from_stage") or "").strip()
    if not raw_stage:
        if require_stage:
            raise ValueError("缺少 start_from_stage")
        start_from_stage: str | None = None
    else:
        start_from_stage = normalize_pipeline_stage(raw_stage)

    raw_targets = data.get("rerun_targets")
    rerun_targets: list[str] | None = None
    if raw_targets is not None:
        if isinstance(raw_targets, str):
            item = raw_targets.strip()
            rerun_targets = [item] if item else None
        elif isinstance(raw_targets, list):
            cleaned = [str(x).strip() for x in raw_targets if str(x or "").strip()]
            rerun_targets = cleaned or None
        else:
            raise ValueError("rerun_targets 必须为字符串列表")

    raw_inst = (
        data.get("stage_instructions")
        if data.get("stage_instructions") is not None
        else data.get("instructions")
    )
    stage_instructions: dict[str, str] | str | None = None
    if raw_inst is not None:
        if isinstance(raw_inst, str):
            stage_instructions = raw_inst.strip() or None
        elif isinstance(raw_inst, dict):
            mapped = {
                str(k).strip(): str(v).strip()
                for k, v in raw_inst.items()
                if str(k or "").strip() and str(v or "").strip()
            }
            stage_instructions = mapped or None
        else:
            raise ValueError("instructions 必须为字符串或阶段映射字典")

    return start_from_stage, rerun_targets, stage_instructions


def validate_task_output_dir(cwd: Path, value: object) -> Path | None:
    """Validate that a persisted task output directory exists inside *cwd*."""
    if not value:
        return None
    raw = Path(str(value))
    if not raw.is_absolute():
        raw = cwd / raw
    path = raw.resolve()
    try:
        safe_resolve(path, cwd.resolve())
    except ValueError as exc:
        raise ValueError("任务产物目录不在当前工作区内，无法重跑") from exc
    if not path.is_dir():
        raise ValueError("任务产物目录不存在，无法重跑")
    return path


def find_latest_session_paper_task(
    store: PlatformStore,
    session_id: str,
) -> dict[str, Any] | None:
    """Return the most recent paper-pipeline task derived from *session_id*."""
    for task in store.list_tasks_for_session(session_id, limit=50):
        raw_meta = task.get("metadata")
        meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
        if task.get("mode") == "pipeline" or meta.get("workflow_id") == "paper":
            return task
    return None


def start_paper_stage_rerun(
    *,
    hub: BackgroundTaskHub,
    store: PlatformStore,
    project: dict[str, Any],
    cwd: Path,
    task_record: dict[str, Any],
    start_from_stage: str,
    rerun_targets: list[str] | None = None,
    stage_instructions: dict[str, str] | str | None = None,
    model: str | None = None,
    provider: str | None = None,
    source_store: Any = None,
    generate_fn: Any = None,
) -> TaskHandle:
    """Launch a durable background task that reruns *task_record* from *start_from_stage*."""
    canonical_stage = normalize_pipeline_stage(start_from_stage)
    output_path = validate_task_output_dir(cwd, task_record.get("output_dir"))
    if output_path is None:
        raise ValueError("任务缺少有效的 output_dir，无法进行阶段重跑")

    # BUG-WEB-7：同一论文输出目录严禁并发双跑（会互写 drafts/figures）。
    norm_target = os.path.normcase(str(output_path.resolve()))
    for other in list(getattr(hub, "handles", {}).values()):
        if other.status in {"queued", "running", "stopping"}:
            other_dir = getattr(other, "output_dir", None)
            if other_dir and os.path.normcase(str(Path(other_dir).resolve())) == norm_target:
                raise RuntimeError(
                    "该论文输出目录已有正在运行的任务，请先停止后再重跑阶段"
                )

    query = str(task_record.get("query") or "").strip()
    if not query:
        run_state = load_run_state(output_path) or {}
        query = str(run_state.get("query") or "").strip()
    if not query:
        raise ValueError("任务缺少 query，无法进行阶段重跑")

    raw_old_meta = task_record.get("metadata")
    old_meta: dict[str, Any] = raw_old_meta if isinstance(raw_old_meta, dict) else {}
    resolved_model = model or old_meta.get("model")
    resolved_provider = provider or old_meta.get("provider")
    source_session_id = str(task_record.get("source_session_id") or "").strip() or None
    budget_limits = BudgetLimits.from_env()

    if generate_fn is None:
        from ..api import generate_paper
        generate_fn = generate_paper

    async def _runner(handle: TaskHandle):
        def _push_approval(request: Any) -> None:
            current_task = hub.store.get_task(handle.task_id) or {}
            push_platform_approval(
                store=hub.store,
                hub=hub,
                handle=handle,
                project_id=handle.project_id,
                task_metadata=current_task.get("metadata"),
                request=request,
            )

        approver = QueueApprover(
            handle.approvals,
            timeout=120.0,
            on_request=_push_approval,
            waiters=handle.pending_approvals,
        )
        retrieval_block = (
            await asyncio.to_thread(
                source_store.export_context_block,
                [query.strip()] if query.strip() else [],
            )
            if source_store is not None
            else ""
        )
        prior_block = await asyncio.to_thread(
            stage_prior_chat_sources, cwd, str(output_path), source_session_id,
        )
        if prior_block:
            retrieval_block = (
                f"{retrieval_block}\n\n{prior_block}".strip()
                if retrieval_block
                else prior_block
            )
        live_project = await asyncio.to_thread(store.ensure_project, cwd)
        project_instructions = str((live_project or project).get("instructions") or "")
        from ..tools.permissions import policy_from_env
        import inspect
        task_policy = policy_from_env(
            mode_override=old_meta.get("permission_mode"),
            work_dir=cwd,
            session_allowed_tools=handle.session_allowed_tools,
        )
        gen_kwargs: dict[str, Any] = dict(
            query=query,
            cwd=str(cwd),
            model=resolved_model,
            provider=resolved_provider,
            multi_agent=True,
            cancel_event=handle.cancel_event,
            budget_limits=budget_limits,
            approver=approver,
            track_token_usage=True,
            steer_queue=handle.steers,
            output_dir=str(output_path),
            project_instructions=project_instructions,
            retrieval_block=retrieval_block,
            start_from_stage=canonical_stage,
            rerun_targets=rerun_targets,
            stage_instructions=stage_instructions,
            source_store=source_store,
        )
        try:
            if "permission_policy" in inspect.signature(generate_fn).parameters:
                gen_kwargs["permission_policy"] = task_policy
        except (TypeError, ValueError):
            pass
        generation = generate_fn(**gen_kwargs)
        try:
            async for update in generation:
                yield update
        finally:
            await generation.aclose()

    meta: dict[str, Any] = {
        "workflow_id": "paper",
        "rerun_from_task": task_record.get("id"),
        "start_from_stage": canonical_stage,
    }
    if rerun_targets:
        meta["rerun_targets"] = list(rerun_targets)
    if stage_instructions:
        meta["stage_instructions"] = stage_instructions
    if old_meta.get("title"):
        meta["title"] = old_meta["title"]

    return hub.start(
        project_id=str(project["id"]),
        query=query,
        mode="pipeline",
        runner_factory=_runner,
        output_dir=str(output_path),
        metadata=meta,
        steps=[dict(step) for step in PAPER_WORKFLOW],
        source_session_id=source_session_id,
    )
