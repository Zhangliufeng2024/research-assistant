"""Security hardening regression tests for FIX-03 (DD-02 & DD-06)."""

from __future__ import annotations

import io
import socket
import zipfile
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from research_assistant.config import app_config_env_path  # noqa: E402
from research_assistant.runtime.platform_store import PlatformStore  # noqa: E402
from research_assistant.tools.bash import _is_python_invocation, _segments  # noqa: E402
from research_assistant.tools.browser_automation import _validate_url  # noqa: E402
from research_assistant.tools.permissions import PermissionPolicy  # noqa: E402
from research_assistant.web import routes as routes_mod  # noqa: E402
from research_assistant.web.app import TokenInjectingStatic, generate_api_token  # noqa: E402
from research_assistant.web.routes import (  # noqa: E402
    _build_project_export_bytes,
    _execute_project_import,
)
from research_assistant.web.settings import EXTENDED_KEYS  # noqa: E402
from research_assistant.web.settings import router as settings_router  # noqa: E402

FULL_KEY = "sk-abcdefghijklmnop1234"


# ---------------------------------------------------------------------------
# 1. web/settings.py: partial payload preservation, SSRF & key-leak guard
# ---------------------------------------------------------------------------


class TestSettingsPartialSaveAndSsrf:
    @pytest.fixture(autouse=True)
    def _isolated_env(self, isolated_appdata, monkeypatch):
        for key in (
            "LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL", "LLM_PROVIDER",
            "PARALLEL_API_KEY", "IMAGE_API_KEY", *EXTENDED_KEYS,
        ):
            monkeypatch.delenv(key, raising=False)

    def _client(self, tmp_path: Path) -> TestClient:
        app = FastAPI()
        app.include_router(settings_router, prefix="/api")
        app.state.cwd = tmp_path
        app.state.env_file = app_config_env_path()
        return TestClient(app)

    def test_partial_payload_preserves_existing_llm_fields(self, tmp_path: Path):
        c = self._client(tmp_path)
        r1 = c.post(
            "/api/settings",
            json={
                "llm_api_key": FULL_KEY,
                "llm_base_url": "https://api.deepseek.com",
                "llm_model": "deepseek-chat",
                "llm_provider": "openai",
            },
        )
        assert r1.status_code == 200

        # Partial payload omitting llm_base_url, llm_model, llm_provider
        r2 = c.post("/api/settings", json={"ra_max_turns": 25})
        assert r2.status_code == 200

        got = c.get("/api/settings").json()
        assert got["configured"] is True
        assert got["llm_base_url"] == "https://api.deepseek.com"
        assert got["llm_model"] == "deepseek-chat"
        assert got["llm_provider"] == "openai"
        assert got["ra_max_turns"] == 25

        # Explicit empty string clears the field
        r3 = c.post("/api/settings", json={"llm_base_url": ""})
        assert r3.status_code == 200
        assert c.get("/api/settings").json()["llm_base_url"] == ""
        assert c.get("/api/settings").json()["llm_model"] == "deepseek-chat"

    @pytest.mark.parametrize(
        "bad_url",
        [
            "file:///etc/passwd",
            "ftp://api.example.com/v1",
            "javascript:alert(1)",
            "https://user:secret@api.example.com/v1",
            "http://token@api.example.com/v1",
            "http://169.254.169.254/latest/meta-data/",
            "http://169.254.10.20/v1",
            "http://2852039166/latest/meta-data/",
            "http://0xa9fea9fe/latest/meta-data/",
            "http://[fe80::1]/v1",
            "http://[fd00:ec2::254]/latest/meta-data/",
            "http://[::ffff:169.254.169.254]/v1",
        ],
    )
    def test_test_settings_rejects_bad_scheme_credentials_and_metadata_ips(
        self, tmp_path: Path, bad_url: str,
    ):
        r = self._client(tmp_path).post(
            "/api/settings/test",
            json={
                "llm_api_key": FULL_KEY,
                "llm_base_url": bad_url,
                "llm_model": "gpt-4o",
            },
        )
        assert r.status_code == 400

    @pytest.mark.parametrize("resolved_ip", ["169.254.169.254", "fe80::1", "fd00:ec2::254"])
    def test_test_settings_blocks_dns_rebinding_to_metadata_ips(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, resolved_ip: str,
    ):
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (resolved_ip, port))],
        )
        r = self._client(tmp_path).post(
            "/api/settings/test",
            json={
                "llm_api_key": FULL_KEY,
                "llm_base_url": "https://rebind.evil.test/v1",
                "llm_model": "gpt-4o",
            },
        )
        assert r.status_code == 400

    def test_test_settings_does_not_leak_persisted_key_to_different_base_url(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ):
        calls: list[dict] = []

        class FakeClient:
            def __init__(self, **kw):
                calls.append(kw)

            async def chat(self, *a, **kw):
                from research_assistant.llm.base import LLMResponse

                return LLMResponse(content="正常")

            async def close(self):
                pass

        monkeypatch.setattr(
            "research_assistant.llm.factory.create_llm_client",
            lambda **kw: FakeClient(**kw),
        )
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
        )

        c = self._client(tmp_path)
        c.post(
            "/api/settings",
            json={
                "llm_api_key": FULL_KEY,
                "llm_base_url": "https://api.deepseek.com",
                "llm_model": "deepseek-chat",
                "llm_provider": "openai",
            },
        )

        # Different base URL without explicit api_key -> MUST be 400 and never create client
        r_diff = c.post(
            "/api/settings/test",
            json={
                "llm_api_key": "",
                "llm_base_url": "https://attacker.example.com/v1",
                "llm_model": "deepseek-chat",
            },
        )
        assert r_diff.status_code == 400
        assert calls == []

        # Matching persisted base URL without api_key -> falls back to persisted key
        r_same = c.post(
            "/api/settings/test",
            json={
                "llm_api_key": "",
                "llm_base_url": "https://api.deepseek.com",
                "llm_model": "deepseek-chat",
            },
        )
        assert r_same.status_code == 200
        assert calls[-1]["api_key"] == FULL_KEY

        # Explicit api_key with different base URL -> uses explicit key, not persisted key
        r_explicit = c.post(
            "/api/settings/test",
            json={
                "llm_api_key": "sk-explicit-override-key",
                "llm_base_url": "http://127.0.0.1:11434/v1",
                "llm_model": "llama3",
            },
        )
        assert r_explicit.status_code == 200
        assert calls[-1]["api_key"] == "sk-explicit-override-key"


# ---------------------------------------------------------------------------
# 2. web/app.py: TokenInjectingStatic security headers & env opt-out
# ---------------------------------------------------------------------------


class TestTokenInjectingStaticSecurity:
    def _app_with_static(self, tmp_path: Path, token: str) -> FastAPI:
        (tmp_path / "index.html").write_text(
            "<html><head></head><body>ok</body></html>", encoding="utf-8",
        )
        app = FastAPI()
        app.state.api_token = token
        static = StaticFiles(directory=str(tmp_path), html=True)
        app.mount("/", TokenInjectingStatic(static, tmp_path / "index.html"))
        return app

    def test_security_headers_and_default_injection(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("RA_DISABLE_HTML_TOKEN_INJECTION", raising=False)
        token = generate_api_token()
        with TestClient(self._app_with_static(tmp_path, token)) as client:
            for path in ("/", "/index.html"):
                resp = client.get(path)
                assert resp.status_code == 200
                assert resp.headers.get("x-frame-options") == "DENY"
                assert resp.headers.get("content-security-policy") == "frame-ancestors 'none'"
                assert resp.headers.get("referrer-policy") == "no-referrer"
                assert resp.headers.get("cache-control") == "no-store"
                assert f'window.__RA_API_TOKEN__="{token}"' in resp.text

    def test_disable_html_token_injection_env(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("RA_DISABLE_HTML_TOKEN_INJECTION", "1")
        token = generate_api_token()
        with TestClient(self._app_with_static(tmp_path, token)) as client:
            resp = client.get("/")
        assert resp.status_code == 200
        assert "__RA_API_TOKEN__" not in resp.text
        assert token not in resp.text
        assert resp.headers.get("x-frame-options") == "DENY"
        assert resp.headers.get("content-security-policy") == "frame-ancestors 'none'"
        assert resp.headers.get("referrer-policy") == "no-referrer"


# ---------------------------------------------------------------------------
# 3. web/routes.py: ZIP bomb metadata cap & junction/resolved export checks
# ---------------------------------------------------------------------------


class TestProjectImportExportHardening:
    def _make_zip_file(self, path: Path, entries: dict[str, bytes]) -> Path:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in entries.items():
                zf.writestr(name, data)
        return path

    @pytest.mark.parametrize("meta_name", ["research_manifest.json", "sources.json"])
    def test_import_rejects_oversized_metadata_entry_before_mutation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, meta_name: str,
    ):
        monkeypatch.setattr(routes_mod, "MAX_IMPORT_METADATA_BYTES", 64)
        ws = tmp_path / "ws"
        ws.mkdir()
        store = PlatformStore(ws / ".ra" / "platform.sqlite3")
        project = store.ensure_project(ws)

        pkg = self._make_zip_file(
            tmp_path / "bomb.zip",
            {
                meta_name: b'{"data": "' + b"A" * 128 + b'"}',
                "workspace/hello.txt": b"should-not-be-written",
            },
        )
        with pytest.raises(fastapi.HTTPException) as exc_info:
            _execute_project_import(
                pkg,
                root=ws,
                conflict="overwrite",
                platform_store=store,
                project_id=project["id"],
                source_store=None,
            )
        assert exc_info.value.status_code == 413
        assert not (ws / "hello.txt").exists()

    @pytest.mark.parametrize("meta_name", ["research_manifest.json", "sources.json"])
    def test_import_rejects_spoofed_zipinfo_size_via_bounded_stream(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, meta_name: str,
    ):
        monkeypatch.setattr(routes_mod, "MAX_IMPORT_METADATA_BYTES", 64)
        ws = tmp_path / "ws"
        ws.mkdir()
        store = PlatformStore(ws / ".ra" / "platform.sqlite3")
        project = store.ensure_project(ws)

        pkg = self._make_zip_file(
            tmp_path / "spoof.zip",
            {
                meta_name: b'{"data": "ok"}',
                "workspace/hello.txt": b"should-not-be-written",
            },
        )
        real_open = zipfile.ZipFile.open

        class _BombStream(io.BytesIO):
            def __init__(self, payload: bytes) -> None:
                super().__init__(payload)

        def spoofed_open(self_zf, name_or_info, mode="r", *args, **kwargs):
            name = name_or_info.filename if isinstance(name_or_info, zipfile.ZipInfo) else name_or_info
            if name == meta_name and mode == "r":
                return _BombStream(b"X" * 200)
            return real_open(self_zf, name_or_info, mode, *args, **kwargs)

        monkeypatch.setattr(zipfile.ZipFile, "open", spoofed_open)
        with pytest.raises(fastapi.HTTPException) as exc_info:
            _execute_project_import(
                pkg,
                root=ws,
                conflict="overwrite",
                platform_store=store,
                project_id=project["id"],
                source_store=None,
            )
        assert exc_info.value.status_code == 413
        assert not (ws / "hello.txt").exists()

    def test_export_skips_junctions_and_checks_resolved_relative_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ):
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "public.md").write_text("ok", encoding="utf-8")
        (ws / "junc_file.txt").write_text("secret-junction", encoding="utf-8")
        (ws / ".ra").mkdir()
        (ws / ".ra" / "secret.db").write_bytes(b"db-secret")
        (ws / "alias_to_ra.txt").write_text("placeholder", encoding="utf-8")

        orig_is_junction = getattr(Path, "is_junction", None)

        def fake_is_junction(self_path: Path) -> bool:
            if self_path.name == "junc_file.txt":
                return True
            return orig_is_junction(self_path) if orig_is_junction else False

        monkeypatch.setattr(Path, "is_junction", fake_is_junction, raising=False)

        orig_safe_resolve = routes_mod.safe_resolve

        def fake_safe_resolve(p: Path, root: Path) -> Path:
            if p.name == "alias_to_ra.txt":
                return (ws / ".ra" / "secret.db").resolve()
            return orig_safe_resolve(p, root)

        monkeypatch.setattr(routes_mod, "safe_resolve", fake_safe_resolve)

        data = _build_project_export_bytes(ws, {"project": {"name": "demo"}}, [])
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = set(zf.namelist())
        assert "workspace/public.md" in names
        assert "workspace/junc_file.txt" not in names
        assert "workspace/alias_to_ra.txt" not in names
        assert "workspace/.ra/secret.db" not in names


# ---------------------------------------------------------------------------
# 4. tools/permissions.py: single & and \r segment splitting
# ---------------------------------------------------------------------------


class TestPermissionsSegmentSplit:
    @pytest.mark.parametrize(
        "cmd",
        [
            "echo ok & rm -r -f /",
            "echo ok & rm --recursive --force /etc",
            "echo ok\rrm -r -f /",
            "echo ok\r\nrm -r -f /home/alice",
        ],
    )
    def test_single_ampersand_and_cr_split_catches_dangerous_rm(self, cmd: str):
        verdict = PermissionPolicy().check("bash", {"command": cmd})
        assert not verdict.allowed, f"Expected denial for: {cmd!r}"

    def test_single_ampersand_allows_safe_workspace_rm(self):
        assert PermissionPolicy().check("bash", {"command": "echo ok & rm -rf ./build"}).allowed


# ---------------------------------------------------------------------------
# 5. tools/bash.py: python invocation guard hardening
# ---------------------------------------------------------------------------


class TestBashPythonInvocationHardening:
    @pytest.mark.parametrize(
        "cmd",
        [
            "$(python a.py)",
            "$(python3)",
            "(python -V)",
            "`python -V`",
            "$(cd sub && python)",
            "echo $(python -V)",
            'echo "$(python -V)"',
            'py""thon a.py',
            "py''thon a.py",
            "py^thon a.py",
            "p^y^t^h^o^n -V",
            r"C:\Py^thon\py""thon.exe a.py",
            "$(py^thon)",
            'bash -c "env python a.py"',
            'sh -eu -c "FOO=1 pip install requests"',
            'cmd /d /c "py^thon a.py"',
            'pwsh -NoProfile -ExecutionPolicy Bypass -Command "py""thon a.py"',
            'bash -c "sh -c \'pip list\'"',
            r"find . -name '*.py' -exec python {} \;",
            "find . -execdir python3 {} +",
            r'find . -exec bash -c "pip install foo" \;',
            r"find . -exec echo {} \; -exec python {} \;",
        ],
    )
    def test_obfuscated_and_nested_python_invocations_detected(self, cmd: str):
        assert any(_is_python_invocation(seg) for seg in _segments(cmd)), f"Missed: {cmd}"

    @pytest.mark.parametrize(
        "cmd",
        [
            "find . -name python -print",
            r"find . -exec echo python {} \;",
            'bash -c "echo hello"',
            'sh -c "grep python notes.txt"',
            'pwsh -Command "Get-ChildItem"',
            "ip""ython --version",
            "echo 'learn python today'",
        ],
    )
    def test_benign_commands_not_false_positived(self, cmd: str):
        assert not any(_is_python_invocation(seg) for seg in _segments(cmd)), f"False positive: {cmd}"


# ---------------------------------------------------------------------------
# 6. tools/browser_automation.py: fail-closed DNS resolution by default
# ---------------------------------------------------------------------------


class TestBrowserStrictDnsDefault:
    def test_dns_failure_fails_closed_by_default(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("RA_BROWSER_ALLOW_PRIVATE", raising=False)
        monkeypatch.delenv("RA_BROWSER_STRICT_DNS", raising=False)

        def failing_getaddrinfo(*_a, **_kw):
            raise OSError("DNS lookup failed")

        monkeypatch.setattr(socket, "getaddrinfo", failing_getaddrinfo)
        with pytest.raises(ValueError, match="无法解析"):
            _validate_url("https://unresolvable.invalid/page")

    @pytest.mark.parametrize("opt_out", ["0", "false", "no", "FALSE"])
    def test_dns_failure_fails_open_only_when_explicitly_disabled(
        self, monkeypatch: pytest.MonkeyPatch, opt_out: str,
    ):
        monkeypatch.delenv("RA_BROWSER_ALLOW_PRIVATE", raising=False)
        monkeypatch.setenv("RA_BROWSER_STRICT_DNS", opt_out)

        def failing_getaddrinfo(*_a, **_kw):
            raise OSError("DNS lookup failed")

        monkeypatch.setattr(socket, "getaddrinfo", failing_getaddrinfo)
        assert _validate_url("https://unresolvable.invalid/page") == "https://unresolvable.invalid/page"
