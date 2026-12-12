from pathlib import Path

import pytest

from research_assistant.tools.browser_automation import (
    BrowserAutomation,
    _is_safe_navigation_url,
    _validate_url,
)
from research_assistant.tools.registry import ToolRegistry


def test_browser_schema_is_visible(tmp_path):
    registry = ToolRegistry(work_dir=str(tmp_path))
    schema = next(item for item in registry.get_schemas() if item["name"] == "browser")
    assert "screenshot" in schema["parameters"]["properties"]["action"]["enum"]


def test_browser_blocks_private_network_by_default(monkeypatch):
    monkeypatch.delenv("RA_BROWSER_ALLOW_PRIVATE", raising=False)
    with pytest.raises(ValueError, match="内网"):
        _validate_url("http://127.0.0.1/admin")


def test_browser_navigation_guard_blocks_file_and_loopback(monkeypatch):
    monkeypatch.delenv("RA_BROWSER_ALLOW_PRIVATE", raising=False)
    assert _is_safe_navigation_url("https://example.com/paper.pdf") is True
    assert _is_safe_navigation_url("about:blank") is True
    assert _is_safe_navigation_url("http://127.0.0.1:8000/api/status") is False
    assert _is_safe_navigation_url("file:///etc/passwd") is False


@pytest.mark.asyncio
async def test_browser_download_blocks_redirect_to_loopback(tmp_path, monkeypatch):
    monkeypatch.delenv("RA_BROWSER_ALLOW_PRIVATE", raising=False)
    browser = BrowserAutomation(tmp_path)

    class _FakeResp:
        status = 302
        ok = False
        headers = {"location": "http://127.0.0.1/secret"}

    class _FakeRequest:
        async def get(self, url, **kwargs):
            return _FakeResp()

    browser._context = type("Ctx", (), {"request": _FakeRequest()})()
    with pytest.raises(ValueError, match="内网"):
        await browser._validated_download_get("https://example.com/file.pdf", 5000)


def test_browser_output_path_cannot_escape_workspace(tmp_path):
    browser = BrowserAutomation(tmp_path)
    with pytest.raises(ValueError):
        browser._output_path(str(Path(tmp_path).parent / "escape.png"), "unused.png")


@pytest.mark.asyncio
async def test_missing_playwright_returns_actionable_error(tmp_path, monkeypatch):
    browser = BrowserAutomation(tmp_path)

    async def unavailable():
        raise RuntimeError("浏览器自动化未安装：playwright install chromium")

    monkeypatch.setattr(browser, "_ensure_page", unavailable)
    registry = ToolRegistry(work_dir=str(tmp_path))
    registry.browser = browser
    result = await registry.execute("browser", {"action": "open", "url": "https://example.com"})
    assert result.startswith("Error executing browser:")
    assert "playwright" in result


def test_browser_blocks_sub_localhost_and_noncanonical_ip(monkeypatch):
    monkeypatch.delenv("RA_BROWSER_ALLOW_PRIVATE", raising=False)
    for blocked in (
        "http://sub.localhost/admin",
        "http://2130706433/admin",
        "http://0x7f000001/admin",
        "http://127.1/admin",
    ):
        with pytest.raises(ValueError, match="本机/内网"):
            _validate_url(blocked)


@pytest.mark.asyncio
async def test_ensure_page_closes_on_launch_failure(tmp_path, monkeypatch):
    import sys
    import types

    browser = BrowserAutomation(tmp_path)
    stopped: list[str] = []

    class _FakePwInstance:
        class _Chromium:
            async def launch(self, **_kw):
                raise RuntimeError("boom launch")

        chromium = _Chromium()

        async def stop(self):
            stopped.append("stopped")

    class _FakeStarter:
        async def start(self):
            return _FakePwInstance()

    fake_mod = types.ModuleType("playwright.async_api")
    fake_mod.async_playwright = lambda: _FakeStarter()  # type: ignore[attr-defined]
    fake_pkg = types.ModuleType("playwright")
    monkeypatch.setitem(sys.modules, "playwright", fake_pkg)
    monkeypatch.setitem(sys.modules, "playwright.async_api", fake_mod)

    with pytest.raises(RuntimeError, match="boom launch"):
        await browser._ensure_page()
    assert stopped == ["stopped"]
    assert browser._pw is None


def test_browser_blocks_trailing_dot_localhost_and_dns_private_resolution(monkeypatch):
    import socket

    monkeypatch.delenv("RA_BROWSER_ALLOW_PRIVATE", raising=False)
    monkeypatch.delenv("RA_BROWSER_STRICT_DNS", raising=False)

    # Trailing-dot localhost bypass must be blocked
    for blocked in (
        "http://localhost.:8000/admin",
        "http://sub.localhost.:8000/admin",
    ):
        with pytest.raises(ValueError, match="本机/内网"):
            _validate_url(blocked)

    # Domain resolving to loopback (127.0.0.1) must be blocked by default
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))],
    )
    with pytest.raises(ValueError, match="本机/内网"):
        _validate_url("https://rebind.evil.test/internal")

    # Domain resolving to cloud metadata IP (169.254.169.254) must be blocked by default
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))],
    )
    with pytest.raises(ValueError, match="本机/内网"):
        _validate_url("https://metadata.evil.test/latest/meta-data/")


def test_browser_search_url_configurable_via_env(monkeypatch):
    from research_assistant.tools.browser_automation import _build_search_url

    monkeypatch.delenv("RA_BROWSER_SEARCH_URL", raising=False)
    default_url = _build_search_url("quantum battery")
    assert "quantum+battery" in default_url
    assert "google.com" not in default_url

    monkeypatch.setenv("RA_BROWSER_SEARCH_URL", "https://search.example.org/find?q={query}&lang=zh")
    custom_url = _build_search_url("solid state")
    assert custom_url == "https://search.example.org/find?q=solid+state&lang=zh"


@pytest.mark.asyncio
async def test_browser_route_guard_blocks_async_dns_rebind_and_strips_proxy_env(tmp_path, monkeypatch):
    import socket
    import sys
    import types

    monkeypatch.delenv("RA_BROWSER_ALLOW_PRIVATE", raising=False)
    monkeypatch.delenv("RA_BROWSER_STRICT_DNS", raising=False)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:8888")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:8888")

    captured_launch_kwargs: list[dict] = []
    captured_guard = []

    class _FakePage:
        def is_closed(self) -> bool:
            return False

    class _FakeContext:
        async def route(self, _pat, handler):
            captured_guard.append(handler)

        async def new_page(self):
            return _FakePage()

        async def close(self):
            return None

    class _FakeBrowser:
        async def new_context(self, **_kw):
            return _FakeContext()

        async def close(self):
            return None

    class _FakePwInstance:
        class _Chromium:
            async def launch(self, **kw):
                captured_launch_kwargs.append(kw)
                return _FakeBrowser()

        chromium = _Chromium()

        async def stop(self):
            return None

    class _FakeStarter:
        async def start(self):
            return _FakePwInstance()

    fake_mod = types.ModuleType("playwright.async_api")
    fake_mod.async_playwright = lambda: _FakeStarter()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.async_api", fake_mod)

    browser = BrowserAutomation(tmp_path)
    await browser._ensure_page()
    try:
        assert captured_launch_kwargs
        launch_kw = captured_launch_kwargs[0]
        assert "--no-proxy-server" in launch_kw.get("args", [])
        assert "HTTP_PROXY" not in launch_kw.get("env", {})
        assert "HTTPS_PROXY" not in launch_kw.get("env", {})

        # Verify async route guard blocks DNS resolving to private IP
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))],
        )
        actions: list[str] = []

        class _FakeRoute:
            request = type("Req", (), {"url": "https://rebind.evil.test/secret"})()

            async def continue_(self):
                actions.append("continue")

            async def abort(self, reason=""):
                actions.append(f"abort:{reason}")

        await captured_guard[0](_FakeRoute())
        assert actions == ["abort:blockedbyclient"]
    finally:
        await browser.close()
