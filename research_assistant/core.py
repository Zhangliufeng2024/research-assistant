"""Core utilities for research assistant."""

import os
import shutil
import sys
import time
import uuid
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any

from .constants import DATA_EXTENSIONS, IMAGE_EXTENSIONS, MANUSCRIPT_EXTENSIONS, SOURCE_EXTENSIONS
from .prompts import RESEARCH_RIGOR_BLOCK as RESEARCH_RIGOR_BLOCK
from .prompts import TOOL_DECISION_TREE_BLOCK as TOOL_DECISION_TREE_BLOCK
from .prompts import SkillEntry as SkillEntry
from .prompts import compose_role_system_prompt as compose_role_system_prompt
from .prompts import discover_skills as discover_skills
from .prompts import render_available_skills_block as render_available_skills_block

_dotenv_loaded = False


def safe_resolve(path: Path, sandbox: Path) -> Path:
    """Resolve *path* and verify it stays within *sandbox*.

    Raises ``ValueError`` if the resolved path escapes the sandbox.
    Both *path* and *sandbox* are resolved before comparison so symlinks
    and ``..`` segments cannot escape.

    围栏覆盖边界（P1-7，必须与 README 的安全说明一致）：

    - **覆盖**：``file_ops`` 全部五个工具（read/write/edit/glob/grep）与
      ``apply_patch`` —— 它们的路径参数都经 ``safe_resolve`` 或
      ``_reject_windows_hazard`` 校验；
    - **不覆盖**：``bash`` 与 ``run_python``。这两个执行工具只校验 ``cwd``
      落点（registry.py 的 ``_execute_via_provider``），命令/代码文本本身
      不经围栏——模型一条 ``cmd /c echo x > C:\\...`` 即可写到围栏外。这是
      设计取舍（研究助手必须能跑脚本），**不是疏漏**；真正的隔离手段是
      沙箱化（容器/受限进程），见 docs/plans §8 的 deferred 项。对其余
      危险性用 ``RA_PERMISSION_MODE=deny_dangerous`` 的黑名单缓解
      （tools/permissions.py），不要在本函数里试图补救。
    """
    resolved = path.resolve()
    sandbox_resolved = sandbox.resolve()
    # ``is_relative_to`` 语义比字符串前缀比较更严格（不会把 ``/a/bc`` 当成 ``/a/b``
    # 的子路径），且根目录沙箱（``D:\``、``/``）不再因为拼接分隔符而误拒。
    # Windows 上对尚未落盘（大小写未归一）的路径，用 normcase 兜底比较。
    inside = resolved == sandbox_resolved or resolved.is_relative_to(sandbox_resolved)
    if not inside and os.name == "nt":
        inside = os.path.normcase(str(resolved)).startswith(
            os.path.normcase(str(sandbox_resolved)) + os.sep
        )
    if not inside:
        raise ValueError(
            f"Path escapes sandbox: {resolved} is not inside {sandbox_resolved}"
        )
    return resolved


def atomic_write_text(
    path: str | Path,
    content: str,
    *,
    encoding: str = "utf-8",
    newline: str | None = None,
) -> None:
    """Durably replace a text file without exposing a partial JSON/file.

    The temporary file is created beside the destination so ``os.replace``
    remains atomic on the same filesystem, including on Windows.

    ``newline`` is passed through to :func:`open`; callers that decoded raw
    bytes (and therefore already hold ``\\r\\n`` literally) must pass ``""``
    to avoid translating them a second time.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(temporary, "w", encoding=encoding, newline=newline) as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(10):
            try:
                os.replace(temporary, target)
                break
            except PermissionError:
                if os.name != "nt" or attempt == 9:
                    raise
                time.sleep(0.01 * (attempt + 1))
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass  # os.replace 成功后临时文件已不存在，属正常竞争


def ensure_dotenv_loaded() -> None:
    """Load .env once on first call. No-op on subsequent calls.

    语义边界（P2-5 交叉标注，**与 ``config.load_project_env`` 不同**）：
    本函数面向 **CLI 入口**，只加载 ``cwd`` 向上搜索到的 ``.env``，且
    ``override=False``——shell 里显式导出的变量优先于文件。不要在 Web 请求
    路径上用它：Web 的权威口径是 ``config.load_project_env``（全局配置先行、
    工作区覆盖、托管键终局裁决），由 ``api._load_env_for`` 按工作区缓存调用。
    """
    global _dotenv_loaded
    if _dotenv_loaded:
        return
    _dotenv_loaded = True
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass  # 可选依赖：未安装 python-dotenv 时静默跳过，环境变量照常读取


SYNC_MANIFEST_NAME = ".sync_manifest.json"
SYNC_EXCLUDED_FILES = frozenset({SYNC_MANIFEST_NAME, "settings.local.json"})


def _file_hash(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sync_tree(source_dir: Path, dest_dir: Path) -> dict[str, int]:
    """Incrementally mirror *source_dir* into *dest_dir*.

    Fixes the long-standing bug where ``copytree(dirs_exist_ok=True)`` left
    stale skill copies on user machines forever. Rules:

    - new/changed tracked files are copied;
    - previously-synced files that vanished from the source are deleted;
    - **existing untracked files are never touched** — a WRITER.md the user
      edited locally stays theirs until they delete it;
    - local-only state files (``settings.local.json`` and
      ``.sync_manifest.json``) are always excluded from syncing and cleanup;
    - a ``.sync_manifest.json`` of content hashes records what we shipped
      and is written atomically via :func:`atomic_write_text`.

    Returns ``{"updated": int, "removed": int}``.
    """
    import json as _json

    manifest_path = dest_dir / SYNC_MANIFEST_NAME
    old: dict[str, str] = {}
    if manifest_path.exists():
        try:
            old = _json.loads(manifest_path.read_text(encoding="utf-8")) or {}
        except (OSError, ValueError):
            old = {}

    source_files: dict[str, str] = {}
    for p in sorted(source_dir.rglob("*")):
        if p.is_file():
            rel = p.relative_to(source_dir).as_posix()
            if (
                rel in SYNC_EXCLUDED_FILES
                or p.name in SYNC_EXCLUDED_FILES
                or "__pycache__" in p.parts
            ):
                continue
            try:
                source_files[rel] = _file_hash(p)
            except OSError:
                continue

    dest_dir.mkdir(parents=True, exist_ok=True)
    updated = removed = 0

    for rel, digest in source_files.items():
        target = dest_dir / rel
        if old.get(rel) == digest and target.exists():
            continue                      # unchanged since last sync
        if target.exists() and rel not in old:
            continue                      # user-created file — hands off
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_dir / rel, target)
        updated += 1

    for rel in list(old.keys()):
        if rel in SYNC_EXCLUDED_FILES or Path(rel).name in SYNC_EXCLUDED_FILES:
            continue
        if rel not in source_files:
            target = dest_dir / rel
            try:
                if target.exists():
                    target.unlink()
                    removed += 1
            except OSError:
                pass  # 尽力而为：陈旧副本清理失败不阻断同步主流程（下次重试）

    try:
        atomic_write_text(
            manifest_path,
            _json.dumps(source_files, indent=0, sort_keys=True),
            encoding="utf-8",
        )
    except OSError:
        pass  # 尽力而为：清单写失败只退化下次同步为全量比对，不影响本次结果
    return {"updated": updated, "removed": removed}


def setup_claude_skills(package_dir: Path, work_dir: Path) -> None:
    """
    Set up Claude skills and WRITER.md by syncing .claude/ from package to
    the working directory (incremental, version-aware).

    Args:
        package_dir: Package installation directory containing .claude/
        work_dir: User's working directory where .claude/ should be synced
    """
    source_claude = package_dir / ".claude"
    dest_claude = work_dir / ".claude"

    if source_claude.exists():
        try:
            report = sync_tree(source_claude, dest_claude)
            if report["updated"] or report["removed"]:
                print(
                    f"[research-assistant] Skills synced "
                    f"({report['updated']} updated, {report['removed']} removed)",
                    file=sys.stderr,
                )
        except Exception as e:
            print(
                f"[research-assistant] Warning: Could not sync skills to {dest_claude}: {e}",
                file=sys.stderr,
            )


def get_api_key(api_key: str | None = None) -> str:
    """Get the LLM API key.

    Checks: explicit param -> LLM_API_KEY env -> local Magpie/loopback fallback.

    Raises:
        ValueError: If no API key is found.
    """
    if api_key:
        return api_key

    ensure_dotenv_loaded()
    env_key = os.getenv("LLM_API_KEY")
    if not env_key:
        from .llm.factory import MAGPIE_DEFAULT_API_KEY, is_loopback_base_url

        raw_prov = (os.getenv("LLM_PROVIDER") or "").strip().lower()
        raw_base = (os.getenv("LLM_BASE_URL") or "").strip()
        if raw_prov == "magpie" or is_loopback_base_url(raw_base):
            return MAGPIE_DEFAULT_API_KEY
        raise ValueError(
            "No API key found. Set LLM_API_KEY in .env"
        )
    return env_key


def load_system_instructions(work_dir: Path) -> str:
    """
    Load system instructions from .claude/WRITER.md in the working directory.

    Args:
        work_dir: Working directory containing .claude/WRITER.md.

    Returns:
        System instructions string.
    """
    instructions_file = work_dir / ".claude" / "WRITER.md"

    if instructions_file.exists():
        with open(instructions_file, encoding='utf-8') as f:
            return f.read()
    else:
        # Fallback if WRITER.md doesn't exist
        return (
            "You are a scientific writing assistant. Follow best practices for "
            "scientific communication and always present a plan before execution."
        )


def ensure_output_folder(cwd: Path, custom_dir: str | None = None) -> Path:
    """
    Ensure the writing_outputs folder exists.

    Args:
        cwd: Current working directory (project root).
        custom_dir: Optional custom output directory path. Relative paths are
            resolved against *cwd*; absolute paths must also stay inside *cwd*.

    Returns:
        Path to the output folder.

    Raises:
        ValueError: If *custom_dir* escapes *cwd* (P2 围栏：此前任意绝对路径
            都会被 ``mkdir``/复用，promote/API 侧的可控参数因此能指向围栏外）。
    """
    root = Path(cwd).resolve()
    if custom_dir:
        candidate = Path(custom_dir)
        if not candidate.is_absolute():
            candidate = root / candidate
        try:
            output_folder = safe_resolve(candidate, root)
        except ValueError:
            raise ValueError(
                f"输出目录必须位于工作目录内：{custom_dir}（工作目录 {root}）"
            ) from None
    else:
        output_folder = cwd / "writing_outputs"

    output_folder.mkdir(exist_ok=True, parents=True)
    return output_folder


_FROZEN_CONTRACT = """

IMPORTANT - EXECUTION ENVIRONMENT (PACKAGED BUILD):
- 这台机器没有独立的 Python 解释器。禁止用 bash 或 subprocess 调用任何
  python/pip/python3/py 命令——`sys.executable` 是本应用自身，把它当解释器
  启动会重启整个桌面应用（弹「目录不存在」对话框）。
- 一切 Python 代码都通过 run_python 工具执行（进程内沙箱，已内置
  numpy/pandas/matplotlib 等）。
- 需要运行 .py 脚本文件时，使用 run_python 里可直接调用的助手：
  `run_script(路径, argv=None)`——它会正确设置 sys.argv/__name__/__file__。
- 全局常量 `WS` 是工作区根目录的绝对路径，可用于拼接共享数据路径。
- 产物一律写入系统提示中给出的产物目录；跨目录读写用绝对路径。
"""

_DEV_CONTRACT = "\n\n[开发态：系统 Python 可用；打包版会替换为冻结执行契约。]"

_WINDOWS_SHELL_NOTE = (
    "\n- Windows bash uses cmd.exe: NEVER run ls/head/find; "
    "use glob_files, grep_search, read_file, or run_python."
)


def execution_contract_addendum() -> str:
    """Return the execution-environment contract appended to every system prompt.

    冻结（打包）版没有独立 Python：bash/subprocess 调 python 会把应用 exe
    再启动一遍。契约向模型讲清替代路径（run_python / run_script / WS），
    开发版只留一行占位。注入点：build_system_instructions、pipeline 各阶段、
    chat 会话指令——三处共用同一份文本。
    """
    win_note = _WINDOWS_SHELL_NOTE if sys.platform == "win32" else ""
    if getattr(sys, "frozen", False):
        return _FROZEN_CONTRACT + win_note
    return _DEV_CONTRACT + win_note


def get_image_extensions() -> frozenset[str]:
    """Return a set of common image file extensions."""
    return IMAGE_EXTENSIONS


def get_manuscript_extensions() -> frozenset[str]:
    """Return a set of manuscript file extensions that should go to drafts/ folder."""
    return MANUSCRIPT_EXTENSIONS


def get_source_extensions() -> frozenset[str]:
    """Return a set of source/context file extensions that should go to sources/ folder."""
    return SOURCE_EXTENSIONS


def get_data_extensions() -> frozenset[str]:
    """Return a set of data file extensions that should go to data/ folder."""
    return DATA_EXTENSIONS


def get_data_files(cwd: Path, data_files: list[str] | None = None) -> list[Path]:
    """
    Get data files either from provided list or from data folder.

    Args:
        cwd: Current working directory (project root).
        data_files: Optional list of file paths. If not provided, reads from data/ folder.

    Returns:
        List of Path objects for data files.
    """
    if data_files:
        resolved_files: list[Path] = []
        for raw in data_files:
            p = Path(raw)
            candidate = p if p.is_absolute() else cwd / p
            try:
                resolved = safe_resolve(candidate, cwd)
            except ValueError:
                continue
            if resolved.is_file():
                resolved_files.append(resolved)
        return resolved_files

    data_folder = cwd / "data"
    if not data_folder.exists():
        return []

    files = []
    for file_path in data_folder.iterdir():
        if file_path.is_file():
            files.append(file_path)

    return files


def extract_images_from_docx(docx_path: Path, figures_output: Path) -> list[dict[str, Any]]:
    """
    Extract all images from a .docx file and copy them to the figures folder.

    A .docx file is a ZIP archive containing images in the word/media/ directory.
    This function extracts all image files and copies them to the specified output directory.

    Args:
        docx_path: Path to the .docx file.
        figures_output: Path to the figures output directory.

    Returns:
        List of dictionaries containing information about extracted images.
        Each dict has 'name', 'path', and 'source_docx' keys.
    """
    extracted_images = []
    image_extensions = get_image_extensions()

    try:
        with zipfile.ZipFile(docx_path, 'r') as zip_ref:
            # List all files in the archive
            all_files = zip_ref.namelist()

            # Filter for files in word/media/ directory that are images
            media_files = [f for f in all_files if f.startswith('word/media/')]

            for media_file in media_files:
                # Get the filename from the path
                file_name = Path(media_file).name
                file_ext = Path(media_file).suffix.lower()

                # Only extract if it's an image file
                if file_ext in image_extensions:
                    # Extract to figures folder
                    output_path = figures_output / file_name

                    # Read the file from the zip and write it to the output
                    with zip_ref.open(media_file) as source:
                        with open(output_path, 'wb') as target:
                            target.write(source.read())

                    extracted_images.append({
                        'name': file_name,
                        'path': str(output_path),
                        'source_docx': docx_path.name
                    })

    except (zipfile.BadZipFile, RuntimeError, KeyError):
        print(f"Warning: {docx_path.name} is not a valid .docx file (ZIP archive)")
    except Exception as e:
        print(f"Warning: Could not extract images from {docx_path.name}: {str(e)}")

    return extracted_images


def process_data_files(
    cwd: Path,
    data_files: list[Path],
    paper_output_path: str,
    delete_originals: bool = False,
) -> dict[str, Any] | None:
    """
    Process data files by copying them to the paper output folder.
    Manuscript files (.tex, .docx) go to drafts/,
    Source files (.md, .pdf) go to sources/,
    images go to figures/,
    data files (csv, json, etc.) go to data/,
    everything else goes to sources/.

    Args:
        cwd: Current working directory (project root).
        data_files: List of file paths to process.
        paper_output_path: Path to the paper output directory.
        delete_originals: Whether to delete original files after copying.

    Returns:
        Dictionary with information about processed files, or None if no files.
    """
    if not data_files:
        return None

    paper_output = Path(paper_output_path)
    data_output = paper_output / "data"
    figures_output = paper_output / "figures"
    drafts_output = paper_output / "drafts"
    sources_output = paper_output / "sources"

    # Ensure output directories exist
    data_output.mkdir(parents=True, exist_ok=True)
    figures_output.mkdir(parents=True, exist_ok=True)
    drafts_output.mkdir(parents=True, exist_ok=True)
    sources_output.mkdir(parents=True, exist_ok=True)

    image_extensions = get_image_extensions()
    manuscript_extensions = get_manuscript_extensions()
    get_source_extensions()
    data_extensions = get_data_extensions()

    processed_info: dict[str, list[dict[str, Any]]] = {
        'data_files': [],
        'image_files': [],
        'manuscript_files': [],
        'source_files': [],
        'all_files': []
    }

    for file_path in data_files:
        file_ext = file_path.suffix.lower()
        file_name = file_path.name

        # Determine destination based on file type
        # Priority: manuscript (.tex, .docx) → drafts/, images → figures/,
        # data files → data/, source files (.md, .pdf) → sources/, everything else → sources/

        if file_ext in manuscript_extensions:
            # .tex and .docx manuscript files go to drafts/ folder for editing workflow
            destination = drafts_output / file_name
            file_type = 'manuscript'
            processed_info['manuscript_files'].append({
                'name': file_name,
                'path': str(destination),
                'original': str(file_path),
                'extension': file_ext
            })
        elif file_ext in image_extensions:
            destination = figures_output / file_name
            file_type = 'image'
            processed_info['image_files'].append({
                'name': file_name,
                'path': str(destination),
                'original': str(file_path)
            })
        elif file_ext in data_extensions:
            destination = data_output / file_name
            file_type = 'data'
            processed_info['data_files'].append({
                'name': file_name,
                'path': str(destination),
                'original': str(file_path)
            })
        else:
            # Source files (.md, .pdf) and everything else go to sources/
            destination = sources_output / file_name
            file_type = 'source'
            processed_info['source_files'].append({
                'name': file_name,
                'path': str(destination),
                'original': str(file_path),
                'extension': file_ext
            })

        # Copy the file
        try:
            shutil.copy2(file_path, destination)
            processed_info['all_files'].append({
                'name': file_name,
                'type': file_type,
                'destination': str(destination),
                'original': str(file_path),  # track original for later deletion
            })

            # If it's a .docx file, extract images to figures folder
            if file_ext == '.docx':
                extracted_images = extract_images_from_docx(file_path, figures_output)
                if extracted_images:
                    for img_info in extracted_images:
                        processed_info['image_files'].append(img_info)

        except Exception as e:
            print(f"Warning: Could not process {file_name}: {str(e)}")

    # Only delete originals after ALL files have been successfully copied.
    # This prevents data loss if a later copy step fails.
    if delete_originals and processed_info['all_files']:
        for file_record in processed_info['all_files']:
            original = Path(file_record['original'])
            try:
                if original.exists():
                    original.unlink()
            except Exception as e:
                print(f"Warning: Could not delete original file {original.name}: {e}")

    return processed_info


def create_data_context_message(processed_info: dict[str, Any] | None) -> str:
    """
    Create a context message about available data files.

    Args:
        processed_info: Dictionary with processed file information.

    Returns:
        Context message string.
    """
    if not processed_info or not processed_info['all_files']:
        return ""

    context_parts = ["\n[DATA FILES AVAILABLE]"]

    # CRITICAL: If manuscript files (.tex / .docx) are present, this is an EDITING task
    if processed_info.get('manuscript_files'):
        exts_label = "/".join(
            sorted({
                str(f.get('extension', '')).strip()
                for f in processed_info['manuscript_files']
                if f.get('extension')
            })
        ) or ".tex/.docx"
        context_parts.append(f"\n⚠️  EDITING MODE - Manuscript files ({exts_label}) detected!")
        context_parts.append("\nManuscript files (in drafts/ folder for editing):")
        for file_info in processed_info['manuscript_files']:
            context_parts.append(f"  - {file_info['name']} ({file_info['extension']}): {file_info['path']}")
        context_parts.append("\n🔧 TASK: This is an EDITING task, not creating from scratch.")
        context_parts.append("   → Read the existing manuscript from drafts/")
        context_parts.append("   → Apply the requested changes/improvements")
        context_parts.append("   → Create new version following version numbering protocol")
        context_parts.append("   → Document changes in revision_notes.md")

    if processed_info.get('source_files'):
        context_parts.append("\nSource/Context files (in sources/ folder for reference):")
        for file_info in processed_info['source_files']:
            ext = file_info.get('extension', '')
            context_parts.append(f"  - {file_info['name']} ({ext}): {file_info['path']}")
        context_parts.append("\nNote: These files are available as reference/context material.")

    if processed_info.get('data_files'):
        context_parts.append("\nData files (in data/ folder):")
        for file_info in processed_info['data_files']:
            context_parts.append(f"  - {file_info['name']}: {file_info['path']}")

    if processed_info.get('image_files'):
        # Separate images by source (direct vs extracted from docx)
        direct_images = [img for img in processed_info['image_files'] if 'source_docx' not in img]
        extracted_images = [img for img in processed_info['image_files'] if 'source_docx' in img]

        context_parts.append("\nImage files (in figures/ folder):")

        if direct_images:
            context_parts.append("  Directly provided:")
            for file_info in direct_images:
                context_parts.append(f"    - {file_info['name']}: {file_info['path']}")

        if extracted_images:
            images_by_docx: dict[str, list] = defaultdict(list)
            for img in extracted_images:
                images_by_docx[img['source_docx']].append(img)

            context_parts.append("  Extracted from .docx files:")
            for docx_name, images in images_by_docx.items():
                img_names = ', '.join([img['name'] for img in images])
                context_parts.append(f"    - From {docx_name}: {img_names}")

        context_parts.append("\nNote: These images can be referenced as figures in the paper.")

    context_parts.append("[END DATA FILES]\n")

    return "\n".join(context_parts)
