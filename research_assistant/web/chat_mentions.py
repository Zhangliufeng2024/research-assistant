"""Chat session skills/mentions context resolution and derived task brief/promote/rerun routes.

从 ``research_assistant/web/chat.py`` 拆分（Phase 5 模块化）。
"""

from __future__ import annotations

import asyncio
import logging
import re
import sys
from pathlib import Path
from typing import Any, TypeVar, cast

from fastapi import APIRouter, HTTPException, Request

from ..api import generate_paper
from ..config import resolve_model
from ..core import get_api_key, safe_resolve
from ..pipeline.artifacts import normalize_pipeline_stage
from ..runtime.stage_rerun import (
    find_latest_session_paper_task,
    parse_rerun_options,
    start_paper_stage_rerun,
)
from ..session.store import load_run_state as _load_run_state
from ..workflows.registry import get_workflow_registry
from .chat_protocol import (
    EARLY_CONTEXT_COMPRESS_SYSTEM_PROMPT,
    MAX_USER_LENGTH,
    _fence_data_files,
    build_chat_context_excerpt,
    collect_session_artifacts_preview,
    detect_session_plan,
    fallback_idea_brief,
    idea_brief_system_prompt,
    idea_plan_supplement_system_prompt,
    parse_brief_json,
    parse_plan_supplement_json,
)
from .chat_state import (
    _cwd_of,
    _is_tombstoned,
    _read_history,
    _resolve_session_dir,
)

router = APIRouter()
LOG = logging.getLogger("ra.web.chat")

_T = TypeVar("_T")

_SKILL_MAX_CHARS = 8000
PROMOTE_CONTEXT_MESSAGES = 20
PROMOTE_CONTEXT_CHARS = 6000
BRIEF_LLM_TIMEOUT_S = 20

_SOURCE_MENTION_RE = re.compile(r"@\[source:([^\]]+)\]")
_SOURCE_PAGE_SUFFIX_RE = re.compile(r"^(?P<target>.+?)\s*#p(?P<page>\d+)$", re.IGNORECASE)
_CLAIM_MENTION_RE = re.compile(r"@\[claim:([^\]]+)\]")

_ORIG_GENERATE_PAPER = generate_paper


def _chat_override(name: str, current: _T, original: _T | None = None) -> _T:
    """Resolve monkeypatches applied to ``research_assistant.web.chat`` for backward compat."""
    chat_mod = sys.modules.get("research_assistant.web.chat")
    if chat_mod is not None:
        patched = getattr(chat_mod, name, None)
        if patched is not None and (original is None or patched is not original):
            return cast(_T, patched)
    return current


def _platform_of(request: Request) -> tuple[Any, Any]:
    """platform_store + project_id（无库降级 None，与 routes.py 口径一致）。"""
    store = getattr(request.app.state, "platform_store", None)
    project = getattr(request.app.state, "project", None) or {}
    return store, project.get("id")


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
            page_match = _SOURCE_PAGE_SUFFIX_RE.match(ref)
            target_page: int | None = None
            lookup_ref = ref
            if page_match:
                candidate_ref = page_match.group("target").strip()
                parsed_page = int(page_match.group("page"))
                if candidate_ref:
                    lookup_ref = candidate_ref
                    if parsed_page >= 1:
                        target_page = parsed_page

            def _find_source(query_ref: str) -> dict[str, Any] | None:
                found = source_store.get_source(query_ref)
                if found is not None:
                    return found
                q_low = query_ref.lower()
                found = next(
                    (s for s in all_sources if str(s.get("name") or "") == query_ref),
                    None,
                )
                if found is None:
                    found = next(
                        (s for s in all_sources if q_low in str(s.get("name") or "").lower()),
                        None,
                    )
                return found

            src = _find_source(lookup_ref)
            if src is None and lookup_ref != ref:
                src = _find_source(ref)
                if src is not None:
                    target_page = None
            if src is None:
                continue
            src_id = str(src["id"])
            src_name = str(src.get("name") or lookup_ref)

            def _search_for_source(q: str, target_source_id: str = src_id) -> list[dict[str, Any]]:
                if not q.strip():
                    return []
                raw_hits = source_store.search(q, limit=20)
                return [
                    h
                    for h in raw_hits
                    if str((h.get("anchor") or {}).get("source_id") or "") == target_source_id
                ][:3]

            hits: list[dict[str, Any]] = []
            if target_page is not None and hasattr(source_store, "get_source_page"):
                try:
                    page_data = source_store.get_source_page(
                        src_id, target_page, workspace_root=cwd,
                    )
                    if isinstance(page_data, dict) and page_data.get("text"):
                        hits.append({
                            "anchor": {
                                "source_id": src_id,
                                "page": page_data.get("page") or target_page,
                            },
                            "snippet": str(page_data.get("text") or ""),
                            "_explicit_page": True,
                        })
                except Exception:  # noqa: BLE001
                    pass

            if hits:
                if clean_query:
                    extra_hits = [
                        h
                        for h in _search_for_source(clean_query)
                        if (h.get("anchor") or {}).get("page") != target_page
                    ][:2]
                    hits.extend(extra_hits)
            else:
                hits = _search_for_source(clean_query or src_name)
                if not hits and clean_query:
                    hits = _search_for_source(src_name)
                if not hits:
                    hits = _search_for_source("the a of in")
                if not hits and hasattr(source_store, "get_source_page"):
                    try:
                        page_data = source_store.get_source_page(
                            src_id, target_page or 1, workspace_root=cwd,
                        )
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
            ref_stem = Path(src_name).stem.lower().strip()
            norm_stem = re.sub(r"[^\w\u4e00-\u9fff]+", " ", ref_stem).strip()
            norm_src = re.sub(r"[^\w\u4e00-\u9fff]+", " ", src_name.lower()).strip()
            stem_tokens = set(norm_stem.split())
            for entry in bib_entries:
                e_key = str(getattr(entry, "key", "") or "").strip()
                e_title = str(getattr(entry, "title", "") or "").strip()
                e_src_id = str(getattr(entry, "source_id", "") or "").strip()
                e_key_low = e_key.lower()
                norm_title = re.sub(r"[^\w\u4e00-\u9fff]+", " ", e_title.lower()).strip()
                title_tokens = set(norm_title.split())

                matched = bool(
                    (e_src_id and e_src_id == src_id)
                    or (e_key_low and e_key_low in (ref_stem, src_name.lower().strip()))
                    or (
                        len(norm_title) >= 12
                        and norm_title in (norm_stem, norm_src)
                    )
                )
                if not matched and len(norm_stem) >= 12 and len(norm_title) >= 12 and stem_tokens and title_tokens:
                    jaccard = len(stem_tokens & title_tokens) / len(stem_tokens | title_tokens)
                    matched = jaccard >= 0.8
                if matched:
                    title = e_title or title
                    doi = str(getattr(entry, "doi", "") or "")
                    bib_key = e_key
                    break

            for hit in hits:
                hit_text = str(hit.get("snippet") or hit.get("text") or "")
                if not doi:
                    doi_m = re.search(
                        r"(?:DOI|doi)\s*[:：]\s*[`*'\"\(]*(10\.\d{4,9}/[^\s\]\)\}\"'<>,;，。；：（）【】]+)",
                        hit_text,
                    )
                    if doi_m:
                        doi = doi_m.group(1).strip("`*'\".,;:)】）]} ")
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
                    limit = 1200 if hit.get("_explicit_page") else 400
                    excerpt = " ".join(str(hit.get("snippet") or hit.get("text") or "").split())[:limit]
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


@router.post("/chat/sessions/{session_id}/brief")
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


@router.get("/chat/sessions/{session_id}/tasks")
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


@router.post("/chat/sessions/{session_id}/promote")
async def promote_session_to_task(session_id: str, request: Request):
    """R17：把当前对话转为后台任务（对话→任务互链的核心入口）。"""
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
    if workflow_id != "single":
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
    gen_fn = _chat_override("generate_paper", generate_paper, _ORIG_GENERATE_PAPER)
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
            generate_fn=gen_fn,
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


@router.post("/chat/sessions/{session_id}/rerun")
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

    rerun_fn = _chat_override("trigger_session_stage_rerun", trigger_session_stage_rerun)
    try:
        return await rerun_fn(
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
