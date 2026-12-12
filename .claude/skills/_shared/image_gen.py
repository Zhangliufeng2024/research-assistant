"""Shared AI image generation helpers for generate-image, scientific-schematics, and scientific-slides."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import importlib.util
import ipaddress
import json
import os
import random
import re
import socket
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

DEFAULT_IMAGE_REQUEST_INTERVAL = 4.0
MAX_IMAGE_SIZE_MB = 20
DEFAULT_REQUEST_TIMEOUT = 120
DEFAULT_MAX_RETRIES = 3
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_IMAGE_MODEL = "gpt-image-1"
_last_image_request_time: float = 0.0

ASPECT_RATIO_SIZES: Dict[str, Tuple[int, int]] = {
    "1:1": (1024, 1024),
    "16:9": (1600, 896),
    "9:16": (896, 1600),
    "4:3": (1152, 896),
    "3:4": (896, 1152),
    "3:2": (1248, 832),
    "2:3": (832, 1248),
}

_IMAGES_API_PREFIXES = (
    "gpt-image",
    "dall-e",
    "hunyuan-image",
    "qwen-image",
    "imagen",
    "flux",
    "sdxl",
    "stable-diffusion",
    "seedream",
    "wanx",
    "cogview",
    "kolors",
    "recraft",
    "ideogram",
)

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


class HttpTimeoutError(RuntimeError):
    """Raised when an HTTP request times out."""


class HttpRequestError(RuntimeError):
    """Raised when an HTTP request fails due to transport/network errors."""


class SimpleHTTPResponse:
    """Minimal unified HTTP response wrapper for requests and urllib.request."""

    def __init__(
        self,
        status_code: int,
        headers: Optional[Dict[str, str]] = None,
        content: bytes = b"",
        text: Optional[str] = None,
        json_loader: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.status_code = int(status_code)
        self.headers = dict(headers or {})
        self.content = bytes(content) if content is not None else b""
        self._text = text
        self._json_loader = json_loader

    @property
    def text(self) -> str:
        if self._text is not None:
            return self._text
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        if self._json_loader is not None:
            return self._json_loader()
        return json.loads(self.text)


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


def is_loopback_url(url: str) -> bool:
    """Return True if *url* points to localhost / 127.0.0.1 / ::1."""
    raw = (url or "").strip()
    if not raw:
        return False
    try:
        parsed = urllib.parse.urlparse(raw)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            return False
        host = parsed.hostname.split("%", 1)[0].rstrip(".").lower()
        if host == "localhost":
            return True
        ip = ipaddress.ip_address(host)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            return ip.ipv4_mapped.is_loopback
        return ip.is_loopback
    except Exception:
        return False


def normalize_openai_base(base_url: str, default_url: str = DEFAULT_OPENAI_BASE_URL) -> str:
    """Strip trailing slash and append /v1 when a loopback gateway omits a path."""
    cleaned = (base_url or "").strip().rstrip("/")
    if not cleaned:
        return default_url
    try:
        if is_loopback_url(cleaned) and urllib.parse.urlparse(cleaned).path.rstrip("/") == "":
            return f"{cleaned}/v1"
    except Exception:
        pass
    return cleaned


def is_images_api_model(model: str) -> bool:
    """Detect models that use /images/generations (OpenAI / Magpie drawer API).

    Gemini image models are intentionally excluded because Gemini image generation
    uses multimodal /chat/completions rather than /images/generations.
    """
    leaf = (model or "").strip().lower().rsplit("/", 1)[-1]
    if not leaf or leaf.startswith("gemini"):
        return False
    return leaf.startswith(_IMAGES_API_PREFIXES)


def resolve_endpoint_style(
    model: str,
    api_key: str,
    endpoint: Optional[str] = None,
) -> Tuple[str, str]:
    """Resolve image endpoint style ('nvidia', 'images', or 'chat') and explain why."""
    explicit = (endpoint or "").strip().lower()
    source = "--endpoint"
    if not explicit or explicit == "auto":
        env_style = (os.environ.get("IMAGE_API_STYLE") or "").strip().lower()
        if env_style and env_style != "auto":
            explicit = env_style
            source = "IMAGE_API_STYLE"

    if explicit and explicit != "auto":
        if explicit not in {"nvidia", "images", "chat"}:
            raise ValueError(
                f"[ERROR] Invalid endpoint style '{explicit}'. "
                "Expected one of: auto, images, chat, nvidia."
            )
        return explicit, f"explicit {source}={explicit}"

    if (api_key or "").startswith("nvapi-"):
        return "nvidia", "IMAGE_API_KEY starts with 'nvapi-'"
    if is_images_api_model(model):
        return "images", f"model '{model}' matched /images/generations prefix"
    return "chat", f"defaulting '{model}' to /chat/completions"


def parse_retry_after(header_value: Optional[str], default_wait: float) -> float:
    """Parse Retry-After header (seconds or HTTP-date), falling back safely."""
    if not header_value:
        return default_wait
    raw = header_value.strip()
    if not raw:
        return default_wait
    try:
        seconds = float(raw)
        return max(0.5, min(120.0, seconds))
    except (TypeError, ValueError):
        pass
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = (dt - datetime.now(timezone.utc)).total_seconds()
        return max(0.5, min(120.0, delta))
    except Exception:
        return default_wait


def format_api_error(
    status_code: int,
    text: str,
    data: Optional[Dict[str, Any]] = None,
) -> str:
    """Format an HTTP/API error, preferring structured JSON error fields over raw truncation."""
    parsed = data
    if parsed is None and text:
        try:
            candidate = json.loads(text)
            if isinstance(candidate, dict):
                parsed = candidate
        except Exception:
            parsed = None

    if isinstance(parsed, dict) and "error" in parsed:
        err = parsed["error"]
        if isinstance(err, dict):
            msg = err.get("message") or str(err)
            code = err.get("code")
            err_type = err.get("type")
            param = err.get("param")
            extras = [
                f"{k}={v}"
                for k, v in (("code", code), ("type", err_type), ("param", param))
                if v is not None and v != ""
            ]
            suffix = f" ({', '.join(extras)})" if extras else ""
            return f"HTTP {status_code}: {msg}{suffix}"
        return f"HTTP {status_code}: {err}"

    snippet = (text or "").strip()
    if len(snippet) > 1000:
        snippet = snippet[:1000] + "..."
    return f"HTTP {status_code}: {snippet or 'empty response'}"


def has_requests() -> bool:
    """Return True if the requests package is importable in the current runtime."""
    try:
        import requests  # noqa: F401
        return True
    except ImportError:
        return False


def http_request(
    method: str,
    url: str,
    headers: Optional[Dict[str, str]] = None,
    json_body: Optional[Dict[str, Any]] = None,
    timeout: int = DEFAULT_REQUEST_TIMEOUT,
) -> SimpleHTTPResponse:
    """Send an HTTP request using requests when available, or stdlib urllib.request."""
    req_headers = dict(headers or {})
    method_upper = method.upper()

    try:
        import requests
    except ImportError:
        requests = None  # type: ignore[assignment]

    if requests is not None:
        try:
            if method_upper == "POST":
                resp = requests.post(url, headers=req_headers, json=json_body, timeout=timeout)
            elif method_upper == "GET":
                resp = requests.get(url, headers=req_headers, timeout=timeout)
            else:
                resp = requests.request(
                    method_upper, url, headers=req_headers, json=json_body, timeout=timeout
                )
        except requests.exceptions.Timeout as exc:
            raise HttpTimeoutError(f"Request timed out after {timeout}s") from exc
        except requests.exceptions.RequestException as exc:
            raise HttpRequestError(str(exc)) from exc

        raw_content = getattr(resp, "content", None)
        if isinstance(raw_content, (bytes, bytearray)):
            content_bytes = bytes(raw_content)
        else:
            content_bytes = (getattr(resp, "text", "") or "").encode("utf-8", errors="replace")

        resp_json_fn = getattr(resp, "json", None)
        return SimpleHTTPResponse(
            status_code=getattr(resp, "status_code", 200),
            headers=dict(getattr(resp, "headers", {}) or {}),
            content=content_bytes,
            text=getattr(resp, "text", None),
            json_loader=resp_json_fn if callable(resp_json_fn) else None,
        )

    # Stdlib fallback (frozen exe or minimal sandbox without requests)
    data_bytes = json.dumps(json_body).encode("utf-8") if json_body is not None else None
    req = urllib.request.Request(url, data=data_bytes, headers=req_headers, method=method_upper)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
            resp_headers = {k: v for k, v in resp.headers.items()} if resp.headers else {}
            return SimpleHTTPResponse(status_code=resp.status, headers=resp_headers, content=body)
    except urllib.error.HTTPError as exc:
        body = exc.read() if hasattr(exc, "read") else b""
        resp_headers = {k: v for k, v in exc.headers.items()} if exc.headers else {}
        return SimpleHTTPResponse(status_code=exc.code, headers=resp_headers, content=body)
    except (TimeoutError, socket.timeout) as exc:
        raise HttpTimeoutError(f"Request timed out after {timeout}s") from exc
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise HttpTimeoutError(f"Request timed out after {timeout}s") from exc
        raise HttpRequestError(str(reason)) from exc


def _parse_jpeg_dimensions(data: bytes) -> Tuple[Optional[int], Optional[int]]:
    idx = 2
    n = len(data)
    while idx + 4 <= n:
        if data[idx] != 0xFF:
            idx += 1
            continue
        while idx < n and data[idx] == 0xFF:
            idx += 1
        if idx >= n:
            break
        marker = data[idx]
        idx += 1
        if marker in (0xD8, 0xD9, 0x00):
            continue
        if idx + 2 > n:
            break
        seg_len = struct.unpack(">H", data[idx : idx + 2])[0]
        if seg_len < 2 or idx + seg_len > n:
            break
        if marker in (0xC0, 0xC1, 0xC2) and seg_len >= 7:
            h, w = struct.unpack(">HH", data[idx + 3 : idx + 7])
            return w, h
        idx += seg_len
    return None, None


def _parse_webp_dimensions(data: bytes) -> Tuple[Optional[int], Optional[int]]:
    if len(data) < 30:
        return None, None
    chunk = data[12:16]
    if chunk == b"VP8X" and len(data) >= 30:
        w = 1 + int.from_bytes(data[24:27], "little")
        h = 1 + int.from_bytes(data[27:30], "little")
        return w, h
    if chunk == b"VP8L" and len(data) >= 25:
        bits = int.from_bytes(data[21:25], "little")
        w = (bits & 0x3FFF) + 1
        h = ((bits >> 14) & 0x3FFF) + 1
        return w, h
    if chunk == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
        w, h = struct.unpack("<HH", data[26:30])
        return w & 0x3FFF, h & 0x3FFF
    return None, None


def validate_and_inspect_image(data: bytes) -> Dict[str, Any]:
    """Validate image magic bytes and inspect dimensions without external deps."""
    if not data:
        raise RuntimeError("[ERROR] Empty image payload received.")

    fmt: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None

    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        fmt = "PNG"
        if len(data) >= 24 and data[12:16] == b"IHDR":
            width, height = struct.unpack(">II", data[16:24])
    elif data.startswith(b"\xff\xd8\xff"):
        fmt = "JPEG"
        width, height = _parse_jpeg_dimensions(data)
    elif data.startswith((b"GIF87a", b"GIF89a")):
        fmt = "GIF"
        if len(data) >= 10:
            width, height = struct.unpack("<HH", data[6:10])
    elif len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        fmt = "WEBP"
        width, height = _parse_webp_dimensions(data)
    else:
        preview = data[:120].decode("utf-8", errors="replace")
        raise RuntimeError(
            f"[ERROR] Invalid image data (unrecognized header, {len(data)} bytes): {preview!r}"
        )

    return {
        "format": fmt,
        "width": width,
        "height": height,
        "size_bytes": len(data),
    }


def download_image_url(
    url: str,
    timeout: int = 60,
    max_retries: int = 2,
    log_fn: Optional[Callable[[str], None]] = None,
) -> bytes:
    """Download an image URL with retries and magic-byte validation."""
    last_error: Optional[Exception] = None
    attempts = max(1, max_retries + 1)

    for attempt in range(attempts):
        try:
            resp = http_request(
                "GET",
                url,
                headers={"User-Agent": "ResearchAssistant/1.0"},
                timeout=timeout,
            )
            if resp.status_code == 200:
                validate_and_inspect_image(resp.content)
                return resp.content
            if resp.status_code in (429, 500, 502, 503, 504) and attempt + 1 < attempts:
                wait = parse_retry_after(
                    resp.headers.get("Retry-After"),
                    1.5 * (2 ** attempt) + random.uniform(0, 0.5),
                )
                if log_fn:
                    log_fn(f"[WARN] Image URL download HTTP {resp.status_code}; retrying in {wait:.1f}s...")
                time.sleep(wait)
                last_error = RuntimeError(f"[ERROR] Failed to download image from URL: {resp.status_code}")
                continue
            raise RuntimeError(f"[ERROR] Failed to download image from URL: {resp.status_code}")
        except (HttpTimeoutError, HttpRequestError) as exc:
            last_error = RuntimeError(f"[ERROR] Failed to download image from URL: {exc}")
            if attempt + 1 < attempts:
                wait = 1.5 * (2 ** attempt) + random.uniform(0, 0.5)
                if log_fn:
                    log_fn(f"[WARN] Image URL download error: {exc}; retrying in {wait:.1f}s...")
                time.sleep(wait)
                continue
            raise last_error from exc

    raise last_error or RuntimeError("[ERROR] Failed to download image from URL")


def _default_log(msg: str) -> None:
    print(msg)


def request_images_api(
    base_url: str,
    api_key: str,
    model: str,
    prompt: str,
    size: str = "1024x1024",
    timeout: int = DEFAULT_REQUEST_TIMEOUT,
    max_retries: int = DEFAULT_MAX_RETRIES,
    log_fn: Optional[Callable[[str], None]] = None,
) -> bytes:
    """Call /images/generations with retry, Retry-After handling, and b64/URL decoding."""
    log = log_fn or _default_log
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload: Dict[str, Any] = {
        "model": model,
        "prompt": prompt,
        "size": size,
        # Images API contract: return_base64=true makes the endpoint fill data[0].b64_json
        # (replaces legacy response_format/n fields). Some gateways still return data[0].url.
        "return_base64": True,
    }

    url = f"{base_url.rstrip('/')}/images/generations"
    last_exception: Optional[Exception] = None
    attempts = max(1, max_retries)

    for attempt in range(attempts):
        try:
            throttle_image()
            resp = http_request("POST", url, headers=headers, json_body=payload, timeout=timeout)
            if resp.status_code == 200:
                result = resp.json()
                if "error" in result:
                    raise RuntimeError(f"[ERROR] {format_api_error(200, resp.text, result)}")

                data_list = result.get("data", [])
                if not data_list:
                    raise RuntimeError("[ERROR] No image data in response.")

                first = data_list[0]
                if first.get("b64_json"):
                    raw_bytes = base64.b64decode(first["b64_json"])
                    validate_and_inspect_image(raw_bytes)
                    return raw_bytes
                if first.get("url"):
                    return download_image_url(
                        first["url"],
                        timeout=min(timeout, 60),
                        max_retries=2,
                        log_fn=log,
                    )
                raise RuntimeError(f"[ERROR] Unexpected response format: {json.dumps(result)[:500]}")

            if resp.status_code == 429:
                default_delay = 2 ** attempt + random.uniform(0, 1)
                delay = parse_retry_after(resp.headers.get("Retry-After"), default_delay)
                log(f"[WARN] Rate limited (429). Retrying in {delay:.1f}s...")
                time.sleep(delay)
                last_exception = RuntimeError(format_api_error(resp.status_code, resp.text))
                continue

            if resp.status_code >= 500:
                delay = 2 ** attempt + random.uniform(0, 1)
                log(f"[WARN] Server error ({resp.status_code}). Retrying in {delay:.1f}s...")
                time.sleep(delay)
                last_exception = RuntimeError(format_api_error(resp.status_code, resp.text))
                continue

            raise RuntimeError(f"[ERROR] API Error ({format_api_error(resp.status_code, resp.text)})")

        except HttpTimeoutError:
            delay = 2 ** attempt + random.uniform(0, 1)
            log(f"[WARN] Timeout after {timeout}s. Retrying in {delay:.1f}s...")
            time.sleep(delay)
            last_exception = RuntimeError(f"[ERROR] Request timed out after {timeout}s")
        except HttpRequestError as exc:
            delay = 2 ** attempt + random.uniform(0, 1)
            log(f"[WARN] Request failed: {exc}. Retrying in {delay:.1f}s...")
            time.sleep(delay)
            last_exception = RuntimeError(f"[ERROR] Request failed: {exc}")

    raise last_exception or RuntimeError("[ERROR] API request failed after all retries")


def _is_modalities_param_error(status_code: int, text: str) -> bool:
    if status_code != 400:
        return False
    lowered = (text or "").lower()
    if "modalities" in lowered:
        return True
    return any(tok in lowered for tok in ("unknown parameter", "unrecognized", "additional properties", "extra_forbidden"))


def request_chat_completions(
    base_url: str,
    api_key: str,
    model: str,
    messages: list[Dict[str, Any]],
    modalities: Optional[list[str]] = None,
    timeout: int = DEFAULT_REQUEST_TIMEOUT,
    max_retries: int = DEFAULT_MAX_RETRIES,
    extra_headers: Optional[Dict[str, str]] = None,
    log_fn: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Call /chat/completions with retry, Retry-After handling, and modalities 400 fallback."""
    log = log_fn or _default_log
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if extra_headers:
        headers.update(extra_headers)

    payload: Dict[str, Any] = {
        "model": model,
        "messages": messages,
    }
    if modalities:
        payload["modalities"] = modalities

    url = f"{base_url.rstrip('/')}/chat/completions"
    last_exception: Optional[Exception] = None
    attempts = max(1, max_retries)
    retried_without_modalities = False

    attempt = 0
    while attempt < attempts:
        try:
            throttle_image()
            resp = http_request("POST", url, headers=headers, json_body=payload, timeout=timeout)
            if resp.status_code == 200:
                return resp.json()

            if (
                not retried_without_modalities
                and "modalities" in payload
                and _is_modalities_param_error(resp.status_code, resp.text)
            ):
                retried_without_modalities = True
                payload = {k: v for k, v in payload.items() if k != "modalities"}
                log("[WARN] Backend rejected 'modalities' parameter (HTTP 400); retrying without 'modalities'...")
                continue

            if resp.status_code == 429:
                default_delay = 2 ** attempt + random.uniform(0, 1)
                delay = parse_retry_after(resp.headers.get("Retry-After"), default_delay)
                log(f"[WARN] Rate limited (429). Retrying in {delay:.1f}s...")
                time.sleep(delay)
                last_exception = RuntimeError(format_api_error(resp.status_code, resp.text))
                attempt += 1
                continue

            if resp.status_code >= 500:
                delay = 2 ** attempt + random.uniform(0, 1)
                log(f"[WARN] Server error ({resp.status_code}). Retrying in {delay:.1f}s...")
                time.sleep(delay)
                last_exception = RuntimeError(format_api_error(resp.status_code, resp.text))
                attempt += 1
                continue

            raise RuntimeError(f"[ERROR] API Error ({format_api_error(resp.status_code, resp.text)})")

        except HttpTimeoutError:
            delay = 2 ** attempt + random.uniform(0, 1)
            log(f"[WARN] Timeout after {timeout}s. Retrying in {delay:.1f}s...")
            time.sleep(delay)
            last_exception = RuntimeError(f"[ERROR] Request timed out after {timeout}s")
            attempt += 1
        except HttpRequestError as exc:
            delay = 2 ** attempt + random.uniform(0, 1)
            log(f"[WARN] Request failed: {exc}. Retrying in {delay:.1f}s...")
            time.sleep(delay)
            last_exception = RuntimeError(f"[ERROR] Request failed: {exc}")
            attempt += 1

    raise last_exception or RuntimeError("[ERROR] API request failed after all retries")
