"""Session-scoped persistent Python kernel over JSON-lines stdio."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import os
import random
import runpy
import signal
import subprocess
import sys
import traceback
import uuid
from pathlib import Path
from typing import Any, TextIO

from ..constants import truncate_tool_output
from ..core import safe_resolve
from .exec_provider import sanitized_exec_env

LOG = logging.getLogger(__name__)

_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg")
_SUBPROCESS_STREAM_LIMIT = 16 * 1024 * 1024
_STDERR_RING_BYTES = 64 * 1024
WORKER_CLI_FLAG = "--ra-py-kernel-worker"

_KERNEL_WORKER_SCRIPT = r"""
import contextlib
import io
import json
import os
import random
import runpy
import sys
import traceback
from pathlib import Path

_WS = sys.argv[1]
_SEED = int(sys.argv[2])
_IMG_EXTS = (".png", ".jpg", ".jpeg")

_REAL_STDOUT = sys.stdout
_REAL_STDERR = sys.stderr


def _apply_seed(seed: int) -> None:
    random.seed(seed)
    np_mod = sys.modules.get("numpy")
    if np_mod is not None:
        try:
            np_mod.random.seed(seed)
        except Exception:
            pass


def _make_run_script(ws: str):
    def run_script(path, argv=None):
        p = Path(str(path)).expanduser()
        if not p.is_file() and not p.is_absolute():
            cand = Path(ws) / p
            if cand.is_file():
                p = cand
        if not p.is_file():
            return (
                f"Error: script not found: {path}\n"
                "请用绝对路径定位脚本（工作区根见全局常量 WS；不要用 bash/subprocess 调 python）。"
            )
        resolved = p.resolve()
        old_argv, old_path = list(sys.argv), list(sys.path)
        try:
            sys.argv = [str(resolved), *(str(a) for a in (argv or []))]
            sys.path.insert(0, str(resolved.parent))
            try:
                runpy.run_path(
                    str(resolved),
                    init_globals={"WS": ws, "run_script": run_script},
                    run_name="__main__",
                )
            except SystemExit as e:
                print(f"(exit: {e.code})")
                if e.code not in (None, 0):
                    raise
        finally:
            sys.argv[:] = old_argv
            sys.path[:] = old_path
        return ""

    return run_script


def _fresh_namespace() -> dict:
    return {
        "__name__": "__main__",
        "__package__": None,
        "WS": _WS,
        "run_script": _make_run_script(_WS),
    }


_SKIP_IMG_DIRS = frozenset({".git", "node_modules", ".venv", "__pycache__", "dist", "build", ".ra"})
_MAX_IMG_SCAN_FILES = 5000


def _snapshot_images(base: Path) -> dict[str, tuple[int, int]]:
    snaps: dict[str, tuple[int, int]] = {}
    scanned = 0
    try:
        for root, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if d not in _SKIP_IMG_DIRS]
            for name in files:
                scanned += 1
                if scanned > _MAX_IMG_SCAN_FILES:
                    return snaps
                if not name.lower().endswith(_IMG_EXTS):
                    continue
                p = Path(root) / name
                try:
                    st = p.stat()
                    snaps[str(p.resolve())] = (st.st_mtime_ns, st.st_size)
                except OSError:
                    continue
    except OSError:
        pass
    return snaps


def _summarize_value(val: object) -> str:
    tname = type(val).__name__
    shape = getattr(val, "shape", None)
    if shape is not None:
        return f"{tname}(shape={shape})"
    if isinstance(val, (list, tuple, dict, set)):
        return f"{tname}(len={len(val)})"
    try:
        r = repr(val)
    except Exception:
        return tname
    if len(r) > 100:
        r = r[:97] + "..."
    return f"{tname}: {r}"


def _collect_variables(ns: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    skip = {"WS", "run_script"}
    for k, v in ns.items():
        if k.startswith("_") or k in skip:
            continue
        if isinstance(v, type(sys)) or callable(v) and getattr(v, "__module__", "") != "__main__":
            continue
        if len(out) >= 50:
            break
        out[k] = _summarize_value(v)
    return out


def _collect_packages() -> dict[str, str]:
    pkgs: dict[str, str] = {}
    for name in ("numpy", "pandas", "matplotlib", "scipy", "sklearn", "torch", "statsmodels"):
        mod = sys.modules.get(name)
        if mod is not None:
            pkgs[name] = str(getattr(mod, "__version__", "loaded"))
    return pkgs


def _apply_rlimits() -> None:
    if sys.platform == "win32" or os.environ.get("RA_KERNEL_RESTRICTED") != "1":
        return
    try:
        import resource
    except ImportError:
        return

    def _set_clamped(limit_name: str, raw_val: str | None) -> None:
        if raw_val is None:
            return
        limit = getattr(resource, limit_name, None)
        if limit is None:
            return
        try:
            value = int(raw_val)
        except ValueError:
            return
        if value < 0:
            return
        try:
            _cur_soft, cur_hard = resource.getrlimit(limit)
            hard = value if cur_hard == resource.RLIM_INFINITY else min(value, cur_hard)
            resource.setrlimit(limit, (hard, hard))
        except (OSError, ValueError):
            pass

    _set_clamped("RLIMIT_FSIZE", os.environ.get("RA_KERNEL_RLIMIT_FSIZE"))
    _set_clamped("RLIMIT_CORE", os.environ.get("RA_KERNEL_RLIMIT_CORE"))
    _set_clamped("RLIMIT_AS", os.environ.get("RA_KERNEL_RLIMIT_MEM"))
    _set_clamped("RLIMIT_NPROC", os.environ.get("RA_KERNEL_RLIMIT_NPROC"))


def _write_response(payload: dict) -> None:
    line = json.dumps(payload, ensure_ascii=False)
    _REAL_STDOUT.write(line + "\n")
    _REAL_STDOUT.flush()


_apply_rlimits()
_ns = _fresh_namespace()
_apply_seed(_SEED)

for _raw_line in sys.stdin:
    _line = _raw_line.strip()
    if not _line:
        continue
    try:
        req = json.loads(_line)
    except Exception as exc:
        _write_response({"id": "", "exit_code": 1, "stdout": "", "stderr": f"Invalid kernel request: {exc}"})
        continue

    req_id = str(req.get("id") or "")
    action = str(req.get("action") or "exec")

    if action == "shutdown":
        _write_response({"id": req_id, "ok": True})
        break

    if action == "ping":
        _write_response({"id": req_id, "ok": True, "seed": _SEED})
        continue

    if action == "reset":
        _ns = _fresh_namespace()
        _apply_seed(_SEED)
        _write_response({"id": req_id, "ok": True, "seed": _SEED})
        continue

    code = str(req.get("code") or "")
    req_cwd = req.get("cwd")
    if isinstance(req_cwd, str) and req_cwd.strip():
        try:
            ws_resolved = Path(_WS).resolve()
            cand_dir = Path(req_cwd).resolve()
            if cand_dir == ws_resolved or cand_dir.is_relative_to(ws_resolved):
                os.chdir(cand_dir)
        except OSError:
            pass

    cur_dir = Path.cwd()
    before_imgs = _snapshot_images(cur_dir)
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    exit_code = 0

    try:
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            compiled = compile(code, "<kernel>", "exec")
            exec(compiled, _ns)
    except SystemExit as exc:
        code_val = exc.code
        if isinstance(code_val, int):
            exit_code = code_val
        elif code_val is None:
            exit_code = 0
        else:
            exit_code = 1
            err_buf.write(f"{code_val}\n")
    except Exception:
        exit_code = 1
        err_buf.write(traceback.format_exc())

    after_imgs = _snapshot_images(cur_dir)
    generated = [
        p for p, st in sorted(after_imgs.items())
        if before_imgs.get(p) != st
    ]

    _write_response({
        "id": req_id,
        "stdout": out_buf.getvalue(),
        "stderr": err_buf.getvalue(),
        "exit_code": exit_code,
        "variables": _collect_variables(_ns),
        "generated_images": generated,
        "seed": _SEED,
        "packages": _collect_packages(),
    })
"""


def _memory_limit_bytes() -> int:
    raw_mem_bytes = os.getenv("RA_EXEC_MEMORY_BYTES")
    if raw_mem_bytes is not None:
        return int(raw_mem_bytes)
    mem_mb = int(os.getenv("RA_EXEC_MEM_LIMIT_MB", "4096"))
    return max(64, mem_mb) * 1024 * 1024


def _attach_windows_job(pid: int, timeout: int = 0) -> Any:
    """Attach a Windows child process (by PID) to a bounded Job Object."""
    del timeout  # Cumulative job CPU limit is intentionally disabled for persistent kernels.
    if sys.platform != "win32":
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
        limits.BasicLimitInformation.LimitFlags = 0x2000 | 0x0008 | 0x0100 | 0x0200
        limits.BasicLimitInformation.ActiveProcessLimit = int(os.getenv("RA_EXEC_PIDS", "128"))
        memory = _memory_limit_bytes()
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
            assigned = kernel32.AssignProcessToJobObject(job, proc_handle)
        finally:
            kernel32.CloseHandle(proc_handle)
        if not assigned:
            kernel32.CloseHandle(job)
            return None
        return job
    except Exception:
        return None


def _close_windows_job(job: Any) -> None:
    if job is None or sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(job)
    except Exception:
        pass


class PersistentPythonKernel:
    """Session-scoped long-lived Python subprocess over JSON-lines stdio.

    Persists variables, DataFrames, and models across turns, supports timeout
    recovery, automatic crash restart, ``reset()``, and ``close()``.
    """

    def __init__(
        self,
        *,
        cwd: str | Path = ".",
        workspace_root: str | Path | None = None,
        seed: int = 42,
        timeout: int = 120,
        restricted: bool = True,
    ) -> None:
        ws_path = Path(workspace_root or cwd).resolve()
        self.workspace_root = str(ws_path)
        raw_cwd = Path(cwd)
        self.cwd = str(safe_resolve(raw_cwd if raw_cwd.is_absolute() else ws_path / raw_cwd, ws_path))
        self.seed = int(seed)
        self.default_timeout = max(1, int(timeout))
        self.restricted = bool(restricted)
        self._proc: asyncio.subprocess.Process | None = None
        self._win_job: Any = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_buf = bytearray()
        self._lock = asyncio.Lock()
        self._restart_count = 0

    def _resolve_cwd(self, cwd: str | None) -> str:
        if not cwd or not str(cwd).strip():
            return self.cwd
        ws = Path(self.workspace_root)
        raw = Path(str(cwd))
        return str(safe_resolve(raw if raw.is_absolute() else ws / raw, ws))

    @property
    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    def _worker_command(self) -> list[str]:
        """Build the subprocess command for both standard and frozen builds."""
        if getattr(sys, "frozen", False):
            return [
                sys.executable,
                WORKER_CLI_FLAG,
                self.workspace_root,
                str(self.seed),
            ]
        return [
            sys.executable,
            "-u",
            "-c",
            _KERNEL_WORKER_SCRIPT,
            self.workspace_root,
            str(self.seed),
        ]

    async def start(self) -> None:
        """Start the underlying Python subprocess if not already running."""
        if self.is_alive:
            return
        child_env = {
            **sanitized_exec_env(),
            "PYTHONUTF8": "1",
            "PYTHONUNBUFFERED": "1",
            "MPLBACKEND": "Agg",
        }
        kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        elif self.restricted:
            mem_limit = _memory_limit_bytes()
            child_env["RA_KERNEL_RESTRICTED"] = "1"
            child_env["RA_KERNEL_RLIMIT_MEM"] = str(mem_limit)
            child_env["RA_KERNEL_RLIMIT_FSIZE"] = str(256 * 1024 * 1024)
            child_env["RA_KERNEL_RLIMIT_CORE"] = "0"
            nproc_raw = os.getenv("RA_EXEC_PIDS")
            if nproc_raw is not None:
                child_env["RA_KERNEL_RLIMIT_NPROC"] = nproc_raw
            kwargs["start_new_session"] = True

        self._stderr_buf.clear()
        self._proc = await asyncio.create_subprocess_exec(
            *self._worker_command(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=_SUBPROCESS_STREAM_LIMIT,
            cwd=self.cwd,
            env=child_env,
            **kwargs,
        )
        if self._proc.stderr is not None:
            self._stderr_task = asyncio.create_task(self._drain_stderr(self._proc.stderr))
        if sys.platform == "win32" and self.restricted and self._proc.pid:
            self._win_job = _attach_windows_job(self._proc.pid)

    async def _drain_stderr(self, stream: asyncio.StreamReader) -> None:
        """Continuously drain worker stderr into a bounded ring buffer to prevent pipe deadlock."""
        try:
            while True:
                chunk = await stream.read(8192)
                if not chunk:
                    break
                self._stderr_buf.extend(chunk)
                if len(self._stderr_buf) > _STDERR_RING_BYTES:
                    del self._stderr_buf[: len(self._stderr_buf) - _STDERR_RING_BYTES]
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    def _consume_stderr(self) -> str:
        if not self._stderr_buf:
            return ""
        text = self._stderr_buf.decode("utf-8", errors="replace").strip()
        self._stderr_buf.clear()
        return text

    async def _stop_stderr_task(self) -> None:
        task = self._stderr_task
        self._stderr_task = None
        if task is None:
            return
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(task, timeout=1.0)

    async def _kill_proc(self) -> None:
        proc = self._proc
        self._proc = None
        job = self._win_job
        self._win_job = None
        _close_windows_job(job)
        if proc is None:
            await self._stop_stderr_task()
            return
        if proc.returncode is None:
            try:
                if sys.platform != "win32" and self.restricted and proc.pid:
                    try:
                        os.killpg(proc.pid, getattr(signal, "SIGKILL", 9))
                    except OSError:
                        proc.kill()
                else:
                    proc.kill()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except Exception:
                pass
        await self._stop_stderr_task()

    async def _send_request(self, payload: dict[str, Any], timeout: int) -> dict[str, Any]:
        restarted = False
        if not self.is_alive:
            if self._proc is not None:
                # Previous process exited unexpectedly -> crash recovery.
                await self._kill_proc()
                self._restart_count += 1
                restarted = True
            await self.start()

        proc = self._proc
        assert proc is not None and proc.stdin is not None and proc.stdout is not None

        req_id = uuid.uuid4().hex[:12]
        req = {**payload, "id": req_id}
        line = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")

        try:
            proc.stdin.write(line)
            await proc.stdin.drain()
        except Exception as exc:
            await self._kill_proc()
            extra_err = self._consume_stderr()
            err_msg = f"Error: Python kernel write failed ({type(exc).__name__}: {exc})"
            if extra_err:
                err_msg = f"{err_msg}\n{extra_err}"
            return {
                "stdout": "",
                "stderr": err_msg,
                "exit_code": -1,
                "variables": {},
                "generated_images": [],
                "seed": self.seed,
                "packages": {},
                "restarted": restarted,
            }

        deadline = asyncio.get_running_loop().time() + timeout
        data: Any = None
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                await self._kill_proc()
                return {
                    "stdout": "",
                    "stderr": f"Error: Python code timed out after {timeout} seconds",
                    "exit_code": -1,
                    "variables": {},
                    "generated_images": [],
                    "seed": self.seed,
                    "packages": {},
                    "timed_out": True,
                    "restarted": restarted,
                }
            try:
                raw_resp = await asyncio.wait_for(proc.stdout.readline(), timeout=remaining)
            except asyncio.TimeoutError:
                await self._kill_proc()
                return {
                    "stdout": "",
                    "stderr": f"Error: Python code timed out after {timeout} seconds",
                    "exit_code": -1,
                    "variables": {},
                    "generated_images": [],
                    "seed": self.seed,
                    "packages": {},
                    "timed_out": True,
                    "restarted": restarted,
                }
            except Exception as exc:
                # Never replay user code after it has been sent (e.g. >limit output ValueError).
                await self._kill_proc()
                extra_err = self._consume_stderr()
                err_msg = f"Error: Python kernel failed ({type(exc).__name__}: {exc})"
                if extra_err:
                    err_msg = f"{err_msg}\n{extra_err}"
                return {
                    "stdout": "",
                    "stderr": err_msg,
                    "exit_code": -1,
                    "variables": {},
                    "generated_images": [],
                    "seed": self.seed,
                    "packages": {},
                    "restarted": restarted,
                }

            if not raw_resp:
                await self._kill_proc()
                extra_err = self._consume_stderr()
                err_msg = "Error: Python kernel exited unexpectedly (EOF)"
                if extra_err:
                    err_msg = f"{err_msg}\n{extra_err}"
                return {
                    "stdout": "",
                    "stderr": err_msg,
                    "exit_code": -1,
                    "variables": {},
                    "generated_images": [],
                    "seed": self.seed,
                    "packages": {},
                    "restarted": restarted,
                }

            try:
                data = json.loads(raw_resp.decode("utf-8", errors="replace"))
            except json.JSONDecodeError as exc:
                await self._kill_proc()
                return {
                    "stdout": "",
                    "stderr": f"Error: Invalid JSON from Python kernel: {exc}",
                    "exit_code": -1,
                    "variables": {},
                    "generated_images": [],
                    "seed": self.seed,
                    "packages": {},
                    "restarted": restarted,
                }

            if not isinstance(data, dict):
                await self._kill_proc()
                return {
                    "stdout": "",
                    "stderr": f"Error: Non-dict JSON from Python kernel: {type(data).__name__}",
                    "exit_code": -1,
                    "variables": {},
                    "generated_images": [],
                    "seed": self.seed,
                    "packages": {},
                    "restarted": restarted,
                }

            if data.get("id") != req_id:
                LOG.warning(
                    "Discarding stale kernel response id=%r (expected %r)",
                    data.get("id"),
                    req_id,
                )
                continue
            break

        if isinstance(data, dict) and restarted:
            data["restarted"] = True
        return data

    async def execute(
        self,
        code: str,
        *,
        timeout: int | None = None,
        cwd: str | None = None,
    ) -> dict[str, Any]:
        """Execute *code* in the persistent namespace and return structured output."""
        target_cwd = self._resolve_cwd(cwd)
        eff_timeout = max(1, int(timeout if timeout is not None else self.default_timeout))
        async with self._lock:
            res = await self._send_request(
                {"action": "exec", "code": code, "cwd": target_cwd},
                timeout=eff_timeout,
            )

        stdout = truncate_tool_output(str(res.get("stdout") or ""))
        stderr = truncate_tool_output(str(res.get("stderr") or ""))
        if res.get("restarted") and not stderr.startswith("Error:"):
            note = "[kernel restarted after previous crash; previous variables were cleared]"
            stderr = f"{note}\n{stderr}".strip() if stderr else note

        return {
            "stdout": stdout,
            "stderr": stderr,
            "exit_code": int(res.get("exit_code", 0)),
            "variables": dict(res.get("variables") or {}),
            "generated_images": list(res.get("generated_images") or []),
            "seed": int(res.get("seed", self.seed)),
            "packages": dict(res.get("packages") or {}),
        }

    async def reset(self) -> dict[str, Any]:
        """Clear all user variables in the persistent namespace and re-seed RNG."""
        async with self._lock:
            if not self.is_alive:
                await self.start()
                return {"ok": True, "seed": self.seed}
            res = await self._send_request({"action": "reset"}, timeout=10)
            return {"ok": bool(res.get("ok", True)), "seed": int(res.get("seed", self.seed))}

    async def close(self) -> None:
        """Gracefully shut down the kernel subprocess."""
        async with self._lock:
            proc = self._proc
            if proc is None:
                return
            if proc.returncode is None and proc.stdin is not None:
                try:
                    req = (json.dumps({"id": "shutdown", "action": "shutdown"}) + "\n").encode("utf-8")
                    proc.stdin.write(req)
                    await proc.stdin.drain()
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except Exception:
                    pass
            await self._kill_proc()


def _worker_apply_seed(seed: int) -> None:
    random.seed(seed)
    np_mod = sys.modules.get("numpy")
    if np_mod is not None:
        try:
            np_mod.random.seed(seed)
        except Exception:
            pass


def _worker_make_run_script(ws: str) -> Any:
    def run_script(path: str | Path, argv: list[str] | None = None) -> str:
        p = Path(str(path)).expanduser()
        if not p.is_file() and not p.is_absolute():
            cand = Path(ws) / p
            if cand.is_file():
                p = cand
        if not p.is_file():
            return (
                f"Error: script not found: {path}\n"
                "请用绝对路径定位脚本（工作区根见全局常量 WS；不要用 bash/subprocess 调 python）。"
            )
        resolved = p.resolve()
        old_argv, old_path = list(sys.argv), list(sys.path)
        try:
            sys.argv = [str(resolved), *(str(a) for a in (argv or []))]
            sys.path.insert(0, str(resolved.parent))
            try:
                runpy.run_path(
                    str(resolved),
                    init_globals={"WS": ws, "run_script": run_script},
                    run_name="__main__",
                )
            except SystemExit as e:
                print(f"(exit: {e.code})")
                if e.code not in (None, 0):
                    raise
        finally:
            sys.argv[:] = old_argv
            sys.path[:] = old_path
        return ""

    return run_script


_WORKER_SKIP_IMG_DIRS = frozenset({".git", "node_modules", ".venv", "__pycache__", "dist", "build", ".ra"})
_WORKER_MAX_IMG_SCAN_FILES = 5000


def _worker_snapshot_images(base: Path) -> dict[str, tuple[int, int]]:
    snaps: dict[str, tuple[int, int]] = {}
    scanned = 0
    try:
        for root, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if d not in _WORKER_SKIP_IMG_DIRS]
            for name in files:
                scanned += 1
                if scanned > _WORKER_MAX_IMG_SCAN_FILES:
                    return snaps
                if not name.lower().endswith(_IMAGE_SUFFIXES):
                    continue
                p = Path(root) / name
                try:
                    st = p.stat()
                    snaps[str(p.resolve())] = (st.st_mtime_ns, st.st_size)
                except OSError:
                    continue
    except OSError:
        pass
    return snaps


def _worker_summarize_value(val: object) -> str:
    tname = type(val).__name__
    shape = getattr(val, "shape", None)
    if shape is not None:
        return f"{tname}(shape={shape})"
    if isinstance(val, (list, tuple, dict, set)):
        return f"{tname}(len={len(val)})"
    try:
        r = repr(val)
    except Exception:
        return tname
    if len(r) > 100:
        r = r[:97] + "..."
    return f"{tname}: {r}"


def _worker_collect_variables(ns: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    skip = {"WS", "run_script"}
    for k, v in ns.items():
        if k.startswith("_") or k in skip:
            continue
        if isinstance(v, type(sys)) or (callable(v) and getattr(v, "__module__", "") != "__main__"):
            continue
        if len(out) >= 50:
            break
        out[k] = _worker_summarize_value(v)
    return out


def _worker_collect_packages() -> dict[str, str]:
    pkgs: dict[str, str] = {}
    for name in ("numpy", "pandas", "matplotlib", "scipy", "sklearn", "torch", "statsmodels"):
        mod = sys.modules.get(name)
        if mod is not None:
            pkgs[name] = str(getattr(mod, "__version__", "loaded"))
    return pkgs


def _worker_apply_rlimits() -> None:
    """Apply POSIX resource limits inside the child worker before executing user code."""
    if sys.platform == "win32" or os.environ.get("RA_KERNEL_RESTRICTED") != "1":
        return
    try:
        import resource
    except ImportError:
        return

    def _set_clamped(limit_name: str, raw_val: str | None) -> None:
        if raw_val is None:
            return
        limit = getattr(resource, limit_name, None)
        if limit is None:
            return
        try:
            value = int(raw_val)
        except ValueError:
            return
        if value < 0:
            return
        try:
            _cur_soft, cur_hard = resource.getrlimit(limit)
            hard = value if cur_hard == resource.RLIM_INFINITY else min(value, cur_hard)
            resource.setrlimit(limit, (hard, hard))
        except (OSError, ValueError):
            pass

    _set_clamped("RLIMIT_FSIZE", os.environ.get("RA_KERNEL_RLIMIT_FSIZE"))
    _set_clamped("RLIMIT_CORE", os.environ.get("RA_KERNEL_RLIMIT_CORE"))
    _set_clamped("RLIMIT_AS", os.environ.get("RA_KERNEL_RLIMIT_MEM"))
    _set_clamped("RLIMIT_NPROC", os.environ.get("RA_KERNEL_RLIMIT_NPROC"))


def run_kernel_worker_loop(
    workspace_root: str,
    seed: int = 42,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    """In-process JSON-lines worker loop used by frozen builds (and CLI entry)."""
    _worker_apply_rlimits()
    in_stream = stdin if stdin is not None else sys.stdin
    out_stream = stdout if stdout is not None else sys.stdout
    ws_str = str(Path(workspace_root).resolve())
    seed_int = int(seed)

    def _fresh_ns() -> dict[str, Any]:
        return {
            "__name__": "__main__",
            "__package__": None,
            "WS": ws_str,
            "run_script": _worker_make_run_script(ws_str),
        }

    def _write_resp(payload: dict[str, Any]) -> None:
        out_stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
        out_stream.flush()

    ns = _fresh_ns()
    _worker_apply_seed(seed_int)

    for raw_line in in_stream:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as exc:
            _write_resp({"id": "", "exit_code": 1, "stdout": "", "stderr": f"Invalid kernel request: {exc}"})
            continue

        req_id = str(req.get("id") or "")
        action = str(req.get("action") or "exec")

        if action == "shutdown":
            _write_resp({"id": req_id, "ok": True})
            break
        if action == "ping":
            _write_resp({"id": req_id, "ok": True, "seed": seed_int})
            continue
        if action == "reset":
            ns = _fresh_ns()
            _worker_apply_seed(seed_int)
            _write_resp({"id": req_id, "ok": True, "seed": seed_int})
            continue

        code = str(req.get("code") or "")
        req_cwd = req.get("cwd")
        if isinstance(req_cwd, str) and req_cwd.strip():
            try:
                ws_resolved = Path(ws_str).resolve()
                cand_dir = Path(req_cwd).resolve()
                if cand_dir == ws_resolved or cand_dir.is_relative_to(ws_resolved):
                    os.chdir(cand_dir)
            except OSError:
                pass

        cur_dir = Path.cwd()
        before_imgs = _worker_snapshot_images(cur_dir)
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        exit_code = 0

        try:
            with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                compiled = compile(code, "<kernel>", "exec")
                exec(compiled, ns)
        except SystemExit as exc:
            code_val = exc.code
            if isinstance(code_val, int):
                exit_code = code_val
            elif code_val is None:
                exit_code = 0
            else:
                exit_code = 1
                err_buf.write(f"{code_val}\n")
        except Exception:
            exit_code = 1
            err_buf.write(traceback.format_exc())

        after_imgs = _worker_snapshot_images(cur_dir)
        generated = [
            p for p, st in sorted(after_imgs.items())
            if before_imgs.get(p) != st
        ]

        _write_resp({
            "id": req_id,
            "stdout": out_buf.getvalue(),
            "stderr": err_buf.getvalue(),
            "exit_code": exit_code,
            "variables": _worker_collect_variables(ns),
            "generated_images": generated,
            "seed": seed_int,
            "packages": _worker_collect_packages(),
        })
    return 0


def maybe_run_worker_from_argv(
    argv: list[str] | None = None,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> bool:
    """Intercept ``--ra-py-kernel-worker <workspace_root> [seed]`` and run the worker loop.

    Returns ``True`` when the worker flag was present and the worker ran (callers
    should exit immediately without launching the main application), ``False`` otherwise.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    if WORKER_CLI_FLAG not in args:
        return False
    idx = args.index(WORKER_CLI_FLAG)
    workspace_root = args[idx + 1] if idx + 1 < len(args) else "."
    seed = 42
    if idx + 2 < len(args):
        try:
            seed = int(args[idx + 2])
        except ValueError:
            seed = 42
    run_kernel_worker_loop(workspace_root, seed, stdin=stdin, stdout=stdout)
    return True


if __name__ == "__main__":
    if maybe_run_worker_from_argv():
        raise SystemExit(0)
