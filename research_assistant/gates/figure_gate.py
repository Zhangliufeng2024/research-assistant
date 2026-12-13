"""Figure quality gate — generated figure images must exist, be valid, and meet size/visual checks."""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import logging
import re
import struct
import tempfile
import xml.etree.ElementTree as ET
import zlib
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from .base import Gate, GateResult

LOG = logging.getLogger(__name__)

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_JPEG_SIGNATURE = b"\xff\xd8\xff"
_SOF_MARKERS = {
    0xC0, 0xC1, 0xC2, 0xC3,
    0xC5, 0xC6, 0xC7,
    0xC9, 0xCA, 0xCB,
    0xCD, 0xCE, 0xCF,
}


def _png_dimensions_from_bytes(data: bytes) -> tuple[int, int] | None:
    """Extract (width, height) from a PNG IHDR chunk without external dependencies."""
    if len(data) < 24 or not data.startswith(_PNG_SIGNATURE):
        return None
    if data[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


def _jpeg_dimensions_from_bytes(data: bytes) -> tuple[int, int] | None:
    """Extract (width, height) from JPEG SOF markers without external dependencies."""
    if len(data) < 4 or not data.startswith(_JPEG_SIGNATURE):
        return None
    idx = 2
    size = len(data)
    while idx + 3 < size:
        if data[idx] != 0xFF:
            idx += 1
            continue
        while idx < size and data[idx] == 0xFF:
            idx += 1
        if idx >= size:
            break
        marker = data[idx]
        idx += 1
        if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
            continue
        if idx + 2 > size:
            break
        seg_len = struct.unpack(">H", data[idx : idx + 2])[0]
        if seg_len < 2 or idx + seg_len > size:
            break
        if marker in _SOF_MARKERS and idx + 7 <= size:
            height, width = struct.unpack(">HH", data[idx + 3 : idx + 7])
            return int(width), int(height)
        idx += seg_len
    return None


def _is_blank_or_uniform_png(path: Path, data: bytes) -> bool:
    """Return True if a PNG image is completely blank/uniform (zero pixel variance)."""
    try:
        from PIL import Image

        with Image.open(path) as img:
            extrema: Any = img.convert("RGB").getextrema()
            return all(
                isinstance(pair, tuple) and len(pair) == 2 and pair[0] == pair[1]
                for pair in extrema
            )
    except ImportError:
        pass
    except Exception:
        return False

    if not data.startswith(_PNG_SIGNATURE) or len(data) < 33:
        return False
    try:
        pos = 8
        width = height = bit_depth = color_type = 0
        idat_parts: list[bytes] = []
        while pos + 8 <= len(data):
            length = struct.unpack(">I", data[pos : pos + 4])[0]
            ctype = data[pos + 4 : pos + 8]
            chunk_data = data[pos + 8 : pos + 8 + length]
            if ctype == b"IHDR" and len(chunk_data) >= 10:
                width, height, bit_depth, color_type = struct.unpack(">IIBB", chunk_data[:10])
            elif ctype == b"IDAT":
                idat_parts.append(chunk_data)
            elif ctype == b"IEND":
                break
            pos += 12 + length
        if not idat_parts or width <= 0 or height <= 0:
            return False
        raw = zlib.decompress(b"".join(idat_parts))
        channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color_type, 3)
        bpp = max(1, (bit_depth * channels + 7) // 8)
        stride = 1 + width * bpp
        if len(raw) != height * stride:
            return False
        first_pixel = raw[1 : 1 + bpp]
        expected_row = first_pixel * width
        return all(
            raw[r * stride] == 0 and raw[r * stride + 1 : (r + 1) * stride] == expected_row
            for r in range(height)
        )
    except Exception:
        return False


_SVG_DRAWABLE_TAGS: frozenset[str] = frozenset({
    "path",
    "rect",
    "circle",
    "ellipse",
    "line",
    "polyline",
    "polygon",
    "text",
    "image",
    "use",
})


def _svg_has_drawable_element(node: ET.Element) -> bool:
    """Return True when *node* contains at least one drawable SVG element outside ``<defs>``."""
    tag = node.tag.split("}")[-1].lower()
    if tag == "defs":
        return False
    if tag in _SVG_DRAWABLE_TAGS:
        return True
    return any(_svg_has_drawable_element(child) for child in node)


def _inspect_svg(data: bytes) -> tuple[list[int] | None, str | None]:
    """Validate an SVG file, verify drawable content, and extract [width, height]."""
    try:
        text = data.decode("utf-8")
        root = ET.fromstring(text)
    except (UnicodeDecodeError, ET.ParseError) as exc:
        return None, f"invalid SVG XML: {exc}"
    tag = root.tag.split("}")[-1].lower()
    if tag != "svg":
        return None, f"invalid SVG root element: <{tag}>"
    if not _svg_has_drawable_element(root):
        return None, "blank SVG: no drawable geometry, text, or image elements"
    w_raw = root.attrib.get("width", "")
    h_raw = root.attrib.get("height", "")
    w_m = re.match(r"^\s*(\d+(?:\.\d+)?)", w_raw)
    h_m = re.match(r"^\s*(\d+(?:\.\d+)?)", h_raw)
    if w_m and h_m:
        return [int(float(w_m.group(1))), int(float(h_m.group(1)))], None
    vb = (root.attrib.get("viewBox") or "").strip().split()
    if len(vb) == 4:
        try:
            return [int(float(vb[2])), int(float(vb[3]))], None
        except ValueError:
            pass
    return None, "unable to read SVG dimensions"


def _inspect_image_dimensions(path: Path, data: bytes) -> tuple[int, int] | None:
    """Read image (width, height) via Pillow when available, falling back to header parsing."""
    pil_image: Any = None
    try:
        from PIL import Image
        pil_image = Image
    except ImportError:
        pil_image = None

    if pil_image is not None:
        with pil_image.open(path) as img:
            width, height = img.size
            img.verify()
        return int(width), int(height)

    if data.startswith(_PNG_SIGNATURE):
        return _png_dimensions_from_bytes(data)
    if data.startswith(_JPEG_SIGNATURE):
        return _jpeg_dimensions_from_bytes(data)
    return None


def _interpret_inspect_outcome(fig_name: str, outcome: Any) -> str | None:
    """Normalize an optional multimodal inspect_fn return value into None (pass) or failure string."""
    if outcome is None:
        return None
    if isinstance(outcome, bool):
        return None if outcome else f"visual inspection failed: {fig_name}"
    if isinstance(outcome, tuple) and len(outcome) >= 2:
        ok, msg = bool(outcome[0]), str(outcome[1] or "").strip()
        if ok:
            return None
        return msg or f"visual inspection failed: {fig_name}"
    if isinstance(outcome, dict):
        if outcome.get("ok") is None or outcome.get("status") == "inspection_error":
            return None
        ok = bool(outcome.get("passed", outcome.get("ok", True)))
        if ok:
            return None
        issues = outcome.get("issues")
        if isinstance(issues, (list, tuple)):
            issue_text = "; ".join(str(i).strip() for i in issues if str(i).strip())
            if issue_text:
                return f"visual inspection failed ({fig_name}): {issue_text}"
        msg = str(
            outcome.get("reason")
            or outcome.get("feedback")
            or outcome.get("error")
            or ""
        ).strip()
        return f"visual inspection failed ({fig_name}): {msg}" if msg else f"visual inspection failed: {fig_name}"
    if hasattr(outcome, "passed"):
        if bool(outcome.passed):
            return None
        failures = getattr(outcome, "failures", None)
        if failures:
            return "; ".join(str(f) for f in failures)
        reason = getattr(outcome, "reason", "") or getattr(outcome, "error", "")
        return str(reason) if reason else f"visual inspection failed: {fig_name}"
    if isinstance(outcome, str):
        stripped = outcome.strip()
        if stripped.lower() in ("", "ok", "pass", "passed", "yes", "true"):
            return None
        return f"visual inspection failed ({fig_name}): {stripped}"
    return None


#: 审图提示：只回答结构化 JSON，便于解析失败时安全降级。
_VISION_INSPECT_PROMPT = (
    "检查该科研图表是否存在：空白图、坐标轴缺单位、文字重叠、图例遮挡。"
    "仅返回 JSON {\"ok\": bool, \"issues\": [str]}。"
)

_DEFAULT_VISION_MAX_TOKENS = 400
_DEFAULT_VISION_TIMEOUT_S = 120.0

_IMAGE_MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


def _image_media_type(path: Path) -> str:
    """Map an image suffix to the media type used by the unified content parts."""
    return _IMAGE_MEDIA_TYPES.get(Path(path).suffix.lower(), "image/png")


def _extract_json_object(text: str) -> dict[str, Any] | None:
    """Best-effort JSON object extraction (tolerates ```json fences and prose)."""
    stripped = (text or "").strip()
    if not stripped:
        return None
    candidates = [stripped]
    if stripped.startswith("```"):
        body = stripped.strip("`")
        if body.lower().startswith("json"):
            body = body[4:]
        candidates.append(body.strip())
    start, end = stripped.find("{"), stripped.rfind("}")
    if start != -1 and end > start:
        candidates.append(stripped[start : end + 1])
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def build_vision_inspect_fn(
    client_factory: Callable[[], Any],
    *,
    max_tokens: int = _DEFAULT_VISION_MAX_TOKENS,
    timeout_s: float = _DEFAULT_VISION_TIMEOUT_S,
) -> Callable[[Path], Any]:
    """Build an ``inspect_fn`` that asks a multimodal LLM to review a figure.

    *client_factory* returns an :class:`~research_assistant.llm.base.LLMClient`
    (or any object exposing ``chat`` + optional ``close``); it is created per
    inspection and closed afterwards so no connection outlives the gate run.

    Any failure — unreadable file, network/API error, timeout, non-JSON reply —
    degrades to ``{"ok": True, "issues": []}``: a broken reviewer must never
    block publication.
    """

    async def _inspect(path: Path) -> dict[str, Any]:
        client: Any = None
        try:
            data = Path(path).read_bytes()
            parts: list[dict[str, Any]] = [
                {
                    "type": "image",
                    "media_type": _image_media_type(path),
                    "data": base64.b64encode(data).decode("ascii"),
                },
                {"type": "text", "text": _VISION_INSPECT_PROMPT},
            ]
            client = client_factory()
            resp = await asyncio.wait_for(
                client.chat(
                    [{"role": "user", "content": parts}],
                    temperature=0.0,
                    max_tokens=max_tokens,
                ),
                timeout=timeout_s,
            )
            payload = _extract_json_object(getattr(resp, "content", "") or "")
            if payload is None:
                return {
                    "ok": None,
                    "status": "inspection_error",
                    "warning": "vision model returned non-JSON response",
                    "issues": [],
                }
            raw_issues = payload.get("issues") or []
            if not isinstance(raw_issues, (list, tuple)):
                raw_issues = [raw_issues]
            issues = [str(i).strip() for i in raw_issues if str(i).strip()]
            return {"ok": bool(payload.get("ok", True)), "issues": issues}
        except Exception as exc:  # noqa: BLE001 — 审图失败不得阻断发布
            LOG.warning("visual inspection unavailable for %s: %s", path, exc)
            return {
                "ok": None,
                "status": "inspection_error",
                "warning": str(exc),
                "issues": [],
            }
        finally:
            close = getattr(client, "close", None)
            if close is not None:
                try:
                    result = close()
                    if inspect.isawaitable(result):
                        await result
                except Exception:  # noqa: BLE001 — 关闭失败无关紧要
                    pass

    _inspect._requires_raster = True  # type: ignore[attr-defined]
    return _inspect


class FigureGate(Gate):
    """Verify generated figure images exist, are valid PNG/JPEG files, meet dimensions, and pass optional visual inspection."""

    name = "figures"

    def __init__(
        self,
        figures_dir: str | Path,
        expected_figures: Sequence[str | Path] | None = None,
        *,
        min_width: int = 100,
        min_height: int = 100,
        min_bytes: int = 64,
        inspect_fn: Callable[[Path], Any] | None = None,
        severity: str = "blocking",
        allow_empty: bool = False,
    ) -> None:
        self.figures_dir = Path(figures_dir)
        self.expected_figures = (
            [str(f) for f in expected_figures]
            if expected_figures is not None
            else None
        )
        self.min_width = min_width
        self.min_height = min_height
        self.min_bytes = min_bytes
        self.inspect_fn = inspect_fn
        self.severity = severity
        # P1-15：未配置 expected_figures 且目录里一张图都没有时，旧实现
        # 会以"零目标、零失败"静默通过——正文引用 Figure 2 却实际 0 图也
        # 全绿。默认按失败处理（severity 决定阻断还是告警）；确实允许无
        # 图的调用方（如纯文本报告）显式传 allow_empty=True 放行。
        self.allow_empty = allow_empty

    def _resolve_targets(self) -> list[Path]:
        if self.expected_figures is not None:
            targets: list[Path] = []
            for raw in self.expected_figures:
                p = Path(raw)
                targets.append(p if p.is_absolute() else self.figures_dir / p)
            return targets
        if not self.figures_dir.exists():
            return []
        found: list[Path] = []
        for pattern in ("*.png", "*.jpg", "*.jpeg", "*.svg"):
            found.extend(sorted(self.figures_dir.glob(pattern)))
        return found

    async def run(self, context: dict[str, Any]) -> GateResult:
        targets = self._resolve_targets()
        failures: list[str] = []
        missing: list[str] = []
        dimensions: dict[str, list[int]] = {}
        inspected: list[str] = []
        inspection_errors: dict[str, str] = {}

        # P1-15：没有期望清单也没有任何图片文件时，不能静默通过。
        # expected_figures 为显式空列表表示调用方声明"本文不需要图"，放行。
        if (
            not targets
            and self.expected_figures is None
            and not self.allow_empty
        ):
            failures.append(
                f"no figures found in {self.figures_dir} and no expected_figures "
                "configured (pass allow_empty=True to permit a figure-free document)"
            )

        for fig_path in targets:
            label = fig_path.name
            if not fig_path.exists() or not fig_path.is_file():
                missing.append(label)
                failures.append(f"figure not found: {label}")
                continue

            try:
                data = fig_path.read_bytes()
            except OSError as exc:
                failures.append(f"cannot read figure {label}: {exc}")
                continue

            if len(data) == 0 or len(data) < self.min_bytes:
                failures.append(
                    f"figure empty or too small ({len(data)} bytes < {self.min_bytes}): {label}"
                )
                continue

            if fig_path.suffix.lower() == ".svg":
                svg_dims, svg_err = _inspect_svg(data)
                if svg_err:
                    failures.append(f"{svg_err}: {label}")
                    continue
                if svg_dims is None:
                    failures.append(f"unable to read SVG dimensions: {label}")
                    continue
                width, height = svg_dims
                dimensions[label] = [width, height]
                if width < self.min_width or height < self.min_height:
                    failures.append(
                        f"figure dimensions {width}x{height} below minimum "
                        f"{self.min_width}x{self.min_height}: {label}"
                    )
                    continue

                if self.inspect_fn is not None:
                    png_bytes: bytes | None = None
                    try:
                        from ..docgen.templates import convert_svg_to_png_bytes

                        png_bytes = convert_svg_to_png_bytes(fig_path, dpi=150)
                    except Exception:
                        png_bytes = None
                    if png_bytes:
                        with tempfile.TemporaryDirectory() as tmp_dir:
                            tmp_png = Path(tmp_dir) / f"{fig_path.stem}.png"
                            tmp_png.write_bytes(png_bytes)
                            await self._run_inspect_hook(
                                tmp_png, label, inspected, inspection_errors, failures,
                            )
                    elif getattr(self.inspect_fn, "_requires_raster", False):
                        inspection_errors[label] = (
                            "SVG rasterization unavailable; skipped multimodal vision inspection"
                        )
                        inspected.append(label)
                    else:
                        await self._run_inspect_hook(
                            fig_path, label, inspected, inspection_errors, failures,
                        )
                continue

            if not (data.startswith(_PNG_SIGNATURE) or data.startswith(_JPEG_SIGNATURE)):
                failures.append(f"invalid PNG/JPEG image header: {label}")
                continue

            try:
                dims = _inspect_image_dimensions(fig_path, data)
            except Exception as exc:
                failures.append(f"corrupt image {label}: {exc}")
                continue

            if dims is None:
                failures.append(f"unable to read image dimensions: {label}")
                continue

            width, height = dims
            dimensions[label] = [width, height]
            if width < self.min_width or height < self.min_height:
                failures.append(
                    f"figure dimensions {width}x{height} below minimum "
                    f"{self.min_width}x{self.min_height}: {label}"
                )
                continue

            if data.startswith(_PNG_SIGNATURE) and _is_blank_or_uniform_png(fig_path, data):
                failures.append(f"blank or uniform low-entropy PNG image: {label}")
                continue

            if self.inspect_fn is not None:
                await self._run_inspect_hook(
                    fig_path, label, inspected, inspection_errors, failures,
                )

        details: dict[str, Any] = {
            "figures_dir": str(self.figures_dir),
            "expected": [p.name for p in targets],
            "checked": len(targets),
            "missing": missing,
            "dimensions": dimensions,
            "allow_empty": self.allow_empty,
        }
        if self.inspect_fn is not None:
            details["inspected"] = inspected
            if inspection_errors:
                details["inspection_errors"] = inspection_errors

        return self._result(not failures, failures or None, details)

    async def _run_inspect_hook(
        self,
        target_path: Path,
        label: str,
        inspected: list[str],
        inspection_errors: dict[str, str],
        failures: list[str],
    ) -> None:
        if self.inspect_fn is None:
            return
        try:
            outcome = self.inspect_fn(target_path)
            if inspect.isawaitable(outcome):
                outcome = await outcome
            if isinstance(outcome, dict) and (
                outcome.get("ok") is None or outcome.get("status") == "inspection_error"
            ):
                warn = str(
                    outcome.get("warning")
                    or outcome.get("error")
                    or "vision inspection unavailable"
                )
                inspection_errors[label] = warn
                LOG.warning("visual inspection warning for %s: %s", label, warn)
            err = _interpret_inspect_outcome(label, outcome)
            inspected.append(label)
            if err:
                failures.append(err)
        except Exception as exc:
            # 审图本身的故障（网络/模型/解析）不阻断发布：记录后按通过处理。
            inspection_errors[label] = str(exc)
            inspected.append(label)
            LOG.warning("visual inspection error for %s: %s", label, exc)
