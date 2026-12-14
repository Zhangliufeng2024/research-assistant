"""Factory for creating LLM clients based on configuration."""

import ipaddress
import logging
import os
from urllib.parse import urlparse

from ..constants import DEFAULT_ANTHROPIC_MODEL, DEFAULT_OPENAI_MODEL
from .anthropic import AnthropicClient
from .base import LLMClient
from .fallback import FallbackLLMClient
from .openai_compat import OpenAICompatClient

MAGPIE_DEFAULT_BASE_URL = "http://127.0.0.1:3425/v1"
MAGPIE_DEFAULT_API_KEY = "magpie"
LOG = logging.getLogger(__name__)


def _resolve_cross_provider_credentials(
    fb_provider: str,
    *,
    primary_key: str,
    primary_url: str,
    raw_primary_provider: str,
) -> tuple[str, str] | None:
    """Resolve (api_key, base_url) for a cross-provider fallback candidate.

    Prevents leaking the primary provider's API key to another vendor's default
    endpoint when no explicit credentials/endpoint exist for that provider.
    Mixed-protocol gateways (``magpie``) share a single local/custom gateway.
    """
    if raw_primary_provider == "magpie":
        return primary_key, primary_url

    if fb_provider == "openai":
        fb_key = (os.getenv("OPENAI_API_KEY") or "").strip()
        fb_url = (os.getenv("OPENAI_BASE_URL") or "").strip()
    elif fb_provider == "anthropic":
        fb_key = (os.getenv("ANTHROPIC_API_KEY") or "").strip()
        fb_url = (os.getenv("ANTHROPIC_BASE_URL") or "").strip()
    else:
        return None

    if fb_key:
        return fb_key, fb_url
    if fb_url and is_loopback_base_url(fb_url):
        return MAGPIE_DEFAULT_API_KEY, fb_url
    return None


def is_loopback_base_url(base_url: str) -> bool:
    """Return True iff *base_url* is an http(s) URL pointing to a loopback host."""
    raw = (base_url or "").strip()
    if not raw:
        return False
    try:
        parsed = urlparse(raw)
    except ValueError:
        return False
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return False
    host = parsed.hostname.split("%", 1)[0].rstrip(".").lower()
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped.is_loopback
    return ip.is_loopback


def is_anthropic_model(model: str) -> bool:
    """Return True if *model* identifies a Claude model (supports vendor/model prefix)."""
    leaf = (model or "").strip().lower().rsplit("/", 1)[-1]
    return leaf == "claude" or leaf.startswith(("claude-", "claude.", "claude_"))


def detect_provider(
    api_key: str,
    provider: str = "",
    base_url: str = "",
    model: str = "",
) -> str:
    """探测 LLM provider：显式设置（含 magpie 混合路由） > Base URL > Key 前缀 > openai 兜底。

    Base URL 判定优先于 Key 前缀的动机：第三方 Anthropic 兼容网关签发的
    key 往往不是 sk-ant- 前缀（聚合代理自定义格式），但 URL 里带有
    anthropic 字样——按 URL 归类才能选对 Messages 协议；sk-ant- 前缀仅
    作为官方直连时的最后识别手段。
    """
    prov = (provider or "").strip().lower()
    if prov == "magpie":
        if (model or "").strip():
            return "anthropic" if is_anthropic_model(model) else "openai"
        return "magpie"
    if prov:
        return prov
    if "anthropic" in (base_url or "").lower():
        return "anthropic"
    if api_key.startswith("sk-ant-"):
        return "anthropic"
    return "openai"


def _build_client(
    *, api_key: str, base_url: str, provider: str, model: str,
) -> LLMClient:
    if provider == "anthropic":
        return AnthropicClient(
            api_key=api_key, base_url=base_url,
            model=model or DEFAULT_ANTHROPIC_MODEL,
        )
    return OpenAICompatClient(
        api_key=api_key, base_url=base_url,
        model=model or DEFAULT_OPENAI_MODEL,
    )


def create_llm_client(
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    *,
    use_env_fallback: bool = True,
) -> LLMClient:
    """Create an LLM client from explicit params or environment variables.

    Environment variables (fallback when params are None and ``use_env_fallback=True``):
        LLM_API_KEY — API key
        LLM_BASE_URL — base URL
        LLM_MODEL — model name
        LLM_PROVIDER — "anthropic", "openai", or "magpie"

    A+ 阶段 5 / G-5：``RA_MODEL_FALLBACK`` 提供有序备选后返回
    :class:`FallbackLLMClient`，消除"主模型不可用即整个任务失败"的单点。

        RA_MODEL_FALLBACK = "openai:gpt-4o,anthropic:claude-sonnet-5"

    语法：逗号分隔，每项 ``provider:model``（推荐，显式无歧义）或裸模型名
    （provider 按 key/URL 推断，与主项同一套规则）。备选与主项共用同一把
    API key 与 base_url——跨 provider 混用时 key 也通常同源（聚合网关）。
    """
    # url 与 provider 先解析：本地 Magpie / loopback 网关可免密兜底
    if use_env_fallback:
        url = base_url or os.getenv("LLM_BASE_URL") or ""
        raw_prov = (provider or os.getenv("LLM_PROVIDER") or "").strip().lower()
        mdl = model or os.getenv("LLM_MODEL") or ""
        key = api_key or os.getenv("LLM_API_KEY") or ""
    else:
        url = (base_url or "").strip()
        raw_prov = (provider or "").strip().lower()
        mdl = (model or "").strip()
        key = (api_key or "").strip()

    if raw_prov == "magpie" and not url:
        url = MAGPIE_DEFAULT_BASE_URL

    if not key:
        if raw_prov == "magpie" or is_loopback_base_url(url):
            key = MAGPIE_DEFAULT_API_KEY
        else:
            raise ValueError(
                "No LLM API key found. Set LLM_API_KEY in .env"
            )

    prov = detect_provider(key, raw_prov, url, model=mdl)
    wire_prov = "openai" if prov == "magpie" else prov

    primary = _build_client(api_key=key, base_url=url, provider=wire_prov, model=mdl)

    if not use_env_fallback:
        return primary

    fallback_spec = (os.getenv("RA_MODEL_FALLBACK") or "").strip()
    if not fallback_spec:
        return primary

    # primary.model：LLMClient 基类未声明该属性（FallbackLLMClient 以 property
    # 提供），故用 getattr 兜底；具体客户端均在 __init__ 里设置 self.model。
    labels = [f"{wire_prov}:{getattr(primary, 'model', '') or mdl or 'default'}"]
    clients: list[LLMClient] = [primary]
    for raw in fallback_spec.split(","):
        spec = raw.strip()
        if not spec:
            continue
        if ":" in spec:
            fb_provider, _, fb_model = spec.partition(":")
            fb_prov_norm = fb_provider.strip().lower()
            fb_mdl_norm = fb_model.strip()
        else:
            fb_mdl_norm = spec
            if raw_prov == "magpie":
                detected = detect_provider(key, raw_prov, url, model=fb_mdl_norm)
                fb_prov_norm = "openai" if detected == "magpie" else detected
            else:
                fb_prov_norm = wire_prov

        if fb_prov_norm == wire_prov:
            fb_key, fb_url = key, url
        else:
            resolved = _resolve_cross_provider_credentials(
                fb_prov_norm,
                primary_key=key,
                primary_url=url,
                raw_primary_provider=raw_prov,
            )
            if resolved is None:
                LOG.warning(
                    "跳过跨 provider 备选模型 %s:%s：未配置独立密钥或本地端点，禁止复用主 provider 密钥",
                    fb_prov_norm,
                    fb_mdl_norm,
                )
                continue
            fb_key, fb_url = resolved

        clients.append(_build_client(
            api_key=fb_key, base_url=fb_url,
            provider=fb_prov_norm, model=fb_mdl_norm,
        ))
        labels.append(f"{fb_prov_norm}:{fb_mdl_norm}")
    if len(clients) == 1:
        return primary
    return FallbackLLMClient(clients, labels=labels)
