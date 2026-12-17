"""P0-1 回归：设置接口不得把已保存的自定义网关 Key 发往官方默认端点。

场景：用户已保存自定义网关 ``LLM_BASE_URL`` 与 ``LLM_API_KEY``，随后在表单中
清空 Base URL 与 Key（仅保留相同 provider）再点击「拉取模型」或「测试连接」。
修复前 ``/api/settings/models`` 与 ``/api/settings/test`` 会在空 Base URL 时沿用
已保存 Key，却按 ``https://api.openai.com/v1`` / ``https://api.anthropic.com``
请求，导致自定义网关密钥泄露到第三方官方端点。
"""

from __future__ import annotations

import socket

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from research_assistant.config import app_config_env_path  # noqa: E402
from research_assistant.web.settings import EXTENDED_KEYS  # noqa: E402
from research_assistant.web.settings import router as settings_router  # noqa: E402

GATEWAY_BASE = "https://my-gateway.example/v1"
GATEWAY_KEY = "{{API_KEY_ky6w4g0b}}"

_TOUCHED_ENV = (
    "LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL", "LLM_PROVIDER",
    "PARALLEL_API_KEY", "IMAGE_API_KEY",
) + tuple(EXTENDED_KEYS)


@pytest.fixture(autouse=True)
def _clean_environ(monkeypatch):
    for key in _TOUCHED_ENV:
        monkeypatch.delenv(key, raising=False)


def _app(tmp_path) -> TestClient:
    app = FastAPI()
    app.include_router(settings_router, prefix="/api")
    app.state.cwd = tmp_path
    app.state.env_file = app_config_env_path()
    return TestClient(app)


def _patch_dns(monkeypatch) -> None:
    """避免测试依赖真实 DNS 解析。"""
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *a, **kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", int(port or 443)))
        ],
    )


def _save_gateway(client: TestClient, *, provider: str) -> None:
    r = client.post(
        "/api/settings",
        json={
            "llm_api_key": GATEWAY_KEY,
            "llm_base_url": GATEWAY_BASE,
            "llm_model": "gateway-model",
            "llm_provider": provider,
        },
    )
    assert r.status_code == 200, r.text


class _FakeModelsResponse:
    status_code = 200
    text = ""

    def json(self):
        return {"data": [{"id": "gateway-model"}]}


class _RecordingAsyncClient:
    calls: list[tuple[str, dict]] = []

    def __init__(self, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, headers=None):
        type(self).calls.append((url, dict(headers or {})))
        return _FakeModelsResponse()


class TestModelsEndpointUsesPersistedGateway:
    @pytest.mark.parametrize(
        ("provider", "expected_header"),
        [
            ("openai", "Authorization"),
            ("anthropic", "x-api-key"),
        ],
    )
    def test_empty_base_url_and_key_reuse_persisted_gateway(
        self, tmp_path, monkeypatch, provider, expected_header,
    ):
        import httpx

        _patch_dns(monkeypatch)
        _RecordingAsyncClient.calls = []
        monkeypatch.setattr(httpx, "AsyncClient", _RecordingAsyncClient)

        client = _app(tmp_path)
        _save_gateway(client, provider=provider)

        r = client.post(
            "/api/settings/models",
            json={
                "llm_base_url": "",
                "llm_api_key": "",
                "llm_provider": provider,
                "target": "llm",
            },
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["ok"] is True
        assert body["models"] == ["gateway-model"]

        assert _RecordingAsyncClient.calls, "应至少发起一次 /models 请求"
        for url, headers in _RecordingAsyncClient.calls:
            assert url.startswith(GATEWAY_BASE), url
            assert "api.openai.com" not in url
            assert "api.anthropic.com" not in url
            assert headers.get(expected_header) in (f"Bearer {GATEWAY_KEY}", GATEWAY_KEY)

    def test_provider_changed_without_key_rejected(self, tmp_path, monkeypatch):
        import httpx

        _patch_dns(monkeypatch)
        _RecordingAsyncClient.calls = []
        monkeypatch.setattr(httpx, "AsyncClient", _RecordingAsyncClient)

        client = _app(tmp_path)
        _save_gateway(client, provider="openai")

        r = client.post(
            "/api/settings/models",
            json={
                "llm_base_url": "",
                "llm_api_key": "",
                "llm_provider": "anthropic",
                "target": "llm",
            },
        )
        assert r.status_code in (400, 422), r.text
        assert _RecordingAsyncClient.calls == []

    def test_persisted_empty_base_url_without_explicit_key_rejected(
        self, tmp_path, monkeypatch,
    ):
        import httpx

        _patch_dns(monkeypatch)
        _RecordingAsyncClient.calls = []
        monkeypatch.setattr(httpx, "AsyncClient", _RecordingAsyncClient)

        client = _app(tmp_path)
        r_save = client.post(
            "/api/settings",
            json={
                "llm_api_key": GATEWAY_KEY,
                "llm_base_url": "",
                "llm_model": "gateway-model",
                "llm_provider": "openai",
            },
        )
        assert r_save.status_code == 200, r_save.text

        r = client.post(
            "/api/settings/models",
            json={
                "llm_base_url": "",
                "llm_api_key": "",
                "llm_provider": "openai",
                "target": "llm",
            },
        )
        assert r.status_code in (400, 422), r.text
        assert _RecordingAsyncClient.calls == []

    def test_provider_changed_with_explicit_key_allowed(self, tmp_path, monkeypatch):
        import httpx

        _patch_dns(monkeypatch)
        _RecordingAsyncClient.calls = []
        monkeypatch.setattr(httpx, "AsyncClient", _RecordingAsyncClient)

        client = _app(tmp_path)
        _save_gateway(client, provider="openai")

        r = client.post(
            "/api/settings/models",
            json={
                "llm_base_url": "",
                "llm_api_key": "sk-explicit-new-provider-key",
                "llm_provider": "anthropic",
                "target": "llm",
            },
        )
        assert r.status_code == 200, r.text
        assert _RecordingAsyncClient.calls
        url, headers = _RecordingAsyncClient.calls[0]
        assert url.startswith("https://api.anthropic.com")
        assert headers.get("x-api-key") == "sk-explicit-new-provider-key"


class TestTestEndpointUsesPersistedGateway:
    @pytest.fixture()
    def captured_factory(self, monkeypatch):
        calls: list[dict] = []

        class FakeClient:
            def __init__(self, **kw):
                calls.append(kw)

            async def chat(self, messages, **kwargs):
                from research_assistant.llm.base import LLMResponse

                return LLMResponse(content="正常")

            async def close(self):
                pass

        monkeypatch.setattr(
            "research_assistant.llm.factory.create_llm_client",
            lambda **kw: FakeClient(**kw),
        )
        return calls

    def test_empty_base_url_and_key_reuse_persisted_gateway(
        self, tmp_path, monkeypatch, captured_factory,
    ):
        _patch_dns(monkeypatch)
        client = _app(tmp_path)
        _save_gateway(client, provider="openai")

        r = client.post(
            "/api/settings/test",
            json={
                "llm_base_url": "",
                "llm_api_key": "",
                "llm_provider": "openai",
                "llm_model": "gateway-model",
            },
        )
        assert r.status_code == 200, r.text
        assert r.json()["ok"] is True
        assert captured_factory, "应创建一次 LLM client"
        kw = captured_factory[-1]
        assert kw["base_url"] == GATEWAY_BASE
        assert kw["api_key"] == GATEWAY_KEY

    def test_provider_changed_without_key_rejected(
        self, tmp_path, monkeypatch, captured_factory,
    ):
        _patch_dns(monkeypatch)
        client = _app(tmp_path)
        _save_gateway(client, provider="openai")

        r = client.post(
            "/api/settings/test",
            json={
                "llm_base_url": "",
                "llm_api_key": "",
                "llm_provider": "anthropic",
                "llm_model": "claude-sonnet-4-6",
            },
        )
        assert r.status_code in (400, 422), r.text
        assert captured_factory == []

    def test_persisted_empty_base_url_without_explicit_key_rejected(
        self, tmp_path, monkeypatch, captured_factory,
    ):
        _patch_dns(monkeypatch)
        client = _app(tmp_path)
        r_save = client.post(
            "/api/settings",
            json={
                "llm_api_key": GATEWAY_KEY,
                "llm_base_url": "",
                "llm_model": "gateway-model",
                "llm_provider": "openai",
            },
        )
        assert r_save.status_code == 200, r_save.text

        r = client.post(
            "/api/settings/test",
            json={
                "llm_base_url": "",
                "llm_api_key": "",
                "llm_provider": "openai",
                "llm_model": "gateway-model",
            },
        )
        assert r.status_code in (400, 422), r.text
        assert captured_factory == []
