"""工作区 API（R5 计划 R1：W1-W4；R8 增运行时切换 POST /workspace/root）。

约定：工作区根保存在 ``app.state.cwd``；未初始化 state 的轻量测试才回退
到 ``Path.cwd()``。所有端点的 ``path`` 参数均相对该根解析，且必须通过
:func:`research_assistant.core.safe_resolve` 围栏校验：越界一律 403、
目标不存在 404。路由本身不带 ``/api`` 前缀，由 app.py 以
``prefix="/api"`` 挂载（与 web/routes.py 同一惯例）。

R8 运行时切换（POST /workspace/root）只更新 app state，不改变进程 CWD；
避免并发请求、后台任务和第三方库的相对路径语义被全局切换污染。
"""

import asyncio
import logging
import mimetypes
import os
import platform
import re
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from ..artifacts import ArtifactVersionStore
from ..artifacts.versioning import SnapshotMissingError
from ..config import load_project_env, resolve_model
from ..core import ensure_output_folder, safe_resolve, setup_claude_skills
from ..profiles import (
    get_profile,
    list_profiles,
    load_workspace_profile,
    save_workspace_profile,
)
from .chat_state import _valid_session_id
from .routes_papers import _content_disposition

router = APIRouter()
logger = logging.getLogger(__name__)
_SWITCH_LOCK = asyncio.Lock()

#: W2 目录清单忽略项：版本库 / 字节码缓存 / 内部状态 / 前端依赖目录。
_IGNORE_DIRS = frozenset({".git", "__pycache__", ".ra", "node_modules"})

#: W3 文本预览字节上限：超过即截断并置 truncated=True。
TEXT_PREVIEW_LIMIT = 256 * 1024

#: W3 docx 预览最多抽取的正文段落数（表格单元格文本另行全部拼接后再统一截断）。
DOCX_PARAGRAPH_LIMIT = 200

#: W4 禁止经系统默认程序直接打开的可执行/脚本扩展名（防止一键触发代码执行）。
_DANGEROUS_OPEN_EXTENSIONS = frozenset(
    {".exe", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".msi", ".scr", ".com", ".lnk", ".sh"}
)


def _root_of(request: Request) -> Path:
    """Return the request-scoped application workspace root."""
    return Path(getattr(request.app.state, "cwd", None) or Path.cwd()).resolve()


def _version_store(request: Request) -> ArtifactVersionStore:
    return ArtifactVersionStore(_root_of(request))


@router.get("/workspace/changes")
async def list_workspace_changes(
    request: Request,
    limit: int = 200,
    path: str | None = None,
):
    items = _version_store(request).list(limit)
    if path and path.strip():
        norm = path.strip().replace("\\", "/").strip("/")
        if norm:
            items = [
                it
                for it in items
                if (p := str(it.get("path") or "").replace("\\", "/").strip("/")) == norm
                or p.startswith(f"{norm}/")
            ]
    return items


@router.get("/workspace/changes/{change_id}")
async def get_workspace_change(change_id: str, request: Request):
    try:
        return _version_store(request).diff(change_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="变更不存在") from exc


@router.get("/workspace/changes/{change_id}/redline")
async def export_workspace_change_redline(change_id: str, request: Request):
    vstore = _version_store(request)
    record = vstore.get(change_id)
    if record is None:
        raise HTTPException(status_code=404, detail="变更不存在")
    rel_path = str(record.get("path") or "")
    if not rel_path.lower().endswith(".docx"):
        raise HTTPException(status_code=400, detail="仅支持 .docx 文件导出 Word 修订版")
    before_path = vstore.snapshot_path(change_id, "before")
    after_path = vstore.snapshot_path(change_id, "after")
    if before_path is None or after_path is None:
        raise HTTPException(
            status_code=409,
            detail="该变更缺少前后两版 .docx 快照（如新建文件或快照已清理），无法生成 Word 修订版",
        )

    def _build_redline() -> bytes:
        from ..docgen.docx_diff import export_tracked_changes_docx

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "redline.docx"
            export_tracked_changes_docx(before_path, after_path, out_path)
            return out_path.read_bytes()

    try:
        data = await asyncio.to_thread(_build_redline)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"生成 Word 修订版失败：{exc}") from exc

    stem = Path(rel_path).stem or "document"
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": _content_disposition("attachment", f"{stem}_修订版.docx")},
    )


class RestoreChangePayload(BaseModel):
    side: str = "before"


@router.post("/workspace/changes/{change_id}/restore")
async def restore_workspace_change(
    change_id: str, payload: RestoreChangePayload, request: Request,
):
    try:
        return _version_store(request).restore(change_id, payload.side)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="变更不存在") from exc
    except SnapshotMissingError as exc:
        # A+ 阶段 1 / F-1：快照已被清理（如 Janitor 容量淘汰）。
        #
        # 旧实现会把它当成「这一侧当时没有文件」而删除目标文件——恢复按钮
        # 变成销毁按钮。这里改为 409 并给出可操作的文案，用户的文件毫发无损。
        raise HTTPException(
            status_code=409,
            detail=(
                f"{exc}。该快照可能已被磁盘清理策略淘汰，"
                "为避免误删当前文件已拒绝恢复。可改用「变更」页的其它版本，"
                "或手动重建该文件。"
            ),
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

#: W3 视为文本读取的扩展名（小写、含点）；无扩展名的小文件同样按文本处理。
_TEXT_EXTENSIONS = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".rst",
        ".py",
        ".js",
        ".mjs",
        ".cjs",
        ".ts",
        ".tsx",
        ".jsx",
        ".json",
        ".csv",
        ".tsv",
        ".bib",
        ".log",
        ".yaml",
        ".yml",
        ".tex",
        ".html",
        ".htm",
        ".css",
        ".scss",
        ".xml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".sh",
        ".bat",
        ".ps1",
        ".sql",
    }
)


def _fence(path: str | None, root: Path) -> Path:
    """把请求路径解析进工作区根之内，越界抛 403。

    绝对路径、盘符路径、``..`` 回溯（含 URL 编码形式）在「根 + 参数」
    拼接后都会落到根外，统一交给 safe_resolve 拦截。
    """
    raw = (path or "").strip()
    candidate = root / raw if raw else root
    try:
        return safe_resolve(candidate, root)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="路径越界，拒绝访问") from exc


#: 预览/下载端点的敏感目标前缀（P1-5 扩展）。
#:
#: 匹配规则：相对路径**任一段**以下列任一前缀开头即拒绝（startswith，因此
#: ``.env.local``、``.git-credentials``、``id_rsa.pub`` 一并覆盖）。
#:
#: 扩展动机：``switch_workspace_root`` 可把工作区根切到用户家目录，此时
#: ``GET /api/workspace/file?path=.ssh/id_rsa`` 就是一条现成的私钥读取通道
#: ——旧清单只有 ``.env/.ra/.git``，``.ssh``/``.aws``/``.netrc`` 全部可读。
_PROTECTED_PREFIXES = (
    # 环境变量 / 内部状态 / 版本库（原有三项）
    ".env", ".ra", ".git",
    # SSH / GPG 私钥与云凭证目录
    ".ssh", ".aws", ".gnupg", ".kube", ".docker",
    # 各类明文凭证文件
    ".npmrc",          # npm auth token
    ".netrc",          # 通用 host 凭证
    ".pypirc",         # PyPI token
    # 独立的 SSH 私钥文件（可能被复制出 .ssh 目录）
    "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa",
)

#: 预览/下载/打开端点禁止访问的私钥/证书扩展名（小写、含点）。
_PROTECTED_SUFFIXES = frozenset({".pem", ".key", ".p12", ".pfx"})


def _has_protected_part(parts: tuple[str, ...]) -> bool:
    return any(part.lower().startswith(_PROTECTED_PREFIXES) for part in parts)


def _is_allowed_ra_read(rel: Path, *, allow_tree_dir: bool = False) -> bool:
    """Return True for explicitly permitted read-only .ra/ paths.

    Permits:
    (a) ``.ra/outputs/<valid_session_id>/...`` (and ``.ra/outputs`` for tree).
    (b) ``<run_dir>/.ra/artifacts/plan.json`` (and ``<run_dir>/.ra/artifacts`` for tree).
    (c) ``.ra/analysis_runs/<valid_run_id>/...`` (and ``.ra/analysis_runs`` for tree).
    """
    parts = rel.parts
    if not parts:
        return False
    parts_lower = [part.lower() for part in parts]

    # (a) .ra/outputs/<valid_session_id>/...
    if len(parts) >= 2 and parts_lower[0] == ".ra" and parts_lower[1] == "outputs":
        if len(parts) == 2:
            return allow_tree_dir
        sid = parts[2]
        if not _valid_session_id(sid) or sid.startswith("."):
            return False
        return not _has_protected_part(parts[3:])

    # (b) <run_dir>/.ra/artifacts/plan.json
    if len(parts) >= 4 and parts_lower[-3:] == [".ra", "artifacts", "plan.json"]:
        return not _has_protected_part(parts[:-3])
    if allow_tree_dir and len(parts) >= 3 and parts_lower[-2:] == [".ra", "artifacts"]:
        return not _has_protected_part(parts[:-2])

    # (c) .ra/analysis_runs/<valid_run_id>/...
    if len(parts) >= 2 and parts_lower[0] == ".ra" and parts_lower[1] == "analysis_runs":
        if len(parts) == 2:
            return allow_tree_dir
        run_id = parts[2]
        if not _valid_session_id(run_id) or run_id.startswith("."):
            return False
        if len(parts) == 3:
            return allow_tree_dir and not _has_protected_part((run_id,))
        return not _has_protected_part(parts[2:])

    return False


def _is_protected_target(target: Path, root: Path, *, allow_tree_dir: bool = False) -> bool:
    """相对路径任一段命中敏感前缀或后缀命中敏感证书/私钥扩展名即拒绝。"""
    try:
        rel = target.relative_to(root)
    except ValueError:
        return True  # 围栏外的异常情况一律视为受保护
    if target.suffix.lower() in _PROTECTED_SUFFIXES:
        return True
    if _is_allowed_ra_read(rel, allow_tree_dir=allow_tree_dir):
        return False
    return _has_protected_part(rel.parts)


def _rel_posix(path: Path, root: Path) -> str:
    """相对工作区根的 POSIX 风格显示路径；不在根内时回退绝对路径。

    两侧都先 resolve：入参可能是未归一化的相对/混合分隔符路径
    （如 app.state.output_folder），而 ``relative_to`` 本身不做解析。
    """
    try:
        rel = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()
    return "" if rel == "." else rel  # 根本身显示为空串（树接口回显约定）


def _read_text_head(path: Path, size: int) -> tuple[str, bool]:
    """读文件头部 ≤TEXT_PREVIEW_LIMIT 字节并按 UTF-8 解码（非法字节替换）。"""
    with open(path, "rb") as fh:
        chunk = fh.read(TEXT_PREVIEW_LIMIT)
    return chunk.decode("utf-8", errors="replace"), size > len(chunk)


_DOCX_HEADING_RE = re.compile(r"^(?:Heading|标题)\s*([1-6])$", re.IGNORECASE)
_DOCX_REL_ID_RE = re.compile(r"^rId\d{1,6}$")
_DOCX_SAFE_IMAGE_TYPES = frozenset({
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/gif",
    "image/webp",
    "image/bmp",
})
_DOCX_MEDIA_MAX_BYTES = 20 * 1024 * 1024
_NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_NS_WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_NS_V = "urn:schemas-microsoft-com:vml"


def _docx_cell_text(cell: Any) -> str:
    """Format a docx table cell as single-line GFM table content."""
    raw = str(getattr(cell, "text", "") or "")
    cleaned = raw.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").strip()
    return cleaned.replace("|", "\\|")


def _docx_table_to_markdown(table: Any) -> str:
    """Render a python-docx Table as a GFM Markdown table, or empty string if empty."""
    rows = [[_docx_cell_text(cell) for cell in row.cells] for row in table.rows]
    col_count = max((len(row) for row in rows), default=0)
    if col_count == 0:
        return ""
    padded = [row + [""] * (col_count - len(row)) for row in rows]
    lines = [
        "| " + " | ".join(padded[0]) + " |",
        "| " + " | ".join(["---"] * col_count) + " |",
    ]
    for row in padded[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _sanitize_docx_alt(raw: str) -> str:
    cleaned = raw.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").strip()
    cleaned = cleaned.replace("[", "(").replace("]", ")")
    return cleaned or "Word 图片"


def _extract_docx_para_images(
    para: Any,
    related_parts: Mapping[str, Any] | None,
    rel_path: str,
    mtime_tag: str,
) -> list[str]:
    """Extract safe embedded images from a docx paragraph as authenticated Markdown image links."""
    if not related_parts or not rel_path:
        return []
    p_elem = getattr(para, "_p", None)
    if p_elem is None:
        return []

    encoded_path = quote(rel_path, safe="")
    blip_tag = f"{{{_NS_A}}}blip"
    docpr_tag = f"{{{_NS_WP}}}docPr"
    imagedata_tag = f"{{{_NS_V}}}imagedata"
    r_embed_attr = f"{{{_NS_REL}}}embed"
    r_id_attr = f"{{{_NS_REL}}}id"

    images: list[str] = []
    seen_ids: set[str] = set()
    last_alt = ""

    for elem in p_elem.iter():
        if elem.tag == docpr_tag:
            last_alt = str(elem.get("descr") or elem.get("name") or "").strip()
            continue
        rel_id = ""
        if elem.tag == blip_tag:
            rel_id = str(elem.get(r_embed_attr) or "").strip()
        elif elem.tag == imagedata_tag:
            rel_id = str(elem.get(r_id_attr) or "").strip()
        if not rel_id or rel_id in seen_ids or not _DOCX_REL_ID_RE.match(rel_id):
            continue
        part = related_parts.get(rel_id)
        if part is None:
            continue
        ctype = str(getattr(part, "content_type", "") or "").lower().split(";")[0].strip()
        if ctype not in _DOCX_SAFE_IMAGE_TYPES:
            continue
        seen_ids.add(rel_id)
        alt = _sanitize_docx_alt(last_alt)
        last_alt = ""
        v_qs = f"&v={quote(mtime_tag, safe='')}" if mtime_tag else ""
        images.append(
            f"![{alt}](/api/workspace/docx-media?path={encoded_path}&rel_id={rel_id}{v_qs})"
        )
    return images


def _docx_paragraph_to_markdown(
    para: Any,
    *,
    related_parts: Mapping[str, Any] | None = None,
    rel_path: str = "",
    mtime_tag: str = "",
) -> str:
    """Render a python-docx Paragraph as Markdown (embedded images + heading/body text)."""
    img_lines = _extract_docx_para_images(para, related_parts, rel_path, mtime_tag)
    text = str(getattr(para, "text", "") or "").strip()
    text_md = ""
    if text:
        style = getattr(para, "style", None)
        style_name = str(getattr(style, "name", "") or "").strip()
        match = _DOCX_HEADING_RE.match(style_name)
        if match:
            level = int(match.group(1))
            single_line = text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").strip()
            text_md = f"{'#' * level} {single_line}"
        else:
            text_md = text
    parts = [*img_lines]
    if text_md:
        parts.append(text_md)
    return "\n\n".join(parts)


def _docx_preview(
    target: Path,
    size: int | None = None,
    *,
    rel_path: str | None = None,
) -> dict | FileResponse:
    """按文档原始顺序抽取 docx 前 DOCX_PARAGRAPH_LIMIT 个段落（含内嵌图片与标题）与表格为 Markdown 预览。

    解析失败时降级为附件下载，避免单个损坏文档让预览端点报错。
    """
    stat = target.stat()
    if size is None:
        size = stat.st_size
    effective_rel_path = rel_path if rel_path is not None else target.name
    mtime_tag = str(stat.st_mtime_ns)
    try:
        from docx import Document  # 延迟导入：python-docx 导入开销较大
        from docx.oxml.ns import qn
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        document = Document(str(target))
        related_parts = getattr(document.part, "related_parts", None)
        blocks: list[str] = []
        para_count = 0
        p_tag = qn("w:p")
        tbl_tag = qn("w:tbl")
        for child in document.element.body:
            if child.tag == p_tag:
                if para_count >= DOCX_PARAGRAPH_LIMIT:
                    continue
                para_count += 1
                block = _docx_paragraph_to_markdown(
                    Paragraph(child, document),
                    related_parts=related_parts,
                    rel_path=effective_rel_path,
                    mtime_tag=mtime_tag,
                )
                if block:
                    blocks.append(block)
            elif child.tag == tbl_tag:
                block = _docx_table_to_markdown(Table(child, document))
                if block:
                    blocks.append(block)
    except Exception:
        return FileResponse(
            path=str(target),
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": _content_disposition("attachment", target.name)},
        )
    data = "\n\n".join(blocks).encode("utf-8")
    truncated = len(data) > TEXT_PREVIEW_LIMIT
    content = data[:TEXT_PREVIEW_LIMIT].decode("utf-8", errors="replace")
    return {"kind": "markdown", "content": content, "truncated": truncated, "size": size}


@router.get("/workspace")
async def get_workspace(request: Request):
    """W1 工作区名片：根目录、名称、输出目录显示路径、是否 git 仓库与双系统模式。"""
    root = _root_of(request)
    out_raw = getattr(request.app.state, "output_folder", None)
    output_folder = _rel_posix(Path(out_raw), root) if out_raw is not None else None
    prof = load_workspace_profile(root)
    return {
        "root": str(root),
        "name": root.name,
        "output_folder": output_folder,
        "has_git": (root / ".git").exists(),
        "profile": prof.id if prof else None,
        "profile_meta": prof.to_dict() if prof else None,
        "available_profiles": list_profiles(),
    }


class SwitchRootPayload(BaseModel):
    path: str
    profile: str | None = None


class WorkspaceProfilePayload(BaseModel):
    profile: str | None = None


@router.put("/workspace/profile")
async def put_workspace_profile(payload: WorkspaceProfilePayload, request: Request):
    """切换或重置当前工作区的双系统模式（sci_en / cn_eng / null）。"""
    if payload.profile is not None and payload.profile.strip():
        if get_profile(payload.profile) is None:
            raise HTTPException(
                status_code=422,
                detail=f"无效的工作区系统模式：{payload.profile}",
            )
    root = _root_of(request)
    prof = save_workspace_profile(root, payload.profile)
    return {
        "ok": True,
        "root": str(root),
        "profile": prof.id if prof else None,
        "profile_meta": prof.to_dict() if prof else None,
    }


def _bootstrap_workspace_sync(target: Path) -> dict[str, Any]:
    """Run synchronous FS and SQLite workspace bootstrap work off the event loop."""
    from ..context import SourceStore
    from ..runtime import BackgroundTaskHub, PlatformStore

    # 技能随新根重同步：冻结包内 .claude 在 research_assistant/ 下，
    # 开发态在仓库根——两级探测与 desktop.bundle_root 的取法互补。
    package_dir = Path(__file__).parent.parent.absolute()
    if not (package_dir / ".claude").exists():
        package_dir = package_dir.parent
    setup_claude_skills(package_dir, target)
    output_folder = ensure_output_folder(target)  # writing_outputs 就绪
    load_project_env(target)  # 全局 + 新工作区 .env
    new_model = resolve_model(None)
    # Switch the portable project catalog together with the filesystem root.
    # Existing background tasks keep their captured absolute paths and hub;
    # new work is registered in the newly selected project database.
    platform_store = PlatformStore(target / ".ra" / "platform.sqlite3")
    platform_store.mark_orphaned_running_tasks()
    project = platform_store.ensure_project(target)
    task_hub = BackgroundTaskHub(platform_store)
    source_store = SourceStore(target / ".ra" / "sources.sqlite3")
    try:
        ArtifactVersionStore(target).reconcile_snapshots()
    except Exception as exc:  # noqa: BLE001 — 启动/切换路径绝不能因治理逻辑失败而中断
        logger.warning("reconcile_snapshots 失败: %s", exc, exc_info=True)
    return {
        "output_folder": output_folder,
        "model": new_model,
        "platform_store": platform_store,
        "project": project,
        "task_hub": task_hub,
        "source_store": source_store,
    }


@router.post("/workspace/root")
async def switch_workspace_root(payload: SwitchRootPayload, request: Request):
    """R8 反馈 #1：运行时切换工作区根（Claude Desktop 式界面内添加工作目录）。

    切换只刷新 ``app.state`` 的 cwd / output_folder / model；随后重建输出
    目录与技能、重载配置（全局 .env + 新工作区覆盖层）。

    语义边界（有意为之）：
    - 生成任务运行中仍 409 拒绝，避免 UI 与任务所属工作区产生歧义。
    - 已打开的会话连接不受影响：其 ToolRegistry 在连接时捕获了旧工作区
      的**绝对路径**，进行中的回合继续写原目录（会话属于原工作区，语义
      正确）；新建会话/重连即用新根。
    """
    raw = payload.path.strip().strip('"').strip("'")
    if not raw:
        raise HTTPException(status_code=422, detail="请提供工作目录路径")
    target = Path(os.path.expandvars(raw)).expanduser()
    if not target.is_absolute():
        raise HTTPException(status_code=422, detail="请提供绝对路径")
    target = target.resolve()
    if not target.is_dir():
        raise HTTPException(status_code=404, detail=f"目录不存在：{target}")

    requested_profile: str | None = None
    if payload.profile is not None and payload.profile.strip():
        if get_profile(payload.profile) is None:
            raise HTTPException(
                status_code=422,
                detail=f"无效的工作区系统模式：{payload.profile}",
            )
        requested_profile = payload.profile.strip()

    async with _SWITCH_LOCK:
        if _root_of(request) == target:
            prof = (
                save_workspace_profile(target, requested_profile)
                if requested_profile is not None
                else load_workspace_profile(target)
            )
            return {
                "ok": True,
                "root": str(target),
                "unchanged": True,
                "profile": prof.id if prof else None,
            }

        tasks_reg = getattr(request.app.state, "active_tasks", None)
        busy = [
            tid
            for tid, t in (tasks_reg or {}).items()
            if not tid.startswith("chat:") and t.get("status") in ("running", "stopping")
        ]
        hub = getattr(request.app.state, "task_hub", None)
        hub_busy = [
            tid
            for tid, h in (getattr(hub, "handles", None) or {}).items()
            if getattr(h, "status", None) in ("queued", "running", "stopping")
        ]
        analysis_tasks = getattr(request.app.state, "analysis_tasks", None)
        analysis_busy = [
            t for t in (analysis_tasks or ())
            if hasattr(t, "done") and not t.done()
        ]
        if busy or hub_busy or analysis_busy:
            raise HTTPException(
                status_code=409, detail="有生成任务正在运行，请等待完成（或先停止）再切换工作目录"
            )

        boot = await asyncio.to_thread(_bootstrap_workspace_sync, target)
        from ..runtime import build_task_dispatcher, start_janitor_loop

        platform_store = boot["platform_store"]
        project = boot["project"]
        task_hub = boot["task_hub"]
        source_store = boot["source_store"]
        new_model = boot["model"]
        output_folder = boot["output_folder"]

        new_dispatcher = build_task_dispatcher(
            store=platform_store, hub=task_hub, cwd=target,
            project=project, source_store=source_store,
            default_model=new_model,
        )

        old_janitor = getattr(request.app.state, "janitor_task", None)
        if old_janitor is not None and not old_janitor.done():
            old_janitor.cancel()
            await asyncio.gather(old_janitor, return_exceptions=True)

        # 集中同步替换 app.state 关键字段，避免 await 期间出现新旧工作区状态撕裂
        request.app.state.cwd = target
        request.app.state.output_folder = output_folder
        request.app.state.model = new_model
        request.app.state.platform_store = platform_store
        request.app.state.project = project
        request.app.state.task_hub = task_hub
        request.app.state.source_store = source_store
        request.app.state.task_dispatcher = new_dispatcher
        request.app.state.janitor_task = start_janitor_loop(target, platform_store)
        from ..desktop import reconfigure_logging
        await asyncio.to_thread(reconfigure_logging, target)
        prof = (
            save_workspace_profile(target, requested_profile)
            if requested_profile is not None
            else load_workspace_profile(target)
        )
        return {
            "ok": True,
            "root": str(target),
            "output_folder": str(output_folder),
            "profile": prof.id if prof else None,
        }


@router.get("/workspace/tree")
async def get_workspace_tree(request: Request, path: str = "", depth: int = 1):
    """W2 目录树单层懒加载：返回一层子项，深层由前端按需逐层展开。

    忽略 ``.git``/``__pycache__``/``.ra``/``node_modules`` 与一切 ``.`` 开头
    的隐藏项；符号链接等解析后落在根外的条目静默跳过（同 routes.list_runs
    策略）。排序：目录在前、名称升序。``depth`` 为预留参数，当前契约是
    单层懒加载，不做递归。
    """
    root = _root_of(request)
    target = _fence(path, root)
    if target != root and _is_protected_target(target, root, allow_tree_dir=True):
        raise HTTPException(status_code=403, detail="受保护目录，不允许访问")
    if not target.is_dir():
        raise HTTPException(status_code=404, detail="目录不存在")

    items: list[dict] = []
    try:
        children = list(target.iterdir())
    except OSError as exc:
        raise HTTPException(status_code=404, detail="目录不可读") from exc

    for child in children:
        name = child.name
        if name in _IGNORE_DIRS or name.startswith("."):
            continue
        try:
            resolved = safe_resolve(child, root)
            if _is_protected_target(resolved, root, allow_tree_dir=True):
                continue
            if not (resolved.is_dir() or resolved.is_file()):
                continue  # 失效链接等非常规条目
            stat = resolved.stat()
        except (ValueError, OSError):
            continue  # 越界或竞态消失的条目直接跳过
        is_dir = resolved.is_dir()
        items.append(
            {
                "name": name,
                "path": _rel_posix(resolved, root),
                "type": "dir" if is_dir else "file",
                "size": None if is_dir else stat.st_size,
                "mtime": stat.st_mtime,
            }
        )

    items.sort(key=lambda item: (item["type"] != "dir", item["name"].lower()))
    return {"path": _rel_posix(target, root), "items": items}


@router.get("/workspace/file")
async def get_workspace_file(request: Request, path: str, download: bool = False):
    """W3 泛化文件预览：按类型分流返回。

    - 敏感目标（``.env*`` / ``.ra*`` / ``.git*`` 路径段）一律 403，且先于
      存在性判断 —— 不能借 404/200 探测密钥文件是否存在；
    - ``download=True`` 时跳过文本/docx JSON 预览，直接返回原始文件下载；
    - 文本类扩展名 / 无扩展名小文件 → 头部 ≤256KB UTF-8 文本 JSON；
    - ``.docx`` → python-docx 按文档顺序抽段落与表格，输出 Markdown 预览（markdown kind）；
    - 图片 / PDF → FileResponse inline（浏览器内嵌预览）；SVG 除外：
      可携带脚本，强制 attachment 下载；
    - 其余二进制 → FileResponse attachment 下载。
    """
    root = _root_of(request)
    target = _fence(path, root)
    if _is_protected_target(target, root):
        raise HTTPException(status_code=403, detail="受保护文件，不允许预览/下载")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    size = target.stat().st_size
    suffix = target.suffix.lower()

    if download:
        mime, _ = mimetypes.guess_type(str(target))
        return FileResponse(
            path=str(target),
            media_type=mime or "application/octet-stream",
            headers={"Content-Disposition": _content_disposition("attachment", target.name)},
        )

    if suffix in _TEXT_EXTENSIONS or suffix == "":
        content, truncated = _read_text_head(target, size)
        return {"kind": "text", "content": content, "truncated": truncated, "size": size}

    if suffix == ".docx":
        return _docx_preview(target, size, rel_path=_rel_posix(target, root))

    mime, _ = mimetypes.guess_type(str(target))
    inline_ok = mime is not None and (mime.startswith("image/") or mime == "application/pdf")
    if mime == "image/svg+xml":
        # SVG 可内嵌 <script>，浏览器同源渲染有 XSS 风险：只允许附件下载。
        inline_ok = False
    disposition = "inline" if inline_ok else "attachment"
    return FileResponse(
        path=str(target),
        media_type=mime or "application/octet-stream",
        headers={"Content-Disposition": _content_disposition(disposition, target.name)},
    )


def _read_docx_media_part(target: Path, rel_id: str) -> tuple[bytes, str]:
    """Read an embedded image part from a .docx file; raises HTTPException on invalid/missing media."""
    from docx import Document

    document = Document(str(target))
    related_parts = getattr(document.part, "related_parts", None) or {}
    part = related_parts.get(rel_id)
    if part is None:
        raise HTTPException(status_code=404, detail="文档内嵌图片不存在")
    ctype = str(getattr(part, "content_type", "") or "").lower().split(";")[0].strip()
    if ctype not in _DOCX_SAFE_IMAGE_TYPES:
        raise HTTPException(status_code=415, detail="不支持的图片类型")
    blob = bytes(getattr(part, "blob", b"") or b"")
    if len(blob) > _DOCX_MEDIA_MAX_BYTES:
        raise HTTPException(status_code=413, detail="文档内嵌图片过大")
    return blob, ctype


@router.get("/workspace/docx-media")
async def get_docx_media(request: Request, path: str, rel_id: str):
    """Serve an embedded image from a workspace .docx file for live Markdown preview."""
    root = _root_of(request)
    target = _fence(path, root)
    if _is_protected_target(target, root):
        raise HTTPException(status_code=403, detail="受保护文件，不允许访问")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    if target.suffix.lower() != ".docx":
        raise HTTPException(status_code=400, detail="仅支持读取 .docx 文件内的图片")
    clean_rel = (rel_id or "").strip()
    if not _DOCX_REL_ID_RE.match(clean_rel):
        raise HTTPException(status_code=400, detail="非法的文档图片引用 ID")

    try:
        blob, ctype = await asyncio.to_thread(_read_docx_media_part, target, clean_rel)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"读取文档内嵌图片失败：{exc}") from exc

    return Response(
        content=blob,
        media_type=ctype,
        headers={"Cache-Control": "private, max-age=60"},
    )


@router.post("/workspace/open")
async def open_in_system(request: Request, path: str = ""):
    """W4 用系统默认程序打开文件 / 用资源管理器定位目录。

    默认关闭：环境变量 ``RA_ALLOW_SHELL_OPEN`` 不为 ``"1"`` 时一律 403，
    防止 Web 模式下被滥用唤起系统 shell。子进程经 subprocess.Popen 启动，
    不等待其退出。
    """
    if os.getenv("RA_ALLOW_SHELL_OPEN", "").strip() != "1":
        raise HTTPException(status_code=403, detail="未启用：需设置环境变量 RA_ALLOW_SHELL_OPEN=1")
    root = _root_of(request)
    target = _fence(path, root)
    if _is_protected_target(target, root):
        raise HTTPException(status_code=403, detail="受保护目标，禁止通过系统打开")
    if not (target.is_file() or target.is_dir()):
        raise HTTPException(status_code=404, detail="目标不存在")
    if not target.is_dir() and target.suffix.lower() in _DANGEROUS_OPEN_EXTENSIONS:
        raise HTTPException(
            status_code=403,
            detail=f"禁止直接打开可执行或脚本文件：{target.suffix.lower()}",
        )

    system = platform.system()
    try:
        if system == "Windows":
            if target.is_dir():
                subprocess.Popen(["explorer", str(target)])
            else:
                startfile = getattr(os, "startfile", None)
                if callable(startfile):
                    startfile(str(target))
        elif system == "Darwin":
            subprocess.Popen(["open", str(target)])
        else:
            subprocess.Popen(["xdg-open", str(target)])
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"无法打开目标: {exc}") from exc
    return {"ok": True, "path": _rel_posix(target, root)}
