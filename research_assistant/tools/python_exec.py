"""Python code execution tool."""

import asyncio
import base64
import sys
import uuid
from pathlib import Path
from typing import Any

from ..constants import truncate_tool_output
from .bash import _run_process, decode_process_output
from .exec_provider import sanitized_exec_env

# Non-frozen child bootstrap: injects ``WS`` and ``run_script`` (matching
# frozen_exec._make_script_runner) while preserving tracebacks and top-level exit codes.
_NON_FROZEN_BOOTSTRAP = (
    "import runpy, sys\n"
    "from pathlib import Path\n"
    "_target, _ws = sys.argv[1], sys.argv[2]\n"
    "sys.argv = [_target]\n"
    "def run_script(path, argv=None):\n"
    "    p = Path(str(path)).expanduser()\n"
    "    if not p.is_file() and not p.is_absolute():\n"
    "        cand = Path(_ws) / p\n"
    "        if cand.is_file():\n"
    "            p = cand\n"
    "    if not p.is_file():\n"
    "        return (\n"
    "            f'Error: script not found: {path}\\n'\n"
    "            '请用绝对路径定位脚本（工作区根见全局常量 WS；不要用 bash/subprocess 调 python）。'\n"
    "        )\n"
    "    resolved = p.resolve()\n"
    "    old_argv, old_path = list(sys.argv), list(sys.path)\n"
    "    try:\n"
    "        sys.argv = [str(resolved), *(str(a) for a in (argv or []))]\n"
    "        sys.path.insert(0, str(resolved.parent))\n"
    "        try:\n"
    "            runpy.run_path(str(resolved), init_globals={'WS': _ws, 'run_script': run_script}, run_name='__main__')\n"
    "        except SystemExit as e:\n"
    "            print(f'(exit: {e.code})')\n"
    "            if e.code not in (None, 0):\n"
    "                raise\n"
    "    finally:\n"
    "        sys.argv[:] = old_argv\n"
    "        sys.path[:] = old_path\n"
    "    return ''\n"
    "_resolved_target = Path(_target).resolve()\n"
    "_src = _resolved_target.read_text(encoding='utf-8')\n"
    "_globs = {'__name__': '__main__', '__file__': str(_resolved_target), '__package__': None, 'WS': _ws, 'run_script': run_script}\n"
    "exec(compile(_src, str(_resolved_target), 'exec'), _globs)\n"
)


async def run_python_with_status(
    code: str,
    timeout: int = 120,
    cwd: str = ".",
    workspace_root: str | None = None,
    restricted: bool = False,
) -> tuple[str, int | None]:
    """Execute Python code and return ``(output, exit_code)``."""
    if getattr(sys, "frozen", False):
        from .frozen_exec import run_python_inprocess_with_status

        return await run_python_inprocess_with_status(
            code, timeout=timeout, cwd=cwd, workspace_root=workspace_root,
            restricted=restricted,
        )

    temp_name = f"_ra_exec_{uuid.uuid4().hex[:8]}.py"
    temp_path = Path(cwd) / temp_name

    try:
        temp_path.write_text(code, encoding="utf-8")
    except Exception as e:
        return f"Error writing temp file: {e}", -1

    try:
        # Bug A 源头治理：给 python 子进程注入 PYTHONUTF8=1（完整环境副本），
        # 让子进程的 print/文件读写默认 utf-8，减少乱码产生面；输出侧仍有
        # decode_process_output 兜底链双保险。
        # A+ 阶段 5 / G-4：剔除疑似密钥后再交给模型代码（原为完整 os.environ，
        # 模型一行 os.environ["LLM_API_KEY"] 即可读走全部密钥）。
        child_env = {**sanitized_exec_env(), "PYTHONUTF8": "1"}
        ws_str = str(Path(workspace_root or cwd).resolve())
        argv = [sys.executable, "-c", _NON_FROZEN_BOOTSTRAP, str(temp_path), ws_str]
        if restricted:
            returncode, stdout, stderr = await _run_process(
                argv, cwd=cwd, timeout=timeout, env=child_env, restricted=True,
            )
        else:
            returncode, stdout, stderr = await _run_process(
                argv, cwd=cwd, timeout=timeout, env=child_env,
            )
    except asyncio.TimeoutError:
        return f"Error: Python code timed out after {timeout} seconds", -1
    except FileNotFoundError:
        return f"Error: Python interpreter not found: {sys.executable}", -1
    except Exception as e:
        return f"Error executing Python code: {e}", -1
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except Exception:
            pass  # 尽力而为：临时脚本清理失败不影响执行结果返回

    output_parts = []
    if stdout:
        # Bug A：与 bash 同一解码兜底链（utf-8 strict → 本地编码 replace）
        output_parts.append(decode_process_output(stdout))
    if stderr:
        output_parts.append(decode_process_output(stderr))

    result = "\n".join(output_parts).strip()

    if returncode != 0:
        result = f"Exit code: {returncode}\n{result}"

    result = truncate_tool_output(result)

    return result or "(no output)", returncode


async def run_python(
    code: str,
    timeout: int = 120,
    cwd: str = ".",
    workspace_root: str | None = None,
    restricted: bool = False,
) -> str:
    """Execute Python code and return stdout + stderr.

    Writes the code to a temporary file in cwd and runs it with the
    current Python interpreter (inheriting venv site-packages).

    冻结版（PyInstaller）没有独立解释器——sys.executable 是应用自身，
    子进程方式会变成「重启整个应用」；改走进程内执行器（frozen_exec），
    使打包进来的 numpy/matplotlib/pandas 真正可用于会话画图与分析。

    Args:
        code: Python source code to execute.
        timeout: Timeout in seconds.
        cwd: Working directory for execution.
        workspace_root: 工作区根绝对路径（冻结分支注入 WS 常量用；
            开发态忽略）。
    """
    if getattr(sys, "frozen", False):
        from .frozen_exec import run_python_inprocess

        if restricted:
            return await run_python_inprocess(
                code, timeout=timeout, cwd=cwd, workspace_root=workspace_root,
                restricted=True,
            )
        return await run_python_inprocess(
            code, timeout=timeout, cwd=cwd, workspace_root=workspace_root,
        )
    text, _ = await run_python_with_status(
        code=code, timeout=timeout, cwd=cwd,
        workspace_root=workspace_root, restricted=restricted,
    )
    return text


def format_kernel_result(res: dict[str, Any]) -> str:
    """Format a ``PersistentPythonKernel.execute`` dict into standard run_python output."""
    parts: list[str] = []
    stdout = str(res.get("stdout") or "").strip()
    stderr = str(res.get("stderr") or "").strip()
    if stdout:
        parts.append(stdout)
    if stderr:
        parts.append(stderr)
    result = "\n".join(parts).strip()
    exit_code = int(res.get("exit_code", 0))
    if exit_code != 0:
        result = f"Exit code: {exit_code}\n{result}".strip()
    return truncate_tool_output(result) or "(no output)"


def collect_figure_previews(
    before: dict[Path, tuple[int, int]],
    after: dict[Path, tuple[int, int]],
    *,
    max_images: int = 2,
    max_bytes: int = 4 * 1024 * 1024,
) -> list[dict[str, str]]:
    """Collect up to *max_images* newly created/updated PNG/JPG previews as base64."""
    changed_imgs: list[tuple[int, Path]] = []
    for path, stat_val in after.items():
        if before.get(path) == stat_val:
            continue
        suffix = path.suffix.lower()
        if suffix not in (".png", ".jpg", ".jpeg"):
            continue
        changed_imgs.append((stat_val[0], path))

    # Most recently modified first, deterministic tie-breaker on path.
    changed_imgs.sort(key=lambda item: (-item[0], str(item[1])))
    previews: list[dict[str, str]] = []
    for _mtime, path in changed_imgs:
        if len(previews) >= max_images:
            break
        try:
            if not path.is_file():
                continue
            size = path.stat().st_size
            if size <= 0 or size > max_bytes:
                continue
            raw = path.read_bytes()
        except OSError:
            continue
        media_type = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
        previews.append({
            "type": "image",
            "media_type": media_type,
            "data": base64.b64encode(raw).decode("ascii"),
            "path": str(path),
        })
    return previews
