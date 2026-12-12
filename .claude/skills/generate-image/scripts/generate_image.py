#!/usr/bin/env python3
"""
Unified image generation script — single entry point for all image providers.

Auto-detects provider from IMAGE_API_KEY format and model name (or explicit
--endpoint / IMAGE_API_STYLE=auto|images|chat|nvidia):
  - Starts with "nvapi-" → NVIDIA NIM endpoint
  - Model matches /images/generations prefixes (gpt-image, dall-e, hunyuan-image,
    qwen-image, imagen, flux, sdxl, stable-diffusion, seedream, wanx, cogview,
    kolors, recraft, ideogram; excluding gemini*) → /images/generations
  - Otherwise → OpenAI-compatible /chat/completions endpoint

Supports both image generation and editing (with input image), plus --check
preflight diagnostics and stdlib urllib.request fallback when requests is absent.

Usage:
    run_script(..., ["A scientific diagram of a neural network", "-o", "output.png"])
    run_script(..., ["--check"])

Environment variables (all IMAGE_* — fully decoupled from writing model):
    IMAGE_API_KEY        API key (auto-defaults to "magpie" on loopback URLs)
    IMAGE_BASE_URL       Base URL for image API endpoint (auto-appends /v1 on loopback)
    IMAGE_MODEL          Model name (default: gpt-image-1)
    IMAGE_API_STYLE      Optional endpoint override: auto | images | chat | nvidia
"""

import argparse
import base64
import json
import os
import random
import sys
import time
from pathlib import Path
from typing import Any

# ── Shared Runtime & Helpers ─────────────────────────────────────────────────
_SHARED_DIR = Path(__file__).resolve().parents[2] / "_shared"
if str(_SHARED_DIR) not in sys.path:
    sys.path.insert(0, str(_SHARED_DIR))
from image_gen import (  # noqa: E402
    ASPECT_RATIO_SIZES,
    DEFAULT_IMAGE_MODEL,
    DEFAULT_MAX_RETRIES,
    DEFAULT_OPENAI_BASE_URL,
    DEFAULT_REQUEST_TIMEOUT,
    HttpRequestError,
    HttpTimeoutError,
    configure_utf8_stdio,
    format_api_error,
    has_requests,
    http_request,
    parse_retry_after,
    request_chat_completions,
    request_images_api,
    resolve_endpoint_style,
    validate_and_inspect_image,
)
from image_gen import (  # noqa: E402
    extract_image_from_chat_response as _extract_image_from_chat_response,
)
from image_gen import (  # noqa: E402, F401
    is_images_api_model as _is_images_api_model,
)
from image_gen import (  # noqa: E402
    is_loopback_url as _is_loopback_url,
)
from image_gen import (  # noqa: E402
    load_image_as_base64 as _load_image_as_base64,
)
from image_gen import (  # noqa: E402
    load_style_directives as _shared_load_style_directives,
)
from image_gen import (  # noqa: E402
    normalize_openai_base as _normalize_openai_base,
)
from image_gen import (  # noqa: E402
    throttle_image as _throttle_image,
)
from skill_runtime import load_skill_env as _shared_load_skill_env  # noqa: E402

configure_utf8_stdio()

# ── Constants ────────────────────────────────────────────────────────────────
NVIDIA_NIM_BASE_URL = "https://ai.api.nvidia.com/v1/genai"
REQUEST_TIMEOUT = DEFAULT_REQUEST_TIMEOUT
MAX_RETRIES = DEFAULT_MAX_RETRIES
MAX_PROMPT_LENGTH = 10000

SCIENTIFIC_STYLE_SUFFIX = (
    " Clean white background, sharp lines, high contrast, "
    "publication-ready quality, sans-serif labels, no gradients or shadows, "
    "professional scientific illustration style."
)

# NVIDIA NIM supported models and their parameters
NVIDIA_MODELS = {
    "stabilityai/stable-diffusion-xl": {
        "name": "Stable Diffusion XL",
        "max_width": 1024, "max_height": 1024,
        "default_steps": 25, "default_cfg": 5.0,
        "supports_negative": True,
    },
    "stabilityai/stable-diffusion-3-medium": {
        "name": "Stable Diffusion 3 Medium",
        "max_width": 1024, "max_height": 1024,
        "default_steps": 30, "default_cfg": 7.0,
        "supports_negative": True,
    },
    "stabilityai/sdxl-turbo": {
        "name": "SDXL Turbo",
        "max_width": 1024, "max_height": 1024,
        "default_steps": 4, "default_cfg": 0.0,
        "supports_negative": False,
    },
    "nvidia/consistory": {
        "name": "ConsistoryV2",
        "max_width": 1024, "max_height": 1024,
        "default_steps": 30, "default_cfg": 5.0,
        "supports_negative": True,
    },
    "black-forest-labs/flux.1-dev": {
        "name": "Flux.1 Dev",
        "max_width": 1024, "max_height": 1024,
        "default_steps": 30, "default_cfg": 3.5,
        "supports_negative": True,
    },
    "black-forest-labs/flux.1-schnell": {
        "name": "Flux.1 Schnell",
        "max_width": 1024, "max_height": 1024,
        "default_steps": 4, "default_cfg": 0.0,
        "supports_negative": False,
    },
}

NVIDIA_DEFAULT_MODEL = "black-forest-labs/flux.1-dev"


def _load_env():
    """Load workspace/script .env and global ResearchAssistant .env."""
    _shared_load_skill_env(__file__)


_load_env()


def _load_style_directives() -> str:
    """Load unified Okabe-Ito style directives via _shared/image_gen."""
    return _shared_load_style_directives(__file__)


_UNIFIED_STYLE = _load_style_directives()


# ── Config ───────────────────────────────────────────────────────────────────
def _is_nvidia_key(key: str) -> bool:
    """Detect NVIDIA API key by its nvapi- prefix."""
    return key.startswith("nvapi-")


def get_image_config() -> tuple:
    """Get IMAGE_API_KEY, IMAGE_BASE_URL, IMAGE_MODEL from environment."""
    raw_base = (os.environ.get("IMAGE_BASE_URL") or "").strip()
    api_key = os.environ.get("IMAGE_API_KEY") or ""
    if not api_key and _is_loopback_url(raw_base):
        api_key = "magpie"
    if not api_key:
        raise ValueError(
            "[ERROR] IMAGE_API_KEY not found!\n\n"
            "Set in your .env file:\n"
            "  IMAGE_API_KEY=your-api-key\n\n"
            "Provider auto-detection:\n"
            '  - Key starts with "nvapi-" → NVIDIA NIM\n'
            '  - Model matches /images/generations prefixes → OpenAI Images API\n'
            "  - Otherwise → OpenAI-compatible chat/completions endpoint\n"
        )

    if _is_nvidia_key(api_key):
        default_base = ""
    else:
        default_base = _normalize_openai_base(raw_base or DEFAULT_OPENAI_BASE_URL)

    model = os.environ.get("IMAGE_MODEL", DEFAULT_IMAGE_MODEL)
    return api_key, default_base, model


# ── Backend: NVIDIA NIM ──────────────────────────────────────────────────────
def _generate_nvidia(
    prompt: str,
    model: str,
    api_key: str,
    width: int = 1024,
    height: int = 1024,
    steps: int | None = None,
    cfg_scale: float | None = None,
    seed: int | None = None,
    negative_prompt: str = "",
    scientific_mode: bool = True,
    timeout: int = REQUEST_TIMEOUT,
    max_retries: int = MAX_RETRIES,
) -> bytes:
    """Generate image via NVIDIA NIM API."""
    model_info = NVIDIA_MODELS.get(model)
    if model_info is None:
        raise ValueError(
            f"[ERROR] Unsupported NVIDIA model: {model}\n"
            f"Supported: {', '.join(NVIDIA_MODELS.keys())}"
        )

    width = min(width, model_info["max_width"])
    height = min(height, model_info["max_height"])
    if steps is None:
        steps = model_info["default_steps"]
    if cfg_scale is None:
        cfg_scale = model_info["default_cfg"]

    full_prompt = prompt + SCIENTIFIC_STYLE_SUFFIX if scientific_mode else prompt

    print(f"[NVIDIA NIM] Generating with {model_info['name']} ({model})")
    print(f"  Size: {width}x{height}, Steps: {steps}, CFG: {cfg_scale}")

    url = f"{NVIDIA_NIM_BASE_URL}/{model}"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }

    payload: dict[str, Any] = {
        "text_prompts": [{"text": full_prompt, "weight": 1.0}],
        "cfg_scale": cfg_scale,
        "sampler": "K_DPM_2_ANCESTRAL",
        "seed": seed if seed is not None else random.randint(0, 2**32 - 1),
        "steps": steps,
        "width": width,
        "height": height,
    }

    if negative_prompt and model_info["supports_negative"]:
        payload["text_prompts"].append({"text": negative_prompt, "weight": -1.0})

    last_exception: Exception | None = None
    attempts = max(1, max_retries)
    response = None
    for attempt in range(attempts):
        try:
            _throttle_image()
            response = http_request("POST", url, headers=headers, json_body=payload, timeout=timeout)
            if response.status_code == 200:
                break
            if response.status_code == 402:
                raise RuntimeError(
                    "[ERROR] NVIDIA NIM credits exhausted. "
                    "Get more at https://build.nvidia.com/"
                )
            if response.status_code == 429:
                default_delay = 2 ** attempt + random.uniform(0, 1)
                delay = parse_retry_after(response.headers.get("Retry-After"), default_delay)
                print(f"[WARN] Rate limited (429). Retrying in {delay:.1f}s...")
                time.sleep(delay)
                last_exception = RuntimeError(format_api_error(response.status_code, response.text))
            elif response.status_code >= 500:
                delay = 2 ** attempt + random.uniform(0, 1)
                print(f"[WARN] HTTP {response.status_code}. Retrying in {delay:.1f}s...")
                time.sleep(delay)
                last_exception = RuntimeError(format_api_error(response.status_code, response.text))
            else:
                raise RuntimeError(f"[ERROR] NVIDIA API Error ({format_api_error(response.status_code, response.text)})")
        except HttpTimeoutError:
            delay = 2 ** attempt + random.uniform(0, 1)
            print(f"[WARN] Timeout. Retrying in {delay:.1f}s...")
            time.sleep(delay)
            last_exception = RuntimeError("[ERROR] Request timed out")
        except HttpRequestError as e:
            delay = 2 ** attempt + random.uniform(0, 1)
            print(f"[WARN] Request failed: {e}. Retrying in {delay:.1f}s...")
            time.sleep(delay)
            last_exception = RuntimeError(f"[ERROR] Request failed: {e}")
    else:
        raise last_exception or RuntimeError("[ERROR] NVIDIA request failed after all retries")

    assert response is not None
    result = response.json()
    artifacts = result.get("artifacts", [])
    if not artifacts:
        raise RuntimeError(f"[ERROR] No image in NVIDIA response: {json.dumps(result)[:500]}")

    image_b64 = artifacts[0].get("base64")
    if not image_b64:
        raise RuntimeError("[ERROR] No base64 image data in response artifact")

    finish_reason = artifacts[0].get("finishReason", "unknown")
    if finish_reason == "CONTENT_FILTERED":
        raise RuntimeError("[ERROR] Image filtered by NVIDIA safety system. Try a different prompt.")

    raw_bytes = base64.b64decode(image_b64)
    validate_and_inspect_image(raw_bytes)
    return raw_bytes


# ── Backend: OpenAI Images API (/images/generations) ─────────────────────────
def _generate_images_api(
    prompt: str,
    model: str,
    api_key: str,
    base_url: str,
    size: str = "1024x1024",
    scientific_mode: bool = True,
    timeout: int = REQUEST_TIMEOUT,
    max_retries: int = MAX_RETRIES,
) -> bytes:
    """Generate image via /images/generations endpoint (DALL-E-style API)."""
    full_prompt = f"{_UNIFIED_STYLE}\n\nUSER REQUEST: {prompt}" if scientific_mode else prompt

    print(f"[IMAGES API] Generating with model: {model} (size={size})")
    print(f"  Prompt: {prompt[:80]}{'...' if len(prompt) > 80 else ''}")

    return request_images_api(
        base_url=base_url,
        api_key=api_key,
        model=model,
        prompt=full_prompt,
        size=size,
        timeout=timeout,
        max_retries=max_retries,
    )


# ── Backend: OpenAI-compatible (chat/completions) ────────────────────────────
def _generate_chat_completions(
    prompt: str,
    model: str,
    api_key: str,
    base_url: str,
    input_image: str | None = None,
    scientific_mode: bool = True,
    timeout: int = REQUEST_TIMEOUT,
    max_retries: int = MAX_RETRIES,
) -> bytes:
    """Generate image via OpenAI-compatible chat/completions endpoint."""
    is_editing = input_image is not None
    style_prefix = f"{_UNIFIED_STYLE}\n\n" if scientific_mode else ""

    if is_editing:
        assert input_image is not None
        print(f"[EDIT] Editing image: {input_image}")
        print(f"  Model: {model}")
        print(f"  Instructions: {prompt[:80]}{'...' if len(prompt) > 80 else ''}")
        image_url = _load_image_as_base64(input_image)
        messages = [{
            "role": "user",
            "content": [
                {"type": "text", "text": f"{style_prefix}Edit this image: {prompt}"},
                {"type": "image_url", "image_url": {"url": image_url}},
            ],
        }]
    else:
        print(f"[CHAT API] Generating with model: {model}")
        print(f"  Prompt: {prompt[:80]}{'...' if len(prompt) > 80 else ''}")
        messages = [{"role": "user", "content": f"{style_prefix}{prompt}"}]

    result = request_chat_completions(
        base_url=base_url,
        api_key=api_key,
        model=model,
        messages=messages,
        modalities=["image", "text"],
        timeout=timeout,
        max_retries=max_retries,
    )

    if "error" in result:
        raise RuntimeError(f"[ERROR] {format_api_error(200, '', result)}")

    img_bytes = _extract_image_from_chat_response(result)
    if img_bytes:
        validate_and_inspect_image(img_bytes)
        return img_bytes

    raise RuntimeError(
        "[ERROR] No image data in API response. "
        f"Check if model '{model}' supports image generation on /chat/completions."
    )


# ── Preflight Check (--check) ────────────────────────────────────────────────
def run_preflight_check(
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    endpoint: str | None = None,
    timeout: int = 15,
) -> int:
    """Verify image-generation configuration, endpoint routing, and gateway reachability."""
    print("[CHECK] Image generation preflight diagnostics")
    try:
        cfg_key, cfg_base, cfg_model = get_image_config()
    except ValueError as exc:
        print(f"[FAIL] Config invalid: {exc}")
        return 1

    eff_key = api_key or cfg_key
    eff_base = (base_url or cfg_base).rstrip("/") if (base_url or cfg_base) else ""
    eff_model = model or cfg_model
    eff_style = os.environ.get("IMAGE_API_STYLE") or "auto"

    print(f"[OK]   IMAGE_API_KEY = <SET, {len(eff_key)} chars>")
    print(f"[OK]   IMAGE_BASE_URL = {eff_base or '(NVIDIA NIM default)'}")
    print(f"[OK]   IMAGE_MODEL = {eff_model}")
    print(f"[OK]   IMAGE_API_STYLE = {eff_style}")

    try:
        style_name, reason = resolve_endpoint_style(eff_model, eff_key, endpoint=endpoint)
    except ValueError as exc:
        print(f"[FAIL] {exc}")
        return 1
    print(f"[OK]   Endpoint routing -> {style_name} ({reason})")

    transport = "requests" if has_requests() else "urllib.request (stdlib fallback)"
    print(f"[OK]   HTTP transport -> {transport}")

    if style_name == "nvidia":
        in_registry = eff_model in NVIDIA_MODELS
        status = "[OK]  " if in_registry else "[WARN]"
        print(f"{status} NVIDIA registry check: '{eff_model}' ({'supported' if in_registry else f'will fall back to {NVIDIA_DEFAULT_MODEL}'})")
        return 0

    models_url = f"{eff_base}/models"
    try:
        resp = http_request(
            "GET",
            models_url,
            headers={"Authorization": f"Bearer {eff_key}"},
            timeout=timeout,
        )
    except (HttpTimeoutError, HttpRequestError) as exc:
        print(f"[FAIL] Gateway unreachable at {models_url}: {exc}")
        return 1

    if resp.status_code != 200:
        print(f"[FAIL] Gateway probe {models_url} returned {format_api_error(resp.status_code, resp.text)}")
        return 1

    try:
        payload = resp.json()
        model_ids = [
            m.get("id", "")
            for m in payload.get("data", [])
            if isinstance(m, dict) and m.get("id")
        ]
    except Exception:
        model_ids = []

    if eff_model in model_ids:
        print(f"[OK]   Gateway online ({len(model_ids)} models); '{eff_model}' found in /models")
    else:
        print(
            f"[WARN] Gateway online ({len(model_ids)} models), '{eff_model}' not listed in /models "
            "(image-only drawer models are often omitted by proxies; endpoint may still work)"
        )
    return 0


# ── Unified Public Entry Point ───────────────────────────────────────────────
def generate_image(
    prompt: str,
    output_path: str = "generated_image.png",
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    input_image: str | None = None,
    width: int = 1024,
    height: int = 1024,
    steps: int | None = None,
    cfg_scale: float | None = None,
    seed: int | None = None,
    negative_prompt: str = "",
    scientific_mode: bool = True,
    endpoint: str | None = None,
    aspect: str | None = None,
    style: str | None = None,
    timeout: int | None = None,
    max_retries: int | None = None,
) -> dict[str, Any]:
    """Generate an image, routing to NVIDIA NIM, /images/generations, or /chat/completions.

    Provider / endpoint detection (or explicit endpoint / IMAGE_API_STYLE):
      - IMAGE_API_KEY starts with "nvapi-" → NVIDIA NIM endpoint
      - Model matches /images/generations prefixes → OpenAI /images/generations endpoint
      - Otherwise → OpenAI-compatible /chat/completions endpoint
    """
    if not prompt or not isinstance(prompt, str):
        raise ValueError("[ERROR] Prompt must be a non-empty string")
    if len(prompt) > MAX_PROMPT_LENGTH:
        raise ValueError(f"[ERROR] Prompt too long: {len(prompt)} chars (max {MAX_PROMPT_LENGTH})")

    if aspect is not None:
        if aspect not in ASPECT_RATIO_SIZES:
            supported = ", ".join(ASPECT_RATIO_SIZES.keys())
            raise ValueError(f"[ERROR] Unsupported aspect ratio '{aspect}'. Supported: {supported}")
        if width == 1024 and height == 1024:
            width, height = ASPECT_RATIO_SIZES[aspect]

    if width <= 0 or height <= 0:
        raise ValueError(f"[ERROR] Width and height must be positive integers (got {width}x{height})")

    if style is not None:
        norm_style = style.strip().lower()
        if norm_style == "sci":
            effective_scientific = True
        elif norm_style in {"art", "none"}:
            effective_scientific = False
        else:
            raise ValueError(f"[ERROR] Unsupported style '{style}'. Expected: sci, art, or none.")
    else:
        effective_scientific = scientific_mode

    eff_timeout = timeout if timeout is not None else REQUEST_TIMEOUT
    eff_retries = max_retries if max_retries is not None else MAX_RETRIES

    default_key, default_url, default_model = get_image_config()
    api_key = api_key or default_key
    base_url = (base_url or default_url).rstrip("/") if (base_url or default_url) else ""
    model = model or default_model

    style_name, reason = resolve_endpoint_style(model, api_key, endpoint=endpoint)
    print(f"[INFO] Routing -> {style_name} ({reason}), model={model}")

    if style_name == "nvidia":
        nv_model = model if model in NVIDIA_MODELS else NVIDIA_DEFAULT_MODEL
        if model != nv_model:
            print(f"[INFO] Model '{model}' not in NVIDIA registry, using {nv_model}")
        image_data = _generate_nvidia(
            prompt=prompt, model=nv_model, api_key=api_key,
            width=width, height=height, steps=steps,
            cfg_scale=cfg_scale, seed=seed,
            negative_prompt=negative_prompt,
            scientific_mode=effective_scientific,
            timeout=eff_timeout,
            max_retries=eff_retries,
        )
    elif style_name == "images":
        url = base_url or DEFAULT_OPENAI_BASE_URL
        image_data = _generate_images_api(
            prompt=prompt, model=model, api_key=api_key,
            base_url=url, size=f"{width}x{height}",
            scientific_mode=effective_scientific,
            timeout=eff_timeout,
            max_retries=eff_retries,
        )
    else:
        if width != 1024 or height != 1024 or aspect is not None:
            print("[INFO] Chat completions endpoint ignores width/height; specify aspect ratio in prompt if needed.")
        url = base_url or DEFAULT_OPENAI_BASE_URL
        image_data = _generate_chat_completions(
            prompt=prompt, model=model, api_key=api_key,
            base_url=url, input_image=input_image,
            scientific_mode=effective_scientific,
            timeout=eff_timeout,
            max_retries=eff_retries,
        )

    meta = validate_and_inspect_image(image_data)
    actual_w = meta["width"]
    actual_h = meta["height"]
    actual_fmt = meta["format"]

    if (
        style_name in {"images", "nvidia"}
        and actual_w
        and actual_h
        and height > 0
        and actual_h > 0
    ):
        req_ratio = width / height
        act_ratio = actual_w / actual_h
        if abs(act_ratio - req_ratio) / req_ratio > 0.15:
            print(
                f"[WARN] Returned aspect ratio ({actual_w}x{actual_h} = {act_ratio:.2f}) "
                f"differs from requested ({width}x{height} = {req_ratio:.2f})."
            )

    out_dir = Path(output_path).parent
    if str(out_dir) not in ("", "."):
        out_dir.mkdir(parents=True, exist_ok=True)

    with open(output_path, "wb") as f:
        f.write(image_data)

    dims_label = f", {actual_w}x{actual_h}" if (actual_w and actual_h) else ""
    print(f"[OK] Image saved to: {output_path} ({len(image_data)} bytes{dims_label}, {actual_fmt})")

    provider_map = {"nvidia": "nvidia", "images": "openai-images", "chat": "openai-compat"}
    return {
        "model": model,
        "output_path": output_path,
        "provider": provider_map[style_name],
        "endpoint": style_name,
        "size_bytes": len(image_data),
        "width": actual_w,
        "height": actual_h,
        "format": actual_fmt,
    }


# ── CLI ──────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(
        description="Generate images with auto-detected or explicit provider routing",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""
Examples:
  generate_image.py --check
  generate_image.py "Neural network architecture" -o nn.png
  generate_image.py "Jiangnan autumn watercolor" -o art.png --aspect 9:16 --style art
  generate_image.py "Add a hat" -o edited.png --input original.png

Environment variables (all IMAGE_* — fully decoupled from writing model):
  IMAGE_API_KEY       API key (auto-defaults to "magpie" on loopback URLs)
  IMAGE_BASE_URL      Base URL for image API endpoint (auto-appends /v1 on loopback)
  IMAGE_MODEL         Model name (default: {DEFAULT_IMAGE_MODEL})
  IMAGE_API_STYLE     Optional override: auto | images | chat | nvidia
        """,
    )

    parser.add_argument("prompt", nargs="?", default=None, help="Text description of the image to generate")
    parser.add_argument("-o", "--output", default="generated_image.png", help="Output file path")
    parser.add_argument("--model", "-m", default=None, help="Model ID")
    parser.add_argument("--input", "-i", default=None, help="Input image path for editing")
    parser.add_argument("--width", type=int, default=1024, help="Image width in pixels (Images API and NVIDIA NIM)")
    parser.add_argument("--height", type=int, default=1024, help="Image height in pixels (Images API and NVIDIA NIM)")
    parser.add_argument(
        "--aspect",
        choices=sorted(ASPECT_RATIO_SIZES.keys()),
        default=None,
        help="Target aspect ratio preset (maps to supported widthxheight when width/height are default)",
    )
    parser.add_argument(
        "--endpoint",
        choices=["auto", "images", "chat", "nvidia"],
        default=None,
        help="Override endpoint routing (default: auto or IMAGE_API_STYLE)",
    )
    parser.add_argument(
        "--style",
        choices=["sci", "art", "none"],
        default=None,
        help="Prompt style preset (sci enables scientific suffix; art/none disables it)",
    )
    parser.add_argument("--steps", type=int, default=None, help="Diffusion steps / NVIDIA only")
    parser.add_argument("--cfg-scale", type=float, default=None, help="CFG scale / NVIDIA only")
    parser.add_argument("--seed", type=int, default=None, help="Random seed / NVIDIA only")
    parser.add_argument("--negative-prompt", default="", help="Negative prompt / NVIDIA only")
    parser.add_argument("--no-scientific", action="store_true", help="Disable scientific style suffix")
    parser.add_argument("--timeout", type=int, default=None, help=f"HTTP timeout in seconds (default: {REQUEST_TIMEOUT})")
    parser.add_argument("--retries", type=int, default=None, help=f"Max retry attempts (default: {MAX_RETRIES})")
    parser.add_argument("--check", action="store_true", help="Run preflight config & gateway check and exit")
    parser.add_argument("--api-key", default=None, help="API key")
    parser.add_argument("--base-url", default=None, help="API base URL")

    args = parser.parse_args()

    if args.check:
        rc = run_preflight_check(
            model=args.model,
            api_key=args.api_key,
            base_url=args.base_url,
            endpoint=args.endpoint,
        )
        sys.exit(rc)

    if not args.prompt:
        parser.error("prompt is required unless --check is specified")

    try:
        generate_image(
            prompt=args.prompt,
            output_path=args.output,
            model=args.model,
            api_key=args.api_key,
            base_url=args.base_url,
            input_image=args.input,
            width=args.width,
            height=args.height,
            steps=args.steps,
            cfg_scale=args.cfg_scale,
            seed=args.seed,
            negative_prompt=args.negative_prompt,
            scientific_mode=not args.no_scientific,
            endpoint=args.endpoint,
            aspect=args.aspect,
            style=args.style,
            timeout=args.timeout,
            max_retries=args.retries,
        )
    except (ValueError, RuntimeError) as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
