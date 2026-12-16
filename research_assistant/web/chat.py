"""R2 会话模式后端：会话 REST CRUD + 通用 agentic 会话循环（/ws/chat）。

Phase 5 模块化拆分：
- 技能/角色与 @引用上下文解析、Idea 简报、派生任务晋升与阶段重跑位于 ``chat_mentions.py``；
- WebSocket 连接/出站信箱/回合生命周期位于 ``chat_stream.py``；
- 本模块保留会话核心 CRUD、连接管理与 ``ws_chat`` 端点，并完整 re-export 所有公开与内部符号。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect

from ..agent import RunConfig, run_agent
from ..api import generate_paper, usage_ticks
from ..config import build_llm_client, resolve_model
from ..core import (
    atomic_write_text,
    get_api_key,
    safe_resolve,
)
from ..kernel.approval import QueueApprover, ToolApprovalRequest
from ..kernel.budget import BudgetGuard
from ..kernel.events import HookBus
from ..kernel.memory import build_memory_store, extract_memory_candidates
from ..kernel.tracing import maybe_attach_tracing
from ..pipeline.artifacts import normalize_pipeline_stage
from ..runtime.stage_rerun import (
    find_latest_session_paper_task,
    parse_rerun_options,
    start_paper_stage_rerun,
)
from ..session.store import load_run_state as _load_run_state
from ..tools.memory_tools import build_memory_extensions, memory_prompt_section
from ..tools.permissions import policy_from_env
from ..tools.registry import ToolRegistry
from ..workflows.registry import get_workflow_registry
from .chat_history import router as _chat_history_router
from .chat_mentions import (
    _SKILL_MAX_CHARS,
    _SOURCE_MENTION_RE,
    BRIEF_LLM_TIMEOUT_S,
    PROMOTE_CONTEXT_CHARS,
    PROMOTE_CONTEXT_MESSAGES,
    _format_pending_context_entry,
    _is_safe_skill_name,
    _package_skills_root,
    _parse_rerun_slash,
    _platform_of,
    _relative_posix,
    _resolve_mention_context,
    _resolve_skill_markdown,
    _scan_task_artifacts,
    build_idea_brief,
    list_session_derived_tasks,
    promote_session_to_task,
    rerun_session_derived_task,
    trigger_session_stage_rerun,
)
from .chat_mentions import (
    router as _chat_mentions_router,
)
from .chat_protocol import (
    COMMAND_HELP_TEXT,
    EARLY_CONTEXT_COMPRESS_SYSTEM_PROMPT,
    MAX_STEER_LENGTH,
    MAX_USER_LENGTH,
    OUTBOX_MAXSIZE,
    PREVIEW_LIMIT,
    VISION_IMAGE_MAX_BYTES,
    VISION_MAX_IMAGES,
    _apply_budget_override,
    _attachment_text_block,
    _budget_limits_summary,
    _chat_system_instructions,
    _content_for_llm,
    _fence_data_files,
    _image_parts_from_entry,
    _is_network_error,
    _jsonable_arguments,
    _outbox_maxsize,
    _planner_instructions,
    _PlannerTools,
    _prepare_attachments,
    _split_slash,
    bounded_put,
    build_chat_context_excerpt,
    collect_session_artifacts_preview,
    detect_session_plan,
    extract_artifact_paths,
    fallback_idea_brief,
    idea_brief_system_prompt,
    idea_plan_supplement_system_prompt,
    parse_brief_json,
    parse_plan_supplement_json,
)
from .chat_state import (
    _ACTIVE,
    _LIVE,
    _SESSIONS,
    _SINKS,
    _TOMBSTONES,
    DELETE_SETTLE_TIMEOUT_S,
    SessionStore,
    _add_tombstone,
    _cwd_of,
    _discard_tombstone,
    _is_tombstoned,
    _new_session_dir,
    _outputs_root,
    _read_history,
    _resolve_session_dir,
    _session_summary,
    _sessions_root,
    _sweep_zero_turn_sessions,
    _TurnHandle,
    _valid_session_id,
    _workspace_key,
    _write_history,
)
from .chat_stream import (
    _NETWORK_HINT,
    _WS_HEARTBEAT_INTERVAL_S,
    PLAN_DECISION_TIMEOUT_S,
    _ChatSessionConn,
)

__all__ = [
    "BRIEF_LLM_TIMEOUT_S",
    "BudgetGuard",
    "COMMAND_HELP_TEXT",
    "DELETE_SETTLE_TIMEOUT_S",
    "EARLY_CONTEXT_COMPRESS_SYSTEM_PROMPT",
    "HookBus",
    "MANIFEST_MAX_FILES",
    "MANIFEST_NAME",
    "MAX_STEER_LENGTH",
    "MAX_USER_LENGTH",
    "ORPHAN_GRACE_S",
    "ORPHAN_HARD_CANCEL_S",
    "OUTBOX_MAXSIZE",
    "PLAN_DECISION_TIMEOUT_S",
    "PREVIEW_LIMIT",
    "PROMOTE_CONTEXT_CHARS",
    "PROMOTE_CONTEXT_MESSAGES",
    "QueueApprover",
    "RunConfig",
    "SessionStore",
    "ToolApprovalRequest",
    "ToolRegistry",
    "VISION_IMAGE_MAX_BYTES",
    "VISION_MAX_IMAGES",
    "_ACTIVE",
    "_DELETING_SESSIONS",
    "_LIVE",
    "_NETWORK_HINT",
    "_SESSIONS",
    "_SINKS",
    "_SKILL_MAX_CHARS",
    "_SOURCE_MENTION_RE",
    "_TOMBSTONES",
    "_WS_HEARTBEAT_INTERVAL_S",
    "_ChatSessionConn",
    "_PlannerTools",
    "_TurnHandle",
    "_add_tombstone",
    "_apply_budget_override",
    "_attachment_text_block",
    "_budget_limits_summary",
    "_build_chat_tools",
    "_cancel_turn_handle",
    "_chat_system_instructions",
    "_close_quietly",
    "_content_for_llm",
    "_cwd_of",
    "_discard_tombstone",
    "_fence_data_files",
    "_format_pending_context_entry",
    "_has_active_turn",
    "_image_parts_from_entry",
    "_is_network_error",
    "_is_safe_skill_name",
    "_is_tombstoned",
    "_jsonable_arguments",
    "_load_run_state",
    "_new_session_dir",
    "_orphan_reap",
    "_outbox_maxsize",
    "_outputs_root",
    "_package_skills_root",
    "_parse_rerun_slash",
    "_planner_instructions",
    "_platform_of",
    "_prepare_attachments",
    "_prepare_ws_session_sync",
    "_read_history",
    "_register_connection",
    "_relative_posix",
    "_resolve_mention_context",
    "_resolve_session_dir",
    "_resolve_skill_markdown",
    "_scan_outputs_for_manifest",
    "_scan_task_artifacts",
    "_session_summary",
    "_sessions_root",
    "_settle_active_turn",
    "_split_slash",
    "_sweep_zero_turn_sessions",
    "_valid_session_id",
    "_workspace_key",
    "_write_history",
    "atomic_write_text",
    "bounded_put",
    "build_chat_context_excerpt",
    "build_idea_brief",
    "build_llm_client",
    "build_memory_extensions",
    "build_memory_store",
    "collect_session_artifacts_preview",
    "create_session",
    "delete_session",
    "detect_session_plan",
    "extract_artifact_paths",
    "extract_memory_candidates",
    "fallback_idea_brief",
    "find_latest_session_paper_task",
    "generate_paper",
    "get_api_key",
    "get_session",
    "get_session_manifest",
    "get_workflow_registry",
    "idea_brief_system_prompt",
    "idea_plan_supplement_system_prompt",
    "list_session_derived_tasks",
    "list_sessions",
    "maybe_attach_tracing",
    "memory_prompt_section",
    "normalize_pipeline_stage",
    "parse_brief_json",
    "parse_plan_supplement_json",
    "parse_rerun_options",
    "policy_from_env",
    "promote_session_to_task",
    "rename_session",
    "rerun_session_derived_task",
    "resolve_model",
    "rest_router",
    "router",
    "run_agent",
    "safe_resolve",
    "set_session_flags",
    "start_paper_stage_rerun",
    "trigger_session_stage_rerun",
    "usage_ticks",
    "ws_chat",
    "ws_router",
]

rest_router = APIRouter()
ws_router = APIRouter()
router = APIRouter()
LOG = logging.getLogger("ra.web.chat")
rest_router.include_router(_chat_history_router)
rest_router.include_router(_chat_mentions_router)
_DELETING_SESSIONS: set[tuple[str, str]] = set()
_SESSION_LIFECYCLE_LOCK = threading.Lock()


class _SessionDeletedError(Exception):
    """Raised when attempting to attach/prepare a deleted or deleting session."""

MANIFEST_MAX_FILES = 500
MANIFEST_NAME = "manifest.json"
ORPHAN_GRACE_S = max(30.0, float(os.getenv("RA_CHAT_ORPHAN_GRACE_SECONDS", "900")))
ORPHAN_HARD_CANCEL_S = 30.0


@rest_router.post("/chat/sessions")
async def create_session(request: Request):
    """新建会话目录（run.json mode="chat" + 空 history.json），返回名片。"""
    title = ""
    try:  # body 可选：空 body / 非 JSON 一律按无标题处理
        body = await request.json()
        if isinstance(body, dict):
            title = str(body.get("title") or "").strip()[:80]
    except Exception:
        pass

    cwd = _cwd_of(request)

    def _create() -> tuple[str, float]:
        run_dir = _new_session_dir(_sessions_root(cwd), title)
        store = SessionStore.create(
            run_dir,
            query=title,
            model=resolve_model(None),
            mode="chat",
        )
        store.log_event("session_create", {"title": title})
        _write_history(run_dir, [])
        return run_dir.name, store.state.created_at

    sid, created_at = await asyncio.to_thread(_create)
    return {"id": sid, "created_at": created_at}


@rest_router.get("/chat/sessions")
async def list_sessions(request: Request):
    """全部会话摘要，按 updated_at 倒序（最近活跃在前）。"""
    root = _sessions_root(_cwd_of(request))

    def _scan() -> list[dict]:
        _sweep_zero_turn_sessions(root, _outputs_root(_cwd_of(request)))
        items: list[dict] = []
        if root.is_dir():
            for child in sorted(root.iterdir()):
                if not child.is_dir() or child.name.startswith("."):
                    continue
                if _load_run_state(child) is None:
                    continue  # 无 run.json 的杂散目录不算会话
                try:
                    items.append(_session_summary(child))
                except OSError:
                    continue  # 并发删除等竞态：跳过即可
        return items

    items = await asyncio.to_thread(_scan)
    store = getattr(request.app.state, "platform_store", None)
    if store is not None and items:
        ids = [str(item["id"]) for item in items]
        flags = await asyncio.to_thread(store.get_session_flags_map, ids)
        counts = await asyncio.to_thread(store.count_tasks_for_sessions, ids)
        for item in items:
            meta = flags.get(str(item["id"])) or {}
            item["pinned"] = bool(meta.get("pinned"))
            item["archived"] = bool(meta.get("archived"))
            item["derived_run_count"] = int(counts.get(str(item["id"])) or 0)
    else:
        for item in items:
            item.setdefault("pinned", False)
            item.setdefault("archived", False)
            item.setdefault("derived_run_count", 0)
    items.sort(
        key=lambda item: (not item.get("pinned"), -(item.get("updated_at") or 0)),
    )
    return items


@rest_router.post("/chat/sessions/{session_id}/flags")
async def set_session_flags(session_id: str, request: Request):
    """R17：设置会话置顶/归档标志（持久在 platform.sqlite3，跨端可见）。"""
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict) or (
        body.get("pinned") is None and body.get("archived") is None
    ):
        raise HTTPException(status_code=422, detail="需要 pinned 或 archived 字段")
    cwd = _cwd_of(request)
    try:
        await asyncio.to_thread(_resolve_session_dir, cwd, session_id)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="会话 ID 不合法") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="会话不存在") from exc
    if _is_tombstoned(cwd, session_id):
        raise HTTPException(status_code=404, detail="会话不存在")
    store, project_id = _platform_of(request)
    if store is None:
        raise HTTPException(status_code=503, detail="平台存储不可用")
    pinned = body.get("pinned")
    archived = body.get("archived")
    result = await asyncio.to_thread(
        store.set_session_flags,
        session_id,
        pinned=None if pinned is None else bool(pinned),
        archived=None if archived is None else bool(archived),
        project_id=str(project_id or ""),
    )
    return {"ok": True, **result}


def _scan_outputs_for_manifest(outputs_dir: Path) -> list[dict[str, Any]]:
    """递归扫描会话产物目录，返回清单条目（mtime 倒序，截 MANIFEST_MAX_FILES）。"""
    entries: list[dict[str, Any]] = []
    for p in outputs_dir.rglob("*"):
        if not p.is_file() or p.name == MANIFEST_NAME:
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        rel = p.relative_to(outputs_dir).as_posix()
        entries.append({
            "path": rel,
            "name": p.name,
            "ext": p.suffix.lower(),
            "size": st.st_size,
            "mtime": st.st_mtime,
        })
    entries.sort(key=lambda e: e["mtime"], reverse=True)
    return entries[:MANIFEST_MAX_FILES]


@rest_router.get("/chat/sessions/{session_id}/manifest")
async def get_session_manifest(session_id: str, request: Request):
    """迭代2：会话产物清单（懒生成 + 落盘 manifest.json + 回填 artifacts 索引）。"""
    cwd = _cwd_of(request)
    try:
        run_dir = _resolve_session_dir(cwd, session_id)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="会话 ID 不合法") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="会话不存在") from exc
    if _is_tombstoned(cwd, session_id):
        raise HTTPException(status_code=404, detail="会话不存在")

    state = _load_run_state(run_dir) or {}
    outputs_rel = state.get("outputs_dir")
    if outputs_rel:
        try:
            outputs_dir = safe_resolve(cwd / outputs_rel, cwd)
        except ValueError as exc:
            raise HTTPException(status_code=403, detail="产物目录越界") from exc
        if outputs_dir == cwd.resolve():
            raise HTTPException(status_code=403, detail="产物目录越界")
    else:
        outputs_dir = _outputs_root(cwd) / session_id
    if not outputs_dir.is_dir():
        return {"session_id": session_id, "count": 0, "files": []}

    files = await asyncio.to_thread(_scan_outputs_for_manifest, outputs_dir)

    def _write_manifest() -> None:
        try:
            atomic_write_text(
                outputs_dir / MANIFEST_NAME,
                json.dumps(
                    {"session_id": session_id, "generated_at": time.time(), "files": files},
                    ensure_ascii=False, indent=2,
                ),
            )
        except OSError:
            pass

    await asyncio.to_thread(_write_manifest)

    store, project_id = _platform_of(request)
    if store is not None:
        await asyncio.to_thread(
            store.replace_artifacts, session_id, files,
            project_id=str(project_id or ""),
        )
    return {"session_id": session_id, "count": len(files), "files": files}


@rest_router.get("/chat/sessions/{session_id}")
async def get_session(session_id: str, request: Request):
    """取单个会话的全量归约历史（前端恢复聊天流用）。"""
    cwd = _cwd_of(request)
    try:
        run_dir = _resolve_session_dir(cwd, session_id)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="会话 ID 不合法") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="会话不存在") from exc
    if _is_tombstoned(cwd, session_id):
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"id": session_id, "messages": _read_history(run_dir)}


def _cancel_turn_handle(handle: _TurnHandle | None) -> None:
    """Set cancel_event and wake any pending approval waiters immediately."""
    if handle is None:
        return
    handle.cancel_event.set()
    for fut in list(handle.approval_waiters.values()):
        if not fut.done():
            fut.set_result(False)
    handle.approval_waiters.clear()
    try:
        handle.approvals.put_nowait(None)
    except asyncio.QueueFull:
        pass


async def _settle_active_turn(handle: _TurnHandle | None) -> None:
    """等一轮回合真正收尾（上限 DELETE_SETTLE_TIMEOUT_S）。"""
    if handle is None or handle.task is None or handle.task.done():
        return
    _, pending = await asyncio.wait({handle.task}, timeout=DELETE_SETTLE_TIMEOUT_S)
    if pending:
        LOG.warning("删除会话：回合 %.0fs 未收尾，硬取消兜底",
                    DELETE_SETTLE_TIMEOUT_S)
        _cancel_turn_handle(handle)
        handle.task.cancel()
        await asyncio.wait({handle.task}, timeout=2.0)


@rest_router.delete("/chat/sessions/{session_id}")
async def delete_session(session_id: str, request: Request):
    """删除整个会话目录（含 run/events/history）。"""
    cwd = _cwd_of(request)
    try:
        run_dir = _resolve_session_dir(cwd, session_id)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="会话 ID 不合法") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="会话不存在") from exc

    ws_key = _workspace_key(cwd)
    deleting_key = (ws_key, session_id)
    with _SESSION_LIFECYCLE_LOCK:
        _add_tombstone(cwd, session_id)
        _DELETING_SESSIONS.add(deleting_key)

    try:
        live = _LIVE.get_scoped(ws_key, session_id)
        if live is not None:
            try:
                await live.close(code=4002, reason="会话已被删除")
            except Exception:
                pass

        handle = _ACTIVE.get_scoped(ws_key, session_id)
        if handle is not None:
            _cancel_turn_handle(handle)
            await _settle_active_turn(handle)
        _ACTIVE.pop_scoped(ws_key, session_id, None)
        _SESSIONS.pop_scoped(ws_key, session_id, None)

        await asyncio.to_thread(shutil.rmtree, run_dir, ignore_errors=True)
        await asyncio.to_thread(
            shutil.rmtree,
            _outputs_root(cwd) / session_id,
            ignore_errors=True,
        )
        _store = getattr(request.app.state, "platform_store", None)
        if _store is not None:
            try:
                await asyncio.to_thread(_store.drop_artifacts, session_id)
            except Exception:  # noqa: BLE001
                pass
        return {"ok": True}
    finally:
        with _SESSION_LIFECYCLE_LOCK:
            _DELETING_SESSIONS.discard(deleting_key)


@rest_router.patch("/chat/sessions/{session_id}")
async def rename_session(session_id: str, request: Request):
    """重命名会话：更新 run.json 的标题字段（query，列表摘要 title 的来源）。"""
    try:
        body = await request.json()
    except Exception:
        body = None
    raw_title = body.get("title") if isinstance(body, dict) else None
    title = str(raw_title or "").strip()[:80]
    if not title:
        raise HTTPException(status_code=422, detail="会话标题不能为空")
    cwd = _cwd_of(request)
    try:
        run_dir = _resolve_session_dir(cwd, session_id)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="会话 ID 不合法") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="会话不存在") from exc
    if _is_tombstoned(cwd, session_id):
        raise HTTPException(status_code=404, detail="会话不存在")

    def _do_rename() -> None:
        store = SessionStore(run_dir)
        state = store.state.to_dict()
        state["query"] = title
        atomic_write_text(
            run_dir / SessionStore.RUN_FILE,
            json.dumps(state, indent=2, ensure_ascii=False),
        )
        store.log_event("session_rename", {"title": title})

    await asyncio.to_thread(_do_rename)
    return {"ok": True, "id": session_id, "title": title}


def _has_active_turn(sid: str, cwd: Path | str | None = None) -> bool:
    """sid 是否已有**未结束**的活动回合。"""
    ws_key = _workspace_key(cwd) if cwd is not None else None
    handle = _ACTIVE.get_scoped(ws_key, sid)
    if handle is None:
        return False
    return not (handle.task is not None and handle.task.done())


def _register_connection(
    sid: str, websocket: Any, sink: Any, cwd: Path | str | None = None,
) -> Any:
    """原子接管 sid 的连接登记，返回被替换掉的旧 socket（无则 None）。"""
    ws_key = _workspace_key(cwd) if cwd is not None else None
    previous = _LIVE.get_scoped(ws_key, sid)
    _LIVE.set_scoped(ws_key, sid, websocket)
    _SINKS.set_scoped(ws_key, sid, sink)
    return previous


async def _close_quietly(sock: Any, *, code: int, reason: str) -> None:
    """后台关闭一条 WebSocket，吞掉一切异常。"""
    try:
        await sock.close(code=code, reason=reason)
    except asyncio.CancelledError:
        raise
    except Exception:
        LOG.debug("关闭被替换的旧连接失败", exc_info=True)


async def _orphan_reap(
    sid: str, handle: _TurnHandle, ws_key: str | None = None,
) -> None:
    """孤儿回合看门狗：最后一个观察者离开满 ORPHAN_GRACE_S 后收尸。"""
    try:
        await asyncio.sleep(ORPHAN_GRACE_S)
        if _ACTIVE.get_scoped(ws_key, sid) is not handle:
            return
        LOG.info("孤儿回合宽限到期，协作停止 sid=%s", sid)
        _cancel_turn_handle(handle)
        if handle.task is not None:
            await asyncio.wait({handle.task}, timeout=ORPHAN_HARD_CANCEL_S)
            if not handle.task.done():
                LOG.warning("回合未响应协作停止，硬取消兜底 sid=%s", sid)
                handle.task.cancel()
    except asyncio.CancelledError:
        pass


async def _build_chat_tools(
    *,
    cwd: Path,
    outputs_abs: Path,
    platform_store: Any,
    project_id: str | None,
    source_store: Any,
    memory_store: Any,
    session_id: str,
) -> ToolRegistry:
    """Assemble the chat session ToolRegistry via the shared tool factory."""
    vision_disabled = os.getenv("RA_VISION_DISABLED", "0").strip() == "1"
    vision_tool_flag = os.getenv("RA_VISION_TOOL_RESULTS", "1").strip().lower()
    enable_vision_tool_results = (not vision_disabled) and (
        vision_tool_flag not in {"0", "false", "no", "off"}
    )
    try:
        from ..tools.factory import build_tool_registry

        tools = build_tool_registry(
            cwd,
            output_dir=outputs_abs,
            source_store=source_store,
            platform_store=platform_store,
            memory_store=memory_store,
            analysis_project_id=project_id,
            artifact_store=platform_store,
            enable_mcp=False,
            enable_memory_tools=True,
            enable_vision_tool_results=enable_vision_tool_results,
        )
        if hasattr(tools, "_artifact_session"):
            tools._artifact_session = session_id
    except ImportError:
        tools = ToolRegistry(
            work_dir=str(cwd),
            write_anchor=str(outputs_abs),
            exec_cwd=str(outputs_abs),
            artifact_store=platform_store,
            artifact_session=session_id,
            analysis_project_id=project_id,
            analysis_task_id=None,
            enable_vision_tool_results=enable_vision_tool_results,
        )
        for _ext in build_memory_extensions(cwd, store=memory_store):
            tools.register_extension(_ext)
        if source_store is not None:
            from ..tools.source_tools import build_source_store_extension

            tools.register_extension(build_source_store_extension(source_store))

    from ..mcp_client import attach_configured_mcp

    await attach_configured_mcp(tools)
    return tools


def _prepare_ws_session_sync(
    cwd: Path, session: str | None,
) -> tuple[Path, SessionStore, Path]:
    """Resolve/create session dir, SessionStore, and outputs dir off the event loop."""
    root = _sessions_root(cwd)
    if session:
        candidate = session.strip()
        if not _valid_session_id(candidate):
            raise ValueError(f"会话 ID 不合法: {candidate!r}")
        run_dir = safe_resolve(root / candidate, root)
        ws_key = _workspace_key(cwd)
        with _SESSION_LIFECYCLE_LOCK:
            if (ws_key, candidate) in _DELETING_SESSIONS:
                raise _SessionDeletedError("会话正在删除中，请稍后重试")
            if _is_tombstoned(cwd, candidate):
                raise _SessionDeletedError("会话已被删除")
            run_dir.mkdir(parents=True, exist_ok=True)
    else:
        run_dir = _new_session_dir(root, "")

    sid = run_dir.name
    if (run_dir / SessionStore.RUN_FILE).is_file():
        store = SessionStore(run_dir)
        store.state.mode = "chat"
    else:
        store = SessionStore.create(
            run_dir, query="", model=resolve_model(None), mode="chat",
        )
    store.save()
    store.log_event("session_open", {"via": "ws"})

    outputs_abs = _outputs_root(cwd) / sid
    outputs_abs.mkdir(parents=True, exist_ok=True)
    outputs_rel = Path(os.path.relpath(outputs_abs, cwd)).as_posix()
    if store.state.outputs_dir != outputs_rel:
        store.state.outputs_dir = outputs_rel
        store.save()
    return run_dir, store, outputs_abs


async def _cleanup_and_send_ws_error(
    websocket: WebSocket, conn: _ChatSessionConn, exc: Exception,
) -> None:
    """Cancel background tasks and send final error frame on WebSocket failure."""
    LOG.warning("会话连接异常 sid=%s：%s", conn.sid, str(exc)[:300])
    for task_attr in ("heartbeat_task", "pump_task"):
        task = getattr(conn, task_attr, None)
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            setattr(conn, task_attr, None)
    try:
        await websocket.send_json({"type": "error", "message": str(exc)})
    except Exception:
        pass


@ws_router.websocket("/ws/chat")
async def ws_chat(websocket: WebSocket, session: str | None = None):
    """通用 agentic 会话端点（R16 耐久化：回合生命周期与连接解耦）。"""
    await websocket.accept()
    conn = _ChatSessionConn(websocket=websocket)
    sink_fn = conn.make_sink()
    conn.pump_task = asyncio.get_running_loop().create_task(conn.pump())

    try:
        conn.cwd = _cwd_of(websocket)
        conn.ws_key = _workspace_key(conn.cwd)
        if session:
            candidate = session.strip()
            if not _valid_session_id(candidate):
                await conn.send({"type": "error", "message": "会话 ID 不合法"})
                await conn.drain()
                await websocket.close()
                return
            reject_msg: str | None = None
            reject_reason: str | None = None
            with _SESSION_LIFECYCLE_LOCK:
                if (conn.ws_key, candidate) in _DELETING_SESSIONS:
                    reject_msg = "会话正在删除中，请稍后重试"
                    reject_reason = "会话正在删除中"
                elif _is_tombstoned(conn.cwd, candidate):
                    reject_msg = "会话已被删除"
                    reject_reason = "会话已被删除"
            if reject_msg is not None:
                await conn.send({"type": "error", "message": reject_msg})
                await conn.drain()
                await websocket.close(code=4002, reason=reject_reason or "会话已被删除")
                return
        try:
            run_dir, store, outputs_abs = await asyncio.to_thread(
                _prepare_ws_session_sync, conn.cwd, session,
            )
        except _SessionDeletedError as exc:
            await conn.send({"type": "error", "message": str(exc)})
            await conn.drain()
            await websocket.close(code=4002, reason=str(exc))
            return
        except ValueError:
            await conn.send({"type": "error", "message": "会话 ID 不合法"})
            await conn.drain()
            await websocket.close()
            return
        except OSError as exc:
            LOG.warning("会话/产物目录创建失败：%s", exc)
            await conn.send({"type": "error", "message": f"无法创建会话或产物目录：{exc}"})
            await conn.drain()
            await websocket.close()
            return

        conn.run_dir, conn.store, conn.outputs_abs = run_dir, store, outputs_abs
        conn.sid = run_dir.name

        deleted_before_reg: str | None = None
        previous = None
        with _SESSION_LIFECYCLE_LOCK:
            if (conn.ws_key, conn.sid) in _DELETING_SESSIONS:
                deleted_before_reg = "会话正在删除中"
            elif _is_tombstoned(conn.cwd, conn.sid):
                deleted_before_reg = "会话已被删除"
            else:
                previous = _register_connection(conn.sid, websocket, sink_fn, cwd=conn.cwd)
        if deleted_before_reg is not None:
            await conn.send({"type": "error", "message": deleted_before_reg})
            await conn.drain()
            await websocket.close(code=4002, reason=deleted_before_reg)
            return
        if previous is not None and previous is not websocket:
            asyncio.get_running_loop().create_task(
                _close_quietly(previous, code=4001, reason="replaced by newer connection")
            )

        conn.rt = _SESSIONS.setdefault_scoped(conn.ws_key, conn.sid, {})
        conn.budget = conn.rt.get("budget")
        if conn.budget is None:
            conn.budget = BudgetGuard(model=resolve_model(None))
            conn.rt["budget"] = conn.budget

        conn.platform_store = getattr(websocket.app.state, "platform_store", None)
        project = getattr(websocket.app.state, "project", None) or {}
        conn.project_id = (
            project.get("id") if isinstance(project, dict) else getattr(project, "id", None)
        )
        conn.memory_store = await asyncio.to_thread(build_memory_store, conn.cwd)
        conn.tools = await _build_chat_tools(
            cwd=conn.cwd,
            outputs_abs=conn.outputs_abs,
            platform_store=conn.platform_store,
            project_id=conn.project_id,
            source_store=getattr(websocket.app.state, "source_store", None),
            memory_store=conn.memory_store,
            session_id=conn.sid,
        )
        conn.system_instructions = _chat_system_instructions(conn.cwd, conn.outputs_abs)

        LOG.info("会话连接建立 sid=%s outputs=%s", conn.sid, store.state.outputs_dir)
        await conn.send({
            "type": "connected",
            "session_id": conn.sid,
            "outputs_dir": store.state.outputs_dir,
        })
        conn.heartbeat_task = asyncio.get_running_loop().create_task(conn.heartbeat())

        while True:
            msg = await websocket.receive_json()
            if msg.get("action") == "user":
                await conn.handle_user_message(msg)
            else:
                await conn.dispatch(msg)

    except WebSocketDisconnect:
        LOG.info("会话连接断开 sid=%s", conn.sid)
    except Exception as exc:
        await _cleanup_and_send_ws_error(websocket, conn, exc)
    finally:
        conn.ws_closed = True
        for h in list(conn.watching):
            conn.release(h)
        if conn.sid and _LIVE.get_scoped(conn.ws_key, conn.sid) is websocket:
            _LIVE.pop_scoped(conn.ws_key, conn.sid, None)
        if conn.sink_fn is not None and _SINKS.get_scoped(conn.ws_key, conn.sid) is conn.sink_fn:
            _SINKS.pop_scoped(conn.ws_key, conn.sid, None)
        if conn.heartbeat_task is not None:
            conn.heartbeat_task.cancel()
            try:
                await conn.heartbeat_task
            except asyncio.CancelledError:
                pass
        if conn.pump_task is not None:
            conn.pump_task.cancel()
            try:
                await conn.pump_task
            except asyncio.CancelledError:
                pass
        await conn.close_tools_if_idle()


router.include_router(rest_router)
router.include_router(ws_router)
