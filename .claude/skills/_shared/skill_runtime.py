"""Shared runtime helpers for skill scripts (global .env loading + in-process execution)."""

from __future__ import annotations

import os
import runpy
import sys
from pathlib import Path


def _parse_env_file(env_path: Path) -> bool:
    if not env_path.is_file():
        return False
    try:
        from dotenv import load_dotenv

        load_dotenv(dotenv_path=env_path, override=False)
        return True
    except ImportError:
        try:
            for raw in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key = key.strip()
                val = val.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = val
            return True
        except OSError:
            return False


def _global_env_candidates() -> list[Path]:
    candidates: list[Path] = []
    override = os.environ.get("RA_CONFIG_DIR", "").strip()
    if override:
        candidates.append(Path(override) / ".env")
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        candidates.append(Path(appdata) / "ResearchAssistant" / ".env")
    elif sys.platform == "darwin":
        candidates.append(
            Path.home() / "Library" / "Application Support" / "ResearchAssistant" / ".env"
        )
    xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    candidates.append(Path(xdg) / "research-assistant" / ".env")
    return candidates


def load_skill_env(script_file: str | Path | None = None) -> bool:
    """Load workspace/script .env files and global ResearchAssistant .env (override=False)."""
    loaded = False
    cwd = Path.cwd()
    for level in [cwd, *list(cwd.parents)[:5]]:
        if _parse_env_file(level / ".env"):
            loaded = True
            break
    if script_file:
        base = Path(script_file).resolve().parent
        for level in [base, *list(base.parents)[:5]]:
            if _parse_env_file(level / ".env"):
                loaded = True
                break
    for global_env in _global_env_candidates():
        if _parse_env_file(global_env):
            loaded = True
            break
    return loaded


def run_script_inprocess(script_path: str | Path, argv: list[str] | None = None) -> int:
    """Execute a sibling skill script in-process via runpy (safe under PyInstaller)."""
    target = Path(script_path).resolve()
    old_argv = list(sys.argv)
    old_path = list(sys.path)
    try:
        sys.argv = [str(target), *(str(a) for a in (argv or []))]
        sys.path.insert(0, str(target.parent))
        try:
            runpy.run_path(str(target), run_name="__main__")
            return 0
        except SystemExit as exc:
            if exc.code is None:
                return 0
            return exc.code if isinstance(exc.code, int) else 1
    finally:
        sys.argv = old_argv
        sys.path[:] = old_path
