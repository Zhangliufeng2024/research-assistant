"""WebSocket transport for durable background document generation."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..api import generate_paper
from ..config import resolve_model
from ..core import safe_resolve
from ..kernel.budget import BudgetLimits
from ..models import IdeaSpec
from ..pipeline.context_staging import stage_prior_chat_sources
from ..runtime.approval_push import push_platform_approval
from ..runtime.output_alloc import allocate_output_dir as _allocate_output_dir
from ..runtime.stage_rerun import parse_rerun_options, validate_task_output_dir
from ..tools.permissions import CANONICAL_PERMISSION_MODES, policy_from_env
from ..workflows import get_workflow_registry
from ..workflows.runner import run_registered_workflow
from .chat_state import _valid_session_id

router = APIRouter()
MAX_QUERY_LENGTH = 10_000
MAX_STEER_LENGTH = 2_000
_WS_HEARTBEAT_INTERVAL_S = 25.0


def _validate_resume_dir(output_folder: object, name: str) -> tuple[Path | None, str]:
    if not name or name in (".", ".."):
        return None, "resume_run 目录名不合法"
    if "/" in name or "\\" in name or ":" in name:
        return None, "resume_run 目录名不能包含路径分隔符"
    if output_folder is None:
        return None, "输出目录不可用，无法续跑"
    root = Path(str(output_folder))
    if not root.is_dir():
        return None, "输出目录不可用，无法续跑"
    run_dir = root / name
    try:
        safe_resolve(run_dir, root)
    except ValueError:
        return None, "路径不合法"
    if not run_dir.is_dir():
        return None, f"运行目录不存在: {name}"
    if not (run_dir / "run.json").is_file():
        return None, f"缺少 run.json，无法续跑: {name}"
    return run_dir, ""


def _read_resume_query(run_dir: Path) -> str:
    try:
        state = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        state = {}
    return str(state.get("query") or "").strip() if isinstance(state, dict) else ""


def _merge_budget_limits(msg: dict[str, Any]) -> BudgetLimits:
    """Merge per-request budget overrides onto RA_MAX_* / settings defaults."""
    env_limits = BudgetLimits.from_env()
    return BudgetLimits(
        max_cost_usd=msg.get("max_cost_usd") or env_limits.max_cost_usd,
        max_total_tokens=msg.get("max_total_tokens") or env_limits.max_total_tokens,
        max_turns=msg.get("max_turns") or env_limits.max_turns,
        max_wall_seconds=msg.get("max_wall_seconds") or env_limits.max_wall_seconds,
    )


def _stage_prior_chat_sources(
    cwd: Path,
    output_dir: str,
    source_session_id: str | None,
    **kwargs: Any,
) -> str:
    """Delegate prior chat literature staging to the shared pipeline helper."""
    return stage_prior_chat_sources(cwd, output_dir, source_session_id, **kwargs)


def _validate_task_output_dir(cwd: Path, value: object) -> Path | None:
    """Validate a persisted artifact root before resuming a durable task."""
    return validate_task_output_dir(cwd, value)


def _resolve_task_for_resume(
    websocket: WebSocket,
    task_id: str,
    *,
    allow_complete: bool,
) -> tuple[str, Path | None, bool, str]:
    """Load and validate an existing platform task for resume or stage rerun."""
    task_record = websocket.app.state.platform_store.get_task(task_id)
    if (
        task_record is None
        or task_record.get("project_id") != websocket.app.state.project["id"]
    ):
        raise ValueError("任务不存在")
    allowed_statuses = (
        {"complete", "interrupted", "failed", "cancelled"}
        if allow_complete
        else {"interrupted", "failed", "cancelled"}
    )
    if task_record.get("status") not in allowed_statuses:
        raise ValueError(
            "任务仍在运行或状态不支持续跑/重跑"
            if allow_complete
            else "只有中断、失败或取消的任务可以续跑"
        )
    cwd = Path(getattr(websocket.app.state, "cwd", Path.cwd()))
    output_path = _validate_task_output_dir(cwd, task_record.get("output_dir"))
    query = str(task_record.get("query") or "").strip()
    if not query and output_path is not None:
        query = _read_resume_query(output_path)
    if not query:
        raise ValueError("任务缺少 query，无法续跑")
    multi_agent = task_record.get("mode") != "single"
    metadata = task_record.get("metadata") or {}
    workflow_id = str(
        metadata.get("workflow_id")
        or ("paper" if task_record.get("mode") == "pipeline" else "single")
    )
    return query, output_path, multi_agent, workflow_id


def _parse_start(websocket: WebSocket, msg: dict) -> dict:
    resume_name = str(msg.get("resume_run") or "").strip()
    resume_task_id = str(msg.get("resume_task_id") or "").strip()
    start_from_stage, rerun_targets, stage_instructions = parse_rerun_options(msg)
    if resume_name and resume_task_id:
        raise ValueError("resume_run 和 resume_task_id 不能同时指定")

    output_dir: str | None = None
    resumed_from: str | None = None
    multi_agent = bool(msg.get("multi_agent", False))
    workflow_id: str | None = None
    if resume_name:
        run_dir, error = _validate_resume_dir(
            getattr(websocket.app.state, "output_folder", None), resume_name,
        )
        if error:
            raise ValueError(error)
        query = _read_resume_query(run_dir) if run_dir is not None else ""
        if not query:
            raise ValueError(f"无法续跑: {resume_name} 的 run.json 缺少 query")
        output_dir = str(run_dir)
        multi_agent = True
    elif resume_task_id:
        task_query, output_path, task_multi, task_wf = _resolve_task_for_resume(
            websocket,
            resume_task_id,
            allow_complete=bool(start_from_stage),
        )
        override_query = str(msg.get("query") or "").strip()
        if override_query and len(override_query) > MAX_QUERY_LENGTH:
            raise ValueError(f"query 过长（最大 {MAX_QUERY_LENGTH} 字符）")
        query = override_query or task_query
        output_dir = str(output_path) if output_path is not None else None
        resume_name = output_path.name if output_path is not None else ""
        resumed_from = resume_task_id
        multi_agent = True if start_from_stage else task_multi
        workflow_id = "paper" if start_from_stage else task_wf
    else:
        query = str(msg.get("query") or "").strip()
        if not query:
            raise ValueError("query 不能为空")
        if len(query) > MAX_QUERY_LENGTH:
            raise ValueError(f"query 过长（最大 {MAX_QUERY_LENGTH} 字符）")
        if start_from_stage:
            multi_agent = True

    if workflow_id is None:
        workflow_id = str(msg.get("workflow_id") or ("paper" if multi_agent else "single"))
    if workflow_id not in {"", "single"}:
        multi_agent = True
    return {
        "query": query,
        "resume_name": resume_name,
        "resumed_from": resumed_from,
        "output_dir": output_dir,
        "multi_agent": multi_agent,
        "workflow_id": workflow_id,
        "start_from_stage": start_from_stage,
        "rerun_targets": rerun_targets,
        "stage_instructions": stage_instructions,
    }


def _has_active_output_dir(hub: Any, output_dir: str | Path) -> bool:
    """Return True if *hub* already has a live task writing into *output_dir*."""
    has_active_fn = getattr(hub, "has_active_output_dir", None)
    if callable(has_active_fn) and has_active_fn(str(output_dir)):
        return True
    norm_target = os.path.normcase(str(Path(output_dir).resolve()))
    for other in list((getattr(hub, "handles", None) or {}).values()):
        if getattr(other, "status", None) in {"queued", "running", "stopping"}:
            other_dir = getattr(other, "output_dir", None)
            if other_dir and os.path.normcase(str(Path(other_dir).resolve())) == norm_target:
                return True
    return False


@router.websocket("/ws/generate")
async def ws_generate(websocket: WebSocket):
    """Create or observe work; disconnecting only removes the observer."""
    await websocket.accept()
    legacy_mode = not hasattr(websocket.app.state, "task_hub")
    if legacy_mode:
        # Test harnesses and embedders that construct a bare FastAPI app do not
        # run the normal lifespan.  Install the same runtime lazily there.
        from ..runtime import BackgroundTaskHub, PlatformStore
        root = Path(getattr(websocket.app.state, "cwd", None) or Path.cwd())
        store = PlatformStore(root / ".ra" / "platform.sqlite3")
        websocket.app.state.platform_store = store
        websocket.app.state.project = store.ensure_project(root)
        websocket.app.state.task_hub = BackgroundTaskHub(store)
        websocket.app.state.active_tasks = getattr(websocket.app.state, "active_tasks", {})
    hub = websocket.app.state.task_hub
    app_cwd = Path(getattr(websocket.app.state, "cwd", None) or Path.cwd())
    app_platform_store = getattr(websocket.app.state, "platform_store", None)
    app_project = getattr(websocket.app.state, "project", None) or {}
    app_project_id = (
        app_project.get("id")
        if isinstance(app_project, dict)
        else getattr(app_project, "id", None)
    )
    app_source_store = getattr(websocket.app.state, "source_store", None)
    app_active_tasks = getattr(websocket.app.state, "active_tasks", None)
    task_id = ""
    event_queue: asyncio.Queue | None = None
    pump: asyncio.Task | None = None
    heartbeat_task: asyncio.Task | None = None
    send_lock = asyncio.Lock()

    async def _send_frame(payload: dict[str, Any]) -> None:
        async with send_lock:
            await websocket.send_json(payload)
    try:
        msg = await websocket.receive_json()
        action = msg.get("action")
        if action == "observe":
            task_id = str(msg.get("task_id") or "").strip()
            if app_platform_store is None:
                raise ValueError("任务不存在")
            task_record = app_platform_store.get_task(task_id)
            if (
                task_record is None
                or task_record.get("project_id") != app_project_id
            ):
                raise ValueError("任务不存在")
            event_queue = hub.subscribe(task_id, after=int(msg.get("after") or 0))
            if (
                event_queue is not None
                and task_record.get("status") in {"complete", "failed", "cancelled", "interrupted"}
                and hub.live_task(task_id) is None
            ):
                queued = list(getattr(event_queue, "_queue", ()))
                if not any(isinstance(ev, dict) and ev.get("type") == "done" for ev in queued):
                    if event_queue.full():
                        try:
                            event_queue.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                    event_queue.put_nowait({
                        "type": "done",
                        "status": task_record.get("status"),
                        "task_id": task_id,
                    })
            await websocket.send_json({
                "type": "connected", "task_id": task_id, "observing": True,
                "background": True, "status": task_record.get("status"),
            })
        elif action in {"start", "resume_task"}:
            resumed_from: str | None = None
            registry = get_workflow_registry()
            if action == "resume_task":
                resumed_from = str(msg.get("task_id") or "").strip()
                start_from_stage, rerun_targets, stage_instructions = parse_rerun_options(msg)
                query, output_path, multi_agent, workflow_id = _resolve_task_for_resume(
                    websocket,
                    resumed_from,
                    allow_complete=bool(start_from_stage),
                )
                if start_from_stage:
                    multi_agent = True
                    workflow_id = "paper"
                output_dir = str(output_path) if output_path is not None else None
                resume_name = output_path.name if output_path is not None else ""
            else:
                parsed = _parse_start(websocket, msg)
                query = parsed["query"]
                resume_name = parsed["resume_name"]
                resumed_from = parsed["resumed_from"]
                output_dir = parsed["output_dir"]
                multi_agent = parsed["multi_agent"]
                workflow_id = parsed["workflow_id"]
                start_from_stage = parsed["start_from_stage"]
                rerun_targets = parsed["rerun_targets"]
                stage_instructions = parsed["stage_instructions"]
            if multi_agent:
                try:
                    workflow = registry.get_workflow(workflow_id)
                except KeyError as exc:
                    raise ValueError(str(exc)) from exc
            else:
                workflow = None
                workflow_id = "single"
            cwd = app_cwd
            raw_source_sid = str(msg.get("source_session_id") or "").strip()
            source_session_id: str | None = None
            if raw_source_sid:
                if not _valid_session_id(raw_source_sid):
                    raise ValueError("source_session_id 不合法")
                source_session_id = raw_source_sid
            task_title = str(msg.get("title") or "").strip()[:120] or None
            include_context = msg.get("include_context", True) is not False
            raw_handoff = str(msg.get("handoff_mode") or "").strip().lower()
            handoff_mode = "plan" if raw_handoff == "plan" else "summary"
            raw_pm = str(msg.get("permission_mode") or "").strip().lower()
            if raw_pm in CANONICAL_PERMISSION_MODES:
                permission_mode: str | None = raw_pm
            elif action == "resume_task" and resumed_from and app_platform_store is not None:
                prev_rec = app_platform_store.get_task(resumed_from) or {}
                prev_pm = str((prev_rec.get("metadata") or {}).get("permission_mode") or "").strip().lower()
                permission_mode = prev_pm if prev_pm in CANONICAL_PERMISSION_MODES else None
            else:
                permission_mode = None
            raw_data_files = msg.get("data_files")
            safe_data_files: list[str] | None = None
            if isinstance(raw_data_files, list) and raw_data_files:
                checked_files: list[str] = []
                for item in raw_data_files[:20]:
                    raw_path = str(item or "").strip()
                    if not raw_path:
                        continue
                    candidate = Path(raw_path)
                    if not candidate.is_absolute():
                        candidate = cwd / candidate
                    try:
                        resolved = safe_resolve(candidate, cwd)
                    except ValueError:
                        continue
                    if resolved.is_file():
                        checked_files.append(str(resolved))
                if checked_files:
                    safe_data_files = checked_files
            if output_dir is None:
                output_dir = str(_allocate_output_dir(cwd, task_title or query))
            if output_dir and _has_active_output_dir(hub, output_dir):
                raise RuntimeError(
                    "该论文输出目录已有正在运行的任务，请先停止后再启动"
                )
            budget_limits = _merge_budget_limits(msg)

            async def _runner(handle):
                generation = None
                try:
                    from ..kernel.approval import QueueApprover

                    def _push_approval(request) -> None:
                        task_record = hub.store.get_task(handle.task_id) or {}
                        push_platform_approval(
                            store=hub.store, hub=hub,
                            handle=handle, project_id=handle.project_id,
                            task_metadata=task_record.get("metadata"), request=request,
                        )

                    approver = QueueApprover(
                        handle.approvals, timeout=120.0, on_request=_push_approval,
                        waiters=handle.pending_approvals,
                    )
                    task_policy = policy_from_env(
                        mode_override=permission_mode,
                        work_dir=cwd,
                        session_allowed_tools=handle.session_allowed_tools,
                    )
                    retrieval_block = (
                        await asyncio.to_thread(
                            app_source_store.export_context_block,
                            [query.strip()] if query.strip() else [],
                        )
                        if app_source_store is not None else ""
                    )
                    prior_block = await asyncio.to_thread(
                        _stage_prior_chat_sources,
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
                    idea_spec: IdeaSpec | None = None
                    if handoff_mode == "plan" or source_session_id is not None:
                        idea_spec = IdeaSpec(
                            title=task_title or query.splitlines()[0][:60],
                            goal=query,
                            approved_plan=query if handoff_mode == "plan" else "",
                            workflow_id=workflow_id,
                            data_files=list(safe_data_files or []),
                            source_session_id=source_session_id,
                            prior_sources_index="sources/prior_chat/INDEX.md" if prior_block else "",
                        )
                    project_instructions = str(
                        (
                            app_project.get("instructions")
                            if isinstance(app_project, dict)
                            else getattr(app_project, "instructions", "")
                        )
                        or ""
                    )
                    if workflow_id == "paper":
                        generation = generate_paper(
                            query=query, cwd=str(cwd), model=msg.get("model"),
                            provider=msg.get("provider"), multi_agent=True,
                            data_files=safe_data_files, cancel_event=handle.cancel_event,
                            budget_limits=budget_limits, approver=approver,
                            track_token_usage=True, steer_queue=handle.steers,
                            output_dir=output_dir,
                            project_instructions=project_instructions,
                            retrieval_block=retrieval_block,
                            start_from_stage=start_from_stage,
                            rerun_targets=rerun_targets,
                            stage_instructions=stage_instructions,
                            source_store=app_source_store,
                            idea_spec=idea_spec,
                            permission_policy=task_policy,
                        )
                    elif workflow_id == "single":
                        generation = generate_paper(
                            query=query, cwd=str(cwd), model=msg.get("model"),
                            provider=msg.get("provider"), multi_agent=False,
                            data_files=safe_data_files, cancel_event=handle.cancel_event,
                            budget_limits=budget_limits, approver=approver,
                            track_token_usage=True, steer_queue=handle.steers,
                            output_dir=output_dir,
                            project_instructions=project_instructions,
                            retrieval_block=retrieval_block,
                            source_store=app_source_store,
                            idea_spec=idea_spec,
                            permission_policy=task_policy,
                        )
                    else:
                        if workflow is None:
                            raise ValueError(f"未知工作流: {workflow_id}")
                        generation = run_registered_workflow(
                            workflow=workflow,
                            query=query,
                            model=resolve_model(msg.get("model")),
                            work_dir=cwd,
                            output_dir=Path(output_dir),
                            provider=msg.get("provider"),
                            data_files=safe_data_files,
                            cancel_event=handle.cancel_event,
                            budget_limits=budget_limits,
                            approver=approver,
                            steer_queue=handle.steers,
                            project_instructions=project_instructions,
                            retrieval_block=retrieval_block,
                            permission_policy=task_policy,
                        )
                    async for update in generation:
                        yield update
                finally:
                    try:
                        if generation is not None:
                            await generation.aclose()
                    finally:
                        if isinstance(app_active_tasks, dict):
                            app_active_tasks.pop(handle.task_id, None)

            start_meta: dict[str, Any] = {
                "resume_run": resume_name or None,
                "resumed_from": resumed_from,
                "workflow_id": workflow_id,
            }
            if start_from_stage:
                start_meta["start_from_stage"] = start_from_stage
            if rerun_targets:
                start_meta["rerun_targets"] = rerun_targets
            if stage_instructions:
                start_meta["stage_instructions"] = stage_instructions
            if task_title:
                start_meta["title"] = task_title
            if permission_mode:
                start_meta["permission_mode"] = permission_mode
            start_meta["handoff_mode"] = handoff_mode
            handle = hub.start(
                project_id=app_project_id, query=query,
                mode=("pipeline" if workflow_id == "paper" else f"workflow:{workflow_id}")
                if multi_agent else "single",
                runner_factory=_runner, output_dir=output_dir,
                metadata=start_meta,
                steps=(
                    [step.to_task_step() for step in workflow.steps]
                    if workflow is not None else []
                ),
                source_session_id=source_session_id,
            )
            task_id = handle.task_id
            if isinstance(app_active_tasks, dict):
                app_active_tasks[task_id] = {
                    "status": "running", "query": query[:100],
                    "cancel_event": handle.cancel_event,
                    "approvals": handle.approvals, "steers": handle.steers,
                }
            event_queue = hub.subscribe(task_id)
            await websocket.send_json({
                "type": "connected", "task_id": task_id,
                "resumed": resume_name or None,
                "resumed_from": resumed_from,
                "workflow_id": workflow_id,
                "background": True,
            })
        else:
            raise ValueError("Expected action: start, resume_task or observe")

        if event_queue is None:
            raise ValueError("无法订阅任务")

        async def _pump() -> None:
            try:
                while True:
                    reply = await websocket.receive_json()
                    control = reply.get("action")
                    if control == "approval":
                        hub.approve(
                            task_id,
                            bool(reply.get("approved")),
                            str(reply.get("id") or ""),
                            remember=bool(reply.get("remember")),
                        )
                    elif control == "steer":
                        message = str(reply.get("message") or "").strip()
                        if not message:
                            await _send_frame(
                                {"type": "error", "message": "steer 内容不能为空"}
                            )
                        elif len(message) > MAX_STEER_LENGTH:
                            await _send_frame({
                                "type": "error",
                                "message": f"steer 过长(最大 {MAX_STEER_LENGTH} 字符)",
                            })
                        elif hub.steer(task_id, message):
                            await _send_frame({"type": "steer_ok"})
                    elif control == "stop":
                        hub.stop(task_id)
            except Exception:
                return

        async def _heartbeat() -> None:
            interval = float(_WS_HEARTBEAT_INTERVAL_S)
            if interval <= 0:
                return
            try:
                while True:
                    await asyncio.sleep(interval)
                    await _send_frame({"type": "heartbeat"})
            except asyncio.CancelledError:
                raise
            except Exception:
                return

        heartbeat_task = asyncio.create_task(_heartbeat())
        pump = asyncio.create_task(_pump())
        while True:
            waiter = asyncio.create_task(event_queue.get())
            done, _ = await asyncio.wait(
                {waiter, pump}, return_when=asyncio.FIRST_COMPLETED,
            )
            if pump in done and waiter not in done:
                waiter.cancel()
                break
            frame = waiter.result()
            await _send_frame(frame)
            if frame.get("type") == "done":
                break
    except WebSocketDisconnect:
        # Real app sockets are observers; legacy bare-app embedders retain the
        # historical ownership semantics for backwards compatibility.
        if legacy_mode and task_id:
            hub.stop(task_id)
    except Exception as exc:
        if heartbeat_task is not None:
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except (asyncio.CancelledError, Exception):
                pass
            heartbeat_task = None
        if pump is not None:
            pump.cancel()
            try:
                await pump
            except (asyncio.CancelledError, Exception):
                pass
            pump = None
        try:
            await _send_frame({"type": "error", "message": str(exc)})
        except Exception:
            pass  # 尽力而为：socket 已坏时错误帧发不出去，不掩盖原始异常
    finally:
        legacy_task = None
        if legacy_mode and task_id:
            hub.stop(task_id)
            legacy_handle = hub.live_task(task_id)
            legacy_task = legacy_handle.task if legacy_handle is not None else None
        if event_queue is not None and task_id:
            hub.unsubscribe(task_id, event_queue)
        if heartbeat_task is not None:
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except (asyncio.CancelledError, Exception):
                pass
        if pump is not None:
            pump.cancel()
            try:
                await pump
            except (asyncio.CancelledError, Exception):
                pass
        if legacy_task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(legacy_task), timeout=2.0)
            except (TimeoutError, asyncio.CancelledError):
                legacy_task.cancel()
