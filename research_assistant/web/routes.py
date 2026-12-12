"""REST API routes for system status, tasks, scheduler, search, and sub-router assembly.

Phase 5 模块化拆分：
- 项目导出/导入位于 ``routes_export.py``；
- 产物审阅/预览/差异/修订派发位于 ``routes_reviews.py``；
- 科研对象图谱与 Rebuttal 矩阵位于 ``routes_rebuttal.py``；
- 论文/分析/资料子路由分别位于 ``routes_papers.py``、``routes_analysis.py``、``routes_sources.py``；
- 本模块挂载全部子路由并完整 re-export 所有公开与内部符号，保持 100% 向后兼容。
"""

import asyncio
import hashlib
import importlib.metadata
import json
import logging
import math
import mimetypes  # noqa: F401 - 保留供测试打桩 routes.mimetypes.guess_type
import os
import platform
import shutil  # noqa: F401 - 保留供测试打桩 routes.shutil.rmtree
import subprocess  # noqa: F401 - 保留供测试打桩 routes.subprocess.run
import tempfile  # noqa: F401 - 保留供测试打桩 routes.tempfile.NamedTemporaryFile
import time
import zipfile  # noqa: F401 - 保留供测试打桩 routes.zipfile.ZipFile
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request

from ..api import generate_paper
from ..config import resolve_model
from ..core import atomic_write_text, get_api_key, safe_resolve
from ..llm.factory import detect_provider
from ..runtime.analysis import profile_dataset  # noqa: F401
from ..runtime.stage_rerun import parse_rerun_options, start_paper_stage_rerun
from ..runtime.task_hub import BackgroundTaskHub, UnsafeOutputPathError
from ..workflows import get_workflow_registry
from .chat_protocol import _fence_data_files
from .chat_state import _valid_session_id
from .routes_analysis import (
    _frozen_reproduce_bootstrap,  # noqa: F401
    _is_frozen,  # noqa: F401
    _reproduce_analysis,  # noqa: F401
    _run_reproduce_script,  # noqa: F401
    _run_reproduce_script_frozen,  # noqa: F401
    _ScriptResult,  # noqa: F401
)
from .routes_analysis import router as _analysis_router
from .routes_export import (
    _IMPORT_CHUNK_BYTES,  # noqa: F401
    MAX_IMPORT_ARCHIVE_BYTES,  # noqa: F401
    MAX_IMPORT_METADATA_BYTES,  # noqa: F401
    MAX_IMPORT_SINGLE_FILE_BYTES,  # noqa: F401
    MAX_IMPORT_UNCOMPRESSED_BYTES,  # noqa: F401
    _build_project_export_bytes,  # noqa: F401
    _build_project_export_zip,  # noqa: F401
    _execute_project_import,  # noqa: F401
    _project_root,
    _read_bounded_zip_entry,  # noqa: F401
    _validate_import_rel_path,  # noqa: F401
    _verify_zip_entry_stream,  # noqa: F401
    export_project,  # noqa: F401
    import_project,  # noqa: F401
)
from .routes_export import router as _export_router
from .routes_papers import (
    _EXPORT_SENSITIVE_PREFIXES,  # noqa: F401
    _EXPORT_SENSITIVE_SUFFIXES,  # noqa: F401
    _EXPORT_SKIP_DIRS,  # noqa: F401
    DEFAULT_TAIL_EVENTS,  # noqa: F401
    MAX_TAIL_EVENTS,  # noqa: F401
    _build_paper_export_bytes,  # noqa: F401
    _build_paper_export_zip,  # noqa: F401
    _content_disposition,  # noqa: F401
    _is_sensitive_export_path,  # noqa: F401
    _paper_summary,  # noqa: F401
    _parse_events_file,  # noqa: F401
    _rel,  # noqa: F401
    _run_summary,  # noqa: F401
    _safe_run_dir,  # noqa: F401
    _unlink_quietly,  # noqa: F401
)
from .routes_papers import router as _papers_router
from .routes_rebuttal import (
    _workspace_snapshot,  # noqa: F401
    create_research_claim,  # noqa: F401
    create_research_decision,  # noqa: F401
    create_research_evidence,  # noqa: F401
    create_research_item,  # noqa: F401
    create_research_rebuttal,  # noqa: F401
    delete_research_claim,  # noqa: F401
    delete_research_decision,  # noqa: F401
    delete_research_evidence,  # noqa: F401
    delete_research_item,  # noqa: F401
    delete_research_rebuttal,  # noqa: F401
    link_research_evidence,  # noqa: F401
    list_research_claims,  # noqa: F401
    list_research_decisions,  # noqa: F401
    list_research_evidence,  # noqa: F401
    list_research_items,  # noqa: F401
    list_research_rebuttals,  # noqa: F401
    research_evidence_matrix,  # noqa: F401
    research_overview,  # noqa: F401
    research_quality,  # noqa: F401
    unlink_research_evidence,  # noqa: F401
    update_research_claim,  # noqa: F401
    update_research_decision,  # noqa: F401
    update_research_evidence,  # noqa: F401
    update_research_item,  # noqa: F401
    update_research_rebuttal,  # noqa: F401
)
from .routes_rebuttal import router as _rebuttal_router
from .routes_reviews import (
    _ARTIFACT_REVISION_DOCX_SYSTEM_PROMPT,  # noqa: F401
    _ARTIFACT_REVISION_MAX_TURNS,  # noqa: F401
    _ARTIFACT_REVISION_STEP_ID,  # noqa: F401
    _ARTIFACT_REVISION_SYSTEM_PROMPT,  # noqa: F401
    _ARTIFACT_TEXT_EXTENSIONS,  # noqa: F401
    _artifact_review_or_404,  # noqa: F401
    _artifact_revision_runner,  # noqa: F401
    _build_revision_tools,  # noqa: F401
    _dispatch_artifact_revision,  # noqa: F401
    _json_dict,
    _research_store,
    diff_artifact_review,  # noqa: F401
    get_artifact_review,  # noqa: F401
    get_artifact_review_provenance,  # noqa: F401
    list_artifact_reviews,  # noqa: F401
    preview_artifact_review,  # noqa: F401
    request_artifact_changes,  # noqa: F401
    review_artifact,  # noqa: F401
)
from .routes_reviews import router as _reviews_router
from .routes_sources import (
    _TABULAR_EXTENSIONS,  # noqa: F401
    _sync_project_bib,  # noqa: F401
)
from .routes_sources import router as _sources_router

router = APIRouter()

LOG = logging.getLogger(__name__)

_SCHEDULER_PAYLOAD_KEYS = {
    "query", "model", "provider", "output_dir", "data_files",
    "source_session_id",
    "max_cost_usd", "max_wall_seconds", "rerun_step",
    "start_from_stage", "rerun_targets", "stage_instructions",
}


def _safe_scheduler_payload(value: object, *, cwd: Path) -> dict:
    """Keep queue payloads declarative and prevent credentials being persisted.

    ``data_files`` 必须显式传入工作区根 *cwd*：调度器会把它们复制进工作区并
    作为上下文喂给模型，未围栏的绝对路径等于任意文件读取。
    """
    if not isinstance(value, dict):
        return {}
    result: dict = {}
    for key in _SCHEDULER_PAYLOAD_KEYS:
        item = value.get(key)
        if item is None:
            continue
        if key == "data_files":
            fenced = _fence_data_files(cwd, item, limit=100)
            if fenced:
                result[key] = fenced
            continue
        if key == "output_dir":
            raw_dir = str(item).strip()
            if not raw_dir:
                continue
            cand = Path(raw_dir)
            if not cand.anchor and not cand.drive:
                cand = cwd / cand
            try:
                resolved = safe_resolve(cand, cwd)
            except (ValueError, OSError):
                continue
            result[key] = str(resolved)
            continue
        if key in {"max_cost_usd", "max_wall_seconds"}:
            if isinstance(item, bool):
                continue
            try:
                number = float(item)
            except (TypeError, ValueError):
                continue
            if math.isfinite(number) and number > 0:
                result[key] = number
            continue
        if key == "source_session_id":
            cleaned = str(item).strip()
            if cleaned and _valid_session_id(cleaned):
                result[key] = cleaned
            continue
        if key == "rerun_step":
            result[key] = str(item)[:128]
            continue
        if key == "rerun_targets":
            if isinstance(item, list):
                targets = [str(t).strip()[:256] for t in item[:100] if str(t or "").strip()]
                if targets:
                    result[key] = targets
            elif isinstance(item, str) and item.strip():
                result[key] = [item.strip()[:256]]
            continue
        if key == "stage_instructions":
            if isinstance(item, dict):
                instructions = {
                    str(k).strip()[:128]: str(v).strip()[:4000]
                    for k, v in list(item.items())[:50]
                    if str(k or "").strip() and str(v or "").strip()
                }
                if instructions:
                    result[key] = instructions
            elif isinstance(item, str) and item.strip():
                result[key] = item.strip()[:4000]
            continue
        result[key] = str(item)[:4000]
    return result


def _workspace_root(request: Request) -> Path:
    """data_files 围栏根：与 ws.py 同口径，取工作区根目录。"""
    return Path(str(request.app.state.cwd)).resolve()


def _llm_provider() -> str | None:
    """Best-effort provider label derived from config; never exposes the key."""
    try:
        key = get_api_key(None)
    except ValueError:
        return None
    return detect_provider(
        key,
        os.getenv("LLM_PROVIDER", ""),
        os.getenv("LLM_BASE_URL", ""),
    )


def _base_url_host() -> str | None:
    """Host part of the configured LLM base URL (no key, path, or port)."""
    raw = (os.getenv("LLM_BASE_URL") or "").strip()
    if not raw:
        return None
    return urlsplit(raw).hostname


def _int_env(name: str, default: int) -> int:
    try:
        return int((os.getenv(name) or "").strip() or default)
    except ValueError:
        return default


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("true", "1", "yes")


def _package_version() -> str:
    """版本号以包内 __version__ 为准。"""
    from .. import __version__

    if __version__:
        return __version__
    try:
        return importlib.metadata.version("research-assistant")
    except importlib.metadata.PackageNotFoundError:
        return "dev"


@router.get("/status")
async def get_status(request: Request):
    live = getattr(request.app.state, "task_hub", None)
    live_count = sum(
        1 for handle in getattr(live, "handles", {}).values()
        if handle.status in {"queued", "running", "stopping"}
    )
    return {
        "model": resolve_model(None),
        "model_profiles": {
            "default": resolve_model(None),
            "fast": (
                os.environ.get("RA_FAST_MODEL", "").strip()
                or os.environ.get("RA_MODEL_FAST", "").strip()
                or resolve_model(None)
            ),
            "strong": (
                os.environ.get("RA_WRITING_MODEL", "").strip()
                or os.environ.get("RA_MODEL_STRONG", "").strip()
                or resolve_model(None)
            ),
        },
        "output_folder": str(request.app.state.output_folder),
        "active_tasks": live_count,
        "provider": _llm_provider(),
        "base_url_host": _base_url_host(),
        "approval_mode": os.getenv("RA_APPROVAL_MODE") or "off",
        "permission_mode": os.getenv("RA_PERMISSION_MODE") or "deny_dangerous",
        "repeat_limit": _int_env("RA_REPEAT_TOOL_LIMIT", 3),
        "pipeline": _bool_env("RA_PIPELINE", True),
        "auto_continue": _bool_env("RA_AUTO_CONTINUE", True),
        "version": _package_version(),
        "python": platform.python_version(),
    }


@router.get("/project/home")
async def get_project_home(request: Request):
    """Unified project-space landing payload."""
    store = request.app.state.platform_store
    return await asyncio.to_thread(store.project_home, request.app.state.project["id"])


@router.get("/notifications")
async def list_project_notifications(request: Request, unread_only: bool = False, limit: int = 100):
    store = request.app.state.platform_store
    return await asyncio.to_thread(store.list_notifications, request.app.state.project["id"], unread_only=unread_only, limit=limit)


@router.post("/notifications/{notification_id}/read")
async def mark_project_notification_read(notification_id: str, request: Request):
    store = request.app.state.platform_store
    ok = await asyncio.to_thread(store.mark_notification_read, notification_id, request.app.state.project["id"])
    if not ok:
        raise HTTPException(status_code=404, detail="通知不存在")
    return {"ok": True}


@router.get("/approvals")
async def list_project_approvals(request: Request, status: str | None = "pending", limit: int = 100):
    store, project_id = _research_store(request)
    return await asyncio.to_thread(store.list_agent_approvals, project_id, status=status, limit=limit)


@router.post("/approvals/{approval_id}/resolve")
async def resolve_project_approval(approval_id: str, request: Request):
    body = await _json_dict(request)
    approved = bool((body or {}).get("approved"))
    note = str((body or {}).get("note") or "")
    store, project_id = _research_store(request)
    approvals = await asyncio.to_thread(store.list_agent_approvals, project_id, status="pending", limit=500)
    item = next((row for row in approvals if str(row.get("id")) == approval_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail="审批请求不存在或已处理")
    hub = getattr(request.app.state, "task_hub", None)
    if hub is None or not hub.approve(str(item.get("task_id") or ""), approved, approval_id, note):
        raise HTTPException(status_code=409, detail="对应 Agent 已不在可接管状态，请刷新审批队列")
    resolved = await asyncio.to_thread(store.resolve_agent_approval, approval_id, project_id, approved=approved, note=note)
    return resolved or {"id": approval_id, "status": "resolved"}


@router.get("/workflows")
async def list_workflows():
    """List safe, declarative multi-agent workflows available to the UI."""
    return get_workflow_registry().list_workflows()


@router.post("/tasks/{task_id}/stop")
async def stop_task(task_id: str, request: Request):
    """Cooperatively cancel a running generation task."""
    hub = getattr(request.app.state, "task_hub", None)
    if hub is not None and hub.stop(task_id):
        return {"ok": True, "task_id": task_id, "status": "stopping"}
    legacy_tasks = getattr(request.app.state, "active_tasks", None) or {}
    legacy = legacy_tasks.get(task_id)
    if legacy is None:
        raise HTTPException(status_code=404, detail="任务不存在或已结束")
    cancel_event = legacy.get("cancel_event")
    if not isinstance(cancel_event, asyncio.Event):
        raise HTTPException(status_code=409, detail="任务不可停止：缺少取消句柄")
    cancel_event.set()
    legacy["status"] = "stopping"
    return {"ok": True, "task_id": task_id, "status": "stopping"}


@router.get("/tasks")
async def list_platform_tasks(request: Request, limit: int = 100):
    """List durable tasks for the active research project."""
    store = request.app.state.platform_store
    project = request.app.state.project
    return await asyncio.to_thread(store.list_tasks, project_id=project["id"], limit=limit)


@router.get("/tasks/{task_id}/plan")
async def get_task_plan(task_id: str, request: Request):
    """Return the durable workflow DAG plus per-node lifecycle state."""
    store = request.app.state.platform_store
    task = await asyncio.to_thread(store.get_task, task_id)
    if task is None or task["project_id"] != request.app.state.project["id"]:
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"task_id": task_id, "steps": await asyncio.to_thread(store.list_steps, task_id)}


@router.post("/tasks/{task_id}/rerun")
async def rerun_task_stage(task_id: str, request: Request):
    """Start a new durable paper-pipeline task rerunning from *start_from_stage*."""
    store = request.app.state.platform_store
    project = request.app.state.project
    project_id = project["id"]
    task = await asyncio.to_thread(store.get_task, task_id)
    if task is None or task.get("project_id") != project_id:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.get("status") in {"queued", "running", "stopping"}:
        raise HTTPException(status_code=409, detail="任务仍在运行，不能重跑阶段")

    body = await _json_dict(request)

    try:
        start_from_stage, rerun_targets, stage_instructions = parse_rerun_options(
            body, require_stage=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    assert start_from_stage is not None

    hub = getattr(request.app.state, "task_hub", None)
    if hub is None:
        hub = BackgroundTaskHub(store)
        request.app.state.task_hub = hub

    cwd = _project_root(request)
    source_store = getattr(request.app.state, "source_store", None)
    model = body.get("model") or getattr(request.app.state, "model", None)
    provider = body.get("provider")
    try:
        handle = start_paper_stage_rerun(
            hub=hub,
            store=store,
            project=project,
            cwd=cwd,
            task_record=task,
            start_from_stage=start_from_stage,
            rerun_targets=rerun_targets,
            stage_instructions=stage_instructions,
            model=str(model).strip() if model else None,
            provider=str(provider).strip() if provider else None,
            source_store=source_store,
            generate_fn=generate_paper,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        msg = str(exc)
        status_code = 403 if "不在当前工作区内" in msg else 409
        raise HTTPException(status_code=status_code, detail=msg) from exc

    new_task = await asyncio.to_thread(store.get_task, handle.task_id)
    return {
        "ok": True,
        "task_id": handle.task_id,
        "task": new_task,
        "rerun_from": task_id,
        "start_from_stage": start_from_stage,
        "rerun_targets": rerun_targets or [],
    }


@router.post("/tasks/{task_id}/steps/{step_id}/rerun")
async def rerun_task_step(task_id: str, step_id: str, request: Request):
    """Queue a precise generic-workflow node rerun without mutating history."""
    store = request.app.state.platform_store
    project_id = request.app.state.project["id"]
    task = await asyncio.to_thread(store.get_task, task_id)
    if task is None or task.get("project_id") != project_id:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.get("status") in {"queued", "running", "stopping"}:
        raise HTTPException(status_code=409, detail="任务仍在运行，不能重跑节点")
    metadata = task.get("metadata") or {}
    workflow_id = str(metadata.get("workflow_id") or "")
    if workflow_id in {"", "single", "paper"}:
        raise HTTPException(status_code=409, detail="当前任务没有可单独重跑的通用 Agent 节点")
    steps = await asyncio.to_thread(store.list_steps, task_id)
    if not any(str(step.get("id")) == step_id for step in steps):
        raise HTTPException(status_code=404, detail="工作流节点不存在")
    raw_payload: dict[str, Any] = {
        "query": task.get("query"),
        "output_dir": task.get("output_dir"),
        "rerun_step": step_id,
    }
    for key in ("data_files", "model", "provider", "source_session_id"):
        val = metadata.get(key)
        if val in (None, "", []):
            val = task.get(key)
        if val not in (None, "", []):
            raw_payload[key] = val
    payload = _safe_scheduler_payload(raw_payload, cwd=_workspace_root(request))
    job = await asyncio.to_thread(
        store.enqueue_job, project_id=project_id, workflow_id=workflow_id,
        payload=payload, max_attempts=3,
    )
    return {"ok": True, "job": job, "rerun_step": step_id, "workflow_id": workflow_id}


def _write_step_control_checkpoint(
    *,
    cwd: Path,
    output_dir_raw: str | None,
    step_id: str,
    query: str,
    status: str,
    title: str,
) -> None:
    """Write ``.ra/workflow/<step>.json`` so workflow resume respects skip/takeover."""
    raw = str(output_dir_raw or "").strip()
    if not raw:
        return
    cand = Path(raw)
    if not cand.anchor and not cand.drive:
        cand = cwd / cand
    try:
        output_dir = safe_resolve(cand, cwd)
    except (ValueError, OSError):
        return
    safe_step = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in step_id)
    cp_path = output_dir / ".ra" / "workflow" / f"{safe_step}.json"
    existing_text = ""
    if cp_path.is_file():
        try:
            old = json.loads(cp_path.read_text(encoding="utf-8"))
            if isinstance(old, dict) and isinstance(old.get("text"), str):
                existing_text = old["text"]
        except (OSError, json.JSONDecodeError, TypeError):
            pass
    query_hash = hashlib.sha256(str(query or "").encode("utf-8")).hexdigest()
    record = {
        "step_id": step_id,
        "status": "complete",
        "text": existing_text or f"[{title}] ({status})",
        "query_hash": query_hash,
        "human_controlled": True,
        "control_status": status,
    }
    atomic_write_text(cp_path, json.dumps(record, ensure_ascii=False, indent=2) + "\n")


async def _control_task_step(task_id: str, step_id: str, request: Request, *, status: str, title: str):
    store = request.app.state.platform_store
    project_id = request.app.state.project["id"]
    task = await asyncio.to_thread(store.get_task, task_id)
    if task is None or task.get("project_id") != project_id:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.get("status") in {"queued", "running", "stopping"}:
        raise HTTPException(status_code=409, detail="任务仍在运行，请先停止后再人工控制节点")
    steps = await asyncio.to_thread(store.list_steps, task_id)
    if not any(str(step.get("id")) == step_id for step in steps):
        raise HTTPException(status_code=404, detail="工作流节点不存在")
    await asyncio.to_thread(store.update_step, task_id, step_id, status=status)
    await asyncio.to_thread(
        _write_step_control_checkpoint,
        cwd=_workspace_root(request),
        output_dir_raw=task.get("output_dir"),
        step_id=step_id,
        query=str(task.get("query") or ""),
        status=status,
        title=title,
    )
    return {"ok": True, "task_id": task_id, "step_id": step_id, "status": status, "agent_item": None}


@router.post("/tasks/{task_id}/steps/{step_id}/skip")
async def skip_task_step(task_id: str, step_id: str, request: Request):
    return await _control_task_step(task_id, step_id, request, status="skipped", title="人工跳过 Agent 节点")


@router.post("/tasks/{task_id}/steps/{step_id}/takeover")
async def takeover_task_step(task_id: str, step_id: str, request: Request):
    return await _control_task_step(task_id, step_id, request, status="done", title="人工接管 Agent 节点")


@router.get("/tasks/{task_id}/metrics")
async def get_task_metrics(task_id: str, request: Request):
    """Return task timing and event metrics for performance diagnosis."""
    store = request.app.state.platform_store
    task = await asyncio.to_thread(store.get_task, task_id)
    if task is None or task["project_id"] != request.app.state.project["id"]:
        raise HTTPException(status_code=404, detail="任务不存在")
    return await asyncio.to_thread(store.task_metrics, task_id)


@router.get("/tasks/{task_id}/agents")
async def get_task_agents(task_id: str, request: Request):
    """Return a compact, inspectable Agent roster for the task detail panel."""
    store = request.app.state.platform_store
    project_id = request.app.state.project["id"]
    task = await asyncio.to_thread(store.get_task, task_id)
    if task is None or task.get("project_id") != project_id:
        raise HTTPException(status_code=404, detail="任务不存在")
    metadata = task.get("metadata") or {}
    workflow_id = str(metadata.get("workflow_id") or "")
    workflow = None
    if workflow_id:
        try:
            workflow = get_workflow_registry().get_workflow(workflow_id)
        except KeyError:
            workflow = None
    steps = await asyncio.to_thread(store.list_steps, task_id)
    persisted_runs = await asyncio.to_thread(store.list_agent_runs, project_id, task_id=task_id, limit=100)
    role_by_step = {step.id: step.role for step in (workflow.steps if workflow else ())}
    role_titles = {}
    if workflow:
        registry = get_workflow_registry()
        role_titles = {step.role: registry.get_role(step.role).title for step in workflow.steps}
    agents = []
    run_by_agent = {str(item.get("agent_id")): item for item in persisted_runs}
    for step in steps:
        role = role_by_step.get(str(step.get("id")), "")
        started, finished = step.get("started_at"), step.get("finished_at")
        seconds = None if started is None else round(max(0.0, (finished or time.time()) - started), 3)
        run = run_by_agent.get(str(step.get("id")), {})
        agents.append({
            "agent_id": step.get("id"), "role": role, "role_title": role_titles.get(role, role),
            "title": step.get("title"), "status": step.get("status"), "error": step.get("error") or "",
            "seconds": seconds, "started_at": started, "finished_at": finished,
            "budget": run.get("budget") or {}, "outputs": run.get("outputs") or {},
        })
    thread_id = metadata.get("thread_id")
    items = await asyncio.to_thread(store.list_thread_items, str(thread_id), limit=500) if thread_id else []
    return {"task_id": task_id, "workflow_id": workflow_id, "status": task.get("status"), "agents": agents, "items": items[-100:]}


@router.get("/project/instructions")
async def get_project_instructions(request: Request):
    """Long-term project instructions injected into every pipeline agent."""
    project = request.app.state.project
    return {"instructions": str(project.get("instructions") or "")}


@router.put("/project/instructions")
async def put_project_instructions(request: Request):
    body = await _json_dict(request)
    text = str((body or {}).get("instructions") or "")
    if len(text) > 20_000:
        raise HTTPException(status_code=413, detail="项目指令过长（最大 20000 字符）")
    store = request.app.state.platform_store
    project = request.app.state.project
    updated = store.update_project_instructions(project["id"], instructions=text)
    if updated is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    request.app.state.project = updated
    return {"ok": True, "instructions": str(updated.get("instructions") or "")}


@router.get("/tasks/{task_id}")
async def get_platform_task(task_id: str, request: Request):
    task = await asyncio.to_thread(request.app.state.platform_store.get_task, task_id)
    if task is None or task["project_id"] != request.app.state.project["id"]:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task


@router.delete("/tasks/{task_id}")
async def delete_platform_task(
    task_id: str,
    request: Request,
    delete_output: bool = False,
):
    """Delete a historical task and optionally remove its fenced output directory."""
    store = request.app.state.platform_store
    project = request.app.state.project
    project_id = project["id"]
    task = await asyncio.to_thread(store.get_task, task_id)
    if task is None or task.get("project_id") != project_id:
        raise HTTPException(status_code=404, detail="任务不存在")

    legacy_tasks = getattr(request.app.state, "active_tasks", None)
    if isinstance(legacy_tasks, dict):
        legacy = legacy_tasks.get(task_id)
        if isinstance(legacy, dict) and str(legacy.get("status") or "").lower() in {
            "queued", "running", "stopping", "pending",
        }:
            raise HTTPException(status_code=409, detail="任务正在运行中，请先停止后再删除")

    hub = getattr(request.app.state, "task_hub", None)
    if hub is None:
        hub = BackgroundTaskHub(store)
        request.app.state.task_hub = hub

    cwd_raw = getattr(request.app.state, "cwd", None)
    workspace: Path | None = None
    if cwd_raw is not None:
        workspace = Path(str(cwd_raw)).resolve()
    elif project.get("root"):
        workspace = Path(str(project["root"])).resolve()
    else:
        output_folder = getattr(request.app.state, "output_folder", None)
        if output_folder is not None:
            workspace = Path(str(output_folder)).resolve().parent

    try:
        result = await asyncio.to_thread(
            hub.delete_task,
            task_id,
            delete_output=delete_output,
            workspace=workspace,
        )
    except UnsafeOutputPathError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if result is None:
        raise HTTPException(status_code=404, detail="任务不存在")

    if isinstance(legacy_tasks, dict):
        legacy_tasks.pop(task_id, None)

    return {
        "ok": True,
        "task_id": task_id,
        "output_deleted": bool(result.get("output_deleted")),
    }


@router.get("/scheduler/jobs")
async def list_scheduler_jobs(request: Request, status: str | None = None, limit: int = 100):
    store, project_id = _research_store(request)
    await asyncio.to_thread(store.recover_expired_jobs)
    return await asyncio.to_thread(store.list_jobs, project_id, status=status, limit=limit)


@router.get("/settings/{key}")
async def get_ui_setting(key: str, request: Request):
    """R17：跨端 UI 设置读取（如 verbosity）。"""
    store = getattr(request.app.state, "platform_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="平台存储不可用")
    value = await asyncio.to_thread(store.get_setting, key)
    return {"key": key, "value": value}


@router.put("/settings/{key}")
async def put_ui_setting(key: str, request: Request):
    """R17：跨端 UI 设置写入（替代纯 localStorage，换浏览器不丢）。"""
    body = await _json_dict(request)
    if body.get("value") is None:
        raise HTTPException(status_code=422, detail="需要 value 字段")
    store = getattr(request.app.state, "platform_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="平台存储不可用")
    await asyncio.to_thread(store.set_setting, key, str(body["value"]))
    return {"ok": True, "key": key, "value": str(body["value"])}


@router.get("/search")
async def unified_search(request: Request, q: str = "", scope: str = "all", limit: int = 20):
    """R17：统一检索入口（Ctrl+K 与历史页共用）。"""
    q = q.strip()
    if not q:
        return {"sessions": [], "tasks": [], "artifacts": []}
    result: dict[str, Any] = {"sessions": [], "tasks": [], "artifacts": []}
    cwd = getattr(request.app.state, "cwd", None) or Path.cwd()
    if scope in {"all", "sessions"}:
        sessions_root = cwd / ".ra" / "sessions"

        def _search_sessions() -> list[dict[str, Any]]:
            hits: list[dict[str, Any]] = []
            if not sessions_root.is_dir():
                return hits
            needle = q.lower()
            for child in sorted(sessions_root.iterdir()):
                if not child.is_dir() or child.name.startswith("."):
                    continue
                state_file = child / "run.json"
                try:
                    state = json.loads(state_file.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                title = str(state.get("query") or "")
                if needle in title.lower() or needle in child.name.lower():
                    hits.append({
                        "id": child.name, "title": title or None,
                        "updated_at": state.get("updated_at"),
                    })
                if len(hits) >= limit:
                    break
            return hits

        result["sessions"] = await asyncio.to_thread(_search_sessions)
    if scope in {"all", "tasks"}:
        store = getattr(request.app.state, "platform_store", None)
        project_id = (getattr(request.app.state, "project", None) or {}).get("id")
        if store is not None:
            found = await asyncio.to_thread(
                store.search_runs, project_id, query=q, limit=limit,
            )
            result["tasks"] = found["items"]
    if scope in {"all", "artifacts"}:
        store = getattr(request.app.state, "platform_store", None)
        project_id = (getattr(request.app.state, "project", None) or {}).get("id")
        if store is not None:
            result["artifacts"] = await asyncio.to_thread(
                store.search_artifacts,
                q,
                limit,
                project_id=str(project_id or ""),
            )
    return result


@router.post("/scheduler/jobs")
async def enqueue_scheduler_job(request: Request):
    body = await _json_dict(request)
    workflow_id = str((body or {}).get("workflow_id") or "").strip()
    if not workflow_id:
        raise HTTPException(status_code=422, detail="workflow_id 不能为空")
    store, project_id = _research_store(request)
    if workflow_id != "single":
        try:
            get_workflow_registry().get_workflow(workflow_id)
        except KeyError:
            persisted = await asyncio.to_thread(
                store.list_workflow_definitions, project_id, workflow_id=workflow_id, limit=1,
            )
            if not persisted:
                raise HTTPException(status_code=422, detail=f"未知工作流: {workflow_id}") from None
    return await asyncio.to_thread(store.enqueue_job, project_id=project_id, workflow_id=workflow_id, payload=_safe_scheduler_payload(body.get("payload"), cwd=_workspace_root(request)), max_attempts=body.get("max_attempts") or 3, run_after=body.get("run_after"), priority=body.get("priority") or 0, estimated_seconds=body.get("estimated_seconds"), resource_key=str(body.get("resource_key") or ""))


@router.post("/scheduler/jobs/{job_id}/retry")
async def retry_scheduler_job(job_id: str, request: Request):
    store, project_id = _research_store(request)
    jobs = await asyncio.to_thread(store.list_jobs, project_id, limit=1000)
    job = next((item for item in jobs if item.get("id") == job_id), None)
    if job is None:
        raise HTTPException(status_code=404, detail="队列任务不存在")
    return await asyncio.to_thread(store.enqueue_job, project_id=project_id, workflow_id=str(job["workflow_id"]), payload=_safe_scheduler_payload(job.get("payload"), cwd=_workspace_root(request)), max_attempts=int(job.get("max_attempts") or 3))


@router.get("/tasks/{task_id}/events")
async def get_platform_task_events(
    task_id: str, request: Request, after: int = 0, limit: int = 2000,
):
    store = request.app.state.platform_store
    task = await asyncio.to_thread(store.get_task, task_id)
    if task is None or task["project_id"] != request.app.state.project["id"]:
        raise HTTPException(status_code=404, detail="任务不存在")
    events = await asyncio.to_thread(store.read_events, task_id, after=after, limit=limit)
    return {"events": events, "last_seq": events[-1]["seq"] if events else after}


router.include_router(_analysis_router)
router.include_router(_papers_router)
router.include_router(_sources_router)
router.include_router(_export_router)
router.include_router(_reviews_router)
router.include_router(_rebuttal_router)
