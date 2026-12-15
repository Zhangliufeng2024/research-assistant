"""REST API sub-router for Rebuttal matrix and workspace overview.

从 ``research_assistant/web/routes.py`` 拆分（Phase 5 模块化）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from .routes_reviews import _json_dict, _research_store

router = APIRouter()


@router.get("/research/overview")
async def research_overview(request: Request):
    """只读统一视图：工作区级快照（会话/任务/产物/审稿返修计数/事件）。"""
    store, project_id = _research_store(request)
    return await asyncio.to_thread(_workspace_snapshot, request, store, project_id)


def _workspace_snapshot(request: Request, store: Any, project_id: str) -> dict:
    """聚合工作区级只读快照（全部走既有查询方法与只读 SQL）。"""
    snapshot: dict[str, Any] = {}

    from .chat import _load_run_state, _session_summary, _sessions_root

    cwd = getattr(request.app.state, "cwd", None) or Path.cwd()
    root = _sessions_root(cwd)
    sessions: list[dict[str, Any]] = []
    if root.is_dir():
        for child in sorted(root.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            if _load_run_state(child) is None:
                continue
            try:
                sessions.append(_session_summary(child))
            except OSError:
                continue
    sessions.sort(key=lambda s: -(s.get("updated_at") or 0))
    snapshot["sessions"] = {
        "total": len(sessions),
        "recent": sessions[:20],
    }

    tasks = store.list_tasks(project_id, limit=200)
    task_status_counts: dict[str, int] = {}
    for t in tasks:
        status = str(t.get("status") or "unknown")
        task_status_counts[status] = task_status_counts.get(status, 0) + 1
    snapshot["tasks"] = {
        "total": len(tasks),
        "by_status": task_status_counts,
        "recent": [
            {
                "id": t.get("id"),
                "title": t.get("title") or t.get("query") or "",
                "status": t.get("status"),
                "created_at": t.get("created_at"),
                "updated_at": t.get("updated_at"),
            }
            for t in tasks[:5]
        ],
    }

    rebuttals = store.list_rebuttal_comments(project_id, limit=500)
    snapshot["counts"] = {
        "tasks": len(tasks),
        "rebuttals": len(rebuttals),
    }
    snapshot["artifacts"] = store.artifacts_overview(project_id=project_id)
    snapshot["recent_events"] = store.recent_project_events(project_id, limit=10)
    return snapshot


@router.get("/research/rebuttal")
async def list_research_rebuttals(request: Request, limit: int = 200):
    store, project_id = _research_store(request)
    return await asyncio.to_thread(store.list_rebuttal_comments, project_id, limit=limit)


@router.post("/research/rebuttal")
async def create_research_rebuttal(request: Request):
    body = await _json_dict(request)
    if not str(body.get("comment") or "").strip():
        raise HTTPException(status_code=422, detail="comment 不能为空")
    store, project_id = _research_store(request)
    change_summary = body.get("change_summary") if body.get("change_summary") is not None else body.get("changeSummary")
    try:
        return await asyncio.to_thread(
            store.create_rebuttal_comment,
            project_id=project_id,
            comment=str(body["comment"]),
            reviewer=str(body.get("reviewer") or "R1"),
            severity=str(body.get("severity") or "Major"),
            status=str(body.get("status") or "open"),
            linked_claim_id=str(body.get("linked_claim_id") or body.get("linkedClaimId") or ""),
            change_summary=str(change_summary or ""),
            response=str(body.get("response") or ""),
            metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else {},
            comment_id=str(body["id"]) if body.get("id") else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.put("/research/rebuttal/{comment_id}")
async def update_research_rebuttal(comment_id: str, request: Request):
    body = await _json_dict(request)
    store, project_id = _research_store(request)
    linked_claim_id = body.get("linked_claim_id") if "linked_claim_id" in body else body.get("linkedClaimId")
    change_summary = body.get("change_summary") if "change_summary" in body else body.get("changeSummary")
    metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else None
    try:
        item = await asyncio.to_thread(
            store.update_rebuttal_comment,
            comment_id,
            project_id=project_id,
            reviewer=body.get("reviewer"),
            severity=body.get("severity"),
            status=body.get("status"),
            comment=body.get("comment"),
            linked_claim_id=linked_claim_id,
            change_summary=change_summary,
            response=body.get("response"),
            metadata=metadata,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="审稿返修条目不存在")
    return item


@router.delete("/research/rebuttal/{comment_id}")
async def delete_research_rebuttal(comment_id: str, request: Request):
    store, project_id = _research_store(request)
    deleted = await asyncio.to_thread(store.delete_rebuttal_comment, comment_id, project_id=project_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="审稿返修条目不存在")
    return {"deleted": True, "id": comment_id}


@router.post("/research/rebuttal/run")
async def run_rebuttal_workflow(request: Request):
    """Trigger the rebuttal workflow directly via BackgroundTaskHub."""
    body = await _json_dict(request)
    query = str(body.get("query") or "").strip()
    if not query:
        raise HTTPException(status_code=422, detail="query 不能为空")

    store, _project_id = _research_store(request)
    dispatcher = getattr(request.app.state, "task_dispatcher", None)
    if dispatcher is None:
        hub = getattr(request.app.state, "task_hub", None)
        if hub is None:
            raise HTTPException(status_code=503, detail="后台任务中心未装配")
        from ..runtime import build_task_dispatcher

        cwd_raw = getattr(request.app.state, "cwd", None) or Path.cwd()
        dispatcher = build_task_dispatcher(
            store=store,
            hub=hub,
            cwd=Path(str(cwd_raw)).resolve(),
            project=request.app.state.project,
            source_store=getattr(request.app.state, "source_store", None),
            default_model=str(getattr(request.app.state, "model", "") or ""),
        )
    try:
        handle = dispatcher("rebuttal", {"query": query[:16000]})
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True, "task_id": handle.task_id, "workflow_id": "rebuttal"}
