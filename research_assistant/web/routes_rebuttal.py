"""REST API sub-router for Rebuttal matrix and workspace overview.

从 ``research_assistant/web/routes.py`` 拆分（Phase 5 模块化）。
"""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
import uuid
import zipfile
import zlib
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from ..core import safe_resolve
from ..tools.file_ops import _read_text_preserving
from .chat_protocol import _safe_upload_name
from .routes_export import _project_root
from .routes_papers import _content_disposition
from .routes_reviews import _json_dict, _research_store

router = APIRouter()

DOCX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

#: 审稿意见文件上传上限（20MB）与允许的扩展名。
MAX_REBUTTAL_UPLOAD_BYTES = 20 * 1024 * 1024
_REVIEW_FILE_EXTENSIONS = frozenset({".docx", ".pdf", ".txt", ".md"})
_UPLOAD_CHUNK_BYTES = 64 * 1024

#: .docx 本质为 ZIP：解析前流式校验解压后总量 / 单条目大小 / 条目数，防 zip 炸弹。
MAX_REBUTTAL_DOCX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_REBUTTAL_DOCX_SINGLE_ENTRY_BYTES = 20 * 1024 * 1024
MAX_REBUTTAL_DOCX_ENTRIES = 2000
MAX_REBUTTAL_TEXT_CHARS = 2_000_000


@router.get("/research/overview", summary="[internal] 工作区只读统一视图")
async def research_overview(request: Request, response: Response):
    """只读统一视图：工作区级快照（会话/任务/产物/审稿返修计数/事件）。

    [internal] 冻结接口（V2 阶段 4-2）：前端暂无消费者；响应头 ``X-RA-API-Status: internal``。
    """
    response.headers["X-RA-API-Status"] = "internal"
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


# ---------------------------------------------------------------------------
# 审稿意见文件导入（.docx / .pdf / .txt / .md）
# ---------------------------------------------------------------------------

_REVIEWER_HEADER_RE = re.compile(
    r"^\s*(?:"
    r"(?:reviewer|referee|审稿人|评审人|评审专家)\s*[#：:\-]*\s*([0-9]+|[A-Za-z](?![A-Za-z]))"
    r"|R\s*([0-9]+)"
    r"|(associate\s+editor|editor|ae)"
    r")(?=$|[\s:：\-#.、)）])",
    re.IGNORECASE,
)
_SEVERITY_HEADER_RE = re.compile(
    r"^\s*(?:[#*\-\d.)、]+\s*)?(?:[\[\(（【]\s*)?(major|minor|主要|次要|重大)\s*(?:[\]\)）】])?"
    r"(?:\s*(?:comments?|issues?|concerns?|points?|revisions?|criticism|问题|意见|修改|关切|建议))?"
    r"\s*[:：]?\s*$",
    re.IGNORECASE,
)
_SEVERITY_PREFIX_RE = re.compile(
    r"^\s*(?:[\[\(（【]\s*)?(major|minor|主要|次要|重大)\s*(?:[\]\)）】])?"
    r"(?:\s*(?:comments?|issues?|concerns?))?\s*[:：]\s*(.+)$",
    re.IGNORECASE,
)
_SEVERITY_TAG_RE = re.compile(
    r"^\s*[\[\(（【]\s*(major|minor|主要|次要|重大)\s*[\]\)）】]\s*[:：]?\s*(.+)$",
    re.IGNORECASE,
)
_ITEM_RE = re.compile(
    r"^\s*(?:"
    r"\d{1,3}\s*[.)、]\s*"
    r"|[(（]\s*\d{1,3}\s*[)）]\s*"
    r"|\[\s*\d{1,3}\s*\]\s*"
    r"|(?:comment|point|issue|意见|问题)\s*#?\s*\d{1,3}\s*[:：.)、]\s*"
    r")(?P<body>.*)$",
    re.IGNORECASE,
)
_BULLET_RE = re.compile(r"^\s*(?:[-*](?:\s+|$)|•\s*|·\s*)(?P<body>.*)$")
_PREAMBLE_NOISE_RE = re.compile(
    r"^(?:dear\b.*|response to reviewers?.*|rebuttal.*|cover letter.*|"
    r"thanks?\b.*|thank you\b.*|sincerely\b.*|best regards\b.*|regards\b.*|"
    r"回复信.*|尊敬的.*|审稿回复.*|此致.*|谢谢.*)$",
    re.IGNORECASE,
)
_CONTENT_CHAR_RE = re.compile(r"[0-9A-Za-z一-鿿]")


def _severity_from_word(word: str) -> str:
    return "Minor" if word.strip().lower() in {"minor", "次要"} else "Major"


def _header_candidate(stripped: str) -> str:
    candidate = stripped.lstrip("#").strip()
    if len(candidate) >= 4 and candidate.startswith("**") and candidate.endswith("**"):
        candidate = candidate[2:-2].strip()
    return candidate


def _match_reviewer_header(line: str) -> tuple[str, str] | None:
    match = _REVIEWER_HEADER_RE.match(line)
    if match is None:
        return None
    ident = (match.group(1) or match.group(2) or "").upper()
    if ident:
        reviewer = f"R{ident}"
    else:
        reviewer = "AE"
    rest = line[match.end():].strip().lstrip(":：-—#.、)） ").strip()
    return reviewer, rest


def _match_severity_header(line: str) -> str | None:
    match = _SEVERITY_HEADER_RE.match(line)
    if match is None:
        return None
    return _severity_from_word(match.group(1))


def _extract_leading_severity(text: str) -> tuple[str | None, str]:
    header = _match_severity_header(text)
    if header is not None:
        return header, ""
    for pattern in (_SEVERITY_PREFIX_RE, _SEVERITY_TAG_RE):
        match = pattern.match(text)
        if match is not None:
            return _severity_from_word(match.group(1)), match.group(2).strip()
    return None, text


def _match_item(line: str) -> str | None:
    match = _ITEM_RE.match(line)
    if match is not None:
        return match.group("body").strip()
    bullet = _BULLET_RE.match(line)
    if bullet is not None:
        return bullet.group("body").strip()
    return None


def _has_content(text: str) -> bool:
    return bool(_CONTENT_CHAR_RE.search(text or ""))


def _is_preamble_noise(line: str) -> bool:
    return bool(_PREAMBLE_NOISE_RE.match(line.strip()))


def _fallback_paragraph_entries(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """当文本没有编号/项目符号时，按空行分块提取审稿意见。"""
    entries: list[dict[str, Any]] = []
    warnings: list[str] = []
    reviewer, severity = "R1", "Major"
    blocks = [block for block in re.split(r"\n\s*\n+", text) if block.strip()]
    line_cursor = 1
    for block in blocks:
        lines = [line.strip() for line in block.split("\n") if line.strip()]
        if lines and all(_is_preamble_noise(line) for line in lines):
            line_cursor += block.count("\n") + 2
            continue
        body_lines: list[str] = []
        for line in lines:
            candidate = _header_candidate(line)
            rev = _match_reviewer_header(candidate)
            if rev is not None:
                reviewer, rest = rev
                severity = "Major"
                if rest:
                    sev, remainder = _extract_leading_severity(rest)
                    if sev is not None:
                        severity = sev
                    if remainder:
                        body_lines.append(remainder)
                continue
            sev_only = _match_severity_header(candidate)
            if sev_only is not None:
                severity = sev_only
                continue
            item_body = _match_item(candidate)
            if item_body is not None:
                if _has_content(item_body):
                    body_lines.append(item_body)
                else:
                    warnings.append(f"第 {line_cursor} 行：条目标记后缺少内容，已跳过")
                continue
            body_lines.append(line)
        body = "\n".join(body_lines).strip()
        if body:
            if len(body) < 5:
                warnings.append(
                    f"第 {line_cursor} 行附近：文本片段过短，无法识别为审稿意见（{body[:60]}）"
                )
            else:
                entries.append({
                    "reviewer": reviewer,
                    "severity": severity,
                    "comment": body,
                    "line": line_cursor,
                })
        line_cursor += block.count("\n") + 2
    return entries, warnings


def parse_review_entries(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """把审稿意见文本解析为 Rebuttal 矩阵条目；无法识别的文本进入 warnings 而非静默丢弃。"""
    entries: list[dict[str, Any]] = []
    warnings: list[str] = []
    reviewer, severity = "R1", "Major"
    current: dict[str, Any] | None = None
    preamble: list[tuple[int, str]] = []
    seen_reviewer_header = False

    def start_item(body: str, line_no: int) -> None:
        nonlocal current, severity
        leading_sev, remainder = _extract_leading_severity(body)
        if leading_sev is not None:
            severity = leading_sev
        current = {
            "reviewer": reviewer,
            "severity": severity,
            "lines": [remainder] if remainder else [],
            "start_line": line_no,
        }

    def flush() -> None:
        nonlocal current
        if current is None:
            return
        body = "\n".join(line for line in current["lines"] if line).strip()
        if body:
            entries.append({
                "reviewer": current["reviewer"],
                "severity": current["severity"],
                "comment": body,
                "line": current["start_line"],
            })
        else:
            warnings.append(f"第 {current['start_line']} 行：审稿意见条目内容为空，已跳过")
        current = None

    for line_no, raw_line in enumerate(text.split("\n"), 1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        candidate = _header_candidate(stripped)
        rev = _match_reviewer_header(candidate)
        if rev is not None:
            flush()
            seen_reviewer_header = True
            reviewer, rest = rev
            severity = "Major"
            if rest:
                sev, remainder = _extract_leading_severity(rest)
                if sev is not None:
                    severity = sev
                if remainder:
                    start_item(remainder, line_no)
            continue
        sev_only = _match_severity_header(candidate)
        if sev_only is not None:
            flush()
            severity = sev_only
            continue
        item_body = _match_item(candidate)
        if item_body is not None:
            flush()
            if not _has_content(item_body):
                warnings.append(f"第 {line_no} 行：条目标记后缺少内容，已跳过")
                continue
            start_item(item_body, line_no)
            continue
        if _is_preamble_noise(stripped):
            continue
        if current is not None:
            current["lines"].append(stripped)
        elif seen_reviewer_header:
            start_item(stripped, line_no)
        else:
            preamble.append((line_no, stripped))
    flush()

    if not entries:
        fallback_entries, fallback_warnings = _fallback_paragraph_entries(text)
        entries.extend(fallback_entries)
        warnings.extend(fallback_warnings)
    else:
        for line_no, snippet in preamble:
            if _is_preamble_noise(snippet):
                continue
            warnings.append(
                f"第 {line_no} 行：未能归入任何审稿条目的文本（{snippet[:80]}）"
            )
    return entries, warnings


def _format_size_limit(limit: int) -> str:
    if limit >= 1024 * 1024 and limit % (1024 * 1024) == 0:
        return f"{limit // (1024 * 1024)}MB"
    if limit >= 1024 and limit % 1024 == 0:
        return f"{limit // 1024}KB"
    return f"{limit} 字节"


async def _stream_upload_to_dest(upload: Any, dest: Path, *, max_bytes: int | None = None) -> int:
    """流式写入上传文件到 *dest*，超过大小上限立即中止并清理临时文件。"""
    limit = MAX_REBUTTAL_UPLOAD_BYTES if max_bytes is None else max_bytes
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    total = 0
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=dest.parent,
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
            while True:
                chunk = await upload.read(_UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise HTTPException(
                        status_code=413,
                        detail=f"文件过大（>{_format_size_limit(limit)}）",
                    )
                await asyncio.to_thread(tmp_file.write, chunk)
        await asyncio.to_thread(os.replace, tmp_path, dest)
        tmp_path = None
        return total
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _validate_docx_archive(path: Path) -> None:
    """流式校验 .docx（ZIP）结构、条目数与解压后大小，拦截 zip 炸弹与损坏文件。"""
    max_total = int(MAX_REBUTTAL_DOCX_UNCOMPRESSED_BYTES)
    max_single = int(MAX_REBUTTAL_DOCX_SINGLE_ENTRY_BYTES)
    try:
        with zipfile.ZipFile(path, "r") as archive:
            infos = archive.infolist()
            if len(infos) > MAX_REBUTTAL_DOCX_ENTRIES:
                raise HTTPException(status_code=413, detail=".docx 内部条目过多，已拒绝解析")
            names = {info.filename.replace("\\", "/") for info in infos}
            if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                raise HTTPException(status_code=422, detail="不是有效的 .docx 文件")
            total = 0
            for info in infos:
                if info.is_dir():
                    continue
                if info.file_size > max_single:
                    raise HTTPException(
                        status_code=413,
                        detail=".docx 内单个文件解压后超过上限（疑似压缩包炸弹），已拒绝解析",
                    )
                with archive.open(info, "r") as source:
                    entry_size = 0
                    while True:
                        chunk = source.read(_UPLOAD_CHUNK_BYTES)
                        if not chunk:
                            break
                        entry_size += len(chunk)
                        if entry_size > max_single:
                            raise HTTPException(
                                status_code=413,
                                detail=".docx 内单个文件解压后超过上限（疑似压缩包炸弹），已拒绝解析",
                            )
                        total += len(chunk)
                        if total > max_total:
                            raise HTTPException(
                                status_code=413,
                                detail=".docx 解压后总量超过上限（疑似压缩包炸弹），已拒绝解析",
                            )
    except HTTPException:
        raise
    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        RuntimeError,
        OSError,
        EOFError,
        ValueError,
        NotImplementedError,
        zlib.error,
    ) as exc:
        raise HTTPException(status_code=422, detail=".docx 文件损坏或无法解析") from exc


def _extract_review_text(path: Path) -> str:
    """从 .docx / .pdf / .txt / .md 中提取审稿意见纯文本（在线程池调用）。"""
    suffix = path.suffix.lower()
    if suffix in {".txt", ".md"}:
        try:
            text, _encoding, _raw = _read_text_preserving(path)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="文本文件编码无法识别（需为 UTF-8 或 GB18030）") from exc
        except OSError as exc:
            raise HTTPException(status_code=422, detail="读取审稿意见文件失败") from exc
    elif suffix == ".docx":
        _validate_docx_archive(path)
        try:
            from ..context.sources import SourceStore

            units = SourceStore._extract_docx(path)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 - 第三方解析异常统一转为 422
            raise HTTPException(status_code=422, detail=f".docx 解析失败：{exc}") from exc
        text = "\n".join(unit_text for _page, unit_text in units)
    elif suffix == ".pdf":
        try:
            from ..context.sources import SourceStore

            units = SourceStore._extract_pdf(path)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 - 第三方解析异常统一转为 422
            raise HTTPException(status_code=422, detail=f"PDF 解析失败：{exc}") from exc
        text = "\n\n".join(unit_text for _page, unit_text in units)
    else:
        raise HTTPException(
            status_code=415,
            detail=f"不支持的文件类型 {suffix or '（无扩展名）'}（仅支持 .docx / .pdf / .txt / .md）",
        )
    if "\x00" in text:
        raise HTTPException(status_code=422, detail="文件包含无法识别的二进制内容")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if len(text) > MAX_REBUTTAL_TEXT_CHARS:
        raise HTTPException(
            status_code=413,
            detail=f"解析文本超过上限（>{MAX_REBUTTAL_TEXT_CHARS} 字符），请拆分后再导入",
        )
    if not text.strip():
        raise HTTPException(
            status_code=422,
            detail="未能从文件中提取到文本内容（可能为空文件或扫描版 PDF）",
        )
    return text


def _collect_uploads(form: Any) -> list[tuple[str, Any]]:
    items = form.multi_items() if hasattr(form, "multi_items") else list(form.items())
    return [
        (str(key), value)
        for key, value in items
        if hasattr(value, "filename") and hasattr(value, "read")
    ]


def _summarize_core_concern(comment: str, limit: int = 200) -> str:
    """提取审稿意见的核心关切摘要（首段规范化文本，限长）。"""
    text = " ".join(str(comment or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


@router.post("/research/rebuttal/import")
async def import_research_rebuttal_file(request: Request):
    """上传审稿意见文件（.docx/.pdf/.txt/.md），解析并批量写入 Rebuttal 矩阵。"""
    store, project_id = _research_store(request)
    content_type = request.headers.get("content-type", "")
    if "multipart/form-data" not in content_type:
        raise HTTPException(
            status_code=415,
            detail="请通过 multipart/form-data 上传审稿意见文件（.docx/.pdf/.txt/.md）",
        )
    form = await request.form()
    uploads = _collect_uploads(form)
    if not uploads:
        raise HTTPException(status_code=422, detail="未上传审稿意见文件（字段名 file）")
    upload = next(
        (value for key, value in uploads if key in {"file", "files", "upload"}),
        uploads[0][1],
    )
    raw_filename = str(getattr(upload, "filename", "") or "")
    suffix = Path(raw_filename).suffix.lower()
    if suffix not in _REVIEW_FILE_EXTENSIONS:
        raise HTTPException(
            status_code=415,
            detail=f"不支持的文件类型 {suffix or '（无扩展名）'}（仅支持 .docx / .pdf / .txt / .md）",
        )
    safe_name = _safe_upload_name(raw_filename or f"reviews{suffix}")
    root = _project_root(request)
    uploads_dir = root / "reviews" / "uploads"
    await asyncio.to_thread(uploads_dir.mkdir, parents=True, exist_ok=True)
    dest = safe_resolve(uploads_dir / f"{uuid.uuid4().hex}_{safe_name}", uploads_dir)
    try:
        await _stream_upload_to_dest(upload, dest)
        text = await asyncio.to_thread(_extract_review_text, dest)
        parsed_entries, warnings = await asyncio.to_thread(parse_review_entries, text)
        if not parsed_entries:
            detail = "未能从文件中识别出审稿意见条目"
            if warnings:
                detail = f"{detail}：{warnings[0][:200]}"
            raise HTTPException(status_code=422, detail=detail)
        batch_id = uuid.uuid4().hex
        payload = [
            {
                "reviewer": entry["reviewer"],
                "severity": entry["severity"],
                "status": "open",
                "comment": entry["comment"],
                "change_summary": "",
                "response": "",
                "metadata": {
                    "source_file": safe_name,
                    "source_line": entry.get("line", 0),
                    "import_batch": batch_id,
                    "core_concern": _summarize_core_concern(entry["comment"]),
                },
            }
            for entry in parsed_entries
        ]
        created = await asyncio.to_thread(
            store.create_rebuttal_comments_batch,
            project_id=project_id,
            comments=payload,
        )
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    rel_path = dest.relative_to(root).as_posix()
    counts = {
        "total": len(created),
        "major": sum(1 for item in created if item.get("severity") == "Major"),
        "minor": sum(1 for item in created if item.get("severity") == "Minor"),
    }
    return {
        "ok": True,
        "file": safe_name,
        "path": rel_path,
        "imported": len(created),
        "entries": created,
        "warnings": warnings,
        "counts": counts,
    }


@router.get("/research/rebuttal/response-letter.docx")
async def export_research_rebuttal_letter(
    request: Request,
    manuscript_title: str = "",
    journal: str = "",
):
    """基于 Rebuttal 矩阵生成原生 Word 回复信 Response_Letter.docx。"""
    store, project_id = _research_store(request)
    rebuttals = await asyncio.to_thread(store.list_rebuttal_comments, project_id, limit=1000)
    if not rebuttals:
        raise HTTPException(status_code=404, detail="Rebuttal 矩阵为空，无法导出 Response_Letter.docx")

    def _build() -> bytes:
        from ..docgen.rebuttal_letter import export_response_letter_docx

        with tempfile.TemporaryDirectory(prefix="ra_response_letter_") as tmpdir:
            out_path = Path(tmpdir) / "Response_Letter.docx"
            export_response_letter_docx(
                rebuttals,
                out_path,
                manuscript_title=manuscript_title,
                journal=journal,
            )
            return out_path.read_bytes()

    try:
        data = await asyncio.to_thread(_build)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"生成 Response_Letter.docx 失败：{exc}") from exc
    return Response(
        content=data,
        media_type=DOCX_MEDIA_TYPE,
        headers={"Content-Disposition": _content_disposition("attachment", "Response_Letter.docx")},
    )


@router.post("/research/rebuttal/redline")
async def export_research_rebuttal_redline(request: Request):
    """原稿 .docx vs 修订稿 .docx 对比，导出带原生 w:ins/w:del 的 *_修订版.docx。"""
    content_type = request.headers.get("content-type", "")
    if "multipart/form-data" not in content_type:
        raise HTTPException(
            status_code=415,
            detail="请通过 multipart/form-data 同时上传原稿与修订稿两个 .docx 文件",
        )
    form = await request.form()
    uploads = dict(_collect_uploads(form))
    old_upload = (
        uploads.get("original")
        or uploads.get("old")
        or uploads.get("before")
        or uploads.get("base")
    )
    new_upload = (
        uploads.get("revised")
        or uploads.get("new")
        or uploads.get("after")
        or uploads.get("revision")
    )
    if old_upload is None or new_upload is None:
        raise HTTPException(
            status_code=422,
            detail="必须同时提供原稿（original）与修订稿（revised）两个 .docx 文件，不支持单文件自动修订",
        )
    for label, upload in (("原稿", old_upload), ("修订稿", new_upload)):
        suffix = Path(str(getattr(upload, "filename", "") or "")).suffix.lower()
        if suffix != ".docx":
            raise HTTPException(
                status_code=415,
                detail=f"{label}必须是 .docx 文件（收到 {suffix or '无扩展名'}）",
            )
    original_name = _safe_upload_name(str(getattr(old_upload, "filename", "") or "original.docx"))
    stem = Path(original_name).stem or "document"

    with tempfile.TemporaryDirectory(prefix="ra_rebuttal_redline_") as tmpdir:
        tmp_dir = Path(tmpdir)
        old_path = tmp_dir / "original.docx"
        new_path = tmp_dir / "revised.docx"
        out_path = tmp_dir / "redline.docx"
        await _stream_upload_to_dest(old_upload, old_path)
        await _stream_upload_to_dest(new_upload, new_path)
        await asyncio.to_thread(_validate_docx_archive, old_path)
        await asyncio.to_thread(_validate_docx_archive, new_path)

        def _build() -> bytes:
            from ..docgen.docx_diff import export_tracked_changes_docx

            export_tracked_changes_docx(old_path, new_path, out_path)
            return out_path.read_bytes()

        try:
            data = await asyncio.to_thread(_build)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=422, detail=f"生成 Word 修订版失败：{exc}") from exc

    return Response(
        content=data,
        media_type=DOCX_MEDIA_TYPE,
        headers={
            "Content-Disposition": _content_disposition("attachment", f"{stem}_修订版.docx")
        },
    )
