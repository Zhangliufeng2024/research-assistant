"""Execution provider seam — where bash/python actually run.

Borrowed from DeepSeek Harness's replaceable execution-world design:
swap the provider and the whole tool family (bash, run_python) moves to a
different execution world (container, remote sandbox) without touching the
tool definitions. Today only the local provider exists; remote/container
providers are the documented extension point.
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlsplit, urlunsplit

# ---------------------------------------------------------------------------
# A+ 阶段 5 / G-4（半解）：子进程环境净化
#
# 模型生成的代码跑在本机子进程里。此前 bash / run_python 直接继承完整
# ``os.environ``——``os.environ["LLM_API_KEY"]`` 一行就能把密钥读走并随
# 工具输出回传给模型。这是一个真实的泄露面，而修复成本极低：执行工具
# 几乎从不需要这些变量。
#
# 这是**净化**而不是沙箱：真正的隔离（容器/受限进程）仍是 ExecProvider
# 的后续扩展点。但把密钥从子进程环境里拿掉，能把"一次提示词注入即可
# 外传全部密钥"降级为"需要先找到密钥落在哪"，收益/成本比极高。
# ---------------------------------------------------------------------------

#: 子进程环境里**必删**的变量名（大小写不敏感，按精确名匹配）。
_SENSITIVE_ENV_KEYS = frozenset({
    "LLM_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY",
    "IMAGE_API_KEY", "PARALLEL_API_KEY", "SEMANTIC_SCHOLAR_API_KEY",
    "TAVILY_API_KEY",
    "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
    "GOOGLE_APPLICATION_CREDENTIALS", "SSH_PRIVATE_KEY",
    "DATABASE_URL", "REDIS_URL", "POSTGRES_PASSWORD",
    "AZURE_CLIENT_SECRET", "GCP_SERVICE_ACCOUNT",
})
#: 名称中**包含**这些子串即视为疑似密钥（大小写不敏感）。
#:
#: 为什么是子串而不是前缀：真实世界的密钥名没有统一词位——
#: ``GITHUB_TOKEN`` 以 TOKEN 结尾、``MY_VENDOR_API_KEY`` 的 API_KEY 在中间、
#: ``AWS_SECRET_ACCESS_KEY`` 的 SECRET 也在中间。逐厂商维护清单永远追不全，
#: 子串匹配以极低的误伤成本（被剔除的多半也用不上）换取高覆盖率。
#: 代理设置一并剔除：模型代码经它外联既绕过审计也可能被恶意代理截获。
_SENSITIVE_ENV_SUBSTRINGS = (
    "API_KEY", "APIKEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD",
    "PRIVATE_KEY", "CREDENTIALS", "AUTH_KEY", "_PROXY",
)
_PRESERVED_PROXY_KEYS = frozenset({"HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"})
_PROXY_URL_KEYS = frozenset({"HTTP_PROXY", "HTTPS_PROXY"})


def memory_limit_bytes() -> int:
    raw_mem_bytes = os.getenv("RA_EXEC_MEMORY_BYTES")
    if raw_mem_bytes is not None:
        return int(raw_mem_bytes)
    mem_mb = int(os.getenv("RA_EXEC_MEM_LIMIT_MB", "4096"))
    return max(64, mem_mb) * 1024 * 1024


def attach_windows_restricted_job(pid: int, timeout: int = 0) -> Any:
    """Attach a Windows child process (by PID) to a kill-on-close, bounded Job Object."""
    if sys.platform != "win32" or not pid:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]

        class BASIC_LIMITS(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class EXTENDED_LIMITS(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BASIC_LIMITS),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        limits = EXTENDED_LIMITS()
        flags = 0x2000 | 0x0008 | 0x0100 | 0x0200
        if timeout > 0:
            flags |= 0x0004
            limits.BasicLimitInformation.PerJobUserTimeLimit = max(1, timeout) * 10_000_000
        limits.BasicLimitInformation.LimitFlags = flags
        limits.BasicLimitInformation.ActiveProcessLimit = int(os.getenv("RA_EXEC_PIDS", "128"))
        memory = memory_limit_bytes()
        limits.ProcessMemoryLimit = memory
        limits.JobMemoryLimit = memory
        ok = kernel32.SetInformationJobObject(
            job, 9, ctypes.byref(limits), ctypes.sizeof(limits),
        )
        proc_handle = kernel32.OpenProcess(0x1F0FFF, False, pid)
        if not ok or not proc_handle:
            if proc_handle:
                kernel32.CloseHandle(proc_handle)
            kernel32.CloseHandle(job)
            return None
        try:
            if not kernel32.AssignProcessToJobObject(job, proc_handle):
                kernel32.CloseHandle(job)
                return None
        finally:
            kernel32.CloseHandle(proc_handle)
        return job
    except Exception:
        return None


def close_windows_job(job: Any) -> None:
    if job is None or sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(job)
    except Exception:
        pass


def apply_posix_rlimits(timeout: int = 0) -> None:
    """Apply POSIX resource limits inside a restricted child process."""
    if sys.platform == "win32":
        return
    try:
        os.setsid()
    except OSError:
        pass
    try:
        import resource

        mem_limit = memory_limit_bytes()
        for res_name in ("RLIMIT_AS", "RLIMIT_DATA"):
            res_id = getattr(resource, res_name, None)
            if res_id is not None:
                try:
                    soft, hard = resource.getrlimit(res_id)
                    target = mem_limit if hard == resource.RLIM_INFINITY else min(mem_limit, hard)
                    resource.setrlimit(res_id, (target, hard))
                except (ValueError, OSError):
                    pass
        if timeout > 0 and hasattr(resource, "RLIMIT_CPU"):
            try:
                soft, hard = resource.getrlimit(resource.RLIMIT_CPU)
                cpu_target = max(1, timeout)
                if hard != resource.RLIM_INFINITY:
                    cpu_target = min(cpu_target, hard)
                resource.setrlimit(resource.RLIMIT_CPU, (cpu_target, hard))
            except (ValueError, OSError):
                pass
        if hasattr(resource, "RLIMIT_FSIZE"):
            try:
                fsize_limit = 256 * 1024 * 1024
                soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
                target = fsize_limit if hard == resource.RLIM_INFINITY else min(fsize_limit, hard)
                resource.setrlimit(resource.RLIMIT_FSIZE, (target, hard))
            except (ValueError, OSError):
                pass
        if hasattr(resource, "RLIMIT_CORE"):
            try:
                resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            except (ValueError, OSError):
                pass
        nproc_raw = os.getenv("RA_EXEC_PIDS")
        if nproc_raw is not None and hasattr(resource, "RLIMIT_NPROC"):
            try:
                nproc = max(1, int(nproc_raw))
                soft, hard = resource.getrlimit(resource.RLIMIT_NPROC)
                target = nproc if hard == resource.RLIM_INFINITY else min(nproc, hard)
                resource.setrlimit(resource.RLIMIT_NPROC, (target, hard))
            except (ValueError, OSError):
                pass
    except ImportError:
        pass


def _strip_proxy_credentials(value: str) -> str:
    """Strip embedded ``user[:pass]@`` credentials from a proxy URL string."""
    text = value.strip()
    if not text:
        return value
    if "://" in text:
        parts = urlsplit(text)
        if "@" not in parts.netloc:
            return value
        clean_netloc = parts.netloc.rsplit("@", 1)[-1]
        return urlunsplit((parts.scheme, clean_netloc, parts.path, parts.query, parts.fragment))
    head, sep, tail = text.partition("/")
    if "@" in head:
        clean_head = head.rsplit("@", 1)[-1]
        return f"{clean_head}{sep}{tail}" if sep else clean_head
    return value


def sanitized_exec_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """返回适合交给模型代码子进程的环境变量副本（剔除疑似密钥，保留无凭据的标准 HTTP 代理）。

    Args:
        base: 基底环境；None 表示 ``os.environ`` 的当前快照。

    Returns:
        剔除后的副本。**绝不**原地修改传入的 dict。
    """
    source = dict(os.environ if base is None else base)
    cleaned: dict[str, str] = {}
    for key, value in source.items():
        upper = key.upper()
        if upper in _PRESERVED_PROXY_KEYS:
            cleaned[key] = _strip_proxy_credentials(value) if upper in _PROXY_URL_KEYS else value
            continue
        if upper in _SENSITIVE_ENV_KEYS:
            continue
        if any(token in upper for token in _SENSITIVE_ENV_SUBSTRINGS):
            continue
        cleaned[key] = value
    return cleaned


@runtime_checkable
class ExecProvider(Protocol):
    async def run_bash(self, command: str, timeout: int, cwd: str) -> str: ...

    # workspace_root 为加性扩展（R12 P1）：冻结执行器需要工作区根来注入
    # WS 常量；不能从 cwd 推导（会话模式下 cwd 是产物目录）。默认 None，
    # 旧实现可忽略。
    async def run_python(
        self, code: str, timeout: int, cwd: str,
        workspace_root: str | None = None,
    ) -> str: ...


class LocalExecProvider:
    """Default provider: delegates to the existing local implementations."""

    async def run_bash(self, command: str, timeout: int, cwd: str) -> str:
        from .bash import run_bash

        return await run_bash(command=command, timeout=timeout, cwd=cwd)

    async def run_python_with_status(
        self, code: str, timeout: int, cwd: str,
        workspace_root: str | None = None,
    ) -> tuple[str, int | None]:
        from .python_exec import run_python_with_status

        return await run_python_with_status(
            code=code, timeout=timeout, cwd=cwd,
            workspace_root=workspace_root,
        )

    async def run_python(
        self, code: str, timeout: int, cwd: str,
        workspace_root: str | None = None,
    ) -> str:
        from .python_exec import run_python

        return await run_python(
            code=code, timeout=timeout, cwd=cwd,
            workspace_root=workspace_root,
        )


class RestrictedProcessExecProvider(LocalExecProvider):
    """Local subprocesses with OS resource limits and isolated process groups."""

    async def run_bash(self, command: str, timeout: int, cwd: str) -> str:
        from .bash import run_bash

        return await run_bash(command=command, timeout=timeout, cwd=cwd, restricted=True)

    async def run_python_with_status(
        self, code: str, timeout: int, cwd: str,
        workspace_root: str | None = None,
    ) -> tuple[str, int | None]:
        from .python_exec import run_python_with_status

        return await run_python_with_status(
            code=code, timeout=timeout, cwd=cwd,
            workspace_root=workspace_root, restricted=True,
        )

    async def run_python(
        self, code: str, timeout: int, cwd: str,
        workspace_root: str | None = None,
    ) -> str:
        from .python_exec import run_python

        return await run_python(
            code=code, timeout=timeout, cwd=cwd,
            workspace_root=workspace_root, restricted=True,
        )


class DockerExecProvider:
    """Hard isolation using an ephemeral, network-disabled Docker container."""

    def __init__(self, workspace_root: str | Path, image: str | None = None) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.image: str = image or os.getenv("RA_EXEC_DOCKER_IMAGE", "python:3.12-slim") or "python:3.12-slim"

    def _container_cwd(self, cwd: str) -> str:
        try:
            relative = Path(cwd).resolve().relative_to(self.workspace_root)
        except ValueError as exc:
            raise ValueError("container cwd escapes workspace") from exc
        suffix = relative.as_posix()
        return "/workspace" + (f"/{suffix}" if suffix != "." else "")

    async def _cleanup_container(self, container_name: str) -> None:
        """Best-effort removal of a timed-out or cancelled container."""
        from .bash import _run_process

        try:
            await _run_process(
                ["docker", "rm", "-f", container_name],
                cwd=str(self.workspace_root),
                timeout=5,
            )
        except BaseException:
            pass

    async def _run_with_status(self, argv: list[str], *, timeout: int, cwd: str) -> tuple[str, int | None]:
        from .bash import _run_process, decode_process_output

        container_name = f"ra-exec-{uuid.uuid4().hex[:12]}"
        args: list[str] = [
            "docker", "run", "--rm", "--name", container_name,
            "--network", "none", "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--memory", os.getenv("RA_EXEC_MEMORY", "1g"),
            "--pids-limit", os.getenv("RA_EXEC_PIDS", "128"),
            "--tmpfs", "/tmp:rw,noexec,nosuid,size=256m",
            "-v", f"{self.workspace_root}:/workspace:rw",
            "-w", self._container_cwd(cwd), self.image, *argv,
        ]
        try:
            returncode, stdout, stderr = await _run_process(
                args, cwd=str(self.workspace_root), timeout=timeout,
            )
        except FileNotFoundError:
            return "Error: Docker executable not found; install Docker or set RA_EXEC_PROVIDER=restricted", -1
        except asyncio.CancelledError:
            await self._cleanup_container(container_name)
            raise
        except asyncio.TimeoutError:
            await self._cleanup_container(container_name)
            return f"Error: Docker execution timed out after {timeout} seconds", -1
        output = "\n".join(
            part for part in (decode_process_output(stdout), decode_process_output(stderr)) if part
        ).strip()
        if returncode and "ModuleNotFoundError: No module named" in output:
            output = (
                f"{output}\n\n"
                "[DockerExecProvider] Missing Python package in container image "
                f"({self.image}). Configure a scientific image via RA_EXEC_DOCKER_IMAGE "
                "(with numpy/pandas/matplotlib/scipy) or set RA_EXEC_PROVIDER=restricted."
            )
        return (f"Exit code: {returncode}\n{output}" if returncode else output) or "(no output)", returncode

    async def _run(self, argv: list[str], *, timeout: int, cwd: str) -> str:
        text, _ = await self._run_with_status(argv, timeout=timeout, cwd=cwd)
        return text

    async def run_bash(self, command: str, timeout: int, cwd: str) -> str:
        return await self._run(["/bin/sh", "-lc", command], timeout=timeout, cwd=cwd)

    _DOCKER_BOOTSTRAP_PREFIX = (
        "import runpy as _ra_runpy, sys as _ra_sys\n"
        "from pathlib import Path as _ra_Path\n"
        'WS = "/workspace"\n'
        "def run_script(path, argv=None):\n"
        "    p = _ra_Path(str(path)).expanduser()\n"
        "    if not p.is_file() and not p.is_absolute():\n"
        '        cand = _ra_Path("/workspace") / p\n'
        "        if cand.is_file():\n"
        "            p = cand\n"
        "    if not p.is_file():\n"
        "        return (\n"
        "            f'Error: script not found: {path}\\n'\n"
        "            '请用绝对路径定位脚本（工作区根见全局常量 WS；不要用 bash/subprocess 调 python）。'\n"
        "        )\n"
        "    resolved = p.resolve()\n"
        "    old_argv, old_path = list(_ra_sys.argv), list(_ra_sys.path)\n"
        "    try:\n"
        "        _ra_sys.argv = [str(resolved), *(str(a) for a in (argv or []))]\n"
        "        _ra_sys.path.insert(0, str(resolved.parent))\n"
        "        try:\n"
        "            _ra_runpy.run_path(str(resolved), init_globals={'WS': WS, 'run_script': run_script}, run_name='__main__')\n"
        "        except SystemExit as e:\n"
        "            print(f'(exit: {e.code})')\n"
        "            if e.code not in (None, 0):\n"
        "                raise\n"
        "    finally:\n"
        "        _ra_sys.argv[:] = old_argv\n"
        "        _ra_sys.path[:] = old_path\n"
        "    return ''\n"
    )

    @classmethod
    def _wrap_python_code(cls, code: str) -> str:
        """Wrap user code with container-side ``WS`` and ``run_script`` bootstrap."""
        return (
            cls._DOCKER_BOOTSTRAP_PREFIX
            + "_ra_globs = {'__name__': '__main__', '__file__': __file__, '__package__': None, 'WS': WS, 'run_script': run_script}\n"
            + f"exec(compile({code!r}, __file__, 'exec'), _ra_globs)\n"
        )

    async def run_python_with_status(
        self, code: str, timeout: int, cwd: str,
        workspace_root: str | None = None,
    ) -> tuple[str, int | None]:
        temp = Path(cwd) / f"_ra_exec_{uuid.uuid4().hex[:8]}.py"
        await asyncio.to_thread(temp.write_text, self._wrap_python_code(code), encoding="utf-8")
        try:
            return await self._run_with_status(["python", temp.name], timeout=timeout, cwd=cwd)
        finally:
            await asyncio.to_thread(temp.unlink, missing_ok=True)

    async def run_python(
        self, code: str, timeout: int, cwd: str,
        workspace_root: str | None = None,
    ) -> str:
        text, _ = await self.run_python_with_status(
            code=code, timeout=timeout, cwd=cwd, workspace_root=workspace_root,
        )
        return text


def build_exec_provider(workspace_root: str | Path) -> ExecProvider:
    """Resolve RA_EXEC_PROVIDER=restricted|docker|local (restricted by default)."""
    mode = os.getenv("RA_EXEC_PROVIDER", "restricted").strip().lower()
    if mode in {"docker", "container"}:
        return DockerExecProvider(workspace_root)
    if mode == "local":
        return LocalExecProvider()
    if mode not in {"restricted", "sandbox", ""}:
        raise ValueError(f"unknown RA_EXEC_PROVIDER: {mode}")
    return RestrictedProcessExecProvider()
