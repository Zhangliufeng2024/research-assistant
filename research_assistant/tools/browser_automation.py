"""Stateful Playwright browser automation for research agents.

The dependency is optional so CLI-only installations stay lightweight.  One
``BrowserAutomation`` instance belongs to one ``ToolRegistry`` and therefore
keeps cookies/page state for the lifetime of that agent run.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urljoin, urlparse

from ..core import safe_resolve
from .ssrf import (
    ValidatedURL,
    async_validate_public_url,
    strip_proxy_env,
    validate_public_url,
)

_DEFAULT_SEARCH_URL = "https://duckduckgo.com/?q={query}"


def _allow_private_hosts() -> bool:
    return os.getenv("RA_BROWSER_ALLOW_PRIVATE", "").strip().lower() in {"1", "true", "yes"}


def _build_search_url(query: str) -> str:
    template = os.getenv("RA_BROWSER_SEARCH_URL", "").strip() or _DEFAULT_SEARCH_URL
    encoded = quote_plus(str(query or ""))
    if "{query}" in template:
        return template.replace("{query}", encoded)
    if template.endswith("="):
        return f"{template}{encoded}"
    sep = "&" if "?" in template else "?"
    return f"{template}{sep}q={encoded}"


def _strict_dns_enabled() -> bool:
    return os.getenv("RA_BROWSER_STRICT_DNS", "").strip().lower() not in {"0", "false", "no"}


_BROWSER_SSRF_KWARGS = {
    "invalid_url_msg": "browser URL 必须是 http/https 地址",
    "private_host_msg": "browser 默认禁止访问本机/内网地址（可用 RA_BROWSER_ALLOW_PRIVATE=1 显式放开）",
    "dns_error_msg": "browser 无法解析目标域名：{host}",
    "private_ip_msg": "browser 默认禁止访问本机/内网地址",
}


def _validate_url(url: str) -> str:
    return validate_public_url(
        url,
        allow_private=_allow_private_hosts(),
        strict_dns=_strict_dns_enabled(),
        **_BROWSER_SSRF_KWARGS,
    ).url


async def _async_validate_url(url: str) -> ValidatedURL:
    return await async_validate_public_url(
        url,
        allow_private=_allow_private_hosts(),
        strict_dns=_strict_dns_enabled(),
        **_BROWSER_SSRF_KWARGS,
    )


_MAX_DOWNLOAD_REDIRECTS = 5
_MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_SAFE_INLINE_SCHEMES = frozenset({"about", "data", "blob"})


def _sanitize_download_name(raw_name: str | None) -> str:
    """Strip directory traversal and reject empty/dot download filenames."""
    name = Path(str(raw_name or "").replace("\\", "/")).name
    if not name or name in {".", ".."}:
        return "download.bin"
    return name


def _is_safe_navigation_url(url: str) -> bool:
    scheme = urlparse(str(url).strip()).scheme.lower()
    if scheme in _SAFE_INLINE_SCHEMES:
        return True
    try:
        _validate_url(url)
        return True
    except ValueError:
        return False


async def _is_safe_navigation_url_async(url: str) -> bool:
    scheme = urlparse(str(url).strip()).scheme.lower()
    if scheme in _SAFE_INLINE_SCHEMES:
        return True
    try:
        await _async_validate_url(url)
        return True
    except ValueError:
        return False


class BrowserAutomation:
    """Lazy, stateful Playwright session with workspace-confined downloads."""

    def __init__(self, workspace: str | Path, output_root: str | Path | None = None) -> None:
        self.workspace = Path(workspace).resolve()
        self.output_root = Path(output_root).resolve() if output_root else self.workspace
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._lock = asyncio.Lock()

    async def _install_route_guard(self, context: Any) -> None:
        """Re-validate every browser network request (including redirects) against SSRF policy."""

        async def _guard(route: Any) -> None:
            req_url = str(getattr(route.request, "url", "") or "")
            if await _is_safe_navigation_url_async(req_url):
                await route.continue_()
            else:
                await route.abort("blockedbyclient")

        await context.route("**/*", _guard)

    async def _validated_download_get(self, url: str, timeout_ms: int) -> tuple[str, Any]:
        """Fetch *url* via Playwright APIRequestContext while validating every redirect hop."""
        current_url = (await _async_validate_url(url)).url
        for _ in range(_MAX_DOWNLOAD_REDIRECTS + 1):
            await _async_validate_url(current_url)
            response = await self._context.request.get(
                current_url, timeout=timeout_ms, max_redirects=0,
            )
            resp_url = getattr(response, "url", None)
            if isinstance(resp_url, str) and resp_url and resp_url != current_url:
                await _async_validate_url(resp_url)
            if response.status in _REDIRECT_STATUSES:
                headers = getattr(response, "headers", None) or {}
                location = headers.get("location") or headers.get("Location")
                if not location:
                    raise RuntimeError(f"下载重定向缺少 Location：HTTP {response.status}")
                current_url = (await _async_validate_url(urljoin(current_url, str(location)))).url
                continue
            return current_url, response
        raise RuntimeError("下载失败：重定向次数过多")

    async def _ensure_page(self) -> Any:
        if self._page is not None and not self._page.is_closed():
            return self._page
        if self._page is not None and self._page.is_closed():
            await self.close()
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise RuntimeError(
                "浏览器自动化未安装：pip install 'research-assistant[browser]'，"
                "然后执行 playwright install chromium"
            ) from exc
        try:
            self._pw = await async_playwright().start()
            headless = os.getenv("RA_BROWSER_HEADLESS", "1").strip().lower() not in {"0", "false", "no"}
            channel = os.getenv("RA_BROWSER_CHANNEL", "").strip() or ("msedge" if sys.platform == "win32" else "")
            launch_kwargs: dict[str, Any] = {"headless": headless}
            if not _allow_private_hosts():
                launch_kwargs["env"] = strip_proxy_env()
                launch_kwargs["args"] = ["--no-proxy-server"]
            try:
                self._browser = await self._pw.chromium.launch(
                    **launch_kwargs, **({"channel": channel} if channel else {}),
                )
            except Exception:
                if not channel:
                    raise
                self._browser = await self._pw.chromium.launch(**launch_kwargs)
            downloads = self.output_root / "browser" / "downloads"
            downloads.mkdir(parents=True, exist_ok=True)
            self._context = await self._browser.new_context(accept_downloads=True)
            await self._install_route_guard(self._context)
            self._page = await self._context.new_page()
            return self._page
        except Exception:
            await self.close()
            raise

    def _output_path(self, raw: str, default_name: str) -> Path:
        path = Path(raw or default_name)
        if not path.is_absolute():
            path = self.output_root / path
        resolved = safe_resolve(path, self.workspace)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        return resolved

    async def execute(
        self,
        action: str,
        url: str = "",
        query: str = "",
        selector: str = "",
        text: str = "",
        key: str = "Enter",
        path: str = "",
        wait_for: str = "",
        timeout: int = 30,
    ) -> str:
        action = str(action or "").strip().lower()
        timeout_ms = max(1, min(int(timeout or 30), 120)) * 1000
        async with self._lock:
            if action == "close":
                await self.close()
                return "浏览器会话已关闭"
            page = await self._ensure_page()
            page.set_default_timeout(timeout_ms)
            if action == "search":
                target = (await _async_validate_url(url or _build_search_url(query))).url
                await page.goto(target, wait_until="domcontentloaded")
            elif action == "open":
                await page.goto((await _async_validate_url(url)).url, wait_until="domcontentloaded")
            elif action == "click":
                if not selector:
                    raise ValueError("click 需要 selector")
                await page.locator(selector).first.click()
            elif action == "fill":
                if not selector:
                    raise ValueError("fill 需要 selector")
                await page.locator(selector).first.fill(text)
            elif action == "press":
                if not selector:
                    raise ValueError("press 需要 selector")
                await page.locator(selector).first.press(key or "Enter")
            elif action == "screenshot":
                shot_path = self._output_path(path, "browser/screenshots/page.png")
                await page.screenshot(path=str(shot_path), full_page=True)
                return f"截图已保存：{shot_path}"
            elif action == "download":
                max_mb = _MAX_DOWNLOAD_BYTES // (1024 * 1024)
                if url:
                    target_url, response = await self._validated_download_get(url, timeout_ms)
                    if not response.ok:
                        raise RuntimeError(f"下载失败：HTTP {response.status}")
                    headers = getattr(response, "headers", None) or {}
                    content_length = headers.get("content-length") or headers.get("Content-Length")
                    if content_length is not None:
                        try:
                            if int(content_length) > _MAX_DOWNLOAD_BYTES:
                                raise RuntimeError(f"下载文件超过大小限制（最大 {max_mb} MB）")
                        except ValueError:
                            pass
                    body = await response.body()
                    if len(body) > _MAX_DOWNLOAD_BYTES:
                        raise RuntimeError(f"下载文件超过大小限制（最大 {max_mb} MB）")
                    name = _sanitize_download_name(Path(urlparse(target_url).path).name)
                    dl_path = self._output_path(path, f"browser/downloads/{name}")
                    dl_path.write_bytes(body)
                else:
                    if not selector:
                        raise ValueError("download 需要 url 或触发下载的 selector")
                    async with page.expect_download() as pending:
                        await page.locator(selector).first.click()
                    download = await pending.value
                    safe_name = _sanitize_download_name(getattr(download, "suggested_filename", None))
                    dl_path = self._output_path(path, f"browser/downloads/{safe_name}")
                    await download.save_as(str(dl_path))
                    if dl_path.exists() and dl_path.stat().st_size > _MAX_DOWNLOAD_BYTES:
                        dl_path.unlink(missing_ok=True)
                        raise RuntimeError(f"下载文件超过大小限制（最大 {max_mb} MB）")
                return f"文件已下载：{dl_path}"
            elif action == "extract":
                locator = page.locator(selector).first if selector else page.locator("body")
                content = (await locator.inner_text()).strip()
                return content[:20_000] or "(页面无可见文本)"
            else:
                raise ValueError("未知 browser action；可用 open/search/click/fill/press/extract/screenshot/download/close")
            if wait_for:
                await page.locator(wait_for).first.wait_for()
            return json.dumps(
                {"url": page.url, "title": await page.title(), "action": action},
                ensure_ascii=False,
            )

    async def close(self) -> None:
        for obj in (self._context, self._browser):
            if obj is not None:
                try:
                    await obj.close()
                except Exception:
                    pass
        if self._pw is not None:
            try:
                await self._pw.stop()
            except Exception:
                pass
        self._pw = self._browser = self._context = self._page = None
