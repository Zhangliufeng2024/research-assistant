"""REST API sub-router for portable project archive export and bounded ZIP import.

从 ``research_assistant/web/routes.py`` 拆分（Phase 5 模块化）。
所有上限常量及可被测试 monkeypatch 的辅助符号均经 ``_routes_override`` 向后兼容解析。

API 冻结标记（V2 阶段 4-2）：``POST /api/project/import`` 前端暂无消费者，按非破坏性
冻结方案保留为实验性接口（OpenAPI summary ``[experimental]``，响应头
``X-RA-API-Status: experimental``）；后续决策（接线或删除）见 ``PROJECT_STATUS.md``。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from ..core import safe_resolve
from .routes_papers import (
    _content_disposition,
    _is_sensitive_export_path,
    _routes_override,
    _unlink_quietly,
)

if TYPE_CHECKING:
    from ..runtime.platform_store import PlatformStore

router = APIRouter()

#: 研究包导入的解压上限（P0-6 / BUG-WEB-9：请求体流式限流 + zip bomb 防护）。
MAX_IMPORT_ARCHIVE_BYTES = 1024 * 1024 * 1024  # 压缩包请求体上限 1GB
MAX_IMPORT_UNCOMPRESSED_BYTES = 2 * 1024**3    # 解压后总量 2GB
MAX_IMPORT_SINGLE_FILE_BYTES = 1024**3         # 单文件 1GB
MAX_IMPORT_METADATA_BYTES = 32 * 1024 * 1024   # 清单 / 来源元数据上限 32MB
_IMPORT_CHUNK_BYTES = 64 * 1024                # 流式分块读写尺寸 64KB

_ORIG_SAFE_RESOLVE = safe_resolve


def _project_root(request: Request) -> Path:
    project = getattr(request.app.state, "project", {}) or {}
    return Path(str(project.get("root") or request.app.state.cwd)).resolve()


def _list_all_sources(source_store: Any) -> list[dict[str, Any]]:
    """Return all source records, preferring list_all_sources() with safe fallback."""
    list_all = getattr(source_store, "list_all_sources", None)
    if callable(list_all):
        return list(list_all())
    return list(source_store.list_sources(limit=500))


def _build_project_export_zip(root: Path, manifest: dict, sources: list) -> Path:
    """流式打包工作区导出包到临时 ZIP 文件（防大项目导出 OOM；同步重 IO 经线程池调用）。"""
    safe_resolve_fn = _routes_override("safe_resolve", safe_resolve, _ORIG_SAFE_RESOLVE)
    base_resolved = root.resolve()
    excluded = {".ra", ".git", "__pycache__", "node_modules", ".pytest_cache", ".mypy_cache", "build", "dist"}
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix="ra_project_export_", suffix=".zip", delete=False,
        ) as tmp_file:
            tmp_path = Path(tmp_file.name)
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("research_manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            zf.writestr("sources.json", json.dumps(sources, ensure_ascii=False, indent=2))
            for path in sorted(base_resolved.rglob("*")):
                if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                    continue
                cur = path.parent
                has_link_ancestor = False
                while cur != base_resolved and cur != cur.parent:
                    if cur.is_symlink() or getattr(cur, "is_junction", lambda: False)():
                        has_link_ancestor = True
                        break
                    cur = cur.parent
                if has_link_ancestor:
                    continue
                try:
                    resolved = safe_resolve_fn(path, base_resolved)
                    rel = resolved.relative_to(base_resolved)
                except (ValueError, OSError):
                    continue
                if not resolved.is_file():
                    continue
                if any(part in excluded for part in rel.parts) or _is_sensitive_export_path(rel):
                    continue
                zf.write(resolved, arcname=f"workspace/{rel.as_posix()}")
        return tmp_path
    except BaseException:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


_ORIG_BUILD_PROJECT_EXPORT_ZIP = _build_project_export_zip


def _build_project_export_bytes(root: Path, manifest: dict, sources: list) -> bytes:
    """向后兼容辅助函数：打包工作区导出包并返回字节（底层复用临时文件流式打包）。"""
    build_zip = _routes_override(
        "_build_project_export_zip", _build_project_export_zip, _ORIG_BUILD_PROJECT_EXPORT_ZIP,
    )
    tmp_path = build_zip(root, manifest, sources)
    try:
        return tmp_path.read_bytes()
    finally:
        tmp_path.unlink(missing_ok=True)


@router.get("/project/export")
async def export_project(request: Request):
    """Export a portable research package (artifacts + auditable manifest), streaming from a temp file."""
    store = request.app.state.platform_store
    project_id = request.app.state.project["id"]
    manifest = await asyncio.to_thread(store.export_project_manifest, project_id)
    if not manifest:
        raise HTTPException(status_code=404, detail="项目不存在")
    source_store = getattr(request.app.state, "source_store", None)
    sources = await asyncio.to_thread(_list_all_sources, source_store) if source_store is not None else []
    root = _project_root(request)
    build_zip = _routes_override(
        "_build_project_export_zip", _build_project_export_zip, _ORIG_BUILD_PROJECT_EXPORT_ZIP,
    )
    tmp_zip = await asyncio.to_thread(build_zip, root, manifest, sources)
    name = str((manifest.get("project") or {}).get("name") or root.name).replace("/", "_").replace("\\", "_")
    try:
        return FileResponse(
            path=str(tmp_zip),
            media_type="application/zip",
            headers={"Content-Disposition": _content_disposition("attachment", f"{name}.research.zip")},
            background=BackgroundTask(_unlink_quietly, tmp_zip),
        )
    except BaseException:
        _unlink_quietly(tmp_zip)
        raise


def _validate_import_rel_path(name: str, root: Path, excluded: set[str]) -> tuple[Path, Path]:
    """Validate a workspace ZIP entry path and resolve it inside *root*."""
    safe_resolve_fn = _routes_override("safe_resolve", safe_resolve, _ORIG_SAFE_RESOLVE)
    rel_str = name.removeprefix("workspace/")
    if (
        not rel_str
        or rel_str.startswith("/")
        or ":" in rel_str
        or "\x00" in rel_str
    ):
        raise HTTPException(status_code=422, detail="研究包包含不安全路径")
    rel = Path(rel_str)
    if (
        rel.is_absolute()
        or rel.drive
        or not rel.parts
        or ".." in rel.parts
        or any(part in excluded or part.startswith(".") or ":" in part for part in rel.parts)
    ):
        raise HTTPException(status_code=422, detail="研究包包含不安全路径")
    try:
        resolved = safe_resolve_fn(root / rel, root)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="研究包包含不安全路径") from exc
    return rel, resolved


def _verify_zip_entry_stream(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    rel: Path,
    *,
    verified_total: int,
) -> int:
    """Stream-decompress one ZIP entry to verify true size before any DB/disk mutation."""
    max_single = int(_routes_override(
        "MAX_IMPORT_SINGLE_FILE_BYTES", MAX_IMPORT_SINGLE_FILE_BYTES, MAX_IMPORT_SINGLE_FILE_BYTES,
    ))
    max_uncompressed = int(_routes_override(
        "MAX_IMPORT_UNCOMPRESSED_BYTES", MAX_IMPORT_UNCOMPRESSED_BYTES, MAX_IMPORT_UNCOMPRESSED_BYTES,
    ))
    entry_size = 0
    with archive.open(info, "r") as zsrc:
        while True:
            chunk = zsrc.read(_IMPORT_CHUNK_BYTES)
            if not chunk:
                break
            entry_size += len(chunk)
            if entry_size > max_single:
                raise HTTPException(
                    status_code=413,
                    detail=f"单个文件解压后超过上限（实际 {entry_size} 字节）：{rel.as_posix()}",
                )
            if verified_total + entry_size > max_uncompressed:
                raise HTTPException(
                    status_code=413,
                    detail="研究包解压后总量超过上限（疑似压缩包炸弹），已拒绝导入且未写入任何文件",
                )
    return verified_total + entry_size


def _read_bounded_zip_entry(
    archive: zipfile.ZipFile,
    name: str,
    *,
    max_bytes: int | None = None,
) -> bytes | None:
    """Read a metadata ZIP entry with ZipInfo file_size and chunked stream bounds."""
    default_meta_limit = int(_routes_override(
        "MAX_IMPORT_METADATA_BYTES", MAX_IMPORT_METADATA_BYTES, MAX_IMPORT_METADATA_BYTES,
    ))
    limit = default_meta_limit if max_bytes is None else max_bytes
    try:
        info = archive.getinfo(name)
    except KeyError:
        return None
    if info.file_size > limit:
        raise HTTPException(
            status_code=413,
            detail=f"研究包元数据 {name} 超过大小上限（疑似压缩包炸弹），已拒绝导入且未写入任何文件",
        )
    chunks: list[bytes] = []
    total = 0
    with archive.open(info, "r") as zsrc:
        while True:
            chunk = zsrc.read(_IMPORT_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise HTTPException(
                    status_code=413,
                    detail=f"研究包元数据 {name} 解压后超过大小上限（疑似压缩包炸弹），已拒绝导入且未写入任何文件",
                )
            chunks.append(chunk)
    return b"".join(chunks)


def _execute_project_import(
    archive_path: Path,
    *,
    root: Path,
    conflict: str,
    platform_store: PlatformStore,
    project_id: str,
    source_store: Any,
) -> dict[str, Any]:
    """Verify and extract an uploaded project archive off the event loop."""
    safe_resolve_fn = _routes_override("safe_resolve", safe_resolve, _ORIG_SAFE_RESOLVE)
    max_single = int(_routes_override(
        "MAX_IMPORT_SINGLE_FILE_BYTES", MAX_IMPORT_SINGLE_FILE_BYTES, MAX_IMPORT_SINGLE_FILE_BYTES,
    ))
    max_uncompressed = int(_routes_override(
        "MAX_IMPORT_UNCOMPRESSED_BYTES", MAX_IMPORT_UNCOMPRESSED_BYTES, MAX_IMPORT_UNCOMPRESSED_BYTES,
    ))
    try:
        archive = zipfile.ZipFile(archive_path, "r")
    except zipfile.BadZipFile as exc:
        raise HTTPException(status_code=422, detail="不是有效的研究包") from exc
    imported: list[str] = []
    conflicts: list[str] = []
    excluded = {".ra", ".git", "__pycache__", "node_modules", "build", "dist"}
    stage_dir: Path | None = None
    try:
        safe_entries: list[tuple[zipfile.ZipInfo, Path, Path]] = []
        total_uncompressed = 0
        verified_uncompressed = 0
        for info in archive.infolist():
            name = info.filename.replace("\\", "/")
            if not name.startswith("workspace/") or name.endswith("/"):
                continue
            rel, target = _validate_import_rel_path(name, root, excluded)
            if info.file_size > max_single:
                raise HTTPException(
                    status_code=413,
                    detail=f"单个文件解压后超过 {max_single // 1024**3}GB：{rel.as_posix()}",
                )
            total_uncompressed += info.file_size
            if total_uncompressed > max_uncompressed:
                raise HTTPException(
                    status_code=413,
                    detail=(
                        f"研究包解压后总量超过 {max_uncompressed // 1024**3}GB"
                        "（疑似压缩包炸弹），已拒绝导入且未写入任何文件"
                    ),
                )
            verified_uncompressed = _verify_zip_entry_stream(
                archive, info, rel, verified_total=verified_uncompressed,
            )
            safe_entries.append((info, rel, target))

        manifest_bytes = _read_bounded_zip_entry(archive, "research_manifest.json")
        sources_bytes = _read_bounded_zip_entry(archive, "sources.json")

        manifest: dict = {}
        if manifest_bytes is not None:
            try:
                decoded = json.loads(manifest_bytes.decode("utf-8"))
                if isinstance(decoded, dict):
                    manifest = decoded
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass

        # Extract and validate ALL entries into a temp staging dir before mutating
        # target workspace files or committing the DB manifest.
        stage_parent = root / ".ra"
        stage_parent.mkdir(parents=True, exist_ok=True)
        stage_dir = Path(tempfile.mkdtemp(prefix=".import_stage_", dir=str(stage_parent)))
        staged_items: list[tuple[Path, Path, Path]] = []
        planned_targets: set[Path] = set()
        written_uncompressed = 0
        for idx, (info, rel, target) in enumerate(safe_entries):
            if target.exists():
                conflicts.append(rel.as_posix())
                if conflict == "skip":
                    continue
                if conflict == "rename":
                    stem, suffix = target.stem, target.suffix
                    index = 1
                    while target.exists() or target in planned_targets:
                        target = target.with_name(f"{stem}.import-{index}{suffix}")
                        index += 1
            planned_targets.add(target)
            staged_file = stage_dir / f"entry_{idx}"
            entry_written = 0
            with archive.open(info, "r") as zsrc, open(staged_file, "wb") as dst:
                while True:
                    chunk = zsrc.read(_IMPORT_CHUNK_BYTES)
                    if not chunk:
                        break
                    entry_written += len(chunk)
                    if entry_written > max_single:
                        raise HTTPException(
                            status_code=413,
                            detail=f"单个文件解压后超过上限（实际 {entry_written} 字节）：{rel.as_posix()}",
                        )
                    written_uncompressed += len(chunk)
                    if written_uncompressed > max_uncompressed:
                        raise HTTPException(
                            status_code=413,
                            detail="研究包解压后总量超过上限（疑似压缩包炸弹），导入已中止",
                        )
                    dst.write(chunk)
            staged_items.append((staged_file, rel, target))

        placed_new: list[Path] = []
        backups: list[tuple[Path, Path]] = []
        try:
            for idx, (staged_file, rel, target) in enumerate(staged_items):
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    backup_file = stage_dir / f"backup_{idx}"
                    os.replace(target, backup_file)
                    backups.append((backup_file, target))
                else:
                    placed_new.append(target)
                os.replace(staged_file, target)
                imported.append(rel.as_posix())
            imported_rows = (
                platform_store.import_project_manifest(project_id, manifest) if manifest else {}
            )
        except BaseException:
            for p in placed_new:
                p.unlink(missing_ok=True)
            for backup_file, orig_target in reversed(backups):
                if backup_file.exists():
                    try:
                        os.replace(backup_file, orig_target)
                    except OSError:
                        pass
            raise

        sources_imported = 0
        if source_store is not None:
            raw_sources: object = []
            if sources_bytes is not None:
                try:
                    raw_sources = json.loads(sources_bytes.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    raw_sources = []
            if isinstance(raw_sources, list) and raw_sources:
                existing_names = {
                    str(item.get("name"))
                    for item in _list_all_sources(source_store)
                }
                for src in raw_sources:
                    if not isinstance(src, dict):
                        continue
                    src_name = str(src.get("name") or "").strip()
                    if not src_name or src_name in existing_names:
                        continue
                    match_path = next(
                        (
                            safe_resolve_fn(root / rel_str, root)
                            for rel_str in imported
                            if Path(rel_str).name == src_name
                        ),
                        None,
                    )
                    if match_path is not None and match_path.is_file():
                        source_store.ingest_file(match_path, src_name)
                        existing_names.add(src_name)
                        sources_imported += 1
    finally:
        archive.close()
        if stage_dir is not None:
            shutil.rmtree(stage_dir, ignore_errors=True)
    return {
        "ok": True,
        "imported": imported,
        "conflicts": conflicts,
        "conflict_strategy": conflict,
        "imported_rows": imported_rows,
        "sources_imported": sources_imported,
        "skipped_existing": conflict == "skip",
    }


@router.post("/project/import", summary="[experimental] 导入研究包（ZIP）")
async def import_project(
    request: Request,
    response: Response,
    overwrite: bool | None = None,
    conflict: str = "skip",
):
    """Merge a package with explicit skip/overwrite/rename conflict semantics.

    [experimental] 冻结接口：前端暂无消费者；响应头 ``X-RA-API-Status: experimental``。
    """
    response.headers["X-RA-API-Status"] = "experimental"
    max_archive = int(_routes_override(
        "MAX_IMPORT_ARCHIVE_BYTES", MAX_IMPORT_ARCHIVE_BYTES, MAX_IMPORT_ARCHIVE_BYTES,
    ))
    if overwrite is not None:
        conflict = "overwrite" if overwrite else "skip"
    if conflict not in {"skip", "overwrite", "rename"}:
        raise HTTPException(status_code=422, detail="conflict 必须是 skip、overwrite 或 rename")
    content_length_raw = request.headers.get("content-length")
    if content_length_raw is not None:
        try:
            content_length = int(content_length_raw)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="无效的 Content-Length 头") from exc
        if content_length < 0 or content_length > max_archive:
            raise HTTPException(status_code=413, detail="研究包过大")
    root = _project_root(request)
    tmp_path: Path | None = None
    total_bytes = 0
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".zip") as tmp_file:
            tmp_path = Path(tmp_file.name)
            async for chunk in request.stream():
                if not chunk:
                    continue
                total_bytes += len(chunk)
                if total_bytes > max_archive:
                    raise HTTPException(status_code=413, detail="研究包过大")
                await asyncio.to_thread(tmp_file.write, chunk)
        return await asyncio.to_thread(
            _execute_project_import,
            tmp_path,
            root=root,
            conflict=conflict,
            platform_store=request.app.state.platform_store,
            project_id=request.app.state.project["id"],
            source_store=getattr(request.app.state, "source_store", None),
        )
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
