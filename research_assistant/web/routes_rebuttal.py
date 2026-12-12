"""REST API sub-router for Research OS object graph (items, claims, evidence, decisions, rebuttals).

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
    """只读统一视图：科研对象计数 + 工作区级快照（会话/任务/作业/产物/事件）。"""
    store, project_id = _research_store(request)
    base = await asyncio.to_thread(store.research_overview, project_id)
    base.update(await asyncio.to_thread(_workspace_snapshot, request, store, project_id))
    return base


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

    jobs = store.list_jobs(project_id, limit=200)
    job_status_counts: dict[str, int] = {}
    for j in jobs:
        status = str(j.get("status") or "unknown")
        job_status_counts[status] = job_status_counts.get(status, 0) + 1
    snapshot["jobs"] = {
        "total": len(jobs),
        "by_status": job_status_counts,
        "recent": [
            {
                "id": j.get("id"),
                "workflow_id": j.get("workflow_id"),
                "status": j.get("status"),
                "attempts": j.get("attempts"),
                "updated_at": j.get("updated_at"),
                "last_error": j.get("last_error") or "",
            }
            for j in jobs[:5]
        ],
    }

    snapshot["artifacts"] = store.artifacts_overview(project_id=project_id)
    snapshot["recent_events"] = store.recent_project_events(project_id, limit=10)
    return snapshot


@router.get("/research/quality")
async def research_quality(request: Request):
    store, project_id = _research_store(request)
    return await asyncio.to_thread(store.research_quality_report, project_id)


@router.get("/research/evidence-matrix")
async def research_evidence_matrix(request: Request, limit: int = 300):
    store, project_id = _research_store(request)
    return await asyncio.to_thread(store.evidence_matrix, project_id, limit=limit)


@router.patch("/research/claims/{claim_id}")
async def update_research_claim(claim_id: str, request: Request):
    body = await _json_dict(request)
    store, project_id = _research_store(request)
    metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else None
    try:
        claim = await asyncio.to_thread(
            store.update_claim,
            claim_id,
            project_id=project_id,
            status=body.get("status"),
            confidence=body.get("confidence"),
            text=body.get("text"),
            metadata=metadata,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if claim is None:
        raise HTTPException(status_code=404, detail="主张不存在")
    return claim


@router.delete("/research/claims/{claim_id}")
async def delete_research_claim(claim_id: str, request: Request):
    store, project_id = _research_store(request)
    deleted = await asyncio.to_thread(store.delete_claim, claim_id, project_id=project_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="主张不存在")
    return {"deleted": True, "id": claim_id}


@router.get("/research/items")
async def list_research_items(request: Request, kind: str | None = None, limit: int = 200):
    store, project_id = _research_store(request)
    return await asyncio.to_thread(store.list_research_items, project_id, kind=kind, limit=limit)


@router.post("/research/items")
async def create_research_item(request: Request):
    body = await _json_dict(request)
    if not isinstance(body, dict) or not str(body.get("title") or "").strip():
        raise HTTPException(status_code=422, detail="title 不能为空")
    store, project_id = _research_store(request)
    try:
        return await asyncio.to_thread(
            store.create_research_item, project_id=project_id, kind=str(body.get("kind") or "note"),
            title=str(body["title"]), body=str(body.get("body") or ""), status=str(body.get("status") or "open"),
            metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else {},
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/research/items/{item_id}")
async def update_research_item(item_id: str, request: Request):
    body = await _json_dict(request)
    store, project_id = _research_store(request)
    metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else None
    try:
        item = await asyncio.to_thread(
            store.update_research_item,
            item_id,
            project_id=project_id,
            title=body.get("title"),
            body=body.get("body"),
            status=body.get("status"),
            kind=body.get("kind"),
            metadata=metadata,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="研究对象不存在")
    return item


@router.delete("/research/items/{item_id}")
async def delete_research_item(item_id: str, request: Request):
    store, project_id = _research_store(request)
    deleted = await asyncio.to_thread(store.delete_research_item, item_id, project_id=project_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="研究对象不存在")
    return {"deleted": True, "id": item_id}


@router.get("/research/claims")
async def list_research_claims(request: Request, limit: int = 200):
    store, project_id = _research_store(request)
    return await asyncio.to_thread(store.list_claims, project_id, limit=limit)


@router.post("/research/claims")
async def create_research_claim(request: Request):
    body = await _json_dict(request)
    if not isinstance(body, dict) or not str(body.get("text") or "").strip():
        raise HTTPException(status_code=422, detail="text 不能为空")
    store, project_id = _research_store(request)
    try:
        return await asyncio.to_thread(
            store.create_claim,
            project_id=project_id,
            text=str(body["text"]),
            status=str(body.get("status") or "proposed"),
            confidence=body.get("confidence"),
            metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else {},
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/research/evidence")
async def list_research_evidence(request: Request, claim_id: str | None = None, limit: int = 300):
    store, project_id = _research_store(request)
    return await asyncio.to_thread(store.list_evidence, project_id, claim_id=claim_id, limit=limit)


@router.post("/research/evidence")
async def create_research_evidence(request: Request):
    body = await _json_dict(request)
    store, project_id = _research_store(request)
    return await asyncio.to_thread(
        store.create_evidence,
        project_id=project_id,
        source_id=body.get("source_id"),
        source_anchor=str(body.get("source_anchor") or ""),
        excerpt=str(body.get("excerpt") or ""),
        artifact_path=body.get("artifact_path"),
        kind=str(body.get("kind") or "source"),
        metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else {},
    )


@router.patch("/research/evidence/{evidence_id}")
async def update_research_evidence(evidence_id: str, request: Request):
    body = await _json_dict(request)
    store, project_id = _research_store(request)
    metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else None
    item = await asyncio.to_thread(
        store.update_evidence,
        evidence_id,
        project_id=project_id,
        source_id=body.get("source_id"),
        source_anchor=body.get("source_anchor"),
        excerpt=body.get("excerpt"),
        artifact_path=body.get("artifact_path"),
        kind=body.get("kind"),
        metadata=metadata,
    )
    if item is None:
        raise HTTPException(status_code=404, detail="证据不存在")
    return item


@router.delete("/research/evidence/{evidence_id}")
async def delete_research_evidence(evidence_id: str, request: Request):
    store, project_id = _research_store(request)
    deleted = await asyncio.to_thread(store.delete_evidence, evidence_id, project_id=project_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="证据不存在")
    return {"deleted": True, "id": evidence_id}


@router.post("/research/claims/{claim_id}/evidence")
async def link_research_evidence(claim_id: str, request: Request):
    body = await _json_dict(request)
    evidence_id = str((body or {}).get("evidence_id") or "")
    if not evidence_id:
        raise HTTPException(status_code=422, detail="evidence_id 不能为空")
    store, project_id = _research_store(request)
    try:
        return await asyncio.to_thread(
            store.link_evidence,
            project_id=project_id,
            claim_id=claim_id,
            evidence_id=evidence_id,
            relation=str(body.get("relation") or "supports"),
            strength=body.get("strength"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete("/research/claims/{claim_id}/evidence/{evidence_id}")
async def unlink_research_evidence(claim_id: str, evidence_id: str, request: Request, relation: str | None = None):
    store, project_id = _research_store(request)
    deleted = await asyncio.to_thread(
        store.unlink_evidence,
        project_id=project_id,
        claim_id=claim_id,
        evidence_id=evidence_id,
        relation=relation,
    )
    if not deleted:
        raise HTTPException(status_code=404, detail="证据关联不存在")
    return {"deleted": True, "claim_id": claim_id, "evidence_id": evidence_id}


@router.get("/research/decisions")
async def list_research_decisions(request: Request, limit: int = 200):
    store, project_id = _research_store(request)
    return await asyncio.to_thread(store.list_decisions, project_id, limit=limit)


@router.post("/research/decisions")
async def create_research_decision(request: Request):
    body = await _json_dict(request)
    if not isinstance(body, dict) or not str(body.get("title") or "").strip():
        raise HTTPException(status_code=422, detail="title 不能为空")
    store, project_id = _research_store(request)
    return await asyncio.to_thread(
        store.create_decision,
        project_id=project_id,
        title=str(body["title"]),
        rationale=str(body.get("rationale") or ""),
        status=str(body.get("status") or "active"),
        metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else {},
    )


@router.patch("/research/decisions/{decision_id}")
async def update_research_decision(decision_id: str, request: Request):
    body = await _json_dict(request)
    store, project_id = _research_store(request)
    metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else None
    try:
        item = await asyncio.to_thread(
            store.update_decision,
            decision_id,
            project_id=project_id,
            title=body.get("title"),
            rationale=body.get("rationale"),
            status=body.get("status"),
            metadata=metadata,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if item is None:
        raise HTTPException(status_code=404, detail="决策不存在")
    return item


@router.delete("/research/decisions/{decision_id}")
async def delete_research_decision(decision_id: str, request: Request):
    store, project_id = _research_store(request)
    deleted = await asyncio.to_thread(store.delete_decision, decision_id, project_id=project_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="决策不存在")
    return {"deleted": True, "id": decision_id}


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
    linked_claim_id = body.get("linked_claim_id") if body.get("linked_claim_id") is not None else body.get("linkedClaimId")
    change_summary = body.get("change_summary") if body.get("change_summary") is not None else body.get("changeSummary")
    try:
        return await asyncio.to_thread(
            store.create_rebuttal_comment,
            project_id=project_id,
            comment=str(body["comment"]),
            reviewer=str(body.get("reviewer") or "R1"),
            severity=str(body.get("severity") or "Major"),
            status=str(body.get("status") or "open"),
            linked_claim_id=str(linked_claim_id or ""),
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
