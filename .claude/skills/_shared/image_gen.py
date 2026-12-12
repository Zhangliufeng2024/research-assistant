"""Shared AI image generation helpers for generate-image, scientific-schematics, and scientific-slides."""

from __future__ import annotations

import base64
import importlib.util
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_IMAGE_REQUEST_INTERVAL = 4.0
MAX_IMAGE_SIZE_MB = 20
_last_image_request_time: float = 0.0

DEFAULT_STYLE_DIRECTIVES = """VISUAL STYLE (mandatory):
- Color palette: Okabe-Ito colorblind-safe — use these hex colors in order:
  #E69F00, #56B4E9, #009E73, #0072B2, #D55E00, #CC79A7, #F0E444
- Font: Arial or Helvetica (sans-serif only), no serif fonts
- Font sizes: 8-9pt for labels, 10pt bold for titles
- Axes/borders: show only bottom and left, no top/right border
- Line width: 0.5pt for structure, 1.0pt for data/connections
- Background: solid white, no gradients or textures
- No drop shadows, no 3D effects, no decorative elements
- Clean, minimal, publication-ready aesthetic
- White space: adequate margins, not cramped"""


def configure_utf8_stdio() -> None:
    """Ensure UTF-8 stdout/stderr on Windows so Unicode symbols do not crash."""
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def throttle_image(default_interval: float = DEFAULT_IMAGE_REQUEST_INTERVAL) -> None:
    """Enforce minimum interval between image generation API requests."""
    global _last_image_request_time
    interval = float(os.getenv("IMAGE_REQUEST_INTERVAL", default_interval))
    if interval <= 0:
        return
    now = time.monotonic()
    elapsed = now - _last_image_request_time
    if elapsed < interval and _last_image_request_time > 0:
        time.sleep(interval - elapsed)
    _last_image_request_time = time.monotonic()


def load_style_directives(caller_file: Optional[str] = None) -> str:
    """Load unified style directives from sci_figure_style.py, with Okabe-Ito fallback."""
    try:
        anchor = Path(caller_file).resolve().parent if caller_file else Path(__file__).resolve().parent
        for parent in [anchor, *anchor.parents]:
            style_file = parent / "scripts" / "sci_figure_style.py"
            if style_file.is_file():
                spec = importlib.util.spec_from_file_location("sci_figure_style", style_file)
                if spec and spec.loader:
                    sfx = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(sfx)
                    return sfx.get_ai_style_directives()
    except Exception:
        pass
    return DEFAULT_STYLE_DIRECTIVES


def load_image_as_base64(image_path: str, max_size_mb: int = MAX_IMAGE_SIZE_MB) -> str:
    """Load an image file and return it as a base64 data URL."""
    path = Path(image_path)
    if not path.exists():
        raise ValueError(f"[ERROR] Image file not found: {image_path}")

    file_size = path.stat().st_size
    max_bytes = max_size_mb * 1024 * 1024
    if file_size > max_bytes:
        raise ValueError(
            f"[ERROR] Image too large: {file_size / (1024 * 1024):.1f} MB "
            f"(max {max_size_mb} MB): {image_path}"
        )

    mime_types = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
    }
    mime_type = mime_types.get(path.suffix.lower(), "image/png")
    base64_data = base64.b64encode(path.read_bytes()).decode("utf-8")
    return f"data:{mime_type};base64,{base64_data}"


def extract_image_from_chat_response(response: Dict[str, Any]) -> Optional[bytes]:
    """Extract base64-encoded image bytes from an OpenAI-compatible chat/completions response."""
    try:
        choices = response.get("choices", [])
        if not choices:
            return None

        message = choices[0].get("message", {})

        images = message.get("images", [])
        if images:
            first_image = images[0]
            if isinstance(first_image, dict) and first_image.get("type") == "image_url":
                url_obj = first_image.get("image_url", {})
                url = url_obj.get("url", "") if isinstance(url_obj, dict) else str(url_obj)
                if url and url.startswith("data:image") and "," in url:
                    b64_str = url.split(",", 1)[1].replace("\n", "").replace("\r", "").replace(" ", "")
                    return base64.b64decode(b64_str)

        content = message.get("content", "")
        if isinstance(content, str) and "data:image" in content:
            match = re.search(r"data:image/[^;]+;base64,([A-Za-z0-9+/=\n\r]+)", content, re.DOTALL)
            if match:
                b64_str = match.group(1).replace("\n", "").replace("\r", "").replace(" ", "")
                return base64.b64decode(b64_str)

        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "image_url":
                    url_obj = block.get("image_url", {})
                    url = url_obj.get("url", "") if isinstance(url_obj, dict) else str(url_obj)
                    if url.startswith("data:image") and "," in url:
                        b64_str = url.split(",", 1)[1].replace("\n", "").replace("\r", "").replace(" ", "")
                        return base64.b64decode(b64_str)
                elif block.get("type") == "image":
                    src = block.get("source", {})
                    if isinstance(src, dict) and src.get("data"):
                        return base64.b64decode(src["data"])
    except Exception:
        return None
    return None
