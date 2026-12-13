"""Shared browser/auth helpers for Playwright E2E scripts."""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import sys
from pathlib import Path
from typing import Any


def find_browser_executable() -> str | None:
    """Locate a local Chromium/Edge executable for Playwright."""
    edge_env = os.environ.get("EDGE_EXE")
    if edge_env and Path(edge_env).is_file():
        return edge_env
    for env_key in ("RA_E2E_BROWSER", "CHROME_EXE"):
        val = os.environ.get(env_key)
        if val and Path(val).is_file():
            return val
    for name in (
        "msedge",
        "microsoft-edge",
        "microsoft-edge-stable",
        "google-chrome",
        "chromium",
        "chromium-browser",
    ):
        found = shutil.which(name)
        if found:
            return found
    if sys.platform == "win32":
        candidates = [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
    elif sys.platform == "darwin":
        candidates = [
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ]
    else:
        candidates = [
            "/usr/bin/microsoft-edge",
            "/usr/bin/google-chrome",
            "/usr/bin/chromium",
            "/usr/bin/chromium-browser",
            "/snap/bin/chromium",
        ]
    for path in candidates:
        if Path(path).is_file():
            return path
    return None


def find_free_port(host: str = "127.0.0.1") -> int:
    """Bind an ephemeral TCP socket on *host* and return its free port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def extract_api_token(page: Any, url: str) -> str:
    """Read the injected ``window.__RA_API_TOKEN__`` from the app index page."""
    try:
        resp = page.request.get(f"{url}/", timeout=5000)
        if resp.ok:
            m = re.search(
                r'window\.__RA_API_TOKEN__\s*=\s*("[^"]*"|\'[^\']*\')',
                resp.text(),
            )
            if m:
                raw = m.group(1)
                return str(json.loads(raw) if raw.startswith('"') else raw[1:-1])
    except Exception:
        pass
    return os.environ.get("RA_API_TOKEN", "")


# Backward-compatible private aliases for existing E2E scripts.
_find_browser_executable = find_browser_executable
_extract_api_token = extract_api_token
_require_free_port = find_free_port
