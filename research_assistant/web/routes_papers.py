"""REST API sub-router for paper runs, listing, detail, events, export, and file serving."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import mimetypes
import shutil
import sys
import zipfile
from pathlib import Path
from typing import TypeVar, cast
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response

from ..core import safe_resolve
from ..session.store import load_run_state as _load_run_state
from ..utils import (
    count_citations_in_bib,
    count_words_in_docx,
    count_words_in_tex,
    extract_title_from_docx,
    extract_title_from_tex,
    find_existing_papers,
    scan_paper_directory,
)

router = APIRouter()

LOG = logging.getLogger(__name__)

_T = TypeVar("_T")

#: B2: events tail-read bounds (first-load default / hard cap).
DEFAULT_TAIL_EVENTS = 500
MAX_TAIL_EVENTS = 2000

#: B6: internal directories excluded from the export zip.
_EXPORT_SKIP_DIRS = {"__pycache__", ".ra", ".git", "node_modules"}

_EXPORT_SENSITIVE_PREFIXES = (
    ".env",
    ".ssh",
    ".aws",
    ".gnupg",
    ".kube",
    ".docker",
    ".npmrc",
    ".netrc",
    ".pypirc",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
)
_EXPORT_SENSITIVE_SUFFIXES = frozenset({".pem", ".key", ".p12", ".pfx"})


def _routes_override(name: str, current: _T, original: _T) -> _T:
    """Resolve monkeypatches applied to ``research_assistant.web.routes`` for backward compat."""
    routes_mod = sys.modules.get("research_assistant.web.routes")
    if routes_mod is not None:
        patched = getattr(routes_mod, name, None)
        if patched is not None and patched is not original:
            return cast(_T, patched)
    return current


def _content_disposition(disposition: str, filename: str) -> str:
    """Build RFC 5987 Content-Disposition header safe for Unicode filenames and header injection."""
    clean = filename.replace("\r", "").replace("\n", "").replace("\x00", "").strip() or "download"
    ascii_chars = [
        ch if (32 <= ord(ch) < 127 and ch not in {'"', "\\", ";", "/"}) else "_"
        for ch in clean
    ]
    ascii_fallback = "".join(ascii_chars).strip()
    if not ascii_fallback or not ascii_fallback.strip("_."):
        suffix = Path(clean).suffix
        safe_suffix = (
            suffix
            if suffix and all(32 <= ord(c) < 127 and c not in {'"', "\\", ";", "/"} for c in suffix)
            else ""
        )
        ascii_fallback = f"download{safe_suffix}"
    if ascii_fallback == clean:
        # 纯 ASCII 文件名无需 RFC 5987 扩展，保持与旧契约（及既有单测）一致。
        return f'{disposition}; filename="{ascii_fallback}"'
    encoded = quote(clean, safe="")
    return f'{disposition}; filename="{ascii_fallback}"; filename*=UTF-8\'\'{encoded}'


def _is_sensitive_export_path(rel: Path) -> bool:
    """Return True if *rel* is a hidden, dotenv, private key, or credential path."""
    for part in rel.parts:
        low = part.lower()
        if part.startswith(".") or low.startswith(_EXPORT_SENSITIVE_PREFIXES):
            return True
    name_low = rel.name.lower()
    if name_low == ".env" or name_low.startswith(".env."):
        return True
    if rel.suffix.lower() in _EXPORT_SENSITIVE_SUFFIXES:
        return True
    return False


def _paper_summary(paper_dir: Path) -> dict:
    """Build a summary dict for a single paper directory."""
    name = paper_dir.name
    parts = name.split("_", 2)
    topic = parts[2].replace("_", " ") if len(parts) >= 3 else name

    date_str = ""
    if len(parts) >= 2:
        try:
            d, t = parts[0], parts[1]
            date_str = f"{d[:4]}-{d[4:6]}-{d[6:8]} {t[:2]}:{t[2:4]}"
        except (IndexError, ValueError):
            pass  # 尽力而为：目录名日期段不规范时留空，不影响其余摘要字段

    info = scan_paper_directory(paper_dir)

    docx_file = info.get("docx_final") or (
        info.get("docx_drafts", [None])[0] if info.get("docx_drafts") else None
    )
    tex_file = info.get("tex_final") or (
        info.get("tex_drafts", [None])[0] if info.get("tex_drafts") else None
    )

    title = None
    word_count = None
    if docx_file:
        title = extract_title_from_docx(docx_file)
        word_count = count_words_in_docx(docx_file)
    elif tex_file:
        title = extract_title_from_tex(tex_file)
        word_count = count_words_in_tex(tex_file)

    has_final = info.get("pdf_final") or info.get("docx_final")
    has_draft = (
        info.get("tex_final")
        or info.get("docx_drafts")
        or info.get("tex_drafts")
    )
    status = "success" if has_final else ("partial" if has_draft else "empty")

    return {
        "name": name,
        "topic": topic,
        "date": date_str,
        "status": status,
        "title": title,
        "word_count": word_count,
        "figures_count": len(info.get("figures", [])),
        "citations_count": count_citations_in_bib(info.get("bibliography")),
    }


_ORIG_PAPER_SUMMARY = _paper_summary


@router.get("/papers")
async def list_papers(request: Request):
    output_folder = request.app.state.output_folder

    def _collect() -> list[dict]:
        papers = find_existing_papers(output_folder)
        summary_fn = _routes_override("_paper_summary", _paper_summary, _ORIG_PAPER_SUMMARY)
        return [summary_fn(p["path"]) for p in papers]

    # 每个 paper 目录都要同步解析 docx 数词/标题，属重 IO——放线程池，
    # 避免论文多时卡死事件循环（全部 WS 流一起断）。
    return await asyncio.to_thread(_collect)


# ---------------------------------------------------------------------------
# Run history (B1) + events tail-read (B2)
# ---------------------------------------------------------------------------

def _safe_run_dir(output_folder: Path, name: str) -> Path:
    """Resolve a run directory name inside *output_folder*, rejecting escapes."""
    if (not name or name in (".", "..") or "/" in name or "\\" in name
            or ":" in name):
        raise ValueError(f"目录名不合法: {name!r}")
    return safe_resolve(output_folder / name, output_folder)


def _run_summary(paper_dir: Path) -> dict:
    """Merge a paper directory summary with its run.json state (B1)."""
    state = _load_run_state(paper_dir)
    stat = paper_dir.stat()
    summary_fn = _routes_override("_paper_summary", _paper_summary, _ORIG_PAPER_SUMMARY)
    summary: dict = {
        "name": paper_dir.name,
        "query": "",
        "mode": None,
        "status": "legacy",  # 无（或损坏的）run.json 的旧目录
        "stage": None,
        "stages": {},
        "budget": None,
        "created_at": stat.st_ctime,
        "updated_at": stat.st_mtime,
        "paper": summary_fn(paper_dir),
    }
    if state is None:
        # legacy：尽力用目录名解析出的 topic 充当查询摘要
        summary["query"] = str(summary["paper"].get("topic") or "")[:200]
        return summary

    budget_full = state.get("budget") or {}
    stages_raw = state.get("stages") or {}
    summary.update({
        "query": str(state.get("query") or "")[:200],
        "mode": state.get("mode") or None,
        # 枚举: running|complete|failed|cancelled（未知值原样透传，消费方需容忍）
        "status": state.get("status") or "running",
        "stage": state.get("stage") or None,
        # 精简为 {阶段名: 状态}，前端时间轴只需要状态
        "stages": {
            name: rec.get("status", "pending")
            for name, rec in stages_raw.items() if isinstance(rec, dict)
        },
        "budget": {
            "cost_usd": budget_full.get("cost_usd"),
            "total_tokens": budget_full.get("total_tokens"),
            "turns": budget_full.get("turns"),
        } if budget_full else None,
        "created_at": state.get("created_at") or stat.st_ctime,
        "updated_at": state.get("updated_at") or stat.st_mtime,
    })
    return summary


_ORIG_RUN_SUMMARY = _run_summary


@router.get("/runs")
async def list_runs(request: Request):
    """List every paper directory merged with its run.json state, newest first.

    Only direct subdirectories of ``output_folder`` are listed; entries whose
    resolved path would escape it (e.g. symlinks) are skipped.
    """
    output_folder = Path(request.app.state.output_folder)

    def _scan_runs() -> list[dict]:
        runs: list[dict] = []
        if not output_folder.is_dir():
            return runs
        run_summary_fn = _routes_override("_run_summary", _run_summary, _ORIG_RUN_SUMMARY)
        for child in sorted(output_folder.iterdir(), key=lambda p: p.name, reverse=True):
            if not child.is_dir() or child.name.startswith("."):
                continue
            try:
                safe_resolve(child, output_folder)
            except ValueError:
                continue  # 越界条目（符号链接等）直接跳过
            runs.append(run_summary_fn(child))
        return runs

    return await asyncio.to_thread(_scan_runs)


def _parse_events_file(events_file: Path) -> list[dict]:
    """整份读入并逐行解析 events.jsonl，坏行跳过（同步函数，端点经线程池调用）。

    TODO(B2+): 大文件应记录字节偏移做增量读取，避免每次整份载入内存。
    """
    parsed: list[dict] = []
    if not events_file.is_file():  # 文件不存在时返回空集而非报错
        return parsed
    text = events_file.read_text(encoding="utf-8", errors="replace")
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue  # 跳过坏行
        if isinstance(event, dict):
            parsed.append(event)
    return parsed


@router.get("/runs/{run_name}/events")
async def get_run_events(
    run_name: str,
    request: Request,
    after: int = 0,
    tail: int = DEFAULT_TAIL_EVENTS,
):
    """Incremental tail-read of a run's ``events.jsonl`` (B2).

    ``after`` is the number of events the client already holds — only newer
    events are returned. ``tail`` limits first-load size (default 500, capped
    at 2000); incremental reads are capped at the same hard limit so clients
    can catch up in batches. Lines that fail to parse are skipped and ``total``
    counts only parseable events.
    """
    output_folder = Path(request.app.state.output_folder)
    if not output_folder.is_dir():
        raise HTTPException(status_code=404, detail="输出目录不存在")
    try:
        run_dir = _safe_run_dir(output_folder, run_name)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="路径不合法") from exc
    if not run_dir.is_dir():
        raise HTTPException(status_code=404, detail="运行不存在")

    events_file = run_dir / "events.jsonl"
    # 整份 read_text + 逐行 parse 是同步重 IO，放线程池避免卡事件循环
    parsed: list[dict] = await asyncio.to_thread(_parse_events_file, events_file)

    total = len(parsed)
    start = max(after, 0)
    if start > 0:
        selected = parsed[start:start + MAX_TAIL_EVENTS]
    else:
        limit = max(min(tail, MAX_TAIL_EVENTS), 0)
        selected = parsed[-limit:] if limit else []
    return {"total": total, "events": selected}


@router.get("/papers/{paper_name}")
async def get_paper(paper_name: str, request: Request):
    output_folder = Path(request.app.state.output_folder)

    try:
        paper_dir = _safe_run_dir(output_folder, paper_name)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="路径不合法") from exc

    if not paper_dir.is_dir():
        raise HTTPException(status_code=404, detail="文档不存在")

    info = scan_paper_directory(paper_dir)
    summary = _routes_override("_paper_summary", _paper_summary, _ORIG_PAPER_SUMMARY)(paper_dir)

    summary_content = ""
    if info.get("summary"):
        try:
            summary_content = Path(info["summary"]).read_text(encoding="utf-8")
        except Exception:
            # 真实错误上报：文件登记在案却读不出，静默返回空内容会误导前端
            LOG.warning("summary 文件读取失败: %s", info["summary"], exc_info=True)

    progress_content = ""
    if info.get("progress_log"):
        try:
            progress_content = Path(info["progress_log"]).read_text(encoding="utf-8")
        except Exception:
            LOG.warning("progress_log 文件读取失败: %s", info["progress_log"], exc_info=True)

    return {
        **summary,
        "files": {
            "pdf_final": _rel(info.get("pdf_final"), paper_dir),
            "docx_final": _rel(info.get("docx_final"), paper_dir),
            "tex_final": _rel(info.get("tex_final"), paper_dir),
            "pdf_drafts": [_rel(f, paper_dir) for f in info.get("pdf_drafts", [])],
            "docx_drafts": [_rel(f, paper_dir) for f in info.get("docx_drafts", [])],
            "tex_drafts": [_rel(f, paper_dir) for f in info.get("tex_drafts", [])],
            "figures": [_rel(f, paper_dir) for f in info.get("figures", [])],
            "bibliography": _rel(info.get("bibliography"), paper_dir),
            "data": [_rel(f, paper_dir) for f in info.get("data", [])],
            "sources": [_rel(f, paper_dir) for f in info.get("sources", [])],
        },
        "summary_content": summary_content,
        "progress_content": progress_content,
    }


@router.get("/papers/{paper_name}/files/{file_path:path}")
async def serve_file(paper_name: str, file_path: str, request: Request):
    output_folder = Path(request.app.state.output_folder)

    try:
        paper_dir = _safe_run_dir(output_folder, paper_name)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="路径不合法") from exc

    full_path = paper_dir / file_path
    try:
        safe_resolve(full_path, paper_dir)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="路径不合法") from exc

    if not full_path.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")

    mime, _ = mimetypes.guess_type(str(full_path))
    if mime is None:
        ext = full_path.suffix.lower()
        mime = {
            ".tex": "text/plain",
            ".bib": "text/plain",
            ".md": "text/plain",
            ".log": "text/plain",
        }.get(ext, "application/octet-stream")

    # image/svg+xml 可内嵌 <script>，属 XSS 载体，绝不允许 inline 渲染——
    # 一律走 attachment 下载（浏览器直接打开才会执行其中的脚本）。
    inline_types = {"application/pdf", "image/png", "image/jpeg", "image/gif"}
    disposition = "inline" if mime in inline_types else "attachment"

    return FileResponse(
        path=str(full_path),
        media_type=mime,
        headers={"Content-Disposition": _content_disposition(disposition, full_path.name)},
    )


def _build_paper_export_bytes(paper_dir: Path) -> bytes:
    """内存打包整个论文目录（同步重 IO，由端点经线程池调用）。

    Internal ``.ra`` state, ``__pycache__``, symlinks, hidden sensitive
    directories, dotenv files, and private keys are excluded.
    """
    base = paper_dir.resolve()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(base.rglob("*")):
            if path.is_symlink():
                continue
            try:
                resolved = safe_resolve(path, base)
            except (ValueError, OSError):
                continue
            if not resolved.is_file():
                continue
            rel = path.relative_to(base)
            if any(part in _EXPORT_SKIP_DIRS for part in rel.parts) or _is_sensitive_export_path(rel):
                continue
            zf.write(resolved, arcname=rel.as_posix())
    return buf.getvalue()


@router.get("/papers/{paper_name}/export")
async def export_paper(paper_name: str, request: Request):
    """Zip the entire paper directory for download (B6)."""
    output_folder = Path(request.app.state.output_folder)
    if not output_folder.is_dir():
        raise HTTPException(status_code=404, detail="输出目录不存在")
    try:
        paper_dir = _safe_run_dir(output_folder, paper_name)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="路径不合法") from exc
    if not paper_dir.is_dir():
        raise HTTPException(status_code=404, detail="文档不存在")

    # rglob + zip 压缩是同步重 IO，放线程池避免卡死事件循环
    payload = await asyncio.to_thread(_build_paper_export_bytes, paper_dir)
    zip_name = f"{paper_dir.name}.zip"
    return Response(
        content=payload,
        media_type="application/zip",
        headers={"Content-Disposition": _content_disposition("attachment", zip_name)},
    )


@router.delete("/papers/{paper_name}")
async def delete_paper(paper_name: str, request: Request):
    output_folder = Path(request.app.state.output_folder)

    try:
        paper_dir = _safe_run_dir(output_folder, paper_name)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="路径不合法") from exc

    if not paper_dir.is_dir():
        raise HTTPException(status_code=404, detail="文档不存在")

    # 递归删除可能很慢（大量产物文件），放线程池避免卡死事件循环
    await asyncio.to_thread(shutil.rmtree, paper_dir)
    return {"ok": True}


def _rel(path: str | None, base: Path) -> str | None:
    """Convert absolute path to relative path string, using forward slashes."""
    if not path:
        return None
    try:
        return str(Path(path).relative_to(base)).replace("\\", "/")
    except ValueError:
        return None
