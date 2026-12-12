"""R2 会话模式后端：会话 REST CRUD + 通用 agentic 会话循环（/ws/chat）。

对应 docs/plans/2026-08-22-desktop-workspace.md §3-R2 C1–C4 与 §2 架构决策
D2（history.json 权威持久化）/ D4（安全基线不放宽）：

- 每个会话一个目录 ``<workdir>/.ra/sessions/<YYYYMMDD_HHMMSS_slug>/``，
  复用 SessionStore 写 run.json（mode="chat"）与 events.jsonl 审计镜像；
- ``history.json`` 是对话的唯一权威持久化（D2）：存归约后的
  ``[{role, content}, ...]`` 文本往来，每轮结束整份写回，重启即恢复；
  events.jsonl 仍只作逐条审计镜像（kernel msg_add），不做重放重建；
- 循环直调内核 ``run_agent(RunConfig)``：模型/provider 经 config 层解析，
  预算经 ``BudgetGuard`` 默认从 RA_MAX_* 环境变量继承；steer / 审批 /
  cancel 的接线方式与 ws.py generate 端点同构；
- 流式文本：run_agent 在传入 on_text 时走流式路径（on_chunk 逐段回调，
  见 agent.py），因此每个文本片段即时推送 {"type":"text", delta} 帧；
- 工具卡片（C4）：on_tool_start 推 running 卡，on_tool_use 回填
  status/result_preview/files。

R16 起回合与连接解耦（耐久化）：断开/刷新只减少观察者计数，运行中的
回合继续跑到终态并把回复全路径落盘（用户消息之后必有 assistant 条目，
取消/失败条目带 ``partial: true``）。重连后发 ``{"action":"attach",
"after":<seq>}`` 从环形缓冲（FRAME_RING_CAP）回放错过的帧；孤儿回合由
看门狗在宽限（RA_CHAT_ORPHAN_GRACE_SECONDS，默认 900s）到期后先协作停
止、再硬取消。历史治理 REST：POST …/truncate 截断、PATCH …/messages/
{i} 改写用户消息、POST …/attachments 上传附件（落 outputs/<sid>/
uploads/，send 时引用校验同一围栏）。

挂载方式（app.py 由主会话完成，本文件不改动它）：REST 需 /api 前缀而
WS 必须落在 /ws/chat（前端 ws.js PATHS.chat 硬编码），因此同一 router
include 两次：

    from .chat import router as chat_router
    app.include_router(chat_router, prefix="/api")   # REST: /api/chat/sessions…
    app.include_router(chat_router)                  # WS:   /ws/chat
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import os
import re
import shutil
import time
import traceback
import uuid
from collections import deque
from dataclasses import dataclass, field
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
from .chat_protocol import (
    COMMAND_HELP_TEXT,
    EARLY_CONTEXT_COMPRESS_SYSTEM_PROMPT,
    MAX_STEER_LENGTH,
    MAX_USER_LENGTH,
    OUTBOX_MAXSIZE,
    PREVIEW_LIMIT,
    VISION_IMAGE_MAX_BYTES,  # noqa: F401 — 测试经 chat_mod 读取的兼容再导出
    VISION_MAX_IMAGES,  # noqa: F401 — 测试经 chat_mod 读取的兼容再导出
    _apply_budget_override,
    _attachment_text_block,
    _budget_limits_summary,
    _chat_system_instructions,
    _content_for_llm,
    _fence_data_files,
    _image_parts_from_entry,
    _is_network_error,
    _jsonable_arguments,
    _outbox_maxsize,  # noqa: F401 — 测试经 chat_mod 读取的兼容再导出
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
    _TOMBSTONES,  # noqa: F401 — 测试经 chat_mod 读取的兼容再导出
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
from .settings import is_dynamic_workflow_enabled

rest_router = APIRouter()
ws_router = APIRouter()
router = APIRouter()
LOG = logging.getLogger("ra.web.chat")
rest_router.include_router(_chat_history_router)
PLAN_DECISION_TIMEOUT_S = 600.0
_SKILL_MAX_CHARS = 8000
_WS_HEARTBEAT_INTERVAL_S = 25.0
_DELETING_SESSIONS: set[tuple[str, str]] = set()


def _is_safe_skill_name(name: str) -> bool:
    """Validate that a skill name is a single safe path segment without traversal."""
    if not name or name in (".", ".."):
        return False
    if "/" in name or "\\" in name or ".." in name or ":" in name or "\x00" in name:
        return False
    return Path(name).name == name


def _package_skills_root() -> Path:
    """Locate the package-bundled ``.claude/skills`` directory."""
    package_dir = Path(__file__).resolve().parent.parent
    if not (package_dir / ".claude").exists():
        package_dir = package_dir.parent
    return package_dir / ".claude" / "skills"


def _resolve_skill_markdown(skill_name: str, cwd: Path) -> tuple[Path | None, str]:
    """Resolve ``SKILL.md`` from workspace or package fallback and cap its length."""
    if not _is_safe_skill_name(skill_name):
        return None, ""
    for root in (cwd / ".claude" / "skills", _package_skills_root()):
        try:
            candidate = safe_resolve(root / skill_name / "SKILL.md", root)
        except ValueError:
            continue
        if candidate.is_file():
            content = candidate.read_text(encoding="utf-8", errors="replace").strip()
            if len(content) > _SKILL_MAX_CHARS:
                content = content[:_SKILL_MAX_CHARS] + "\n...[已截断至 8000 字符]"
            return candidate, content
    return None, ""


def _format_pending_context_entry(kind: str, value: str, cwd: Path) -> str:
    """Format a queued ``/role`` or ``/skill`` command for turn-start system injection."""
    if kind == "role":
        try:
            role = get_workflow_registry().get_role(value)
        except KeyError:
            return (
                f"- 角色设定：{value}（未在工作流角色注册表中找到该角色，"
                "按通用助手并参考该角色名执行）"
            )
        return f"- 角色设定：{value}（{role.title}）\n{role.system_prompt}"

    if not _is_safe_skill_name(value):
        return f"- 技能注入：{value}（无效技能名称，已拒绝加载）"
    skill_path, skill_text = _resolve_skill_markdown(value, cwd)
    if skill_path is not None:
        return f"- 技能注入：{value}（已加载 {skill_path}）\n{skill_text}"
    return (
        f"- 技能注入：{value}（未找到对应技能文件 "
        f".claude/skills/{value}/SKILL.md，按通用能力参考技能名执行）"
    )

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
    """全部会话摘要，按 updated_at 倒序（最近活跃在前）。

    零轮次且超过 ZERO_TURN_TTL_S 的残骸目录先被清退（§6.4）。
    R17：合并 platform_store 的 pinned/archived 标志与派生任务计数——
    置顶会话排在最前（组内仍按 updated_at 倒序），归档标志由前端分组。
    """
    root = _sessions_root(_cwd_of(request))

    def _scan() -> list[dict]:
        # P2-3：目录遍历 + 逐会话读 run.json 必须离开事件循环——会话上百时
        # 这是每次列表刷新都会触发的同步 IO，会把所有 /ws/chat、/ws/generate
        # 的流式帧卡住。flags/counts 此前已经走 to_thread，这里对齐口径。
        # 工程债：零轮次清退（同样遍历目录读 run.json）也放进同一线程，
        # 不再在事件循环上同步跑一遍。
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
def _platform_of(request: Request):
    """platform_store + project_id（无库降级 None，与 routes.py 口径一致）。"""
    store = getattr(request.app.state, "platform_store", None)
    project = getattr(request.app.state, "project", None) or {}
    return store, project.get("id")
@rest_router.post("/chat/sessions/{session_id}/flags")
async def set_session_flags(session_id: str, request: Request):
    """R17：设置会话置顶/归档标志（持久在 platform.sqlite3，跨端可见）。

    归档此前只写 localStorage（ra.archived-sessions.v1），换浏览器即丢；
    本端点是唯一权威写入口。会话目录本身必须存在（防给杂散 id 立档）。
    """
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict) or (
        body.get("pinned") is None and body.get("archived") is None
    ):
        raise HTTPException(status_code=422, detail="需要 pinned 或 archived 字段")
    try:
        await asyncio.to_thread(_resolve_session_dir, _cwd_of(request), session_id)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="会话 ID 不合法") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="会话不存在") from exc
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
PROMOTE_CONTEXT_MESSAGES = 20
PROMOTE_CONTEXT_CHARS = 6000
BRIEF_LLM_TIMEOUT_S = 20


def _relative_posix(cwd: Path, raw_path: str | None) -> str | None:
    if not raw_path:
        return None
    try:
        resolved = Path(raw_path).resolve()
        return resolved.relative_to(Path(cwd).resolve()).as_posix()
    except (OSError, ValueError):
        return None


def _scan_task_artifacts(cwd: Path, output_dir: str | None, limit: int = 25) -> list[dict[str, Any]]:
    if not output_dir:
        return []
    root = Path(output_dir)
    if not root.is_absolute():
        root = cwd / root
    try:
        resolved_root = safe_resolve(root, cwd)
    except ValueError:
        return []
    if not resolved_root.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    cwd_resolved = Path(cwd).resolve()
    for p in resolved_root.rglob("*"):
        if not p.is_file():
            continue
        try:
            rel_inside = p.relative_to(resolved_root).as_posix()
        except ValueError:
            continue
        if rel_inside.startswith(".ra/") or "/.ra/" in rel_inside or p.name.startswith("_ra_exec"):
            continue
        try:
            st = p.stat()
            rel_ws = p.resolve().relative_to(cwd_resolved).as_posix()
        except (OSError, ValueError):
            continue
        entries.append({
            "name": p.name,
            "path": rel_ws,
            "rel_path": rel_inside,
            "size": st.st_size,
            "mtime": st.st_mtime,
        })
    entries.sort(key=lambda item: item["mtime"], reverse=True)
    return entries[:limit]


@rest_router.post("/chat/sessions/{session_id}/brief")
async def build_idea_brief(session_id: str, request: Request):
    """从当前会话对话提炼「可执行落地简报」：支持「继承已有计划」与「全量上下文提炼」双分支。

    未配置模型或超时/失败时自动降级为确定性局部摘要，确保「一键落地」永远可用。
    """
    try:
        body = await request.json()
    except Exception:
        body = None
    body = body if isinstance(body, dict) else {}
    focus_text = str(body.get("focus_text") or "").strip()[:8000]
    raw_mode = str(body.get("mode") or "auto").strip().lower()
    mode = raw_mode if raw_mode in ("auto", "plan", "summary") else "auto"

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
    session_title = str(state.get("query") or "").strip()
    messages = _read_history(run_dir)
    detected_plan = detect_session_plan(cwd, session_id, messages, focus_text=focus_text)
    session_artifacts = collect_session_artifacts_preview(cwd, session_id)
    base = fallback_idea_brief(
        session_title,
        messages,
        focus_text=focus_text,
        detected_plan=detected_plan,
        mode=mode,
    )
    meta_fields: dict[str, Any] = {
        "handoff_mode": base["handoff_mode"],
        "plan_detected": bool(detected_plan),
        "plan_source": detected_plan["source"] if detected_plan else None,
        "plan_file": detected_plan.get("file") if detected_plan else None,
        "message_count": len(messages),
        "session_artifacts": session_artifacts,
    }
    if not messages and not focus_text and not detected_plan:
        return {"ok": True, **base, **meta_fields, "used_llm": False}

    try:
        api_key = get_api_key()
    except ValueError:
        return {"ok": True, **base, **meta_fields, "used_llm": False}

    from ..config import get_fast_model
    from ..llm.factory import create_llm_client

    model = getattr(request.app.state, "model", None) or resolve_model(None)
    client = create_llm_client(api_key=api_key, model=model)
    try:
        if base["handoff_mode"] == "plan" and detected_plan is not None:
            plan_text = str(detected_plan["text"]).strip()
            excerpt = build_chat_context_excerpt(
                messages, max_messages=24, max_chars=8000, max_msg_chars=2000,
            )
            prompt_lines = [
                f"会话标题：{session_title or '未命名'}",
                f"已制定的执行计划正文（将原样保留）：\n{plan_text[:6000]}",
            ]
            if excerpt:
                prompt_lines.append(f"对话上下文：\n{excerpt}")
            if base["attachments"]:
                names = ", ".join(a["name"] for a in base["attachments"][:8])
                prompt_lines.append(f"已上传附件：{names}")
            if session_artifacts:
                art_names = ", ".join(a["name"] for a in session_artifacts[:8])
                prompt_lines.append(f"会话期已生成文件：{art_names}")

            chunks: list[str] = []
            resp = await asyncio.wait_for(
                client.chat(
                    [{"role": "user", "content": "\n\n".join(prompt_lines)}],
                    system=idea_plan_supplement_system_prompt(),
                    max_tokens=700,
                    on_chunk=lambda d: chunks.append(d) if d else None,
                ),
                timeout=BRIEF_LLM_TIMEOUT_S,
            )
            raw = ((getattr(resp, "content", "") or "") or "".join(chunks)).strip()
            parsed_sup = parse_plan_supplement_json(raw)
            if parsed_sup:
                extra = parsed_sup["extra_constraints"]
                final_goal = (
                    f"{plan_text}\n\n## 对话补充约束\n{extra}"
                    if extra
                    else plan_text
                )
                return {
                    "ok": True,
                    "title": parsed_sup["title"] or base["title"],
                    "goal": final_goal,
                    "workflow_id": parsed_sup["workflow_id"],
                    "reason": parsed_sup["reason"] or base["reason"],
                    "attachments": base["attachments"],
                    **meta_fields,
                    "used_llm": True,
                }
            parsed_fallback = parse_brief_json(raw)
            if parsed_fallback:
                return {
                    "ok": True,
                    "title": parsed_fallback["title"] or base["title"],
                    "goal": plan_text,
                    "workflow_id": parsed_fallback["workflow_id"],
                    "reason": parsed_fallback["reason"] or base["reason"],
                    "attachments": base["attachments"],
                    **meta_fields,
                    "used_llm": True,
                }
            return {"ok": True, **base, **meta_fields, "used_llm": False}

        # summary 分支：全量保留（超长时先用快模型压缩早期轮次）
        total_chars = sum(len(str(m.get("content") or "")) for m in messages)
        if total_chars > 16000 and len(messages) > 8:
            early_raw = build_chat_context_excerpt(
                messages[:-8], max_messages=40, max_chars=16000, max_msg_chars=2500,
            )
            recent_raw = build_chat_context_excerpt(
                messages[-8:], max_messages=8, max_chars=12000, max_msg_chars=4000,
            )
            early_summary = ""
            if early_raw:
                fast_client = create_llm_client(api_key=api_key, model=get_fast_model(model))
                try:
                    fast_resp = await asyncio.wait_for(
                        fast_client.chat(
                            [{"role": "user", "content": early_raw}],
                            system=EARLY_CONTEXT_COMPRESS_SYSTEM_PROMPT,
                            max_tokens=1000,
                        ),
                        timeout=12,
                    )
                    early_summary = (getattr(fast_resp, "content", "") or "").strip()
                except Exception:
                    LOG.debug("早期对话压缩失败，回退局部摘录", exc_info=True)
                finally:
                    try:
                        await fast_client.close()
                    except Exception:
                        pass
            if early_summary:
                excerpt = f"[早期对话压缩摘要]\n{early_summary}\n\n[近期完整对话]\n{recent_raw}"
            else:
                excerpt = build_chat_context_excerpt(
                    messages, max_messages=60, max_chars=16000, max_msg_chars=6000,
                )
        else:
            excerpt = build_chat_context_excerpt(
                messages, max_messages=60, max_chars=16000, max_msg_chars=6000,
            )

        prompt_lines = [f"会话标题：{session_title or '未命名'}"]
        if focus_text:
            prompt_lines.append(f"用户重点选中的想法片段：\n{focus_text}")
        if excerpt:
            prompt_lines.append(f"完整对话上下文：\n{excerpt}")
        if base["attachments"]:
            names = ", ".join(a["name"] for a in base["attachments"][:8])
            prompt_lines.append(f"已上传附件：{names}")
        if session_artifacts:
            art_names = ", ".join(a["name"] for a in session_artifacts[:8])
            prompt_lines.append(f"会话期已生成文件：{art_names}")

        chunks = []
        resp = await asyncio.wait_for(
            client.chat(
                [{"role": "user", "content": "\n\n".join(prompt_lines)}],
                system=idea_brief_system_prompt(),
                max_tokens=2000,
                on_chunk=lambda d: chunks.append(d) if d else None,
            ),
            timeout=BRIEF_LLM_TIMEOUT_S,
        )
        raw = ((getattr(resp, "content", "") or "") or "".join(chunks)).strip()
        parsed = parse_brief_json(raw)
        if parsed:
            return {
                "ok": True,
                "title": parsed["title"] or base["title"],
                "goal": parsed["goal"],
                "workflow_id": parsed["workflow_id"],
                "reason": parsed["reason"] or base["reason"],
                "attachments": base["attachments"],
                **meta_fields,
                "used_llm": True,
            }
    except Exception:
        LOG.debug("提炼 Idea 简报失败，已回退确定性摘要", exc_info=True)
    finally:
        try:
            await client.close()
        except Exception:
            pass
    return {"ok": True, **base, **meta_fields, "used_llm": False}


@rest_router.get("/chat/sessions/{session_id}/tasks")
async def list_session_derived_tasks(session_id: str, request: Request):
    """返回由指定对话派生的全部后台任务与尚在排队中的作业。"""
    cwd = _cwd_of(request)
    try:
        _resolve_session_dir(cwd, session_id)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="会话 ID 不合法") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="会话不存在") from exc
    if _is_tombstoned(cwd, session_id):
        raise HTTPException(status_code=404, detail="会话不存在")

    store, project_id = _platform_of(request)
    if store is None or not project_id:
        return {"tasks": [], "jobs": []}

    raw_tasks = await asyncio.to_thread(store.list_tasks_for_session, session_id, 30)
    enriched_tasks: list[dict[str, Any]] = []
    for t in raw_tasks:
        tid = str(t.get("id") or "")
        meta = t.get("metadata") if isinstance(t.get("metadata"), dict) else {}
        workflow_id = str(
            meta.get("workflow_id")
            or ("paper" if t.get("mode") == "pipeline" else "single")
        )
        raw_query = str(t.get("query") or "")
        display_title = str(meta.get("title") or "").strip() or raw_query.splitlines()[0].strip()[:60]
        steps = await asyncio.to_thread(store.list_steps, tid)
        out_dir = t.get("output_dir")
        out_rel = _relative_posix(cwd, str(out_dir) if out_dir else None)
        artifacts = await asyncio.to_thread(_scan_task_artifacts, cwd, out_dir)
        enriched_tasks.append({
            "id": tid,
            "title": display_title or tid,
            "query": raw_query,
            "mode": t.get("mode"),
            "workflow_id": workflow_id,
            "status": t.get("status"),
            "error": t.get("error"),
            "created_at": t.get("created_at"),
            "updated_at": t.get("updated_at"),
            "finished_at": t.get("finished_at"),
            "output_dir_rel": out_rel,
            "steps": steps,
            "artifacts": artifacts,
        })

    all_jobs = await asyncio.to_thread(store.list_jobs, project_id, limit=100)
    pending_jobs: list[dict[str, Any]] = []
    for job in all_jobs:
        payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
        if payload.get("source_session_id") != session_id:
            continue
        if job.get("task_id"):
            continue
        if job.get("status") not in ("queued", "running"):
            continue
        raw_q = str(payload.get("query") or "")
        pending_jobs.append({
            "id": job.get("id"),
            "workflow_id": job.get("workflow_id"),
            "status": job.get("status"),
            "title": str(payload.get("title") or "").strip() or raw_q.splitlines()[0].strip()[:60],
            "created_at": job.get("created_at"),
            "updated_at": job.get("updated_at"),
        })

    return {"tasks": enriched_tasks, "jobs": pending_jobs}


@rest_router.post("/chat/sessions/{session_id}/promote")
async def promote_session_to_task(session_id: str, request: Request):
    """R17：把当前对话转为后台任务（对话→任务互链的核心入口）。

    打包最近对话上下文进任务 query，任务携 source_session_id 落库——
    任务详情可回链本会话，会话列表显示派生任务徽标。执行走既有
    scheduler 队列（workflow 默认 single，与后台任务同一条耐久链路）。
    """
    try:
        body = await request.json()
    except Exception:
        body = None
    body = body if isinstance(body, dict) else {}
    try:
        run_dir = _resolve_session_dir(_cwd_of(request), session_id)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="会话 ID 不合法") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="会话不存在") from exc
    store, project_id = _platform_of(request)
    if store is None or not project_id:
        raise HTTPException(status_code=503, detail="平台存储不可用")

    state = _load_run_state(run_dir) or {}
    title = str(state.get("query") or session_id).strip()
    include_context = body.get("include_context", True) is not False
    raw_handoff = str(body.get("handoff_mode") or "").strip().lower()
    handoff_mode = "plan" if raw_handoff == "plan" else "summary"

    goal = str(body.get("prompt") or "").strip()[:MAX_USER_LENGTH]
    custom_title = str(body.get("title") or "").strip()[:120]
    workflow_id = str(body.get("workflow_id") or "single").strip() or "single"
    if workflow_id == "dynamic" and not is_dynamic_workflow_enabled():
        raise HTTPException(
            status_code=422, detail="动态工作流未启用，请在设置中开启后再使用"
        )
    if workflow_id != "single":
        # P1-16：workflow_id 是客户端输入，落库前必须对齐注册表/项目定义。
        # 旧实现原样写入 job payload，未知 ID 要到派发阶段才暴露（或静默降级）。
        try:
            get_workflow_registry().get_workflow(workflow_id)
        except KeyError:
            persisted = await asyncio.to_thread(
                store.list_workflow_definitions,
                project_id,
                workflow_id=workflow_id,
                limit=1,
            )
            if not persisted:
                raise HTTPException(
                    status_code=422, detail=f"未知工作流: {workflow_id}"
                ) from None
    if goal:
        query = goal
    else:
        query = f"继续完成会话「{title[:60]}」中的工作"
    job_payload: dict[str, Any] = {
        "query": query,
        "source_session_id": session_id,
        "include_context": include_context,
        "handoff_mode": handoff_mode,
    }
    if custom_title:
        job_payload["title"] = custom_title
    raw_data_files = body.get("data_files")
    if isinstance(raw_data_files, list) and raw_data_files:
        safe_files = _fence_data_files(_cwd_of(request), raw_data_files, sid=session_id)
        if not safe_files:
            raise HTTPException(
                status_code=400,
                detail="data_files 路径越界或文件不存在（仅允许本会话 uploads 目录内的文件）",
            )
        job_payload["data_files"] = safe_files
    job = await asyncio.to_thread(
        store.enqueue_job,
        project_id=project_id,
        workflow_id=workflow_id,
        payload=job_payload,
    )
    return {"ok": True, "job_id": job.get("id"), "workflow_id": workflow_id}


def _parse_rerun_slash(rest: str) -> tuple[str, list[str] | None, str | None]:
    """Parse ``/rerun <stage> [instructions]`` into ``(stage, targets, instructions)``."""
    cleaned = rest.strip()
    if not cleaned:
        raise ValueError(
            "用法：/rerun <stage> [instructions]"
            "（阶段：plan / research_figures / assemble / gates / finalize；支持 stage:target）"
        )
    parts = cleaned.split(None, 1)
    head = parts[0].strip()
    instructions = parts[1].strip() or None if len(parts) > 1 else None
    targets: list[str] | None = None
    if ":" in head:
        stage_token, raw_targets = head.split(":", 1)
        targets = [t.strip() for t in raw_targets.split(",") if t.strip()] or None
        stage = normalize_pipeline_stage(stage_token)
    elif head.lower().startswith("figure_"):
        stage = "research_figures"
        targets = [head]
    elif head.lower().startswith("research_") and head.lower() != "research_figures":
        stage = "research_figures"
        targets = [head]
    else:
        stage = normalize_pipeline_stage(head)
    return stage, targets, instructions


async def trigger_session_stage_rerun(
    app_state: Any,
    cwd: Path,
    session_id: str,
    *,
    start_from_stage: str,
    rerun_targets: list[str] | None = None,
    stage_instructions: dict[str, str] | str | None = None,
) -> dict[str, Any]:
    """Locate *session_id*'s latest derived paper task and start or enqueue a stage rerun."""
    store = getattr(app_state, "platform_store", None)
    project = getattr(app_state, "project", None)
    if store is None or not project:
        raise RuntimeError("平台存储不可用，无法重跑派生任务")

    task = await asyncio.to_thread(find_latest_session_paper_task, store, session_id)
    if task is None:
        raise LookupError("当前会话没有可重跑的派生论文任务")
    if task.get("status") in {"queued", "running", "stopping"}:
        raise RuntimeError("派生论文任务仍在运行，请先停止后再重跑阶段")

    canonical_stage = normalize_pipeline_stage(start_from_stage)
    hub = getattr(app_state, "task_hub", None)
    if hub is not None and task.get("output_dir"):
        handle = start_paper_stage_rerun(
            hub=hub,
            store=store,
            project=project,
            cwd=cwd,
            task_record=task,
            start_from_stage=canonical_stage,
            rerun_targets=rerun_targets,
            stage_instructions=stage_instructions,
            source_store=getattr(app_state, "source_store", None),
            generate_fn=generate_paper,
        )
        return {
            "ok": True,
            "mode": "task",
            "task_id": handle.task_id,
            "rerun_from": task.get("id"),
            "start_from_stage": canonical_stage,
            "rerun_targets": rerun_targets or [],
        }

    payload: dict[str, Any] = {
        "query": task.get("query") or f"阶段重跑：{canonical_stage}",
        "output_dir": task.get("output_dir"),
        "source_session_id": session_id,
        "start_from_stage": canonical_stage,
    }
    if rerun_targets:
        payload["rerun_targets"] = list(rerun_targets)
    if stage_instructions:
        payload["stage_instructions"] = stage_instructions
    job = await asyncio.to_thread(
        store.enqueue_job,
        project_id=str(project["id"]),
        workflow_id="paper",
        payload=payload,
    )
    return {
        "ok": True,
        "mode": "job",
        "job_id": job.get("id"),
        "rerun_from": task.get("id"),
        "start_from_stage": canonical_stage,
        "rerun_targets": rerun_targets or [],
    }


@rest_router.post("/chat/sessions/{session_id}/rerun")
async def rerun_session_derived_task(session_id: str, request: Request):
    """Trigger a stage-level rerun on the latest paper task derived from *session_id*."""
    cwd = _cwd_of(request)
    try:
        _resolve_session_dir(cwd, session_id)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="会话 ID 不合法") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="会话不存在") from exc
    if _is_tombstoned(cwd, session_id):
        raise HTTPException(status_code=404, detail="会话不存在")

    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="请求体必须是合法 JSON") from exc
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="请求体必须是 JSON 对象")
    normalized_body = dict(body)
    if not normalized_body.get("start_from_stage") and normalized_body.get("stage"):
        normalized_body["start_from_stage"] = normalized_body["stage"]
    try:
        stage, targets, instructions = parse_rerun_options(normalized_body, require_stage=True)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    assert stage is not None

    try:
        return await trigger_session_stage_rerun(
            request.app.state,
            cwd,
            session_id,
            start_from_stage=stage,
            rerun_targets=targets,
            stage_instructions=instructions,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
MANIFEST_MAX_FILES = 500
MANIFEST_NAME = "manifest.json"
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
    """迭代2：会话产物清单（懒生成 + 落盘 manifest.json + 回填 artifacts 索引）。

    清单是产物级检索（/api/search?scope=artifacts）的数据源；每次调用都
    重建（产物是运行期持续变化的），manifest.json 仅供人读/调试。
    """
    try:
        run_dir = _resolve_session_dir(_cwd_of(request), session_id)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="会话 ID 不合法") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="会话不存在") from exc

    cwd = _cwd_of(request)
    state = _load_run_state(run_dir) or {}
    outputs_rel = state.get("outputs_dir")
    if outputs_rel:
        # run.json 可被篡改：不 fence 的话任意目录都会被扫描、并把
        # manifest.json 写进去（文件清单泄露 + 越界写）。
        try:
            outputs_dir = safe_resolve(cwd / outputs_rel, cwd)
        except ValueError as exc:
            raise HTTPException(status_code=403, detail="产物目录越界") from exc
        # safe_resolve 允许「等于沙箱」——"." 会让整个工作区被当成产物目录。
        if outputs_dir == cwd.resolve():
            raise HTTPException(status_code=403, detail="产物目录越界")
    else:
        outputs_dir = _outputs_root(cwd) / session_id
    if not outputs_dir.is_dir():
        return {"session_id": session_id, "count": 0, "files": []}

    files = await asyncio.to_thread(_scan_outputs_for_manifest, outputs_dir)

    def _write_manifest() -> None:
        # manifest.json 落盘失败不阻断响应（artifacts 索引回填才是权威路径）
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
    try:
        run_dir = _resolve_session_dir(_cwd_of(request), session_id)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="会话 ID 不合法") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="会话不存在") from exc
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
    """等一轮回合真正收尾（上限 DELETE_SETTLE_TIMEOUT_S）。

    R16 注册结构带真实 asyncio.Task，直接精确等待；超时（工具僵死未响应
    协作取消）则补一次协作信号加短硬取消兜底——即便仍未退出，迟到的写回
    也已被墓碑拦截，rmtree 不会被复活。
    """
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
    """删除整个会话目录（含 run/events/history）。

    删除**运行中**的会话时先通知活跃连接：close(code=4002) 让前端立即
    离场，随后从 ``_ACTIVE`` 取真实回合句柄——置位 cancel_event 协作停止，
    并精确等到回合收尾（回复落盘/注册项摘除都发生在其 finally 里）再删。

    幽灵会话修复（A3）：rmtree 前**先落墓碑**——此后该会话的一切磁盘写回
    （history.json / run.json / events.jsonl）都在写回点被静默拦截并自删
    残留。即使回合收尾超过等待窗口，迟到的写回也不会把目录重建回幽灵
    会话；墓碑保留到进程结束或同名重建接管（见 _TOMBSTONES）。
    """
    cwd = _cwd_of(request)
    try:
        run_dir = _resolve_session_dir(cwd, session_id)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="会话 ID 不合法") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="会话不存在") from exc

    # 墓碑先行：本语句与下方 rmtree 之间无 await（事件循环不会插入其他
    # 协程的写回），「先标后删」不给迟到写回任何复活窗口。
    _add_tombstone(cwd, session_id)
    ws_key = _workspace_key(cwd)
    deleting_key = (ws_key, session_id)
    _DELETING_SESSIONS.add(deleting_key)

    try:
        live = _LIVE.get_scoped(ws_key, session_id)
        if live is not None:
            try:
                await live.close(code=4002, reason="会话已被删除")
            except Exception:
                pass  # 尽力而为：socket 多半已断，关闭失败不影响删除主流程

        handle = _ACTIVE.get_scoped(ws_key, session_id)
        if handle is not None:
            _cancel_turn_handle(handle)
            await _settle_active_turn(handle)
        # 会话级运行时一并出清：预算账本与帧缓冲随目录一起消亡。
        _ACTIVE.pop_scoped(ws_key, session_id, None)
        _SESSIONS.pop_scoped(ws_key, session_id, None)

        shutil.rmtree(run_dir, ignore_errors=True)
        # R12 P2 双轨制：产物目录 1:1 归会话所有，显式删除时一并清掉
        shutil.rmtree(_outputs_root(_cwd_of(request)) / session_id, ignore_errors=True)
        # 迭代2：产物索引同步清除（防 /api/search artifacts scope 幽灵命中）
        _store = getattr(request.app.state, "platform_store", None)
        if _store is not None:
            try:
                await asyncio.to_thread(_store.drop_artifacts, session_id)
            except Exception:  # noqa: BLE001 —— 清索引失败不影响删除主流程
                pass
        return {"ok": True}
    finally:
        _DELETING_SESSIONS.discard(deleting_key)
@rest_router.patch("/chat/sessions/{session_id}")
async def rename_session(session_id: str, request: Request):
    """重命名会话：更新 run.json 的标题字段（query，列表摘要 title 的来源）。

    只改标题不动时间戳：SessionStore.save() 会把 updated_at 刷成当前时刻，
    而列表按 updated_at 倒序——改名不应把会话顶到列表最前。因此读出完整
    状态、仅替换 query 并原样保留 updated_at，经 atomic_write_text 原子写回
    （与 history.json 同一套断电安全口径）。run.json 损坏时按默认状态重建
    （与 SessionStore._load 的既有语义一致）。
    """
    try:  # body 容错与 create_session 同风格：空 body / 非 JSON 按 422 收场
        body = await request.json()
    except Exception:
        body = None
    raw_title = body.get("title") if isinstance(body, dict) else None
    title = str(raw_title or "").strip()[:80]  # 截断口径对齐 create_session
    if not title:
        raise HTTPException(status_code=422, detail="会话标题不能为空")
    cwd = _cwd_of(request)
    try:
        run_dir = _resolve_session_dir(cwd, session_id)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="会话 ID 不合法") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="会话不存在") from exc
    # 幽灵会话拦截（A3，run_state 保存点）：已删除会话的改名写回会把目录
    # 重建回来——墓碑命中时按「会话不存在」收场（与 GET 同一 404 口径）。
    if _is_tombstoned(cwd, session_id):
        raise HTTPException(status_code=404, detail="会话不存在")

    def _do_rename() -> None:
        store = SessionStore(run_dir)
        state = store.state.to_dict()
        state["query"] = title  # 其余字段（含 created_at/updated_at）原样保留
        atomic_write_text(
            run_dir / SessionStore.RUN_FILE,
            json.dumps(state, indent=2, ensure_ascii=False),
        )
        store.log_event("session_rename", {"title": title})

    await asyncio.to_thread(_do_rename)
    return {"ok": True, "id": session_id, "title": title}
_NETWORK_HINT = (
    "——无法连接模型端点。请检查：① Base URL 是否正确（设置页「测试连接」可验证）；"
    "② 本机网络能否直连该端点——境内服务请确认代理已关闭，"
    "境外服务需网络可达或设置 HTTPS_PROXY 环境变量后重启应用。"
)
ORPHAN_GRACE_S = max(30.0, float(os.getenv("RA_CHAT_ORPHAN_GRACE_SECONDS", "900")))
ORPHAN_HARD_CANCEL_S = 30.0
def _has_active_turn(sid: str, cwd: Path | str | None = None) -> bool:
    """sid 是否已有**未结束**的活动回合。

    A+ 阶段 1 / C-4 的判定核心。独立成模块级函数有两个理由：一是
    ``_start_turn`` 里要复用主循环的同款判据，避免两处各写一份而漂移；
    二是它可被测——原先内联在协程里，只能靠构造竞态才能覆盖。
    """
    ws_key = _workspace_key(cwd) if cwd is not None else None
    handle = _ACTIVE.get_scoped(ws_key, sid)
    if handle is None:
        return False
    return not (handle.task is not None and handle.task.done())
def _register_connection(
    sid: str, websocket: Any, sink: Any, cwd: Path | str | None = None,
) -> Any:
    """原子接管 sid 的连接登记，返回被替换掉的旧 socket（无则 None）。

    A+ 阶段 1 / C-3：本函数内**不得出现任何 await**。

    修复前是 `await previous.close()` 之后再写 `_LIVE`/`_SINKS`：那个挂起点
    让两条几乎同时进入的新连接互相覆盖——后写的把先写的踢出登记表，
    于是某条活跃连接拿不到帧，而另一条会收到不属于自己的回合输出。

    现在「读 previous + 同步占位」在无 await 段内一次完成，关闭旧连接交由
    调用方用后台任务处理（见 ``_close_quietly``）。
    """
    ws_key = _workspace_key(cwd) if cwd is not None else None
    previous = _LIVE.get_scoped(ws_key, sid)
    _LIVE.set_scoped(ws_key, sid, websocket)
    _SINKS.set_scoped(ws_key, sid, sink)
    return previous
async def _close_quietly(sock: Any, *, code: int, reason: str) -> None:
    """后台关闭一条 WebSocket，吞掉一切异常。

    A+ 阶段 1 / C-3 的配套：踢掉旧连接原本是 `await previous.close()`，
    那个挂起点正是 `_LIVE`/`_SINKS` 注册竞态的来源。改为后台任务后，
    关闭失败（连接已断、传输已关）不能影响新连接，故在此静默并记录。
    """
    try:
        await sock.close(code=code, reason=reason)
    except asyncio.CancelledError:
        raise
    except Exception:
        LOG.debug("关闭被替换的旧连接失败", exc_info=True)
async def _orphan_reap(
    sid: str, handle: _TurnHandle, ws_key: str | None = None,
) -> None:
    """孤儿回合看门狗：最后一个观察者离开满 ORPHAN_GRACE_S 后收尸。

    先协作停止（内核在安全点响应 cancel_event 并正常落盘 partial 文本），
    短暂等待后仍未结束才硬取消。重连 attach 会 cancel 本任务——看门狗被
    取消是正常路径，在此吞掉 CancelledError 即可。
    """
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
        pass  # 控制流：定时器自身被取消即正常退出路径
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
            enable_research_os=True,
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
        run_dir = root / candidate
        run_dir.mkdir(parents=True, exist_ok=True)
        safe_resolve(run_dir, root)
        _discard_tombstone(cwd, candidate)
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


_SOURCE_MENTION_RE = re.compile(r"@\[source:([^\]]+)\]")
_CLAIM_MENTION_RE = re.compile(r"@\[claim:([^\]]+)\]")


def _resolve_mention_context(
    text: str,
    *,
    cwd: Path,
    source_store: Any,
    platform_store: Any,
    project_id: str | None,
) -> str:
    """Resolve @[source:...] and @[claim:...] mentions into grounded context."""
    source_refs = list(dict.fromkeys(m.group(1).strip() for m in _SOURCE_MENTION_RE.finditer(text) if m.group(1).strip()))
    claim_refs = list(dict.fromkeys(m.group(1).strip() for m in _CLAIM_MENTION_RE.finditer(text) if m.group(1).strip()))
    if not source_refs and not claim_refs:
        return ""

    clean_query = _CLAIM_MENTION_RE.sub("", _SOURCE_MENTION_RE.sub("", text)).strip()
    bib_entries: list[Any] = []
    bib_path = cwd / "references" / "project_library.bib"
    if bib_path.is_file():
        try:
            from ..docgen import parse_bibtex

            bib_entries = parse_bibtex(str(bib_path))
        except Exception:  # noqa: BLE001
            bib_entries = []

    blocks: list[str] = []
    if source_refs and source_store is not None:
        all_sources = source_store.list_sources(limit=500)
        for ref in source_refs[:8]:
            src = source_store.get_source(ref)
            if src is None:
                ref_low = ref.lower()
                src = next((s for s in all_sources if str(s.get("name") or "") == ref), None)
                if src is None:
                    src = next(
                        (s for s in all_sources if ref_low in str(s.get("name") or "").lower()),
                        None,
                    )
            if src is None:
                continue
            src_id = str(src["id"])
            src_name = str(src.get("name") or ref)

            def _search_for_source(q: str, target_source_id: str = src_id) -> list[dict[str, Any]]:
                if not q.strip():
                    return []
                raw_hits = source_store.search(q, limit=20)
                return [
                    h
                    for h in raw_hits
                    if str((h.get("anchor") or {}).get("source_id") or "") == target_source_id
                ][:3]

            hits = _search_for_source(clean_query or src_name)
            if not hits and clean_query:
                hits = _search_for_source(src_name)
            if not hits:
                hits = _search_for_source("the a of in")
            if not hits and hasattr(source_store, "get_source_page"):
                try:
                    page_data = source_store.get_source_page(src_id, 1, workspace_root=cwd)
                    if isinstance(page_data, dict) and page_data.get("text"):
                        hits = [
                            {
                                "anchor": {"source_id": src_id, "page": page_data.get("page")},
                                "snippet": str(page_data.get("text") or ""),
                            }
                        ]
                except Exception:  # noqa: BLE001
                    pass

            title = src_name
            doi = ""
            bib_key = ""
            ref_stem = Path(src_name).stem.lower()
            for entry in bib_entries:
                e_key = str(getattr(entry, "key", "") or "")
                e_title = str(getattr(entry, "title", "") or "")
                if (
                    e_key.lower() == ref_stem
                    or ref_stem in e_title.lower()
                    or (e_title and e_title.lower() in src_name.lower())
                ):
                    title = e_title or title
                    doi = str(getattr(entry, "doi", "") or "")
                    bib_key = e_key
                    break

            for hit in hits:
                hit_text = str(hit.get("snippet") or hit.get("text") or "")
                if not doi:
                    doi_m = re.search(r"(?:DOI|doi)\s*[:：]\s*(10\.\S+)", hit_text)
                    if doi_m:
                        doi = doi_m.group(1).strip("`.,; ")
                if not bib_key:
                    key_m = re.search(r"BibTeX\s*Key\s*[:：]\s*`?([A-Za-z0-9_:-]+)`?", hit_text)
                    if key_m:
                        bib_key = key_m.group(1).strip()

            lines = [f"### @[source:{ref}]", f"- 标题/名称: {title}"]
            if bib_key:
                lines.append(f"- BibTeX Key: `{bib_key}`")
            if doi:
                lines.append(f"- DOI: {doi}")
            if hits:
                lines.append("- 相关原文片段:")
                for hit in hits:
                    anchor = hit.get("anchor") or {}
                    page = anchor.get("page") if isinstance(anchor, dict) else hit.get("page")
                    page_label = f"p.{page}" if page is not None else "p.?"
                    excerpt = " ".join(str(hit.get("snippet") or hit.get("text") or "").split())[:400]
                    lines.append(f"  - [{page_label}] {excerpt}")
            blocks.append("\n".join(lines))

    if claim_refs and platform_store is not None and project_id:
        claims = platform_store.list_claims(project_id, limit=500)
        for ref in claim_refs[:8]:
            ref_clean = ref.rstrip("…").strip()
            ref_low = ref_clean.lower()
            claim = next((c for c in claims if str(c.get("id") or "") == ref), None)
            if claim is None:
                claim = next(
                    (
                        c
                        for c in claims
                        if str(c.get("text") or "").lower().startswith(ref_low)
                        or ref_low in str(c.get("text") or "").lower()
                    ),
                    None,
                )
            if claim is None:
                continue
            cid = str(claim.get("id") or "")
            lines = [
                f"### @[claim:{ref}]",
                f"- 主张 ID: `{cid}` | 状态: {claim.get('status')}",
                f"- 主张内容: {claim.get('text')}",
            ]
            evidences = platform_store.list_evidence(project_id, claim_id=cid, limit=5)
            if evidences:
                lines.append("- 关联证据:")
                for ev in evidences:
                    anchor = str(ev.get("source_anchor") or "").strip() or "未标注锚点"
                    excerpt = " ".join(str(ev.get("excerpt") or "").split())[:300]
                    lines.append(f"  - [{anchor}] {excerpt}")
            blocks.append("\n".join(lines))

    if not blocks:
        return ""
    return "\n\n## 本轮 @引用 自动注入上下文\n" + "\n\n".join(blocks)


@dataclass
class _ChatSessionConn:
    """Encapsulates one /ws/chat connection, outbox pump, and turn lifecycle."""

    websocket: WebSocket
    outbox: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=OUTBOX_MAXSIZE))
    outbox_dropped: list[int] = field(default_factory=lambda: [0])
    resync_gap: dict[str, Any] = field(
        default_factory=lambda: {"pending": False, "dropped": 0, "last_seq": 0}
    )
    cwd: Path = field(default_factory=Path.cwd)
    ws_key: str = ""
    sid: str = ""
    run_dir: Path = field(default_factory=Path.cwd)
    outputs_abs: Path = field(default_factory=Path.cwd)
    store: Any = None
    rt: dict[str, Any] = field(default_factory=dict)
    budget: Any = None
    tools: ToolRegistry | None = None
    memory_store: Any = None
    platform_store: Any = None
    project_id: str | None = None
    system_instructions: str = ""
    sink_fn: Any = None
    watching: list[_TurnHandle] = field(default_factory=list)
    tools_tasks: set[asyncio.Task[Any]] = field(default_factory=set)
    card_seq: Any = field(default_factory=lambda: itertools.count(1))
    ws_closed: bool = False
    tools_closed: bool = False
    pump_task: asyncio.Task[None] | None = None
    heartbeat_task: asyncio.Task[None] | None = None

    def make_sink(self) -> Any:
        conn = self

        def _post(frame: dict) -> None:
            conn.post(frame)

        _post.__self__ = self.outbox  # type: ignore[attr-defined]
        self.sink_fn = _post
        return _post

    def post(self, frame: dict) -> None:
        """Non-blocking enqueue into bounded outbox; drops oldest on backpressure."""
        evicted_seq: int | None = None
        if self.outbox.full():
            raw_queue = getattr(self.outbox, "_queue", None)
            if raw_queue:
                oldest = raw_queue[0]
                if isinstance(oldest, dict) and oldest.get("seq") is not None:
                    try:
                        evicted_seq = int(oldest["seq"])
                    except (TypeError, ValueError):
                        evicted_seq = None
        if bounded_put(self.outbox, frame):
            self.outbox_dropped[0] += 1
            if evicted_seq is not None:
                self.resync_gap["pending"] = True
                self.resync_gap["dropped"] += 1
                if evicted_seq > self.resync_gap["last_seq"]:
                    self.resync_gap["last_seq"] = evicted_seq
            if self.outbox_dropped[0] == 1 or self.outbox_dropped[0] % 500 == 0:
                LOG.warning(
                    "出站信箱已满，丢弃最旧帧 sid=%s 累计丢弃=%d",
                    self.sid, self.outbox_dropped[0],
                )

    async def send(self, frame: dict) -> None:
        self.post(frame)

    async def emit(self, handle: _TurnHandle, frame: dict) -> None:
        stamped = handle.next_seq(frame)
        sink = _SINKS.get_scoped(self.ws_key, self.sid)
        if sink is not None:
            sink(stamped)

    async def pump(self) -> None:
        while True:
            frame = await self.outbox.get()
            try:
                if self.resync_gap["pending"]:
                    gap_notice = {
                        "type": "resync_gap",
                        "resync_required": True,
                        "dropped": self.resync_gap["dropped"],
                        "last_dropped_seq": self.resync_gap["last_seq"],
                    }
                    self.resync_gap["pending"] = False
                    self.resync_gap["dropped"] = 0
                    await self.websocket.send_json(gap_notice)
                await self.websocket.send_json(frame)
            except Exception:
                break

    async def heartbeat(self) -> None:
        while not self.ws_closed and self.pump_task is not None and not self.pump_task.done():
            interval = float(_WS_HEARTBEAT_INTERVAL_S)
            if interval <= 0:
                return
            await asyncio.sleep(interval)
            if self.ws_closed or (self.pump_task is not None and self.pump_task.done()):
                break
            self.post({"type": "heartbeat"})

    async def drain(self) -> None:
        for _ in range(200):
            if self.outbox.empty():
                return
            await asyncio.sleep(0)

    def observe(self, handle: _TurnHandle) -> None:
        if handle.orphan_task is not None:
            handle.orphan_task.cancel()
            handle.orphan_task = None
        handle.observers += 1
        if handle not in self.watching:
            self.watching.append(handle)

    def release(self, handle: _TurnHandle) -> None:
        if handle not in self.watching:
            return
        self.watching.remove(handle)
        handle.observers = max(0, handle.observers - 1)
        if (
            handle.observers == 0
            and _ACTIVE.get_scoped(self.ws_key, self.sid) is handle
            and handle.orphan_task is None
            and not handle.task.done()
        ):
            handle.orphan_task = asyncio.get_running_loop().create_task(
                _orphan_reap(self.sid, handle, ws_key=self.ws_key)
            )

    async def close_tools_if_idle(self) -> None:
        if self.tools_closed or not self.ws_closed or self.tools is None:
            return
        if any(not t.done() for t in self.tools_tasks):
            return
        self.tools_closed = True
        await self.tools.close()

    async def _on_text(self, handle: _TurnHandle, delta: str) -> None:
        if delta:
            handle.partial_text += delta
            await self.emit(handle, {"type": "text", "delta": delta})

    async def _on_thought(self, handle: _TurnHandle, delta: str) -> None:
        if delta:
            await self.emit(handle, {"type": "text", "delta": delta, "channel": "thought"})

    async def _on_plan_text(self, handle: _TurnHandle, delta: str) -> None:
        if delta:
            handle.plan_text += delta
            await self.emit(handle, {"type": "text", "delta": delta, "channel": "plan"})

    async def _build_turn_context(
        self, text: str, user_entry: dict[str, Any], messages: list[dict],
    ) -> tuple[str, str, list[dict]]:
        model_now = self.rt.get("model_override") or resolve_model(None)
        self.budget.set_model(model_now)
        mem_section = await asyncio.to_thread(memory_prompt_section, self.memory_store)
        system_now = self.system_instructions + mem_section
        project_instructions = ""
        try:
            live_project = getattr(self.websocket.app.state, "project", None) or {}
            if self.platform_store is not None and str(live_project.get("id") or ""):
                refresh = getattr(self.platform_store, "ensure_project", None)
                if refresh is not None:
                    live_project = await asyncio.to_thread(refresh, self.cwd) or live_project
            project_instructions = str((live_project or {}).get("instructions") or "").strip()
        except Exception:  # noqa: BLE001
            project_instructions = ""
        if project_instructions:
            system_now += "\n\n## 项目长期指令（用户设定，必须遵守）\n" + project_instructions
        pending_ctx = self.rt.pop("pending_context", [])
        if pending_ctx:
            lines = "\n".join(
                _format_pending_context_entry(kind, value, self.cwd)
                for kind, value in pending_ctx
            )
            system_now += f"\n\n## 本回合 slash 命令追加上下文\n{lines}"
        app_state = getattr(getattr(self.websocket, "app", None), "state", None)
        source_store = getattr(app_state, "source_store", None) if app_state is not None else None
        mention_ctx = await asyncio.to_thread(
            _resolve_mention_context,
            text,
            cwd=self.cwd,
            source_store=source_store,
            platform_store=self.platform_store,
            project_id=self.project_id,
        )
        if mention_ctx:
            system_now += mention_ctx
        uploads_root = _outputs_root(self.cwd) / self.sid / "uploads"
        history_prefix = [
            _content_for_llm(m, fence_root=uploads_root) for m in messages[:-1]
        ]
        current_images = _image_parts_from_entry(user_entry, fence_root=uploads_root)
        if current_images:
            history_prefix.append({"role": "user", "content": current_images})
        return model_now, system_now, history_prefix

    async def _wait_plan_decision(self, active: _TurnHandle) -> str:
        recv = asyncio.ensure_future(active.plans.get())
        stop_wait = asyncio.ensure_future(active.cancel_event.wait())
        done, pending_set = await asyncio.wait(
            {recv, stop_wait},
            timeout=PLAN_DECISION_TIMEOUT_S,
            return_when=asyncio.FIRST_COMPLETED,
        )
        for t in pending_set:
            t.cancel()
        if recv in done:
            return str(recv.result())
        return "cancel" if stop_wait in done else "timeout"

    async def _run_plan_gate(
        self,
        handle: _TurnHandle,
        query: str,
        *,
        model_now: str,
        system_now: str,
        history_prefix: list[dict],
        messages: list[dict],
    ) -> tuple[bool, str]:
        plan_text = ""
        assert self.tools is not None
        llm_client = build_llm_client(model=model_now)
        plan_hooks = HookBus()
        plan_tracer = maybe_attach_tracing(plan_hooks)
        try:
            result = await run_agent(
                prompt=query,
                system_prompt=_planner_instructions(system_now),
                llm_client=llm_client,
                tools=_PlannerTools(),
                config=RunConfig(
                    auto_continue=False,
                    budget=self.budget,
                    cancel_event=handle.cancel_event,
                    session_log=self.store,
                    initial_messages=history_prefix,
                    hooks=plan_hooks,
                ),
                on_text=lambda delta: self._on_plan_text(handle, delta),
            )
            plan_text = (
                (getattr(result, "text_output", "") or "") or handle.plan_text
            ).strip()
        finally:
            if plan_tracer is not None:
                plan_tracer.close()
            try:
                await llm_client.close()
            except Exception:
                pass
        plan_id = uuid.uuid4().hex
        handle.ask_state["plan"] = plan_id
        await self.emit(handle, {"type": "plan_proposal", "id": plan_id, "plan": plan_text})
        decision = await self._wait_plan_decision(handle)
        handle.ask_state["plan"] = ""
        await asyncio.to_thread(
            self.store.log_event, "plan_decision",
            {"decision": decision, "chars": len(plan_text)},
        )
        if decision != "approve":
            note = "\n\n——计划未获批准（或确认超时），本轮不执行。"
            handle.partial_text += note
            await self.emit(handle, {"type": "text", "delta": note})
            plan_text = (plan_text + note).strip()
        if plan_text:
            messages.append({"role": "assistant", "content": plan_text})
            await asyncio.to_thread(_write_history, self.run_dir, messages)
            if decision == "approve":
                def _write_plan_md() -> None:
                    plan_file = self.outputs_abs / "sources" / "chat_plan.md"
                    plan_file.parent.mkdir(parents=True, exist_ok=True)
                    plan_file.write_text(plan_text, encoding="utf-8")

                try:
                    await asyncio.to_thread(_write_plan_md)
                except OSError:
                    pass
        return decision == "approve", plan_text

    async def _invoke_agent(
        self,
        handle: _TurnHandle,
        user_prompt: str,
        *,
        model_now: str,
        system_now: str,
        history_prefix: list[dict],
        pending_cards: deque[str],
    ) -> Any:
        async def _on_tool_start(tool: str, args: dict) -> None:
            cid = f"c{next(self.card_seq)}"
            pending_cards.append(cid)
            await self.emit(handle, {
                "type": "tool_card", "id": cid, "tool": tool,
                "arguments": _jsonable_arguments(args),
                "status": "running", "result_preview": "", "files": [],
            })

        async def _on_tool_use(tool: str, args: dict, result: object) -> None:
            text_out = result if isinstance(result, str) else str(result)
            cid = pending_cards.popleft() if pending_cards else f"c{next(self.card_seq)}"
            status = "error" if text_out.startswith(("Error", "[DENIED")) else "done"
            await self.emit(handle, {
                "type": "tool_card", "id": cid, "tool": tool,
                "arguments": _jsonable_arguments(args),
                "status": status, "result_preview": text_out[:PREVIEW_LIMIT],
                "files": extract_artifact_paths(tool, args, text_out),
            })

        assert self.tools is not None
        llm_client = build_llm_client(model=model_now)
        run_hooks = HookBus()
        tracer = maybe_attach_tracing(run_hooks)
        try:
            return await run_agent(
                prompt=user_prompt,
                system_prompt=system_now,
                llm_client=llm_client,
                tools=self.tools,
                config=RunConfig(
                    auto_continue=False,
                    budget=self.budget,
                    cancel_event=handle.cancel_event,
                    approver=handle.approver,
                    permission_policy=policy_from_env(),
                    session_log=self.store,
                    initial_messages=history_prefix,
                    hooks=run_hooks,
                ),
                on_text=lambda delta: self._on_text(handle, delta),
                on_thought=lambda delta: self._on_thought(handle, delta),
                on_tool_start=_on_tool_start,
                on_tool_use=_on_tool_use,
                steer_queue=handle.steers,
            )
        finally:
            if tracer is not None:
                tracer.close()
            try:
                await llm_client.close()
            except Exception:
                pass

    async def _persist_turn_usage(
        self, *, model_now: str, elapsed_seconds: float, turns_used: int,
    ) -> None:
        if self.platform_store is None or not self.project_id:
            return
        record_fn = getattr(self.platform_store, "record_chat_usage", None)
        if record_fn is None:
            return
        try:
            snap = self.budget.snapshot()
            prev = getattr(self.budget, "_last_persisted_snap", None) or {}
            delta_cost = max(0.0, float(snap.get("cost_usd") or 0.0) - float(prev.get("cost_usd") or 0.0))
            delta_tokens = max(0, int(snap.get("total_tokens") or 0) - int(prev.get("total_tokens") or 0))
            self.budget._last_persisted_snap = {
                "cost_usd": float(snap.get("cost_usd") or 0.0),
                "total_tokens": int(snap.get("total_tokens") or 0),
            }
            await asyncio.to_thread(
                record_fn,
                project_id=str(self.project_id),
                session_id=self.sid,
                cost_usd=delta_cost,
                total_tokens=delta_tokens,
                turns=max(1, turns_used),
                elapsed_seconds=elapsed_seconds,
                model=model_now,
            )
        except Exception:  # noqa: BLE001 - 遥测写库失败绝不阻断对话收尾
            LOG.debug("记录对话用量失败 sid=%s", self.sid, exc_info=True)

    async def _finalize_turn(
        self,
        handle: _TurnHandle,
        *,
        text: str,
        messages: list[dict],
        agent_result: Any,
        failure: BaseException | None,
        plan_denied: bool,
        turn_t0: float,
        model_now: str,
    ) -> None:
        if plan_denied:
            if failure is None:
                failure = asyncio.CancelledError()
            reply, stop_reason = "", "cancelled"
        elif failure is None:
            reply = ((getattr(agent_result, "text_output", "") or "") or handle.partial_text).strip()
            stop_reason = str(getattr(agent_result, "stop_reason", "") or "")
        elif isinstance(failure, asyncio.CancelledError):
            reply, stop_reason = handle.partial_text.strip(), "cancelled"
        else:
            reply, stop_reason = handle.partial_text.strip(), "error"
        turns_used = int(getattr(agent_result, "turns", 0) or 0)
        if stop_reason in {"max_turns", "budget_exceeded"} and not reply:
            reply = (
                f"已达到单轮工具调用上限（{turns_used} 轮）或预算限制，本轮执行已自动停止。"
                "已生成的中间产物保存在产物目录中，你可以继续发送指令让我基于已有文件直接汇总结论。"
            )
            await self.emit(handle, {"type": "text", "delta": reply})
        elif stop_reason == "loop_detected" and not reply:
            reply = (
                f"检测到工具调用陷入重复循环（共执行 {turns_used} 轮），系统已自动中止重复执行。"
                "已检索保存的文献与中间产物保留在产物目录中，你可以直接发送「基于已有 sources 文件汇总并输出综述对比与写作计划」继续完成后续整理。"
            )
            await self.emit(handle, {"type": "text", "delta": reply})
        cancelled = stop_reason == "cancelled" or isinstance(failure, asyncio.CancelledError)
        errored = (failure is not None and not isinstance(failure, asyncio.CancelledError)) or stop_reason == "error"
        status = "cancelled" if cancelled else ("failed" if errored else "complete")
        partial_flag = bool(reply) and (
            cancelled or errored or stop_reason in {"max_turns", "budget_exceeded", "loop_detected"}
        )
        if reply:
            done_entry: dict[str, Any] = {"role": "assistant", "content": reply}
            if partial_flag:
                done_entry["partial"] = True
            messages.append(done_entry)
            await asyncio.to_thread(_write_history, self.run_dir, messages)
        elapsed = time.monotonic() - turn_t0
        LOG.info("回合结束 sid=%s 状态=%s 用时=%.1fs 字数=%d", self.sid, status, elapsed, len(reply))
        await asyncio.to_thread(self.store.finish, status, self.budget.snapshot())
        await self._persist_turn_usage(model_now=model_now, elapsed_seconds=elapsed, turns_used=turns_used)

        if status == "complete":
            candidates = extract_memory_candidates(text, reply)
            if candidates:
                pending = self.rt.setdefault("memory_candidates", {})
                for candidate in candidates:
                    pending[candidate["id"]] = candidate
                await self.emit(handle, {"type": "memory_candidates", "candidates": candidates})
        if errored and failure is not None:
            message = str(failure) + (_NETWORK_HINT if _is_network_error(failure) else "")
            LOG.warning("回合失败 sid=%s 用时=%.1fs：%s", self.sid, elapsed, str(failure)[:300])
            await self.emit(handle, {
                "type": "error", "message": message,
                "traceback": "".join(traceback.format_exception(failure))[-4000:],
            })
        await self.emit(handle, {
            "type": "result", "stop_reason": stop_reason, "turns": turns_used,
        })
        handle.status = status

    async def _run_turn_main(
        self,
        handle: _TurnHandle,
        *,
        text: str,
        attachments: list[dict],
        plan_query: str | None,
        turn_t0: float,
    ) -> None:
        def _init_turn_files() -> list[dict]:
            msgs = _read_history(self.run_dir)
            entry: dict[str, Any] = {"role": "user", "content": text}
            if attachments:
                entry["attachments"] = attachments
            msgs.append(entry)
            _write_history(self.run_dir, msgs)
            self.store.save()
            self.store.log_event("turn_start", {"chars": len(text)})
            return msgs

        messages = await asyncio.to_thread(_init_turn_files)
        user_entry = messages[-1]
        model_now, system_now, history_prefix = await self._build_turn_context(
            text, user_entry, messages,
        )
        LOG.info(
            "回合开始 sid=%s 字数=%d 模型=%s%s",
            self.sid, len(text), model_now, " [plan]" if plan_query is not None else "",
        )
        pending_cards: deque[str] = deque()
        agent_result: Any = None
        failure: BaseException | None = None
        plan_text = ""
        plan_denied = False

        async def _feeder(agent_task: asyncio.Task[Any]) -> None:
            async for frame in usage_ticks(agent_task, self.budget):
                await self.emit(handle, frame)

        try:
            att_block = _attachment_text_block(attachments)
            if plan_query is not None:
                approved, plan_text = await self._run_plan_gate(
                    handle, f"{plan_query}{att_block}",
                    model_now=model_now, system_now=system_now,
                    history_prefix=history_prefix, messages=messages,
                )
                if not approved:
                    plan_denied = True
                else:
                    handle.partial_text = ""
            if not plan_denied:
                model_prompt = f"{text}{att_block}"
                if plan_query is not None and plan_text:
                    model_prompt = (
                        f"{text}{att_block}\n\n[已确认的执行计划]\n{plan_text}\n\n"
                        "请严格按上述计划执行，完成后汇报结果与产物路径。"
                    )
                agent_task = asyncio.ensure_future(
                    self._invoke_agent(
                        handle, model_prompt,
                        model_now=model_now, system_now=system_now,
                        history_prefix=history_prefix, pending_cards=pending_cards,
                    )
                )
                handle.feeder = asyncio.ensure_future(_feeder(agent_task))
                agent_result = await agent_task
        except asyncio.CancelledError:
            failure = asyncio.CancelledError()
        except Exception as exc:
            failure = exc
        finally:
            if handle.feeder is not None and not handle.feeder.done():
                done, _ = await asyncio.wait({handle.feeder}, timeout=0.5)
                if not done:
                    handle.feeder.cancel()
                    try:
                        await handle.feeder
                    except BaseException:
                        pass
            handle.feeder = None

        await self._finalize_turn(
            handle, text=text, messages=messages, agent_result=agent_result,
            failure=failure, plan_denied=plan_denied, turn_t0=turn_t0, model_now=model_now,
        )

    async def start_turn(
        self, text: str, attachments: list[dict], plan_query: str | None = None,
    ) -> None:
        turn_t0 = time.monotonic()
        if _has_active_turn(self.sid, cwd=self.cwd):
            LOG.warning("拒绝并发回合：sid=%s 已有活动回合", self.sid)
            return
        handle = _TurnHandle(cancel_event=asyncio.Event(), budget=self.budget)
        prev_handle = self.rt.get("last")
        if prev_handle is not None:
            handle.seq = prev_handle.seq

        def _push_approval(req: ToolApprovalRequest) -> None:
            ask_id = req.request_id or uuid.uuid4().hex
            handle.ask_state["current"] = ask_id
            asyncio.get_running_loop().create_task(
                self.emit(handle, {
                    "type": "approval_request", "id": ask_id,
                    "tool": req.tool_name, "summary": req.summary(),
                    "agent_id": req.agent_id, "role": req.agent_role,
                })
            )

        handle.approver = QueueApprover(
            handle.approvals,
            timeout=120.0,
            on_request=_push_approval,
            waiters=handle.approval_waiters,
            on_settle=lambda rid: (
                handle.ask_state.__setitem__("current", "")
                if handle.ask_state.get("current") == rid
                else None
            ),
        )

        async def _turn_main_wrapped() -> None:
            try:
                await self._run_turn_main(
                    handle, text=text, attachments=attachments,
                    plan_query=plan_query, turn_t0=turn_t0,
                )
            finally:
                if _ACTIVE.get_scoped(self.ws_key, self.sid) is handle:
                    _ACTIVE.pop_scoped(self.ws_key, self.sid, None)
                tasks_reg = getattr(self.websocket.app.state, "active_tasks", None)
                if isinstance(tasks_reg, dict):
                    reg = tasks_reg.get(f"chat:{self.sid}")
                    if isinstance(reg, dict) and reg.get("task") is handle.task:
                        tasks_reg.pop(f"chat:{self.sid}", None)
                cur = asyncio.current_task()
                if cur is not None:
                    self.tools_tasks.discard(cur)
                await self.close_tools_if_idle()

        handle.task = asyncio.ensure_future(_turn_main_wrapped())
        self.tools_tasks.add(handle.task)
        _ACTIVE.set_scoped(self.ws_key, self.sid, handle)
        self.rt["last"] = handle
        tasks_reg = getattr(self.websocket.app.state, "active_tasks", None)
        if isinstance(tasks_reg, dict):
            tasks_reg[f"chat:{self.sid}"] = {
                "status": "running", "query": text[:100],
                "cancel_event": handle.cancel_event,
                "approvals": handle.approvals, "steers": handle.steers,
                "task": handle.task,
            }
        self.observe(handle)

    async def handle_attach(self, msg: dict) -> None:
        try:
            after = max(0, int(msg.get("after") or 0))
        except (TypeError, ValueError):
            after = 0
        target = (
            _ACTIVE.get_scoped(self.ws_key, self.sid)
            or (_SESSIONS.get_scoped(self.ws_key, self.sid) or {}).get("last")
        )
        if target is None:
            await self.send({"type": "replay_empty"})
            return
        already = target in self.watching
        if not already:
            self.observe(target)
        first_seq = (
            int(target.frames[0].get("seq", 0)) if target.frames else target.seq + 1
        )
        self.post({
            "type": "replay_begin", "last_seq": target.seq,
            "first_seq": first_seq, "status": target.status,
        })
        for frame in list(target.frames):
            if frame.get("seq", 0) > after:
                self.post(frame)
        self.post({
            "type": "replay_end", "status": target.status, "last_seq": target.seq,
        })
        if already:
            LOG.debug("重复 attach 同一回合 sid=%s after=%d", self.sid, after)

    async def handle_command(self, name: str, rest: str, raw: str) -> None:
        if name == "help":
            await self.send({"type": "command", "command": "help", "message": COMMAND_HELP_TEXT, "raw": raw})
        elif name == "budget":
            error = _apply_budget_override(self.budget, rest)
            if error:
                await self.send({"type": "error", "message": error})
            else:
                await self.send({
                    "type": "command", "command": "budget",
                    "message": _budget_limits_summary(self.budget), "raw": raw,
                })
        elif name == "model":
            parts = rest.split()
            if not parts:
                await self.send({"type": "error", "message": "用法：/model <模型名>"})
            else:
                value = parts[0]
                self.rt["model_override"] = value
                self.budget.set_model(value)
                await self.send({
                    "type": "command", "command": "model",
                    "message": f"本会话后续回合将使用模型 {value}。", "raw": raw,
                })
        elif name in ("role", "skill"):
            parts = rest.split()
            if not parts:
                await self.send({"type": "error", "message": f"用法：/{name} <名称>（下一回合生效）"})
            elif name == "skill" and not _is_safe_skill_name(parts[0]):
                await self.send({
                    "type": "error",
                    "message": "无效技能名称：仅允许单个安全目录名（禁止包含 /、\\ 或 ..）。",
                })
            else:
                self.rt.setdefault("pending_context", []).append((name, parts[0]))
                await self.send({
                    "type": "command", "command": name,
                    "message": f"/{name} {parts[0]} 将在下一回合注入系统上下文。", "raw": raw,
                })
        elif name == "rerun":
            try:
                stage, targets, instructions = _parse_rerun_slash(rest)
                outcome = await trigger_session_stage_rerun(
                    self.websocket.app.state, self.cwd, self.sid,
                    start_from_stage=stage, rerun_targets=targets, stage_instructions=instructions,
                )
            except (ValueError, LookupError, RuntimeError) as exc:
                await self.send({"type": "error", "message": str(exc)})
            else:
                ref = outcome.get("task_id") or outcome.get("job_id") or ""
                await self.send({
                    "type": "command", "command": "rerun",
                    "message": f"已触发从阶段 {stage} 重跑（{ref}）。", "raw": raw, **outcome,
                })
        else:
            await self.send({
                "type": "error",
                "message": f"未知命令: /{name}（输入 /help 查看可用命令）",
            })

    async def dispatch(self, msg: dict) -> None:
        action = msg.get("action")
        handle = _ACTIVE.get_scoped(self.ws_key, self.sid)
        if action == "approval":
            if handle is None:
                return
            ask_id = str(msg.get("id") or "")
            if not ask_id:
                return
            was_current = ask_id == handle.ask_state.get("current")
            if was_current:
                handle.ask_state["current"] = ""
            approved = bool(msg.get("approved"))
            waiter = handle.approval_waiters.pop(ask_id, None)
            if waiter is not None and not waiter.done():
                waiter.set_result(approved)
            elif waiter is None and was_current:
                handle.approvals.put_nowait(str(approved).lower())
        elif action == "steer":
            message = str(msg.get("message") or "").strip()
            if not message:
                await self.send({"type": "error", "message": "steer 内容不能为空"})
            elif len(message) > MAX_STEER_LENGTH:
                await self.send({"type": "error", "message": f"steer 过长（最大 {MAX_STEER_LENGTH} 字符）"})
            elif handle is None:
                await self.send({"type": "error", "message": "当前没有运行中的回合"})
            else:
                handle.steers.put_nowait(message)
        elif action == "stop":
            _cancel_turn_handle(handle)
        elif action == "plan_decision":
            if handle is not None:
                pid = str(msg.get("id") or "")
                if pid and pid == handle.ask_state.get("plan", ""):
                    handle.ask_state["plan"] = ""
                    handle.plans.put_nowait("approve" if msg.get("approved") else "deny")
        elif action == "memory_decision":
            candidate_id = str(msg.get("id") or "")
            pending = self.rt.setdefault("memory_candidates", {})
            candidate = pending.pop(candidate_id, None)
            if candidate is not None and msg.get("approved"):
                scope = "user" if msg.get("scope") == "user" else "workspace"
                saved = await asyncio.to_thread(
                    self.memory_store.add, candidate["text"],
                    tag=candidate.get("tag", "fact"), scope=scope,
                )
                await self.send({
                    "type": "memory_candidate_resolved", "id": candidate_id,
                    "saved": True, "memory_id": saved["id"], "scope": scope,
                })
            else:
                await self.send({
                    "type": "memory_candidate_resolved", "id": candidate_id, "saved": False,
                })
        elif action == "command":
            raw = str(msg.get("text") or "").strip()
            if not raw.startswith("/"):
                await self.send({"type": "error", "message": "命令必须以 / 开头"})
            else:
                name, rest = _split_slash(raw)
                await self.handle_command(name, rest, raw)
        elif action == "attach":
            await self.handle_attach(msg)
        else:
            await self.send({"type": "error", "message": f"未知 action: {action}"})

    async def handle_user_message(self, msg: dict) -> None:
        text = str(msg.get("text") or "").strip()
        if not text:
            await self.send({"type": "error", "message": "消息不能为空", "reset_phase": True})
            return
        if len(text) > MAX_USER_LENGTH:
            await self.send({
                "type": "error",
                "message": f"消息过长（最大 {MAX_USER_LENGTH} 字符）",
                "reset_phase": True,
            })
            return
        active = _ACTIVE.get_scoped(self.ws_key, self.sid)
        if active is not None and not (active.task is not None and active.task.done()):
            active.steers.put_nowait(text[:MAX_STEER_LENGTH])
            return
        atts_meta, att_err = _prepare_attachments(self.cwd, self.sid, msg.get("attachments"))
        if att_err:
            await self.send({"type": "error", "message": att_err, "reset_phase": True})
            return
        if text.startswith("/"):
            name, rest = _split_slash(text)
            if name == "plan":
                if not rest:
                    await self.send({
                        "type": "error",
                        "message": "用法：/plan <请求内容>——助手先给出计划，确认后再执行",
                        "reset_phase": True,
                    })
                else:
                    await self.start_turn(text, atts_meta, plan_query=rest)
            else:
                await self.handle_command(name, rest, text)
            return
        await self.start_turn(text, atts_meta)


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
            if (conn.ws_key, candidate) in _DELETING_SESSIONS:
                await conn.send({"type": "error", "message": "会话正在删除中，请稍后重试"})
                await conn.drain()
                await websocket.close(code=4002, reason="会话正在删除中")
                return
        try:
            run_dir, store, outputs_abs = await asyncio.to_thread(
                _prepare_ws_session_sync, conn.cwd, session,
            )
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

        previous = _register_connection(conn.sid, websocket, sink_fn, cwd=conn.cwd)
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
        if is_dynamic_workflow_enabled():
            from ..tools.workflow_tool import build_workflow_extension
            from ..workflows.primitives import WorkflowContext

            def _workflow_ctx_factory() -> WorkflowContext:
                active_handle = _ACTIVE.get_scoped(conn.ws_key, conn.sid)
                active_model = conn.rt.get("model_override") or resolve_model(None)
                return WorkflowContext(
                    work_dir=conn.cwd,
                    output_dir=conn.outputs_abs,
                    model=active_model,
                    budget=conn.budget,
                    cancel_event=active_handle.cancel_event if active_handle else None,
                    approver=active_handle.approver if active_handle else None,
                    steer_queue=active_handle.steers if active_handle else None,
                    source_store=getattr(websocket.app.state, "source_store", None),
                    platform_store=conn.platform_store,
                    artifact_store=conn.platform_store,
                    analysis_project_id=conn.project_id,
                    artifact_session=conn.sid,
                    enable_mcp=True,
                    enable_research_os=True,
                    event_sink=(
                        (lambda ev: conn.emit(active_handle, {"type": "workflow_event", "event": ev}))
                        if active_handle is not None
                        else None
                    ),
                )

            conn.tools.register_extension(build_workflow_extension(_workflow_ctx_factory))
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
        LOG.warning("会话连接异常 sid=%s：%s", conn.sid, str(exc)[:300])
        try:
            await websocket.send_json({"type": "error", "message": str(exc)})
        except Exception:
            pass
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
