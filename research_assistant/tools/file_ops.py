"""File operation tools: read, write, edit, glob, grep."""

import asyncio
import codecs
import os
import re
import sys
from pathlib import Path

from ..constants import BINARY_EXTENSIONS, GLOB_MAX_RESULTS, GREP_MAX_RESULTS
from ..core import atomic_write_text, safe_resolve
from .permissions import (
    is_sensitive_credential_path,
    reject_sensitive_credential_path,
)


def _is_sensitive_resolved_path(p: Path) -> bool:
    """Check both the literal path and its resolved target (catches symlink aliases)."""
    if is_sensitive_credential_path(p):
        return True
    try:
        resolved = p.resolve()
    except OSError:
        return False
    return is_sensitive_credential_path(resolved)


def _read_text_preserving(p: Path) -> tuple[str, str, bytes]:
    """Read a text file together with the encoding needed to write it back.

    Returns ``(text, encoding, raw_bytes)``. Never uses ``errors="replace"``:
    silently substituting U+FFFD for undecodable bytes would destroy GBK /
    GB18030 manuscripts on write-back (P0: edit destroys non-UTF-8 content).
    BOMs are honoured so UTF-8-SIG / UTF-16 files round-trip byte-identically.
    """
    data = p.read_bytes()
    if data.startswith(codecs.BOM_UTF8):
        return data.decode("utf-8-sig"), "utf-8-sig", data
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16"), "utf-16", data
    for encoding in ("utf-8", "gb18030"):
        try:
            return data.decode(encoding), encoding, data
        except UnicodeDecodeError:
            continue
    raise ValueError(
        f"无法识别文件编码（既非 UTF-8 也非 GB18030）: {p}"
    )


def _unquote_path(file_path: str) -> str:
    """剥掉模型传入路径两端可能自带的包裹引号。

    A+ 修复（路径含空格工作区）：外置产物指针、dir 输出等都可能让模型以
    `"D:\\vscode files\\...\\x.txt"` 的带引号形态回传路径——Windows 工作区
    路径含空格极其常见，引号原样进 ``safe_resolve`` 会被当成文件名的一部分，
    于是「读得到却写不进」这类幽灵故障。只剥**成对**的包裹引号，路径中间
    的引号（合法文件名字符）不受影响。
    """
    text = str(file_path).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'"}:
        return text[1:-1]
    return text


def _resolve_anchored_path(
    raw: str | Path,
    sandbox: str | None,
    write_anchor: str | None,
    prefer_anchor: bool = False,
) -> Path:
    """Resolve *raw* against *sandbox* and optional *write_anchor*.

    - Absolute paths are resolved directly (within *sandbox* if set).
    - Relative paths with *sandbox* and *write_anchor*:
      - When ``prefer_anchor=True`` (``write_file``), always target
        ``<write_anchor>/<raw>``.
      - When ``prefer_anchor=False`` (``read_file``, ``edit_file``,
        ``apply_patch``), check ``<write_anchor>/<raw>`` first and use it if
        it exists; otherwise fall back to ``<sandbox>/<raw>``.
    """
    raw_path = Path(_unquote_path(raw)) if isinstance(raw, str) else raw
    relative = not raw_path.is_absolute()
    if sandbox:
        sandbox_path = Path(sandbox)
        if not relative:
            return safe_resolve(raw_path, sandbox_path)
        if write_anchor is not None:
            anchor_candidate = safe_resolve(Path(write_anchor) / raw_path, sandbox_path)
            if prefer_anchor or anchor_candidate.exists():
                return anchor_candidate
        return safe_resolve(sandbox_path / raw_path, sandbox_path)
    if relative and write_anchor is not None:
        anchor_candidate = (Path(write_anchor) / raw_path).resolve()
        if prefer_anchor or anchor_candidate.exists():
            return anchor_candidate
    return raw_path.resolve()


async def read_file(
    file_path: str,
    offset: int = 0,
    limit: int = 2000,
    sandbox: str | None = None,
    write_anchor: str | None = None,
) -> str:
    """Read a file and return its content with line numbers.

    Args:
        file_path: Absolute or relative path to the file.
        offset: Line number to start reading from (0-based).
        limit: Maximum number of lines to read.
        sandbox: If set, restricts access to this directory tree.
        write_anchor: Anchor-first precedence for relative paths: reads
            from ``write_anchor`` if the file exists there, else falls back
            to ``sandbox`` root.
    """
    sensitive_err = reject_sensitive_credential_path(file_path)
    if sensitive_err is not None:
        return sensitive_err
    raw = Path(_unquote_path(file_path))
    try:
        p = _resolve_anchored_path(raw, sandbox, write_anchor, prefer_anchor=False)
    except ValueError as e:
        return f"Error: {e}"
    sensitive_resolved_err = reject_sensitive_credential_path(p)
    if sensitive_resolved_err is not None:
        return sensitive_resolved_err

    if not p.exists():
        return f"Error: File does not exist: {file_path}"
    if p.is_dir():
        return f"Error: Path is a directory, not a file: {file_path}"

    if p.suffix.lower() in BINARY_EXTENSIONS:
        return f"Error reading file: binary file '{p.suffix}' is not supported"

    try:
        text, _, _ = _read_text_preserving(p)
    except Exception as e:
        return f"Error reading file: {e}"

    lines = text.splitlines()
    total = len(lines)
    selected = lines[offset: offset + limit]

    numbered = []
    for i, line in enumerate(selected, start=offset + 1):
        numbered.append(f"{i}\t{line}")

    result = "\n".join(numbered)
    if offset + limit < total:
        result += f"\n\n... ({total - offset - limit} more lines)"
    return result


#: Windows 保留设备名（修复 H）：整名匹配——con.txt 拒绝、concrete.md 放行。
_WINDOWS_RESERVED_RE = re.compile(
    r"(aux|con|prn|nul|com[1-9]|lpt[1-9])(\..*)?$",
    re.IGNORECASE,
)


def _reject_windows_hazard(file_path: str) -> str | None:
    """Windows 特有非法写入目标校验；返回拒绝文案，合法返回 None（修复 H）。

    - 保留设备名（CON/NUL/AUX/COM1-9/LPT1-9）：即便带扩展名，写入也会被
      系统重定向到设备吞掉内容（静默数据丢失），必须拒绝；
    - 盘符之外的冒号：NTFS 备用数据流（ADS）形态（file:stream），不属于
      普通文件语义，拒绝以防绕过版本跟踪与审阅。

    调用面（P1-4 收敛说明，**全部三处都在本文件这一个实现上**）：
    - ``write_file`` / ``edit_file`` / ``apply_patch`` —— 工具入口，命中即
      **拒绝**（返回 Error 文案给模型）；
    - ``web/chat.py:_safe_upload_name`` —— 附件文件名消毒，命中则**降级**
      （名字加 ``_`` 前缀）而非拒绝：上传是用户主动操作，降级体验更好。
    跨模块 import 私有名是因为两者需要**同一套判定规则**；这里的语义差异
    （拒绝 vs 降级）是调用方的策略，不该复制成两份实现。
    """
    clean = _unquote_path(file_path)
    normalized = clean.replace("\\", "/")
    if normalized.startswith(("//./", "//?/")) or normalized in ("//.", "//?"):
        return (
            f"Error: '{clean}' 使用了 Windows 设备/扩展路径前缀（\\\\.\\ / \\\\?\\），"
            "无法作为普通文件写入。请使用普通文件路径。"
        )
    raw = Path(clean)
    for part in raw.parts:
        stripped = part.rstrip(" .")
        stem = stripped.split(".", 1)[0].rstrip(" .") if stripped else ""
        if (stripped and _WINDOWS_RESERVED_RE.fullmatch(stripped)) or (
            stem and _WINDOWS_RESERVED_RE.fullmatch(stem)
        ):
            return (
                f"Error: '{part}' 是 Windows 保留设备名，无法作为普通文件写入"
                "（内容会被设备吞掉导致静默丢失）。请换一个文件名。"
            )
    if ":" in clean:
        head = normalized.split("/", 1)[0]
        # 仅允许首段出现一次盘符冒号（D:\... / D:/...）；其余位置或数量的
        # 冒号均为 ADS 形态（或驱动器相对路径 C:foo.txt / 非法前缀 1:stream）。
        colon_ok = (
            len(head) == 2
            and head[0].isascii()
            and head[0].isalpha()
            and head[1] == ":"
            and normalized.count(":") == 1
        )
        if not colon_ok:
            return (
                "Error: 文件路径含盘符之外的冒号（疑似 NTFS 备用数据流）:"
                f" {file_path}。请使用普通文件路径。"
            )
    return None


async def write_file(
    file_path: str,
    content: str,
    sandbox: str | None = None,
    write_anchor: str | None = None,
) -> str:
    """Write content to a file, creating parent directories if needed.

    R12 P2 写入归巢：``write_anchor`` 设置时，**相对路径一律解析到
    ``<anchor>/<relpath>``**（确定性落地——产物进产物目录，且会话永不
    静默覆写共享文件；修改既有共享文件走 edit_file，它仍按 sandbox 根
    解析）。无 anchor 时相对路径按 sandbox 根解析（生产中进程 CWD=根的
    旧语义，此处不再依赖进程状态）。sandbox 内绝对路径原样写入。
    成功回执回显最终绝对路径，供模型后续读写与前端 files 启发式定位。

    Args:
        file_path: Absolute or relative path to the file.
        content: The content to write.
        sandbox: If set, restricts writes to this directory tree.
        write_anchor: 归巢目录（相对路径的确定性落点），须位于 sandbox 内。
    """
    sensitive_err = reject_sensitive_credential_path(file_path)
    if sensitive_err is not None:
        return sensitive_err
    hazard = _reject_windows_hazard(file_path)
    if hazard is not None:
        return hazard

    raw = Path(_unquote_path(file_path))
    try:
        p = _resolve_anchored_path(raw, sandbox, write_anchor, prefer_anchor=True)
    except ValueError as e:
        return f"Error: {e}"
    sensitive_resolved_err = reject_sensitive_credential_path(p)
    if sensitive_resolved_err is not None:
        return sensitive_resolved_err
    try:
        atomic_write_text(p, content, encoding="utf-8")
        byte_len = len(content.encode("utf-8"))
        return f"Successfully wrote {byte_len} bytes to {p}"
    except Exception as e:
        return f"Error writing file: {e}"


async def edit_file(
    file_path: str,
    old_string: str,
    new_string: str,
    sandbox: str | None = None,
    write_anchor: str | None = None,
) -> str:
    """Replace an exact string in a file. old_string must appear exactly once.

    Args:
        file_path: Absolute or relative path to the file.
        old_string: The exact text to find and replace.
        new_string: The text to replace it with.
        sandbox: If set, restricts edits to this directory tree.
        write_anchor: anchor 优先存在性（修复 G）：相对路径在 anchor 下存在
            时编辑 anchor 副本（与 write_file 同一落点），否则退回 sandbox 根
            （共享文件编辑兼容）；绝对路径行为完全不变。
    """
    sensitive_err = reject_sensitive_credential_path(file_path)
    if sensitive_err is not None:
        return sensitive_err
    raw = Path(_unquote_path(file_path))
    # P1-4：edit 通道此前漏了 Windows 危险名校验——write_file 与 apply_patch
    # 都在入口处拦（CON/NUL 等保留设备名、NTFS ADS 冒号路径），唯独 edit_file
    # 没有，模型可以用 edit 绕过这两个通道的校验写设备文件。必须在 resolve
    # 之前拦：保留设备名即便带扩展名也会被系统重定向吞掉内容。
    hazard = _reject_windows_hazard(file_path)
    if hazard is not None:
        return hazard
    try:
        p = _resolve_anchored_path(raw, sandbox, write_anchor, prefer_anchor=False)
    except ValueError as e:
        return f"Error: {e}"
    sensitive_resolved_err = reject_sensitive_credential_path(p)
    if sensitive_resolved_err is not None:
        return sensitive_resolved_err

    if not p.exists():
        return f"Error: File does not exist: {file_path}"

    try:
        # 保留原编码（UTF-8 / GB18030 / 带 BOM 的 UTF-16）：任何 replace 兜底
        # 都会把 GBK 存量文稿的中文永久写成 U+FFFD。
        text, encoding, _ = _read_text_preserving(p)
    except Exception as e:
        return f"Error reading file: {e}"

    count = text.count(old_string)
    if count == 0:
        return f"Error: old_string not found in {file_path}"
    if count > 1:
        return f"Error: old_string appears {count} times in {file_path}. Must be unique."

    new_text = text.replace(old_string, new_string, 1)
    try:
        # newline="": text 来自 read_bytes 解码，已含字面 \r\n，再翻译会写成 \r\r\n
        atomic_write_text(p, new_text, encoding=encoding, newline="")
        return f"Successfully edited {file_path}"
    except Exception as e:
        return f"Error writing file: {e}"


def _resolve_edit_target(
    file_path: str,
    sandbox: str | None,
    write_anchor: str | None,
) -> tuple[Path | None, str | None]:
    """Resolve an edit target path using :func:`_resolve_anchored_path`."""
    try:
        p = _resolve_anchored_path(
            file_path, sandbox, write_anchor, prefer_anchor=False,
        )
    except ValueError as e:
        return None, f"Error: {e}"
    return p, None


async def apply_patch(
    patches: list[dict],
    sandbox: str | None = None,
    write_anchor: str | None = None,
) -> str:
    """Apply a batch of exact-replacement edits across multiple files atomically.

    ``patches`` is a list of ``{"file_path", "old_string", "new_string"}``.
    Every ``old_string`` must match **exactly once** in its target file,
    mirroring :func:`edit_file`'s uniqueness contract.

    **Atomicity**: all targets are resolved and *validate-and-read* in a first
    pass; only if every patch in every file is satisfiable are the new contents
    actually written. If any patch fails validation the whole batch is reported
    as failed and **no file is modified** (no partial application).

    Multiple patches may target the same file; they are applied in order within
    that file (sequence matters, mirroring a diff file's hunks).
    """
    if not isinstance(patches, list) or len(patches) == 0:
        return "Error: apply_patch requires a non-empty list of patches"

    # ---- Pass 1: validate structure + resolve + read with uniqueness check ----
    # plan: list[(path, orig_bytes, new_text, encoding)] on success
    plan: list[tuple[Path, bytes, str, str]] = []
    by_file: dict[str, list[dict]] = {}
    labels: dict[str, str] = {}
    for i, patch in enumerate(patches):
        if not isinstance(patch, dict):
            return f"Error: apply_patch patch #{i} is not an object"
        file_path = patch.get("file_path")
        old_string = patch.get("old_string")
        new_string = patch.get("new_string")
        if not isinstance(file_path, str) or not isinstance(old_string, str) \
                or not isinstance(new_string, str):
            return (
                f"Error: apply_patch patch #{i} requires string fields "
                f"'file_path', 'old_string', 'new_string'"
            )
        sensitive_err = reject_sensitive_credential_path(file_path)
        if sensitive_err is not None:
            return f"Error: apply_patch patch #{i}: {sensitive_err}"
        hazard = _reject_windows_hazard(file_path)
        if hazard is not None:
            return f"Error: apply_patch patch #{i}: {hazard}"
        resolved_target, resolve_err = _resolve_edit_target(
            file_path, sandbox, write_anchor
        )
        if resolve_err is not None:
            return f"Error: apply_patch {file_path}: {resolve_err}"
        if resolved_target is None:
            return f"Error: apply_patch File does not exist: {file_path}"
        sensitive_resolved_err = reject_sensitive_credential_path(resolved_target)
        if sensitive_resolved_err is not None:
            return f"Error: apply_patch patch #{i}: {sensitive_resolved_err}"
        # BUG-CORE-9: 按规范化真实路径分组，避免 "a.md" 与 "./a.md" 被当作两个文件
        # 各自读写、后写静默覆盖前写。
        key = os.path.normcase(str(resolved_target))
        labels.setdefault(key, file_path)
        by_file.setdefault(key, []).append(
            {"old": old_string, "new": new_string, "_target": resolved_target}
        )

    for key, file_patches in by_file.items():
        file_path = labels[key]
        target = file_patches[0]["_target"]
        if target is None or not target.exists():
            return f"Error: apply_patch File does not exist: {file_path}"
        try:
            # 保留原编码；raw 快照即原始字节，回滚时逐字节还原。
            text, encoding, raw = _read_text_preserving(target)
        except Exception as e:
            return f"Error: apply_patch reading {file_path}: {e}"
        new_text = text
        for p in file_patches:
            count = new_text.count(p["old"])
            if count == 0:
                return (
                    f"Error: apply_patch {file_path}: old_string not found "
                    f"(patch {p['old'][:40]!r})"
                )
            if count > 1:
                return (
                    f"Error: apply_patch {file_path}: old_string appears "
                    f"{count} times; must be unique"
                )
            new_text = new_text.replace(p["old"], p["new"], 1)
        plan.append((target, raw, new_text, encoding))

    # ---- Pass 2: all validated — write them all, roll back on partial failure ----
    written: list[tuple[Path, bytes]] = []
    for target, orig_bytes, new_text, encoding in plan:
        try:
            atomic_write_text(target, new_text, encoding=encoding, newline="")
        except Exception as e:
            # 原子性契约：任一写入失败即回滚已写文件，不留半应用状态。
            for done_target, orig_bytes in reversed(written):
                try:
                    done_target.write_bytes(orig_bytes)
                except Exception:
                    print(f"apply_patch rollback failed: {done_target}", file=sys.stderr)
            return f"Error: apply_patch writing {target}: {e} (batch rolled back)"
        written.append((target, orig_bytes))

    return f"Successfully applied {sum(len(v) for v in by_file.values())} edit(s) across {len(plan)} file(s)"


async def glob_files(
    pattern: str,
    path: str = ".",
    sandbox: str | None = None,
) -> str:
    """Find files matching a glob pattern, optionally inside *sandbox*."""
    sensitive_path_err = reject_sensitive_credential_path(path)
    if sensitive_path_err is not None:
        return sensitive_path_err
    sensitive_pat_err = reject_sensitive_credential_path(pattern, is_glob=True)
    if sensitive_pat_err is not None:
        return sensitive_pat_err
    base = Path(path)
    if sandbox:
        try:
            sandbox_path = Path(sandbox)
            base = safe_resolve(
                base if base.is_absolute() else sandbox_path / base,
                sandbox_path,
            )
        except ValueError as e:
            return f"Error: {e}"
    else:
        base = base.resolve()
    sensitive_base_err = reject_sensitive_credential_path(base)
    if sensitive_base_err is not None:
        return sensitive_base_err
    if not base.exists():
        return f"Error: Directory does not exist: {path}"

    # 目录遍历可能很重（海量文件/OneDrive 按需文件）：放线程池，
    # 避免在 async def 里同步 rglob 卡死事件循环——那会让所有 WS/REST
    # 一起失联（R9 任务页「无法建立连接」的候选共因）。
    # 工程债：`sorted(base.glob("**/*"))` 会一次性物化全部匹配（含
    # node_modules 时数十万 Path）。改为有界收集——到上限即停再排序，
    # 截断语义不变（列表本就只展示前 GLOB_MAX_RESULTS 个）。
    def _bounded_glob() -> list[Path]:
        out: list[Path] = []
        for match in base.glob(pattern):
            if _is_sensitive_resolved_path(match):
                continue
            out.append(match)
            if len(out) >= GLOB_MAX_RESULTS:
                break
        return sorted(out)

    matches = await asyncio.to_thread(_bounded_glob)
    if sandbox:
        safe_matches: list[Path] = []
        for match in matches:
            try:
                resolved = safe_resolve(match, Path(sandbox))
            except ValueError:
                # Do not expose paths outside the configured workspace. A
                # pattern may contain ``..`` or traverse an external symlink.
                continue
            if _is_sensitive_resolved_path(resolved):
                continue
            safe_matches.append(resolved)
        matches = safe_matches
    if not matches:
        return f"No files matching '{pattern}' in {path}"

    lines = [str(m) for m in matches[:GLOB_MAX_RESULTS]]
    result = "\n".join(lines)
    if len(matches) > GLOB_MAX_RESULTS:
        result += f"\n\n... ({len(matches) - GLOB_MAX_RESULTS} more matches)"
    return result


def _grep_scan(
    regex: re.Pattern, files: list[Path], results: list[str]
) -> None:
    """同步扫描实现（在线程池中执行）：逐文件读入并按行匹配。"""
    for fp in files:
        if _is_sensitive_resolved_path(fp):
            continue
        if not fp.is_file():
            continue
        if fp.suffix.lower() in BINARY_EXTENSIONS:
            continue
        try:
            text = fp.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if regex.search(line):
                results.append(f"{fp}:{i}: {line.rstrip()}")
                if len(results) >= GREP_MAX_RESULTS:
                    return
        if len(results) >= GREP_MAX_RESULTS:
            return


async def grep_search(
    pattern: str,
    path: str = ".",
    glob: str = "",
    sandbox: str | None = None,
) -> str:
    """Search for a regex pattern in files, optionally inside *sandbox*."""
    sensitive_path_err = reject_sensitive_credential_path(path)
    if sensitive_path_err is not None:
        return sensitive_path_err
    if glob:
        sensitive_glob_err = reject_sensitive_credential_path(glob, is_glob=True)
        if sensitive_glob_err is not None:
            return sensitive_glob_err
    base = Path(path)
    if sandbox:
        try:
            sandbox_path = Path(sandbox)
            base = safe_resolve(
                base if base.is_absolute() else sandbox_path / base,
                sandbox_path,
            )
        except ValueError as e:
            return f"Error: {e}"
    else:
        base = base.resolve()
    sensitive_base_err = reject_sensitive_credential_path(base)
    if sensitive_base_err is not None:
        return sensitive_base_err
    if not base.exists():
        return f"Error: Path does not exist: {path}"

    try:
        regex = re.compile(pattern)
    except re.error as e:
        return f"Error: Invalid regex pattern: {e}"

    if base.is_file():
        files: list[Path] = [base]
    else:
        # 工程债：有界收集替代 `sorted(base.rglob(...))` 全量物化；上限
        # 取结果上限的 10 倍（至少 2000），命中后 _grep_scan 自停。极端
        # 病理场景（前 2000 个文件零命中、其后才有）会少报，可接受——
        # 原实现的一次性物化在巨型目录下会 OOM，代价不成比例。
        def _bounded_rglob(pattern: str) -> list[Path]:
            cap = max(GREP_MAX_RESULTS * 10, 2000)
            out: list[Path] = []
            for match in base.rglob(pattern):
                out.append(match)
                if len(out) >= cap:
                    break
            return sorted(out)

        files = await asyncio.to_thread(_bounded_rglob, glob or "*")

    if sandbox:
        safe_files: list[Path] = []
        for match in files:
            try:
                safe_files.append(safe_resolve(match, Path(sandbox)))
            except ValueError:
                continue
        files = safe_files

    results: list[str] = []
    await asyncio.to_thread(_grep_scan, regex, files, results)

    if not results:
        return f"No matches for pattern '{pattern}'"
    output = "\n".join(results)
    if len(results) >= GREP_MAX_RESULTS:
        output += "\n\n... (results truncated)"
    return output
