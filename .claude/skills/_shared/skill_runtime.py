"""Shared runtime helpers for skill scripts (isolated .env loading + in-process execution)."""

from __future__ import annotations

import os
import runpy
import sys
from pathlib import Path

_TRUTHY_FLAGS = frozenset({"1", "true", "yes", "on"})


def _is_dotenv_disabled() -> bool:
    return os.environ.get("RA_SKILL_NO_DOTENV", "").strip().lower() in _TRUTHY_FLAGS


def _parse_env_file(env_path: Path) -> bool:
    try:
        if not env_path.is_file():
            return False
    except OSError:
        return False
    try:
        from dotenv import load_dotenv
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
    try:
        load_dotenv(dotenv_path=env_path, override=False)
        return True
    except OSError:
        return False


def _global_env_candidates() -> list[Path]:
    candidates: list[Path] = []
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
    """Load skill ``.env`` files without upward directory traversal (``override=False``).

    Resolution order:
    1. If ``RA_SKILL_NO_DOTENV`` is truthy (e.g. ``1``), skip all disk ``.env`` reads.
    2. If ``RA_CONFIG_DIR`` is set, load ONLY ``RA_CONFIG_DIR/.env`` (no fallback to
       ``cwd`` or global directories so callers stay strictly isolated).
    3. Otherwise, load ``Path.cwd() / ".env"`` (current directory only, never parent
       directories) and the first existing global ResearchAssistant ``.env``.

    The ``script_file`` parameter is retained for backwards compatibility only; parent
    directories of the script are never traversed.
    """
    del script_file
    if _is_dotenv_disabled():
        return False

    config_dir = os.environ.get("RA_CONFIG_DIR", "").strip()
    if config_dir:
        return _parse_env_file(Path(config_dir) / ".env")

    loaded = False
    if _parse_env_file(Path.cwd() / ".env"):
        loaded = True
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
