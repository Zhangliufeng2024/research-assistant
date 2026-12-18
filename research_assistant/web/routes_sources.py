"""REST API sub-router for project sources, BibTeX paper import, and dataset profiling."""

from __future__ import annotations

import asyncio
import logging
import mimetypes
import os
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse

from ..context.zotero import import_zotero_collection, list_zotero_collections
from ..core import atomic_write_text, safe_resolve
from ..docgen import parse_bibtex
from ..runtime.analysis import format_dataset_profile_markdown, profile_dataset
from ..tools.academic_search import _coerce_authors, _suggest_bib_key, format_result_as_bibtex
from ..tools.citation_import import (
    _BIB_WRITE_LOCK,
    _coerce_year,
    _norm_title,
    download_oa_pdf,
    fetch_and_ingest_oa_pdf,
    format_entries_as_ris,
    normalize_citation_entry,
    parse_citation_text,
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
_CITATION_EXTENSIONS = frozenset({".bib", ".ris"})
_BIB_SYNC_LOCK = _BIB_WRITE_LOCK
_UPLOAD_MAX_BYTES = 50 * 1024 * 1024
_UPLOAD_CHUNK_BYTES = 64 * 1024
_UNSAFE_INLINE_MIMES = frozenset({
    "image/svg+xml",
    "text/html",
    "application/xhtml+xml",
})
_UNSAFE_INLINE_EXTENSIONS = frozenset({".svg", ".svgz", ".html", ".htm", ".xhtml"})


async def _stream_upload_to_file(
    upload: Any,
    dest: Path,
    *,
    max_bytes: int | None = None,
) -> int:
    """Stream an uploaded file to *dest* in bounded chunks to avoid loading 50MB+ into RAM."""
    limit = _UPLOAD_MAX_BYTES if max_bytes is None else max_bytes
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
                    raise HTTPException(status_code=413, detail="文件过大（>50MB）")
                await asyncio.to_thread(tmp_file.write, chunk)
        await asyncio.to_thread(os.replace, tmp_path, dest)
        tmp_path = None
        return total
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _is_source_path_referenced(
    store: Any,
    rel_path: str,
    target: Path,
    root: Path,
) -> bool:
    """Return True if any remaining source record in *store* still references *target*."""
    target_norm = os.path.normcase(str(target.resolve()))
    rel_norm = rel_path.replace("\\", "/").strip()

    def _matches(raw_fp: Any) -> bool:
        fp = str(raw_fp or "").strip()
        if not fp:
            return False
        if fp.replace("\\", "/") == rel_norm:
            return True
        cand = Path(fp)
        if cand.is_absolute():
            return False
        try:
            resolved = safe_resolve(root / cand, root)
        except (ValueError, OSError):
            return False
        return os.path.normcase(str(resolved)) == target_norm

    connect_fn = getattr(store, "_connect", None)
    lock = getattr(store, "_lock", None)
    if callable(connect_fn):
        def _query() -> bool:
            with connect_fn() as conn:
                rows = conn.execute(
                    "SELECT file_path FROM sources WHERE file_path IS NOT NULL AND file_path != ''",
                ).fetchall()
            return any(_matches(row[0] if not isinstance(row, dict) else row.get("file_path")) for row in rows)

        if lock is not None:
            with lock:
                return _query()
        return _query()

    rows = store.list_sources(limit=500) or []
    return any(_matches(row.get("file_path")) for row in rows if isinstance(row, dict))


def _cleanup_deleted_upload(store: Any, root: Path, rel_path: str) -> bool:
    """Safely remove an unreferenced file inside ``sources/uploads/`` after DB deletion."""
    cleaned = (rel_path or "").strip()
    if not cleaned:
        return False
    cand = Path(cleaned)
    if cand.is_absolute():
        return False
    uploads_dir = (root / "sources" / "uploads").resolve()
    try:
        target = safe_resolve(root / cand, uploads_dir)
    except (ValueError, OSError):
        return False
    if target == uploads_dir or not target.is_file():
        return False
    if _is_source_path_referenced(store, cleaned, target, root):
        return False
    try:
        target.unlink(missing_ok=True)
        return True
    except OSError:
        LOG.warning("删除资料磁盘文件失败: %s", target, exc_info=True)
        return False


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


def _source_store_index(store: Any) -> list[tuple[str, str]]:
    """Snapshot existing SourceStore names for citation duplicate detection."""
    try:
        if hasattr(store, "list_all_sources"):
            rows = store.list_all_sources()
        else:
            rows = store.list_sources(limit=500)
    except Exception:
        rows = []
    index: list[tuple[str, str]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        suffix = Path(name).suffix.lower()
        stem = (
            Path(name).stem
            if suffix in {".pdf", ".docx", ".doc", ".md", ".txt", ".bib", ".ris"}
            else name
        )
        index.append((name.lower(), _norm_title(stem)))
    return index


def _entry_matches_source_index(index: list[tuple[str, str]], entry: dict[str, Any]) -> bool:
    doi = normalize_doi(str(entry.get("doi") or "")).lower()
    title = str(entry.get("title") or "")
    norm_title = _norm_title(title)
    cjk_len = len("".join(re.findall(r"[\u4e00-\u9fff]", title)))
    min_len = 4 if cjk_len >= 4 else 6
    for name_lower, stem_norm in index:
        if doi and doi in name_lower:
            return True
        if norm_title and stem_norm:
            if norm_title == stem_norm:
                return True
            if (
                len(norm_title) >= min_len
                and len(stem_norm) >= min_len
                and (norm_title in stem_norm or stem_norm in norm_title)
            ):
                return True
    return False


def _citation_note_name(entry: dict[str, Any], final_key: str) -> str:
    raw_title = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", str(entry.get("title") or "").strip())
    raw_title = re.sub(r"\s+", " ", raw_title).strip().strip(".")
    if len(raw_title) > 120:
        raw_title = raw_title[:120].rstrip()
    return f"{raw_title or final_key or 'citation'}.md"


def _citation_note_text(entry: dict[str, Any], final_key: str, *, origin: str) -> str:
    title = str(entry.get("title") or final_key).strip()
    authors = _coerce_authors(entry.get("authors"))
    meta_rows = [
        ("Authors", ", ".join(authors)),
        ("Year", "" if entry.get("year") in (None, "", 0, "0") else str(entry.get("year"))),
        ("Venue", str(entry.get("venue") or "")),
        ("Volume", str(entry.get("volume") or "")),
        ("Issue", str(entry.get("number") or "")),
        ("Pages", str(entry.get("pages") or "")),
        ("DOI", str(entry.get("doi") or "")),
        ("URL", str(entry.get("url") or "")),
        ("ISSN", str(entry.get("issn") or "")),
        ("ISBN", str(entry.get("isbn") or "")),
        ("Keywords", str(entry.get("keywords") or "")),
        ("BibTeX Key", f"`{final_key}`"),
        ("Import Source", origin),
    ]
    note_lines = [f"# {title}", "", *[f"- **{k}**: {v}" for k, v in meta_rows if v]]
    abstract = str(entry.get("abstract") or "").strip()
    if abstract:
        note_lines.extend(["", "## Abstract", "", abstract])
    return "\n".join(note_lines).strip() + "\n"


def _import_citation_payload(
    *,
    store: Any,
    root: Path,
    entries: list[dict[str, Any]],
    origin: str,
    source_type: str = "paper",
) -> dict[str, Any]:
    """Clean, validate, dedupe, sync to project bib, and ingest metadata notes."""
    valid: list[tuple[int, dict[str, Any], list[str]]] = []
    failed_entries: list[dict[str, Any]] = []
    for idx, raw in enumerate(entries, start=1):
        cleaned, warnings, errors = normalize_citation_entry(raw)
        if errors:
            label = str(cleaned.get("title") or raw.get("title") or "").strip() or f"第 {idx} 条"
            failed_entries.append({
                "index": idx,
                "title": label,
                "reason": "；".join(errors),
                "warnings": warnings,
            })
            continue
        valid.append((idx, cleaned, warnings))

    bib_path = root / "references" / "project_library.bib"
    sync_results = (
        sync_entries_to_bib(bib_path, [entry for _idx, entry, _w in valid])
        if valid
        else []
    )

    source_index = _source_store_index(store)
    batch_keys: set[str] = set()
    entry_results: list[dict[str, Any]] = []
    imported_count = 0
    duplicate_count = 0
    created_sources: list[dict[str, Any]] = []
    tmp_dir = root / ".ra" / "uploads"
    tmp_dir.mkdir(parents=True, exist_ok=True)

    for (idx, entry, warnings), (final_key, added_to_bib) in zip(
        valid, sync_results, strict=True,
    ):
        norm_doi = normalize_doi(str(entry.get("doi") or "")).lower()
        norm_title = _norm_title(str(entry.get("title") or ""))
        dedupe_key = (
            f"doi:{norm_doi}"
            if norm_doi
            else f"title:{norm_title}|{_coerce_year(entry.get('year'))}"
        )
        in_batch_duplicate = dedupe_key in batch_keys
        batch_keys.add(dedupe_key)
        in_store = _entry_matches_source_index(source_index, entry)

        if in_batch_duplicate or (in_store and not added_to_bib):
            duplicate_count += 1
            entry_results.append({
                "index": idx,
                "title": str(entry.get("title") or ""),
                "status": "duplicate",
                "bib_key": final_key,
                "added_to_bib": added_to_bib,
                "source_id": None,
                "warnings": warnings,
            })
            continue

        source_row: dict[str, Any] | None = None
        if not in_store:
            tmp_note = tmp_dir / f"{uuid.uuid4().hex}.md"
            tmp_note.write_text(
                _citation_note_text(entry, final_key, origin=origin), encoding="utf-8",
            )
            try:
                source_row = store.ingest_file(
                    tmp_note,
                    name=_citation_note_name(entry, final_key),
                    source_type=source_type,
                )
            finally:
                tmp_note.unlink(missing_ok=True)
            created_sources.append(source_row)
            source_index.append((str(source_row.get("name") or "").lower(), norm_title))

        imported_count += 1
        entry_results.append({
            "index": idx,
            "title": str(entry.get("title") or ""),
            "status": "imported",
            "bib_key": final_key,
            "added_to_bib": added_to_bib,
            "source_id": str(source_row.get("id")) if source_row else None,
            "warnings": warnings,
        })

    return {
        "total": len(entries),
        "imported": imported_count,
        "duplicates": duplicate_count,
        "failed": len(failed_entries),
        "entries": entry_results,
        "failed_entries": failed_entries,
        "warnings": [
            w
            for item in [*entry_results, *failed_entries]
            for w in item.get("warnings", [])
        ],
        "bib_path": str(bib_path),
        "bib_keys": [key for key, _ in sync_results],
        "source_ids": [
            str(row.get("id") or "") for row in created_sources if row.get("id")
        ],
        "_created_sources": created_sources,
    }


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
    root = Path(str(getattr(request.app.state, "cwd", None) or _routes._project_root(request))).resolve()

    allowed = {".pdf", ".docx", ".md", ".txt", ".bib", ".ris", *_TABULAR_EXTENSIONS}
    last_tabular_path: str | None = None
    last_tabular_profile: dict[str, Any] | None = None
    tabular_paths: dict[str, str] = {}
    query_replace = _is_truthy(request.query_params.get("replace"))
    query_source_type = str(request.query_params.get("source_type") or "").strip()
    citation_summary: dict[str, Any] = {
        "total": 0,
        "imported": 0,
        "duplicates": 0,
        "failed": 0,
        "files": [],
        "entries": [],
        "failed_entries": [],
        "warnings": [],
        "bib_path": "",
    }

    def _merge_citation_result(
        file_label: str, fmt: str, result: dict[str, Any],
    ) -> list[dict[str, Any]]:
        created = result.pop("_created_sources", []) or []
        citation_summary["files"].append({
            "name": file_label,
            "format": fmt,
            "total": result.get("total", 0),
            "imported": result.get("imported", 0),
            "duplicates": result.get("duplicates", 0),
            "failed": result.get("failed", 0),
        })
        for key in ("total", "imported", "duplicates", "failed"):
            citation_summary[key] += int(result.get(key, 0) or 0)
        citation_summary["entries"].extend(result.get("entries") or [])
        citation_summary["failed_entries"].extend(result.get("failed_entries") or [])
        citation_summary["warnings"].extend(result.get("warnings") or [])
        if result.get("bib_path"):
            citation_summary["bib_path"] = str(result["bib_path"])
        return created

    async def ingest_with_change_tracking(
        path: Path,
        *,
        name: str | None = None,
        file_rel_path: str = "",
        source_id: str | None = None,
        replace: bool = False,
        source_type: str = "general",
    ) -> dict:
        if replace and name:
            existing = await asyncio.to_thread(store.list_sources, limit=500)
            for source_row in existing:
                if str(source_row.get("name") or "") == name:
                    await asyncio.to_thread(store.delete_source, str(source_row["id"]))
                    replaced_source_ids.append(str(source_row["id"]))
        return await asyncio.to_thread(
            store.ingest_file,
            path,
            name=name,
            file_rel_path=file_rel_path,
            source_id=source_id,
            replace=replace,
            source_type=source_type,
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
        source_type = str(form.get("source_type") or query_source_type or "general").strip() or "general"
        # Starlette returns ``starlette.datastructures.FormData`` (a MultiDict):
        # ``form.values()`` drops earlier entries when multiple files share the
        # same field name (e.g. ``files``), so iterate ``multi_items()``.
        form_items = form.multi_items() if hasattr(form, "multi_items") else [(k, v) for k, v in form.items()]
        uploads = [v for _, v in form_items if hasattr(v, "filename") and hasattr(v, "read")]
        for up in uploads:
            raw_filename = str(up.filename or "")
            suffix = Path(raw_filename).suffix.lower()
            if suffix not in allowed:
                raise HTTPException(
                    status_code=415,
                    detail=f"不支持的类型 {suffix}（支持 pdf/docx/md/txt/bib/ris/csv/tsv/xlsx/xls/parquet）",
                )
            if suffix in _TABULAR_EXTENSIONS:
                safe_name = _safe_upload_name(raw_filename or f"dataset{suffix}")
                data_dir = root / "data"
                data_dir.mkdir(parents=True, exist_ok=True)
                dest = safe_resolve(data_dir / safe_name, data_dir)
                size_bytes = await _stream_upload_to_file(up, dest)
                enriched, last_tabular_path, last_tabular_profile = await ingest_tabular(
                    dest, safe_name, size_bytes, replace=replace,
                )
                tabular_paths[safe_name] = last_tabular_path
                if raw_filename:
                    tabular_paths[raw_filename] = last_tabular_path
                    base_raw = Path(raw_filename).name
                    if base_raw:
                        tabular_paths[base_raw] = last_tabular_path
                saved.append(enriched)
            else:
                source_id = uuid.uuid4().hex
                safe_name = _safe_upload_name(raw_filename or f"source{suffix}")
                uploads_dir = root / "sources" / "uploads"
                uploads_dir.mkdir(parents=True, exist_ok=True)
                target = safe_resolve(uploads_dir / f"{source_id}_{safe_name}", uploads_dir)
                await _stream_upload_to_file(up, target)
                rel_path = target.relative_to(root).as_posix()
                try:
                    citation_fmt = ""
                    citation_entries: list[dict[str, Any]] = []
                    if suffix in _CITATION_EXTENSIONS:
                        try:
                            citation_text, _encoding, _raw = await asyncio.to_thread(
                                _read_text_preserving, target,
                            )
                        except ValueError as exc:
                            raise HTTPException(
                                status_code=422,
                                detail=(
                                    f"无法识别文件编码（支持 UTF-8 / GB18030 / UTF-16）: "
                                    f"{raw_filename}"
                                ),
                            ) from exc
                        citation_fmt, citation_entries = parse_citation_text(
                            citation_text, filename=safe_name,
                        )
                        if not citation_entries:
                            raise HTTPException(
                                status_code=422,
                                detail=(
                                    f"无法从 {raw_filename} 解析出文献题录；请从知网/万方/NoteExpress "
                                    "导出为 RIS 或 BibTeX（.ris/.bib）格式后重试"
                                ),
                            )
                    source_row = await ingest_with_change_tracking(
                        target,
                        name=raw_filename or safe_name,
                        file_rel_path=rel_path,
                        source_id=source_id,
                        replace=replace,
                        source_type=source_type,
                    )
                    saved.append({**source_row, "path": rel_path})
                    if citation_fmt:
                        note_type = "standard" if source_type == "standard" else "paper"
                        result = await asyncio.to_thread(
                            _import_citation_payload,
                            store=store,
                            root=root,
                            entries=citation_entries,
                            origin=f"{raw_filename or safe_name} ({citation_fmt.upper()})",
                            source_type=note_type,
                        )
                        created = _merge_citation_result(
                            raw_filename or safe_name, citation_fmt, result,
                        )
                        for row in created:
                            saved.append({**row, "citation_entry": True})
                except Exception:
                    target.unlink(missing_ok=True)
                    raise
    else:
        body = await _routes._json_dict(request)
        replace = query_replace or _is_truthy(body.get("replace"))
        source_type = str(body.get("source_type") or query_source_type or "general").strip() or "general"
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
                detail=f"不支持的类型 {suffix}（支持 pdf/docx/md/txt/bib/ris/csv/tsv/xlsx/xls/parquet）",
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
            tabular_paths[safe_name] = last_tabular_path
            tabular_paths[resolved.name] = last_tabular_path
            saved.append(enriched)
        else:
            rel_path = resolved.relative_to(root).as_posix()
            path_citation_fmt = ""
            path_citation_entries: list[dict[str, Any]] = []
            if suffix in _CITATION_EXTENSIONS:
                if resolved.stat().st_size > _UPLOAD_MAX_BYTES:
                    raise HTTPException(status_code=413, detail="文件过大（>50MB）")
                try:
                    path_citation_text, _encoding, _raw = await asyncio.to_thread(
                        _read_text_preserving, resolved,
                    )
                except ValueError as exc:
                    raise HTTPException(
                        status_code=422,
                        detail=(
                            f"无法识别文件编码（支持 UTF-8 / GB18030 / UTF-16）: "
                            f"{resolved.name}"
                        ),
                    ) from exc
                path_citation_fmt, path_citation_entries = parse_citation_text(
                    path_citation_text, filename=resolved.name,
                )
                if not path_citation_entries:
                    raise HTTPException(
                        status_code=422,
                        detail=(
                            f"无法从 {resolved.name} 解析出文献题录；请从知网/万方/NoteExpress "
                            "导出为 RIS 或 BibTeX（.ris/.bib）格式后重试"
                        ),
                    )
            source_row = await ingest_with_change_tracking(
                resolved,
                name=resolved.name,
                file_rel_path=rel_path,
                replace=replace,
                source_type=source_type,
            )
            saved.append({**source_row, "path": rel_path})
            if path_citation_fmt:
                note_type = "standard" if source_type == "standard" else "paper"
                path_result = await asyncio.to_thread(
                    _import_citation_payload,
                    store=store,
                    root=root,
                    entries=path_citation_entries,
                    origin=f"{resolved.name} ({path_citation_fmt.upper()})",
                    source_type=note_type,
                )
                path_created = _merge_citation_result(
                    resolved.name, path_citation_fmt, path_result,
                )
                for row in path_created:
                    saved.append({**row, "citation_entry": True})
    response: dict[str, Any] = {
        "ok": True,
        "sources": saved,
        "items": saved,
        "replaced_source_ids": replaced_source_ids,
    }
    if last_tabular_path is not None:
        response["path"] = last_tabular_path
        response["profile"] = last_tabular_profile
        response["tabular_paths"] = tabular_paths
    if citation_summary["files"]:
        response["citation_import"] = citation_summary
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
    with _BIB_WRITE_LOCK:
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
        _, ris_entries = parse_citation_text(ris_text, fmt="ris")
        if not ris_entries:
            raise HTTPException(status_code=422, detail="无法解析 RIS 内容")
        entries.extend(ris_entries)

    if bib_text:
        _, bib_entries = parse_citation_text(bib_text, fmt="bib")
        if not bib_entries:
            raise HTTPException(status_code=422, detail="无法解析 BibTeX 内容")
        entries.extend(bib_entries)

    valid_entries: list[dict[str, Any]] = []
    failed_entries: list[dict[str, Any]] = []
    entry_warnings: list[str] = []
    for idx, raw_entry in enumerate(entries, start=1):
        cleaned_entry, warnings, errors = normalize_citation_entry(raw_entry)
        if errors:
            label = str(cleaned_entry.get("title") or raw_entry.get("title") or "").strip()
            failed_entries.append({
                "index": idx,
                "title": label or f"第 {idx} 条",
                "reason": "；".join(errors),
                "warnings": warnings,
            })
            continue
        entry_warnings.extend(warnings)
        valid_entries.append(cleaned_entry)
    if not valid_entries:
        detail = "没有可导入的有效文献"
        if failed_entries:
            detail += "：" + "；".join(
                f"{item['title']}：{item['reason']}" for item in failed_entries[:5]
            )
        raise HTTPException(status_code=422, detail=detail)
    entries = valid_entries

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
            tmp_dir = root / ".ra" / "uploads"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            tmp_note = tmp_dir / f"{uuid.uuid4().hex}.md"
            tmp_note.write_text(
                _citation_note_text(entry, final_key, origin="标识符/题录文本导入"),
                encoding="utf-8",
            )
            try:
                source_row = await asyncio.to_thread(
                    store.ingest_file,
                    tmp_note,
                    name=_citation_note_name(entry, final_key),
                )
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
        "imported_count": len(imported),
        "bib_keys": [key for key, _ in sync_results],
        "pdf_downloaded": any_pdf_downloaded,
        "failed_count": len(failed_entries),
        "failed_entries": failed_entries,
        "warnings": entry_warnings,
    }


@router.post("/sources/import-zotero")
async def import_zotero_sources(request: Request):
    """List collections or import items/PDFs from a local Zotero data directory (read-only)."""
    from . import routes as _routes

    body = await _routes._json_dict(request)
    action = str(body.get("action") or "import").strip().lower()
    if action not in {"list", "import"}:
        raise HTTPException(status_code=422, detail="action 必须为 'list' 或 'import'")

    raw_data_dir = str(body.get("data_dir") or "").strip() or None
    collection_name = str(body.get("collection_name") or "").strip() or None
    limit_raw = body.get("limit", 50)
    try:
        limit = max(1, min(int(limit_raw), 500))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="limit 必须为正整数") from exc

    if action == "list":
        try:
            collections = await asyncio.to_thread(list_zotero_collections, raw_data_dir)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"读取 Zotero 目录失败: {exc}") from exc
        return {
            "ok": True,
            "action": "list",
            "collections": collections,
        }

    store = getattr(request.app.state, "source_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="资料库不可用")

    root = Path(str(getattr(request.app.state, "cwd", None) or _routes._project_root(request))).resolve()
    uploads_dir = root / "sources" / "uploads"
    source_type = str(body.get("source_type") or "paper").strip() or "paper"

    try:
        result = await asyncio.to_thread(
            import_zotero_collection,
            raw_data_dir,
            store,
            collection_name=collection_name,
            limit=limit,
            uploads_dir=uploads_dir,
            workspace_root=root,
            source_type=source_type,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Zotero 导入失败: {exc}") from exc
    return result


@router.post("/sources/import-oa")
async def import_oa_source(request: Request):
    """Resolve an identifier or direct OA PDF URL, download PDF, and ingest into SourceStore."""
    from . import routes as _routes

    store = getattr(request.app.state, "source_store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="资料库不可用")

    body = await _routes._json_dict(request)
    identifier_or_url = str(
        body.get("identifier_or_url") or body.get("identifier") or body.get("url") or ""
    ).strip()
    if not identifier_or_url:
        raise HTTPException(status_code=422, detail="identifier_or_url 不能为空")

    name = str(body.get("name") or "").strip() or None
    source_type = str(body.get("source_type") or "paper").strip() or "paper"
    replace = _is_truthy(body.get("replace"))
    sync_bib = _is_truthy(body.get("sync_bib", True))

    root = Path(str(getattr(request.app.state, "cwd", None) or _routes._project_root(request))).resolve()
    uploads_dir = root / "sources" / "uploads"

    try:
        result = await asyncio.to_thread(
            fetch_and_ingest_oa_pdf,
            identifier_or_url,
            store,
            dest_dir=uploads_dir,
            workspace_root=root,
            name=name,
            source_type=source_type,
            replace=replace,
        )
    except ValueError as exc:
        msg = str(exc)
        status = 404 if "not found" in msg.lower() or "no open-access" in msg.lower() else 422
        raise HTTPException(status_code=status, detail=msg) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"OA 全文获取或入库失败: {exc}") from exc

    entry = result.get("entry") or {}
    bib_key = ""
    added_to_bib = False
    if sync_bib and entry.get("title") and (entry.get("doi") or entry.get("authors")):
        bib_path = root / "references" / "project_library.bib"
        sync_res = await asyncio.to_thread(sync_entries_to_bib, bib_path, [entry])
        if sync_res:
            bib_key, added_to_bib = sync_res[0]

    return {
        **result,
        "bib_key": bib_key,
        "added_to_bib": added_to_bib,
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
    filename = str(source.get("name") or target.name)
    mime_base = (mime or "").split(";", 1)[0].strip().lower()
    # 显式禁止 SVG / HTML 等含脚本载体 inline 渲染，防同源 XSS。
    unsafe_inline = (
        mime_base in _UNSAFE_INLINE_MIMES
        or target.suffix.lower() in _UNSAFE_INLINE_EXTENSIONS
        or Path(filename).suffix.lower() in _UNSAFE_INLINE_EXTENSIONS
    )
    inline_ok = (
        not download
        and not unsafe_inline
        and mime is not None
        and (mime.startswith("image/") or mime == "application/pdf" or mime.startswith("text/"))
    )
    disposition = "inline" if inline_ok else "attachment"
    return FileResponse(
        path=str(target),
        media_type=mime or "application/octet-stream",
        headers={
            "Content-Disposition": _content_disposition(disposition, filename),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete("/sources/{source_id}")
async def delete_source(source_id: str, request: Request):
    from . import routes as _routes

    store = getattr(request.app.state, "source_store", None)
    if store is None:
        raise HTTPException(status_code=404, detail="资料不存在")
    existing = await asyncio.to_thread(store.get_source, source_id)
    if existing is None or not await asyncio.to_thread(store.delete_source, source_id):
        raise HTTPException(status_code=404, detail="资料不存在")
    rel_path = str(existing.get("file_path") or "").strip()
    if rel_path:
        root = Path(str(getattr(request.app.state, "cwd", None) or _routes._project_root(request))).resolve()
        await asyncio.to_thread(_cleanup_deleted_upload, store, root, rel_path)
    return {"ok": True, "source_id": source_id}
