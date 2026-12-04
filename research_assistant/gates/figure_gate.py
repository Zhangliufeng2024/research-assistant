"""Figure quality gate — generated figure images must exist, be valid, and meet size/visual checks."""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import logging
import struct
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
                return {"ok": True, "issues": []}
            raw_issues = payload.get("issues") or []
            if not isinstance(raw_issues, (list, tuple)):
                raw_issues = [raw_issues]
            issues = [str(i).strip() for i in raw_issues if str(i).strip()]
            return {"ok": bool(payload.get("ok", True)), "issues": issues}
        except Exception as exc:  # noqa: BLE001 — 审图失败不得阻断发布
            LOG.warning("visual inspection unavailable for %s: %s", path, exc)
            return {"ok": True, "issues": []}
        finally:
            close = getattr(client, "close", None)
            if close is not None:
                try:
                    result = close()
                    if inspect.isawaitable(result):
                        await result
                except Exception:  # noqa: BLE001 — 关闭失败无关紧要
                    pass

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
        for pattern in ("*.png", "*.jpg", "*.jpeg"):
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

            if self.inspect_fn is not None:
                try:
                    outcome = self.inspect_fn(fig_path)
                    if inspect.isawaitable(outcome):
                        outcome = await outcome
                    err = _interpret_inspect_outcome(label, outcome)
                    inspected.append(label)
                    if err:
                        failures.append(err)
                except Exception as exc:
                    # 审图本身的故障（网络/模型/解析）不阻断发布：记录后按通过处理。
                    inspection_errors[label] = str(exc)
                    inspected.append(label)
                    LOG.warning("visual inspection error for %s: %s", label, exc)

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
