"""REST API sub-router for project sources, BibTeX paper import, and dataset profiling."""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import re
import threading
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse

from ..core import atomic_write_text, safe_resolve
from ..docgen import parse_bibtex
from ..runtime.analysis import format_dataset_profile_markdown, profile_dataset
from ..tools.academic_search import _coerce_authors, _suggest_bib_key, format_result_as_bibtex
from ..tools.citation_import import (
    download_oa_pdf,
    format_entries_as_ris,
    parse_bibtex_text,
    parse_ris_text,
    resolve_identifier,
    resolve_oa_pdf_url,
    sync_entries_to_bib,
)
from ..tools.citation_verify import normalize_doi
from ..tools.file_ops import _read_text_preserving
from .chat_protocol import _safe_upload_name
from .routes_papers import _routes_override
from .workspace import _content_disposition

router = APIRouter()

LOG = logging.getLogger(__name__)

_ORIG_PROFILE_DATASET = profile_dataset

_TABULAR_EXTENSIONS = frozenset({".csv", ".tsv", ".xlsx", ".xls", ".parquet"})
_BIB_SYNC_LOCK = threading.Lock()


def _normalize_bib_title(title: str) -> str:
    """Normalize a BibTeX or paper title for case/punctuation-insensitive comparison."""
    cleaned = re.sub(r"[{}]", "", str(title or ""))
    cleaned = re.sub(r"[^\w\u4e00-\u9fff ]|_", " ", cleaned.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _coerce_bib_year(year: Any) -> int:
    try:
        val = int(str(year or "").strip())
        return val if val > 0 else 0
    except (TypeError, ValueError):
        return 0


def _is_truthy(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    return str(val or "").strip().lower() in {"1", "true", "yes", "on"}


@router.post("/sources/upload")
async def upload_source(request: Request):
    """Ingest PDF/DOCX/MD/TXT/BIB or tabular datasets into the project source library."""
    from . import routes as _routes

    store = getattr(request.app.state, "source_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="资料库不可用")
    content_type = request.headers.get("content-type", "")
    saved: list[dict] = []
    replaced_source_ids: list[str] = []
    platform_store = getattr(request.app.state, "platform_store", None)
    project_id = getattr(request.app.state, "project", {}).get("id") if platform_store is not None else None
    root = Path(str(getattr(request.app.state, "cwd", None) or _routes._project_root(request))).resolve()

    allowed = {".pdf", ".docx", ".md", ".txt", ".bib", *_TABULAR_EXTENSIONS}
    last_tabular_path: str | None = None
    last_tabular_profile: dict[str, Any] | None = None
    query_replace = _is_truthy(request.query_params.get("replace"))

    async def ingest_with_change_tracking(
        path: Path,
        *,
        name: str | None = None,
        file_rel_path: str = "",
        source_id: str | None = None,
        replace: bool = False,
    ) -> dict:
        if replace and name:
            existing = await asyncio.to_thread(store.list_sources, limit=500)
            for source_row in existing:
                if str(source_row.get("name") or "") == name:
                    if platform_store is not None and project_id:
                        await asyncio.to_thread(
                            platform_store.mark_source_stale,
                            project_id=project_id,
                            source_id=str(source_row["id"]),
                            reason="资料已重新导入，原证据需要复审",
                        )
                    await asyncio.to_thread(store.delete_source, str(source_row["id"]))
                    replaced_source_ids.append(str(source_row["id"]))
        return await asyncio.to_thread(
            store.ingest_file,
            path,
            name=name,
            file_rel_path=file_rel_path,
            source_id=source_id,
            replace=replace,
        )

    async def ingest_tabular(
        dest: Path, safe_name: str, size_bytes: int, *, replace: bool = False,
    ) -> tuple[dict, str, dict[str, Any] | None]:
        rel_path = dest.relative_to(root).as_posix()
        profile: dict[str, Any] | None = None
        profiler = _routes_override("profile_dataset", profile_dataset, _ORIG_PROFILE_DATASET)
        try:
            profile = await asyncio.to_thread(profiler, dest)
        except Exception:  # noqa: BLE001 - fail-open: upload & note ingest still succeed
            LOG.warning("数据集画像失败 %s", dest, exc_info=True)
        if profile is not None:
            note_md = format_dataset_profile_markdown({**profile, "path": rel_path})
        else:
            note_md = (
                f"## Dataset Profile: `{rel_path}`\n\n"
                f"- **Format**: `{dest.suffix.lower().lstrip('.')}`\n"
                f"- **Size**: {size_bytes} bytes\n"
            )
        tmp_dir = root / ".ra" / "uploads"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp_note = tmp_dir / f"{uuid.uuid4().hex}.md"
        tmp_note.write_text(note_md.rstrip() + "\n", encoding="utf-8")
        try:
            source_row = await ingest_with_change_tracking(
                tmp_note, name=safe_name, file_rel_path=rel_path, replace=replace,
            )
        finally:
            tmp_note.unlink(missing_ok=True)
        enriched = {**source_row, "path": rel_path, "profile": profile}
        return enriched, rel_path, profile

    if "multipart/form-data" in content_type:
        form = await request.form()
        replace = query_replace or _is_truthy(form.get("replace"))
        # Starlette returns ``starlette.datastructures.UploadFile`` instances;
        # checking the upload protocol keeps this compatible with FastAPI's
        # subclass and with lightweight test clients.
        uploads = [v for v in form.values() if hasattr(v, "filename") and hasattr(v, "read")]
        for up in uploads:
            suffix = Path(up.filename or "").suffix.lower()
            if suffix not in allowed:
                raise HTTPException(
                    status_code=415,
                    detail=f"不支持的类型 {suffix}（支持 pdf/docx/md/txt/bib/csv/tsv/xlsx/xls/parquet）",
                )
            data = await up.read()
            if len(data) > 50 * 1024 * 1024:
                raise HTTPException(status_code=413, detail="文件过大（>50MB）")
            if suffix in _TABULAR_EXTENSIONS:
                safe_name = _safe_upload_name(up.filename or f"dataset{suffix}")
                data_dir = root / "data"
                data_dir.mkdir(parents=True, exist_ok=True)
                dest = safe_resolve(data_dir / safe_name, data_dir)
                await asyncio.to_thread(dest.write_bytes, data)
                enriched, last_tabular_path, last_tabular_profile = await ingest_tabular(
                    dest, safe_name, len(data), replace=replace,
                )
                saved.append(enriched)
            else:
                source_id = uuid.uuid4().hex
                safe_name = _safe_upload_name(up.filename or f"source{suffix}")
                uploads_dir = root / "sources" / "uploads"
                uploads_dir.mkdir(parents=True, exist_ok=True)
                target = safe_resolve(uploads_dir / f"{source_id}_{safe_name}", uploads_dir)
                await asyncio.to_thread(target.write_bytes, data)
                rel_path = target.relative_to(root).as_posix()
                try:
                    saved.append(
                        await ingest_with_change_tracking(
                            target,
                            name=up.filename or safe_name,
                            file_rel_path=rel_path,
                            source_id=source_id,
                            replace=replace,
                        )
                    )
                except Exception:
                    target.unlink(missing_ok=True)
                    raise
    else:
        body = await _routes._json_dict(request)
        replace = query_replace or _is_truthy(body.get("replace"))
        raw_path = str(body.get("path") or "").strip()
        if not raw_path:
            raise HTTPException(status_code=400, detail="path 不能为空")
        candidate = Path(raw_path)
        if not candidate.anchor and not candidate.drive:
            candidate = root / candidate
        try:
            resolved = safe_resolve(candidate, root)
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail="路径越界，只允许访问工作区内文件") from exc
        if not resolved.is_file():
            raise HTTPException(status_code=404, detail="文件不存在")
        suffix = resolved.suffix.lower()
        if suffix not in allowed:
            raise HTTPException(
                status_code=415,
                detail=f"不支持的类型 {suffix}（支持 pdf/docx/md/txt/bib/csv/tsv/xlsx/xls/parquet）",
            )
        if suffix in _TABULAR_EXTENSIONS:
            safe_name = _safe_upload_name(resolved.name)
            data_dir = root / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            dest = safe_resolve(data_dir / safe_name, data_dir)
            if resolved != dest:
                await asyncio.to_thread(_routes.shutil.copy2, resolved, dest)
            size_bytes = dest.stat().st_size
            enriched, last_tabular_path, last_tabular_profile = await ingest_tabular(
                dest, safe_name, size_bytes, replace=replace,
            )
            saved.append(enriched)
        else:
            rel_path = resolved.relative_to(root).as_posix()
            saved.append(
                await ingest_with_change_tracking(
                    resolved,
                    name=resolved.name,
                    file_rel_path=rel_path,
                    replace=replace,
                )
            )
    response: dict[str, Any] = {
        "ok": True,
        "sources": saved,
        "replaced_source_ids": replaced_source_ids,
    }
    if last_tabular_path is not None:
        response["path"] = last_tabular_path
        response["profile"] = last_tabular_profile
    return response


def _sync_project_bib(
    bib_path: Path,
    *,
    bib_key: str,
    doi: str,
    entry_text: str,
    title: str = "",
    year: Any = None,
) -> tuple[str, bool]:
    """Append a BibTeX entry deduplicated by DOI or normalized (title, year), disambiguating key collisions."""
    with _BIB_SYNC_LOCK:
        bib_path.parent.mkdir(parents=True, exist_ok=True)
        existing_refs = parse_bibtex(str(bib_path)) if bib_path.is_file() else []
        norm_doi = normalize_doi(doi).lower()
        if norm_doi:
            for ref in existing_refs:
                if normalize_doi(ref.doi).lower() == norm_doi:
                    return ref.key or bib_key, False
        norm_title = _normalize_bib_title(title)
        norm_year = _coerce_bib_year(year)
        if norm_title:
            for ref in existing_refs:
                if (
                    _normalize_bib_title(ref.title) == norm_title
                    and _coerce_bib_year(ref.year) == norm_year
                ):
                    return ref.key or bib_key, False

        existing_keys = {(ref.key or "").strip().lower() for ref in existing_refs if ref.key}
        final_key = bib_key
        suffix_idx = 2
        while final_key.strip().lower() in existing_keys:
            final_key = f"{bib_key}_{suffix_idx}"
            suffix_idx += 1

        entry_to_write = entry_text.strip()
        if final_key != bib_key:
            entry_to_write = re.sub(
                r"^(@\w+\s*\{)\s*[^,\s]+\s*,",
                rf"\g<1>{final_key},",
                entry_to_write,
                count=1,
            )

        if bib_path.is_file():
            prefix_raw, encoding, _ = _read_text_preserving(bib_path)
            prefix = prefix_raw.rstrip()
        else:
            prefix, encoding = "", "utf-8"

        content = f"{prefix}\n\n{entry_to_write}\n" if prefix else f"{entry_to_write}\n"
        try:
            content.encode(encoding)
        except UnicodeEncodeError:
            encoding = "utf-8"
        atomic_write_text(bib_path, content, encoding=encoding, newline="")
        return final_key, True


@router.post("/sources/import-paper")
async def import_paper_source(request: Request):
    """Ingest a discovered paper's summary into source_store and deduplicate into project_library.bib."""
    from . import routes as _routes

    store = getattr(request.app.state, "source_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="资料库不可用")
    body = await _routes._json_dict(request)
    title = str(body.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=422, detail="title 不能为空")
    authors = _coerce_authors(body.get("authors"))
    year = body.get("year")
    venue = str(body.get("venue") or body.get("journal") or "").strip()
    doi = normalize_doi(str(body.get("doi") or ""))
    abstract = str(body.get("abstract") or "").strip()
    oa_pdf_url = str(body.get("oa_pdf_url") or "").strip()
    item = {
        "title": title, "authors": authors, "year": year, "venue": venue,
        "doi": doi, "abstract": abstract, "oa_pdf_url": oa_pdf_url,
    }
    bib_key = _suggest_bib_key(item)
    bib_entry = format_result_as_bibtex(item)
    root = _routes._project_root(request)
    bib_path = root / "references" / "project_library.bib"
    final_key, added_to_bib = await asyncio.to_thread(
        _sync_project_bib,
        bib_path,
        bib_key=bib_key,
        doi=doi,
        entry_text=bib_entry,
        title=title,
        year=year,
    )
    meta_rows = [
        ("Authors", ", ".join(authors)),
        ("Year", "" if year in (None, "", 0, "0") else str(year)),
        ("Venue", venue), ("DOI", doi), ("OA PDF", oa_pdf_url), ("BibTeX Key", f"`{final_key}`"),
    ]
    note_lines = [f"# {title}", "", *[f"- **{k}**: {v}" for k, v in meta_rows if v]]
    if abstract:
        note_lines.extend(["", "## Abstract", "", abstract])
    tmp_dir = root / ".ra" / "uploads"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_note = tmp_dir / f"{uuid.uuid4().hex}.md"
    tmp_note.write_text("\n".join(note_lines).strip() + "\n", encoding="utf-8")
    try:
        source = await asyncio.to_thread(store.ingest_file, tmp_note, name=f"{final_key}.md")
    finally:
        tmp_note.unlink(missing_ok=True)
    return {
        "ok": True,
        "source": source,
        "bib_path": str(bib_path),
        "bib_key": final_key,
        "added_to_bib": added_to_bib,
    }


@router.post("/sources/import-identifier")
async def import_identifier_source(request: Request):
    """Import citations by DOI/arXiv/PMID, RIS text, or BibTeX text with optional OA PDF download."""
    from . import routes as _routes

    store = getattr(request.app.state, "source_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="资料库不可用")

    body = await _routes._json_dict(request)
    identifier = str(body.get("identifier") or "").strip()
    ris_text = str(body.get("ris_text") or "").strip()
    bib_text = str(body.get("bib_text") or "").strip()
    fetch_pdf = _is_truthy(body.get("fetch_pdf", True))

    if not identifier and not ris_text and not bib_text:
        raise HTTPException(status_code=422, detail="identifier、ris_text、bib_text 不能同时为空")

    entries: list[dict[str, Any]] = []
    if identifier:
        try:
            entries.append(await asyncio.to_thread(resolve_identifier, identifier))
        except ValueError as exc:
            msg = str(exc)
            status = 404 if "not found" in msg.lower() else 422
            raise HTTPException(status_code=status, detail=msg) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"文献元数据解析失败: {exc}") from exc

    if ris_text:
        ris_entries = parse_ris_text(ris_text)
        if not ris_entries:
            raise HTTPException(status_code=422, detail="无法解析 RIS 内容")
        entries.extend(ris_entries)

    if bib_text:
        bib_entries = parse_bibtex_text(bib_text)
        if not bib_entries:
            raise HTTPException(status_code=422, detail="无法解析 BibTeX 内容")
        entries.extend(bib_entries)

    root = Path(str(getattr(request.app.state, "cwd", None) or _routes._project_root(request))).resolve()
    bib_path = root / "references" / "project_library.bib"
    sync_results = await asyncio.to_thread(sync_entries_to_bib, bib_path, entries)

    imported: list[dict[str, Any]] = []
    any_pdf_downloaded = False
    uploads_dir = root / "sources" / "uploads"

    for entry, (final_key, added_to_bib) in zip(entries, sync_results, strict=True):
        entry_pdf_downloaded = False
        source_row: dict[str, Any] | None = None

        if fetch_pdf:
            try:
                oa_url = await asyncio.to_thread(resolve_oa_pdf_url, entry)
                if oa_url:
                    source_id = uuid.uuid4().hex
                    safe_name = _safe_upload_name(f"{final_key}.pdf")
                    pdf_path = await asyncio.to_thread(
                        download_oa_pdf,
                        oa_url,
                        uploads_dir,
                        filename=f"{source_id}_{safe_name}",
                    )
                    rel_path = pdf_path.relative_to(root).as_posix()
                    source_row = await asyncio.to_thread(
                        store.ingest_file,
                        pdf_path,
                        name=safe_name,
                        file_rel_path=rel_path,
                        source_id=source_id,
                    )
                    entry_pdf_downloaded = True
                    any_pdf_downloaded = True
            except Exception as exc:  # noqa: BLE001 - fail-open to metadata note
                LOG.warning("OA PDF 下载或入库失败 (%s): %s", final_key, exc)

        if source_row is None:
            authors = _coerce_authors(entry.get("authors"))
            year = entry.get("year")
            venue = str(entry.get("venue") or entry.get("journal") or "").strip()
            doi = normalize_doi(str(entry.get("doi") or ""))
            abstract = str(entry.get("abstract") or "").strip()
            oa_pdf_url = str(entry.get("oa_pdf_url") or "").strip()
            title = str(entry.get("title") or final_key).strip()
            meta_rows = [
                ("Authors", ", ".join(authors)),
                ("Year", "" if year in (None, "", 0, "0") else str(year)),
                ("Venue", venue),
                ("DOI", doi),
                ("OA PDF", oa_pdf_url),
                ("BibTeX Key", f"`{final_key}`"),
            ]
            note_lines = [f"# {title}", "", *[f"- **{k}**: {v}" for k, v in meta_rows if v]]
            if abstract:
                note_lines.extend(["", "## Abstract", "", abstract])
            tmp_dir = root / ".ra" / "uploads"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            tmp_note = tmp_dir / f"{uuid.uuid4().hex}.md"
            tmp_note.write_text("\n".join(note_lines).strip() + "\n", encoding="utf-8")
            try:
                source_row = await asyncio.to_thread(store.ingest_file, tmp_note, name=f"{final_key}.md")
            finally:
                tmp_note.unlink(missing_ok=True)

        assert source_row is not None
        imported.append({
            **source_row,
            "bib_key": final_key,
            "added_to_bib": added_to_bib,
            "pdf_downloaded": entry_pdf_downloaded,
            "title": str(entry.get("title") or ""),
            "doi": normalize_doi(str(entry.get("doi") or "")),
        })

    return {
        "ok": True,
        "imported": imported,
        "bib_keys": [key for key, _ in sync_results],
        "pdf_downloaded": any_pdf_downloaded,
    }


@router.get("/sources/library.bib")
async def export_library_bib(request: Request):
    """Download the project BibTeX bibliography."""
    from . import routes as _routes

    root = Path(str(getattr(request.app.state, "cwd", None) or _routes._project_root(request))).resolve()
    bib_path = root / "references" / "project_library.bib"
    content = ""
    if bib_path.is_file():
        content, _, _ = await asyncio.to_thread(_read_text_preserving, bib_path)
    return PlainTextResponse(
        content,
        media_type="application/x-bibtex; charset=utf-8",
        headers={"Content-Disposition": _content_disposition("attachment", "project_library.bib")},
    )


@router.get("/sources/library.ris")
async def export_library_ris(request: Request):
    """Download the project bibliography exported as Zotero-compatible RIS."""
    from . import routes as _routes

    root = Path(str(getattr(request.app.state, "cwd", None) or _routes._project_root(request))).resolve()
    bib_path = root / "references" / "project_library.bib"
    ris_text = ""
    if bib_path.is_file():
        refs = await asyncio.to_thread(parse_bibtex, str(bib_path))
        ris_text = format_entries_as_ris(refs)
    return PlainTextResponse(
        ris_text,
        media_type="application/x-research-info-systems; charset=utf-8",
        headers={"Content-Disposition": _content_disposition("attachment", "project_library.ris")},
    )


@router.post("/analysis/profile")
async def profile_analysis_dataset(request: Request):
    """Profile a workspace dataset file and return structured stats plus Markdown summary."""
    from . import routes as _routes

    body = await _routes._json_dict(request)
    raw_path = str(body.get("path") or "").strip()
    if not raw_path:
        raise HTTPException(status_code=422, detail="path 不能为空")
    root = _routes._project_root(request)
    cand = Path(raw_path)
    try:
        resolved = safe_resolve(cand if cand.anchor or cand.drive else root / cand, root)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=403, detail="路径越界，只允许访问工作区内文件") from exc
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="数据文件不存在")
    if resolved.suffix.lower() not in _TABULAR_EXTENSIONS:
        raise HTTPException(
            status_code=422,
            detail=f"Unsupported dataset format: {resolved.suffix.lower() or '<none>'}",
        )
    profiler = _routes_override("profile_dataset", profile_dataset, _ORIG_PROFILE_DATASET)
    try:
        profile = await asyncio.to_thread(profiler, resolved)
    except (ValueError, OSError, ImportError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "profile": profile, "markdown": format_dataset_profile_markdown(profile)}


@router.get("/sources")
async def list_sources(request: Request, limit: int = 100):
    store = getattr(request.app.state, "source_store", None)
    if store is None:
        return []
    return await asyncio.to_thread(store.list_sources, limit=limit)


@router.get("/sources/search")
async def search_sources(
    request: Request,
    q: str,
    limit: int = 8,
    mode: str = "hybrid",
):
    """Hybrid source search with stable anchors (file/page/chunk/hash)."""
    store = getattr(request.app.state, "source_store", None)
    if store is None:
        return []
    return await asyncio.to_thread(store.search, q, limit=limit, mode=mode)


@router.get("/sources/{source_id}/pages/{page}")
async def get_source_page(source_id: str, page: int, request: Request):
    """Return 1-based page text, total_pages, and file_url for *source_id*."""
    from . import routes as _routes

    store = getattr(request.app.state, "source_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="资料库不可用")
    source = await asyncio.to_thread(store.get_source, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="资料不存在")
    root = Path(str(getattr(request.app.state, "cwd", None) or _routes._project_root(request))).resolve()
    try:
        page_data = await asyncio.to_thread(
            store.get_source_page, source_id, page, workspace_root=root,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if page_data is None:
        raise HTTPException(status_code=404, detail="资料不存在")
    rel_path = str(source.get("file_path") or "").strip()
    file_url = f"/api/sources/{source_id}/file" if rel_path else ""
    return {
        "source_id": source_id,
        "page": page_data["page"],
        "total_pages": page_data["total_pages"],
        "text": page_data["text"],
        "file_url": file_url,
    }


@router.get("/sources/{source_id}/file")
async def get_source_file(source_id: str, request: Request, download: bool = False):
    """Serve or preview the persisted original file for *source_id* safely inside the workspace fence."""
    from . import routes as _routes

    store = getattr(request.app.state, "source_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="资料库不可用")
    source = await asyncio.to_thread(store.get_source, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="资料不存在")
    rel_path = str(source.get("file_path") or "").strip()
    if not rel_path:
        raise HTTPException(status_code=404, detail="该资料没有保留原始文件")
    root = Path(str(getattr(request.app.state, "cwd", None) or _routes._project_root(request))).resolve()
    cand = Path(rel_path)
    if cand.is_absolute():
        raise HTTPException(status_code=403, detail="路径越界，拒绝访问")
    try:
        target = safe_resolve(root / cand, root)
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=403, detail="路径越界，拒绝访问") from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail="原始文件不存在")

    mime, _ = mimetypes.guess_type(str(target))
    inline_ok = (
        not download
        and mime is not None
        and (mime.startswith("image/") or mime == "application/pdf" or mime.startswith("text/"))
    )
    disposition = "inline" if inline_ok else "attachment"
    filename = str(source.get("name") or target.name)
    return FileResponse(
        path=str(target),
        media_type=mime or "application/octet-stream",
        headers={"Content-Disposition": _content_disposition(disposition, filename)},
    )


@router.delete("/sources/{source_id}")
async def delete_source(source_id: str, request: Request):
    from . import routes as _routes

    store = getattr(request.app.state, "source_store", None)
    if store is None or not await asyncio.to_thread(store.delete_source, source_id):
        raise HTTPException(status_code=404, detail="资料不存在")
    platform_store, project_id = _routes._research_store(request)
    impact = await asyncio.to_thread(
        platform_store.mark_source_stale, project_id=project_id, source_id=source_id,
    )
    return {"ok": True, "source_id": source_id, "impact": impact}
