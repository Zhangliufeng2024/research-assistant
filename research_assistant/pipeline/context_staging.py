"""Stage prior chat session literature into a pipeline run workspace."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from ..core import safe_resolve

_MAX_PRIOR_CHAT_FILES = 30
_ALLOWED_SUFFIXES = {".md", ".bib"}
# 对话期上传的文献/数据附件（uploads/）也要随「一键落地」带入任务，
# 否则用户在对话里传的 PDF/CSV 到了任务里完全看不见。
_ATTACHMENT_SUFFIXES = {
    ".pdf", ".csv", ".tsv", ".xlsx", ".xls", ".json", ".docx", ".doc", ".txt", ".md",
}
_ARTIFACT_SUFFIXES = {
    ".py", ".csv", ".tsv", ".xlsx", ".xls", ".json", ".md", ".docx", ".doc",
    ".tex", ".png", ".svg", ".pdf", ".bib", ".txt",
}
_MAX_ATTACHMENT_BYTES = 50 * 1024 * 1024


def _sessions_root(cwd: Path) -> Path:
    return Path(cwd) / ".ra" / "sessions"


def _outputs_root(cwd: Path) -> Path:
    migrated = Path(cwd) / ".ra" / "outputs"
    if migrated.is_dir():
        return migrated
    return Path(cwd) / "outputs"


def _valid_session_id(name: str) -> bool:
    return (
        bool(name)
        and name not in (".", "..")
        and "/" not in name
        and "\\" not in name
        and ":" not in name
    )


def _resolve_session_dir(cwd: Path, session_id: str) -> Path:
    if not _valid_session_id(session_id):
        raise ValueError(f"会话 ID 不合法: {session_id!r}")
    root = _sessions_root(cwd)
    run_dir = safe_resolve(root / session_id, root)
    if not run_dir.is_dir():
        raise FileNotFoundError(session_id)
    return run_dir


def _read_history(run_dir: Path) -> list[dict[str, Any]]:
    path = run_dir / "history.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(data, list):
        msgs = data
    elif isinstance(data, dict):
        msgs = data.get("messages") or []
    else:
        return []
    return [m for m in msgs if isinstance(m, dict)]


def _stage_chat_artifacts(cwd: Path, source_session_id: str, dst_dir: Path) -> list[str]:
    """将对话期在输出目录产出的有效脚本、数据、图表与计划草稿安全拷贝至 artifacts/。"""
    copied_entries: list[str] = []
    for root in (_outputs_root(cwd), cwd / "outputs"):
        sess_out = root / source_session_id
        if not sess_out.is_dir():
            continue
        target_root = dst_dir / "artifacts"
        candidates: list[Path] = []
        for path in sess_out.rglob("*"):
            if not path.is_file() or path.is_symlink():
                continue
            try:
                rel = path.relative_to(sess_out).as_posix()
            except ValueError:
                continue
            if (
                rel.startswith(".ra/")
                or "/.ra/" in rel
                or rel.startswith("sources/")
                or rel.startswith("uploads/")
                or path.name.startswith("_ra_exec")
            ):
                continue
            if path.suffix.lower() not in _ARTIFACT_SUFFIXES:
                continue
            candidates.append(path)
        candidates.sort(key=_safe_mtime, reverse=True)
        for path in candidates[:_MAX_PRIOR_CHAT_FILES]:
            try:
                resolved_path = safe_resolve(path, sess_out)
                if resolved_path.stat().st_size > _MAX_ATTACHMENT_BYTES:
                    continue
                rel_path = path.relative_to(sess_out)
                dst = target_root / rel_path
                dst.parent.mkdir(parents=True, exist_ok=True)
                if not dst.exists():
                    shutil.copy2(resolved_path, dst)
                size_kb = dst.stat().st_size / 1024.0
                copied_entries.append(
                    f"- `sources/prior_chat/artifacts/{rel_path.as_posix()}` ({size_kb:.1f} KB)"
                )
            except (OSError, ValueError):
                continue
        break
    return copied_entries


def _export_chat_transcript(
    cwd: Path,
    source_session_id: str,
    dst_dir: Path,
) -> tuple[Path | None, int]:
    """将源会话完整对话零截断导出为 sources/prior_chat/chat_transcript.md。"""
    try:
        run_dir = _resolve_session_dir(cwd, source_session_id)
    except (FileNotFoundError, ValueError):
        return None, 0
    messages = _read_history(run_dir)
    if not messages:
        return None, 0

    lines = [
        f"# Prior Chat Transcript ({len(messages)} messages)",
        "",
        "> 完整对话原文（零截断）。如需核对早期讨论中的精确参数、公式或原话，请按需查阅本文件。",
        "",
    ]
    for idx, msg in enumerate(messages, 1):
        role_label = "用户" if msg.get("role") == "user" else "助手"
        content = str(msg.get("content") or "").strip()
        atts = msg.get("attachments")
        lines.append(f"## Turn {idx} · {role_label}")
        if isinstance(atts, list) and atts:
            att_names = ", ".join(str(a.get("name") or a.get("path") or "") for a in atts if isinstance(a, dict))
            if att_names:
                lines.append(f"*附件: {att_names}*")
        lines.append("")
        lines.append(content or "(空)")
        lines.append("")

    dst_dir.mkdir(parents=True, exist_ok=True)
    transcript_path = dst_dir / "chat_transcript.md"
    try:
        transcript_path.write_text("\n".join(lines), encoding="utf-8")
    except OSError:
        return None, 0
    return transcript_path, len(messages)


def _stage_chat_uploads(cwd: Path, source_session_id: str, dst_dir: Path) -> int:
    """把对话附件（uploads/）安全拷贝到任务 sources/prior_chat/uploads/。"""
    for root in (_outputs_root(cwd), cwd / "outputs"):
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
    for root in (_outputs_root(cwd), cwd / "outputs"):
        candidate = root / source_session_id / "sources"
        if candidate.is_dir():
            return candidate
    return None


def stage_prior_chat_sources(
    cwd: Path | str,
    output_dir: Path | str,
    source_session_id: str | None,
    *,
    include_context: bool = True,
    handoff_mode: str = "summary",
    locked_plan: str = "",
) -> str:
    """Copy chat session sources, uploads, artifacts, full transcript, and locked plan."""
    cwd_path = Path(cwd)
    dst_dir = Path(output_dir) / "sources" / "prior_chat"
    valid_sid = bool(source_session_id and _valid_session_id(source_session_id))

    entries: list[str] = []
    if valid_sid and source_session_id is not None:
        src_dir = _resolve_prior_sources_dir(cwd_path, source_session_id)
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

        # 对话期在输出目录生成的脚本、数据、草稿与图表一并继承
        entries.extend(_stage_chat_artifacts(cwd_path, source_session_id, dst_dir))

    transcript_count = 0
    if include_context and valid_sid and source_session_id is not None:
        transcript_path, transcript_count = _export_chat_transcript(
            cwd_path, source_session_id, dst_dir,
        )
        if transcript_path is not None:
            try:
                size_kb = transcript_path.stat().st_size / 1024.0
                entries.append(
                    f"- `sources/prior_chat/chat_transcript.md` ({size_kb:.1f} KB, {transcript_count} messages)"
                )
            except OSError:
                pass

    has_locked_plan = handoff_mode == "plan" and bool(locked_plan.strip())
    if has_locked_plan:
        try:
            dst_dir.mkdir(parents=True, exist_ok=True)
            plan_path = dst_dir / "LOCKED_PLAN.md"
            plan_path.write_text(
                "# Locked Execution Plan (User-Approved)\n\n"
                "> 本计划已在对话阶段由用户审定锁定。规划与各执行阶段必须严格遵循其范围、步骤、方法与交付物，禁止擅自改题、推翻方法或删减步骤。\n\n"
                + locked_plan.strip()
                + "\n",
                encoding="utf-8",
            )
            entries.insert(0, "- `sources/prior_chat/LOCKED_PLAN.md` (Locked User-Approved Plan)")
        except OSError:
            has_locked_plan = False

    if not entries:
        return ""

    index_body = (
        f"# Prior Chat Context & Literature Index ({len(entries)} files)\n\n"
        "Use `grep_search` in `sources/prior_chat/` to locate papers or discussion details relevant to your section. "
        "Do NOT `read_file` every file.\n\n"
        + "\n".join(entries)
        + "\n"
    )
    try:
        dst_dir.mkdir(parents=True, exist_ok=True)
        (dst_dir / "INDEX.md").write_text(index_body, encoding="utf-8")
    except OSError:
        pass

    blocks: list[str] = []
    if has_locked_plan:
        blocks.append(
            "## [LOCKED PLAN CONTRACT] 已审定锁定计划（刚性蓝图）\n"
            "用户已在对话阶段明确制定并锁定执行计划，完整原文已保存至 `sources/prior_chat/LOCKED_PLAN.md`：\n"
            "1. Planner 只负责将该计划忠实映射为本工作流所需的执行结构（章节/图表/节点/编排），**严禁擅自改题、推翻方法或删减已定步骤与约束**；\n"
            "2. 所有下游执行节点必须严格对齐该锁定计划及对话期补充约束交付。"
        )
    elif transcript_count > 0:
        blocks.append(
            "## Prior Chat Handoff Guidance\n"
            f"本次任务由对话工作台一键落地发起，完整无截断对话原文（共 {transcript_count} 条）已导出至 "
            "`sources/prior_chat/chat_transcript.md`：\n"
            "- Planner 可结合工作流特长自主设计最优执行步骤，但**必须严格遵守主指令中的已确认约束与排除项**；\n"
            "- 如需核对早期讨论中的精确参数、公式或原话，请按需使用 `read_file` 或 `grep_search` 查阅 `sources/prior_chat/chat_transcript.md`。"
        )

    blocks.append(
        "## Existing Literature from Prior Chat Session\n"
        f"{len(entries)} prior literature files are staged under `sources/prior_chat/`.\n"
        "1. Read `sources/prior_chat/INDEX.md` FIRST to see all files, artifacts, and topics.\n"
        "2. Use `grep_search` inside `sources/prior_chat/` for keywords specific ONLY to your section.\n"
        "3. `read_file` at most 2-3 relevant files (or targeted line ranges) — NEVER read every file in `prior_chat/`."
    )
    return "\n\n".join(blocks)
