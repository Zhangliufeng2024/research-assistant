"""Session-scoped persistent Python kernel over JSON-lines stdio."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import uuid
from pathlib import Path
from typing import Any

from ..constants import truncate_tool_output
from .exec_provider import sanitized_exec_env

LOG = logging.getLogger(__name__)

_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg")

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


def _snapshot_images(base: Path) -> dict[str, tuple[int, int]]:
    snaps: dict[str, tuple[int, int]] = {}
    try:
        for p in base.rglob("*"):
            if not p.is_file():
                continue
            if p.suffix.lower() not in _IMG_EXTS:
                continue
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


def _write_response(payload: dict) -> None:
    line = json.dumps(payload, ensure_ascii=False)
    _REAL_STDOUT.write(line + "\n")
    _REAL_STDOUT.flush()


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
            os.chdir(req_cwd)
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
    ) -> None:
        self.cwd = str(Path(cwd).resolve())
        self.workspace_root = str(Path(workspace_root or cwd).resolve())
        self.seed = int(seed)
        self.default_timeout = max(1, int(timeout))
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._restart_count = 0

    @property
    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def start(self) -> None:
        """Start the underlying Python subprocess if not already running."""
        if self.is_alive:
            return
        if getattr(sys, "frozen", False):
            raise RuntimeError("PersistentPythonKernel is not supported in frozen builds")
        child_env = {
            **sanitized_exec_env(),
            "PYTHONUTF8": "1",
            "PYTHONUNBUFFERED": "1",
            "MPLBACKEND": "Agg",
        }
        self._proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-u",
            "-c",
            _KERNEL_WORKER_SCRIPT,
            self.workspace_root,
            str(self.seed),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self.cwd,
            env=child_env,
        )

    async def _kill_proc(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except Exception:
                pass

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
            raw_resp = await asyncio.wait_for(proc.stdout.readline(), timeout=timeout)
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
            await self._kill_proc()
            # One automatic crash-recovery retry for transient broken pipe / EOF.
            self._restart_count += 1
            await self.start()
            proc = self._proc
            assert proc is not None and proc.stdin is not None and proc.stdout is not None
            try:
                proc.stdin.write(line)
                await proc.stdin.drain()
                raw_resp = await asyncio.wait_for(proc.stdout.readline(), timeout=timeout)
                restarted = True
            except Exception as retry_exc:
                await self._kill_proc()
                return {
                    "stdout": "",
                    "stderr": f"Error: Python kernel crashed ({exc}; retry failed: {retry_exc})",
                    "exit_code": -1,
                    "variables": {},
                    "generated_images": [],
                    "seed": self.seed,
                    "packages": {},
                    "restarted": True,
                }

        if not raw_resp:
            await self._kill_proc()
            return {
                "stdout": "",
                "stderr": "Error: Python kernel exited unexpectedly (EOF)",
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
        eff_timeout = max(1, int(timeout if timeout is not None else self.default_timeout))
        async with self._lock:
            res = await self._send_request(
                {"action": "exec", "code": code, "cwd": cwd or self.cwd},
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
