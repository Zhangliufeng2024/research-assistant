"""Regression tests for POSIX restricted bash rlimits without fork hooks.

``tools/bash.py`` must not pass a fork hook to ``create_subprocess_exec``
(unsafe in a multithreaded server).  Restricted POSIX children instead receive
their rlimit caps through environment variables and apply them with ``ulimit``
in a tiny ``/bin/sh`` preamble before ``exec``-ing the real command.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from research_assistant.tools import bash as bash_mod


def test_bash_source_has_no_preexec_fn() -> None:
    src = Path(bash_mod.__file__).read_text(encoding="utf-8")
    assert "preexec_fn" not in src


class _FakeProc:
    returncode = 0

    async def communicate(self) -> tuple[bytes, bytes]:
        return b"ok", b""


@pytest.mark.asyncio
async def test_posix_restricted_spawn_uses_ulimit_preamble(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    async def _fake_create_subprocess_exec(*argv: str, **kwargs: object) -> _FakeProc:
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return _FakeProc()

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(
        bash_mod.asyncio, "create_subprocess_exec", _fake_create_subprocess_exec,
    )

    code, out, _err = await bash_mod._run_process(
        ["/bin/bash", "-c", "echo hi"],
        cwd=str(tmp_path),
        timeout=7,
        restricted=True,
    )
    assert code == 0
    assert out == b"ok"

    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert "preexec_fn" not in kwargs
    assert kwargs.get("start_new_session") is True

    argv = captured["argv"]
    assert isinstance(argv, tuple)
    assert argv[0] == "/bin/sh"
    assert argv[1] == "-c"
    preamble = argv[2]
    assert "ulimit" in preamble
    assert 'exec "$@"' in preamble
    assert argv[3] == "ra-restricted"
    assert list(argv[4:]) == ["/bin/bash", "-c", "echo hi"]

    env = kwargs.get("env")
    assert isinstance(env, dict)
    assert env["RA_EXEC_RLIMIT_CPU"] == "7"
    assert env["RA_EXEC_RLIMIT_FSIZE"] == str(256 * 1024 * 1024)
    assert env["RA_EXEC_RLIMIT_CORE"] == "0"


@pytest.mark.asyncio
async def test_posix_unrestricted_spawn_is_not_wrapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    async def _fake_create_subprocess_exec(*argv: str, **kwargs: object) -> _FakeProc:
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return _FakeProc()

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(
        bash_mod.asyncio, "create_subprocess_exec", _fake_create_subprocess_exec,
    )

    code, _out, _err = await bash_mod._run_process(
        ["/bin/bash", "-c", "echo hi"],
        cwd=str(tmp_path),
        timeout=7,
        restricted=False,
    )
    assert code == 0
    assert list(captured["argv"]) == ["/bin/bash", "-c", "echo hi"]  # type: ignore[arg-type]
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert "preexec_fn" not in kwargs
    assert kwargs.get("start_new_session") is False


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX ulimit only")
@pytest.mark.asyncio
async def test_restricted_bash_applies_ulimits(tmp_path: Path) -> None:
    res = await bash_mod.run_bash(
        "echo ok; echo CORE=$(ulimit -c); echo CPU=$(ulimit -t); echo FSIZE=$(ulimit -f)",
        timeout=9,
        cwd=str(tmp_path),
        restricted=True,
    )
    assert "ok" in res
    assert "CORE=0" in res
    cpu_line = next(line for line in res.splitlines() if line.startswith("CPU="))
    cpu = int(cpu_line.split("=", 1)[1])
    assert 1 <= cpu <= 9
    fsize_line = next(line for line in res.splitlines() if line.startswith("FSIZE="))
    blocks = int(fsize_line.split("=", 1)[1])
    # 256 MiB expressed in 1024-byte (bash) or 512-byte (POSIX sh) blocks.
    assert 0 < blocks <= 512 * 1024


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX timeout path only")
@pytest.mark.asyncio
async def test_restricted_bash_timeout_still_cleans_up(tmp_path: Path) -> None:
    res = await bash_mod.run_bash(
        "sleep 30", timeout=1, cwd=str(tmp_path), restricted=True,
    )
    assert "timed out" in res.lower()
