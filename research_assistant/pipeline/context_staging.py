"""Stage prior chat session literature into a pipeline run workspace."""

from __future__ import annotations

import shutil
from pathlib import Path

from ..core import safe_resolve

_MAX_PRIOR_CHAT_FILES = 30
_ALLOWED_SUFFIXES = {".md", ".bib"}
# 对话期上传的文献/数据附件（uploads/）也要随「一键落地」带入任务，
# 否则用户在对话里传的 PDF/CSV 到了任务里完全看不见。
_ATTACHMENT_SUFFIXES = {
    ".pdf", ".csv", ".tsv", ".xlsx", ".xls", ".json", ".docx", ".doc", ".txt", ".md",
}
_MAX_ATTACHMENT_BYTES = 50 * 1024 * 1024


def _stage_chat_uploads(cwd: Path, source_session_id: str, dst_dir: Path) -> int:
    """把对话附件（uploads/）安全拷贝到任务 sources/prior_chat/uploads/。"""
    from ..web import chat_state

    for root in (chat_state._outputs_root(cwd), cwd / "outputs"):
        uploads = root / source_session_id / "uploads"
        if not uploads.is_dir():
            continue
        target = dst_dir / "uploads"
        copied = 0
        for path in sorted(uploads.rglob("*"), key=_safe_mtime, reverse=True):
            if copied >= _MAX_PRIOR_CHAT_FILES:
                break
            if not path.is_file() or path.is_symlink():
                continue
            if path.suffix.lower() not in _ATTACHMENT_SUFFIXES:
                continue
            try:
                resolved_path = safe_resolve(path, uploads)
            except ValueError:
                continue
            try:
                if resolved_path.stat().st_size > _MAX_ATTACHMENT_BYTES:
                    continue
                target.mkdir(parents=True, exist_ok=True)
                shutil.copy2(resolved_path, target / path.name)
                copied += 1
            except OSError:
                continue
        return copied
    return 0


def _extract_source_preview(path: Path) -> str:
    """Return up to 3 compact heading/preview lines from the head of a source file."""
    try:
        raw = path.read_bytes()[:4096].decode("utf-8", errors="replace")
    except OSError:
        return ""
    previews: list[str] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("<!--"):
            continue
        previews.append(stripped[:120])
        if len(previews) >= 3:
            break
    return " | ".join(previews)


def _safe_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _resolve_prior_sources_dir(cwd: Path, source_session_id: str) -> Path | None:
    """Resolve session sources directory across migrated `.ra/outputs` and legacy `outputs`."""
    from ..web import chat_state

    for root in (chat_state._outputs_root(cwd), cwd / "outputs"):
        candidate = root / source_session_id / "sources"
        if candidate.is_dir():
            return candidate
    return None


def stage_prior_chat_sources(
    cwd: Path | str,
    output_dir: Path | str,
    source_session_id: str | None,
) -> str:
    """Copy chat session sources (.md/.bib) into prior_chat/ and build INDEX.md."""
    from ..web import chat_state

    if not source_session_id or not chat_state._valid_session_id(source_session_id):
        return ""
    cwd_path = Path(cwd)
    src_dir = _resolve_prior_sources_dir(cwd_path, source_session_id)
    dst_dir = Path(output_dir) / "sources" / "prior_chat"

    entries: list[str] = []
    if src_dir is not None:
        candidates = sorted(
            (
                p
                for p in src_dir.rglob("*")
                if not p.is_symlink()
                and p.is_file()
                and p.suffix.lower() in _ALLOWED_SUFFIXES
                and p.name != "INDEX.md"
            ),
            key=_safe_mtime,
            reverse=True,
        )
        for src in candidates[:_MAX_PRIOR_CHAT_FILES]:
            if src.is_symlink():
                continue
            try:
                resolved_src = safe_resolve(src, src_dir)
            except ValueError:
                continue
            rel = src.relative_to(src_dir)
            dst = dst_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not dst.exists():
                try:
                    shutil.copy2(resolved_src, dst)
                except OSError:
                    continue
            try:
                size_kb = dst.stat().st_size / 1024.0
            except OSError:
                continue
            preview = _extract_source_preview(dst)
            rel_posix = rel.as_posix()
            entry = f"- `sources/prior_chat/{rel_posix}` ({size_kb:.1f} KB)"
            if preview:
                entry += f" — {preview}"
            entries.append(entry)

    # 对话期上传的 PDF/CSV/DOCX 等附件同样带入任务（即使 sources/ 不存在也要检查）
    uploads_root = dst_dir / "uploads"
    _stage_chat_uploads(cwd_path, source_session_id, dst_dir)

    upload_entries = (
        sorted(uploads_root.rglob("*"), key=_safe_mtime, reverse=True)
        if uploads_root.is_dir()
        else []
    )
    if not entries and not upload_entries:
        return ""
    for up in upload_entries:
        if not up.is_file():
            continue
        try:
            size_kb = up.stat().st_size / 1024.0
        except OSError:
            continue
        entries.append(
            f"- `sources/prior_chat/uploads/{up.name}` ({size_kb:.1f} KB)"
        )

    if not entries:
        return ""

    index_body = (
        f"# Prior Chat Literature Index ({len(entries)} files)\n\n"
        "Use `grep_search` in `sources/prior_chat/` to locate papers relevant to your section. "
        "Do NOT `read_file` every file.\n\n"
        + "\n".join(entries)
        + "\n"
    )
    try:
        (dst_dir / "INDEX.md").write_text(index_body, encoding="utf-8")
    except OSError:
        pass

    return (
        "## Existing Literature from Prior Chat Session\n"
        f"{len(entries)} prior literature files are staged under `sources/prior_chat/`.\n"
        "1. Read `sources/prior_chat/INDEX.md` FIRST to see all files and topics.\n"
        "2. Use `grep_search` inside `sources/prior_chat/` for keywords specific ONLY to your section.\n"
        "3. `read_file` at most 2-3 relevant files (or targeted line ranges) — NEVER read every file in `prior_chat/`."
    )
