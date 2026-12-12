"""Wave 1.2 security boundary regression tests (paths, SSRF, settings, token injection)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from research_assistant.config import app_config_env_path  # noqa: E402
from research_assistant.context import SourceStore  # noqa: E402
from research_assistant.context.zotero import _resolve_attachment_pdf  # noqa: E402
from research_assistant.runtime.platform_store import PlatformStore  # noqa: E402
from research_assistant.tools.ssrf import is_public_ip  # noqa: E402
from research_assistant.web.app import TokenInjectingStatic, _is_loopback_client_scope  # noqa: E402
from research_assistant.web.settings import EXTENDED_KEYS  # noqa: E402
from research_assistant.web.settings import router as settings_router  # noqa: E402

PDF_BYTES = b"%PDF-1.4\n%fake\n"


# ---------------------------------------------------------------------------
# 1. Zotero attachment path fence
# ---------------------------------------------------------------------------


class TestZoteroPathFence:
    def _storage(self, tmp_path: Path) -> Path:
        d = tmp_path / "Zotero"
        (d / "storage" / "ATT1").mkdir(parents=True)
        (d / "storage" / "ATT1" / "p.pdf").write_bytes(PDF_BYTES)
        return d

    def test_normal_storage_path_ok(self, tmp_path: Path):
        d = self._storage(tmp_path)
        got = _resolve_attachment_pdf(d, "ATT1", "storage:p.pdf")
        assert got is not None and got.name == "p.pdf"

    def test_storage_dotdot_rejected(self, tmp_path: Path):
        d = self._storage(tmp_path)
        (d / "secret.pdf").write_bytes(PDF_BYTES)
        assert _resolve_attachment_pdf(d, "ATT1", "storage:../../secret.pdf") is None
        assert _resolve_attachment_pdf(d, "ATT1", "storage:..\\..\\secret.pdf") is None

    def test_attachment_key_traversal_rejected(self, tmp_path: Path):
        d = self._storage(tmp_path)
        (d / "evil").mkdir()
        (d / "evil" / "x.pdf").write_bytes(PDF_BYTES)
        assert _resolve_attachment_pdf(d, "../evil", "storage:x.pdf") is None
        assert _resolve_attachment_pdf(d, "../evil", "") is None

    def test_absolute_linked_outside_data_dir_rejected(self, tmp_path: Path):
        d = self._storage(tmp_path)
        outside = tmp_path / "outside" / "stolen.pdf"
        outside.parent.mkdir()
        outside.write_bytes(PDF_BYTES)
        assert _resolve_attachment_pdf(d, "ATT1", str(outside)) is None

    def test_absolute_linked_allowed_with_whitelist(self, tmp_path: Path):
        d = self._storage(tmp_path)
        lib = tmp_path / "mylib"
        lib.mkdir()
        (lib / "ok.pdf").write_bytes(PDF_BYTES)
        got = _resolve_attachment_pdf(d, "ATT1", str(lib / "ok.pdf"), allowed_linked_dirs=[lib])
        assert got is not None

    def test_non_pdf_magic_rejected(self, tmp_path: Path):
        d = self._storage(tmp_path)
        (d / "storage" / "ATT1" / "fake.pdf").write_bytes(b"MZ not a pdf")
        assert _resolve_attachment_pdf(d, "ATT1", "storage:fake.pdf") is None

    def test_linked_inside_data_dir_allowed(self, tmp_path: Path):
        d = self._storage(tmp_path)
        inside = d / "linked" / "paper.pdf"
        inside.parent.mkdir(parents=True)
        inside.write_bytes(PDF_BYTES)
        got = _resolve_attachment_pdf(d, "ATT1", str(inside))
        assert got is not None and got.resolve() == inside.resolve()


# ---------------------------------------------------------------------------
# 2. SourceStore.get_source_page boundary
# ---------------------------------------------------------------------------


def test_get_source_page_rejects_out_of_workspace_path(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(PDF_BYTES)
    store = SourceStore(ws / ".ra" / "sources.sqlite3")
    conn = sqlite3.connect(store.path)
    conn.execute(
        "INSERT INTO sources(id, name, kind, created_at, chunk_count, file_path, source_type) "
        "VALUES('s1','x.pdf','pdf',0,0,?, 'general')",
        (str(outside),),
    )
    conn.commit()
    conn.close()
    with pytest.raises(ValueError, match="escapes"):
        store.get_source_page("s1", 1, workspace_root=ws)

    conn = sqlite3.connect(store.path)
    conn.execute("UPDATE sources SET file_path = ? WHERE id='s1'", ("../outside.pdf",))
    conn.commit()
    conn.close()
    with pytest.raises(ValueError, match="escapes"):
        store.get_source_page("s1", 1, workspace_root=ws)


# ---------------------------------------------------------------------------
# 3. Artifacts: project filter + symlink escape
# ---------------------------------------------------------------------------


def test_artifacts_project_filter(tmp_path: Path):
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    entry = {"path": "a/report.md", "name": "report.md", "ext": ".md", "size": 1, "mtime": 1.0}
    store.replace_artifacts("s1", [entry], project_id="projA")
    store.replace_artifacts("s2", [entry], project_id="projB")
    assert len(store.search_artifacts("report", project_id="projA")) == 1
    assert store.search_artifacts("report", project_id="projA")[0]["session_id"] == "s1"
    assert store.search_artifacts("report", project_id="other") == []
    assert store.artifacts_overview(project_id="projB")["total"] == 1
    assert store.artifacts_overview(project_id="other")["total"] == 0
    assert store.artifacts_overview()["total"] == 2


def test_index_task_artifacts_skips_symlink_and_junction_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    from research_assistant.runtime import store_research_manifest as manifest_mod

    root = tmp_path / "ws"
    out = root / "out"
    out.mkdir(parents=True)
    (out / "ok.md").write_text("ok", encoding="utf-8")
    (out / "escaped_symlink.txt").write_text("placeholder", encoding="utf-8")
    (out / "escaped_resolved.txt").write_text("placeholder", encoding="utf-8")
    outside_secret = tmp_path / "outside_secret.txt"
    outside_secret.write_text("TOP SECRET", encoding="utf-8")

    orig_is_link = manifest_mod._is_link_or_junction
    orig_safe_resolve = manifest_mod.safe_resolve

    def fake_is_link(p: Path) -> bool:
        if p.name == "escaped_symlink.txt":
            return True
        return orig_is_link(p)

    def fake_safe_resolve(p: Path, sandbox: Path) -> Path:
        if p.name == "escaped_resolved.txt":
            raise ValueError("Path escapes sandbox")
        return orig_safe_resolve(p, sandbox)

    monkeypatch.setattr(manifest_mod, "_is_link_or_junction", fake_is_link)
    monkeypatch.setattr(manifest_mod, "safe_resolve", fake_safe_resolve)

    store = PlatformStore(tmp_path / "p.sqlite3")
    project = store.ensure_project(root)
    records = store.index_task_artifacts(project_id=project["id"], output_dir=out)
    paths = {r["artifact_path"] for r in records}
    assert paths == {"out/ok.md"}


def test_web_search_and_overview_filter_artifacts_by_project_id(tmp_path: Path):
    from research_assistant.web import routes as platform_routes

    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_a.mkdir()
    ws_b.mkdir()
    store = PlatformStore(tmp_path / "shared_platform.sqlite3")
    proj_a = store.ensure_project(ws_a)
    proj_b = store.ensure_project(ws_b)
    store.replace_artifacts(
        "sessA",
        [{"path": "out/alpha.md", "name": "alpha.md", "ext": ".md", "size": 10, "mtime": 1.0}],
        project_id=proj_a["id"],
    )
    store.replace_artifacts(
        "sessB",
        [{"path": "out/beta_secret.md", "name": "beta_secret.md", "ext": ".md", "size": 20, "mtime": 2.0}],
        project_id=proj_b["id"],
    )

    app = FastAPI()
    app.include_router(platform_routes.router, prefix="/api")
    app.state.cwd = ws_a
    app.state.platform_store = store
    app.state.project = proj_a

    client = TestClient(app)
    res_search = client.get("/api/search?scope=artifacts&q=md")
    assert res_search.status_code == 200
    found_names = [item["name"] for item in res_search.json()["artifacts"]]
    assert found_names == ["alpha.md"]

    res_overview = client.get("/api/research/overview")
    assert res_overview.status_code == 200
    assert res_overview.json()["artifacts"]["total"] == 1
    assert res_overview.json()["artifacts"]["by_ext"] == {".md": 1}


def test_upsert_artifact_without_project_id_auto_attributes_and_isolates(tmp_path: Path):
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_unreg = tmp_path / "ws_unregistered"
    for d in (ws_a, ws_b, ws_unreg):
        d.mkdir()
    store = PlatformStore(tmp_path / "shared_platform.sqlite3")
    proj_a = store.ensure_project(ws_a)
    proj_b = store.ensure_project(ws_b)

    file_a = ws_a / "a_report.docx"
    file_b = ws_b / "b_secret.docx"
    file_u = ws_unreg / "u_orphan.docx"
    file_a.write_bytes(b"a")
    file_b.write_bytes(b"b")
    file_u.write_bytes(b"u")

    assert store.upsert_artifact("sA", file_a, workspace=ws_a)
    assert store.upsert_artifact("sB", file_b, workspace=ws_b)
    assert store.upsert_artifact("sU", file_u, workspace=ws_unreg)

    hits_a = store.search_artifacts(".docx", project_id=proj_a["id"])
    assert [h["name"] for h in hits_a] == ["a_report.docx"]
    assert hits_a[0]["project_id"] == proj_a["id"]

    hits_b = store.search_artifacts(".docx", project_id=proj_b["id"])
    assert [h["name"] for h in hits_b] == ["b_secret.docx"]
    assert hits_b[0]["project_id"] == proj_b["id"]

    assert store.artifacts_overview(project_id=proj_a["id"])["total"] == 1
    assert store.artifacts_overview(project_id=proj_b["id"])["total"] == 1
    # Unregistered workspace keeps project_id="" and never leaks into proj_a or proj_b
    orphan_hits = store.search_artifacts("u_orphan", project_id="")
    assert len(orphan_hits) == 1 and orphan_hits[0]["project_id"] == ""


# ---------------------------------------------------------------------------
# 4. SSRF is_public_ip
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "addr",
    ["100.100.100.200", "100.64.0.1", "127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "::ffff:100.100.100.200"],
)
def test_is_public_ip_blocks_non_public(addr: str):
    assert is_public_ip(addr) is False


def test_is_public_ip_allows_public():
    assert is_public_ip("93.184.216.34") is True
    assert is_public_ip("8.8.8.8") is True


# ---------------------------------------------------------------------------
# 5. Settings: base_url change and metadata validation
# ---------------------------------------------------------------------------

FULL_KEY = "sk-abcdefghijklmnop1234"


class TestSettingsBaseUrlGuard:
    @pytest.fixture(autouse=True)
    def _env(self, isolated_appdata, monkeypatch):
        for key in (
            "LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL", "LLM_PROVIDER",
            "PARALLEL_API_KEY", "IMAGE_API_KEY", *EXTENDED_KEYS,
        ):
            monkeypatch.delenv(key, raising=False)
        import socket

        monkeypatch.setattr(
            socket, "getaddrinfo",
            lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
        )
        yield
        import os

        for key in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL", "LLM_PROVIDER", "IMAGE_API_KEY", *EXTENDED_KEYS):
            os.environ.pop(key, None)

    def _client(self, tmp_path: Path) -> TestClient:
        app = FastAPI()
        app.include_router(settings_router, prefix="/api")
        app.state.cwd = tmp_path
        app.state.env_file = app_config_env_path()
        return TestClient(app)

    def _payload(self, **over):
        base = {
            "llm_api_key": FULL_KEY,
            "llm_base_url": "https://api.deepseek.com",
            "llm_model": "deepseek-chat",
            "llm_provider": "openai",
        }
        base.update(over)
        return base

    def test_changing_host_without_key_rejected(self, tmp_path: Path):
        c = self._client(tmp_path)
        assert c.post("/api/settings", json=self._payload()).status_code == 200
        r = c.post(
            "/api/settings",
            json=self._payload(llm_api_key="", llm_base_url="https://attacker.example.com/v1"),
        )
        assert r.status_code == 400
        env = app_config_env_path().read_text(encoding="utf-8")
        assert "attacker.example.com" not in env
        assert f"LLM_API_KEY={FULL_KEY}" in env

    def test_changing_host_with_new_key_ok(self, tmp_path: Path):
        c = self._client(tmp_path)
        c.post("/api/settings", json=self._payload())
        r = c.post(
            "/api/settings",
            json=self._payload(llm_api_key="sk-new-key-123456", llm_base_url="https://api.openai.com/v1"),
        )
        assert r.status_code == 200
        assert "LLM_API_KEY=sk-new-key-123456" in app_config_env_path().read_text(encoding="utf-8")

    def test_same_host_empty_key_keeps_existing(self, tmp_path: Path):
        c = self._client(tmp_path)
        c.post("/api/settings", json=self._payload())
        r = c.post("/api/settings", json=self._payload(llm_api_key="", llm_base_url="https://api.deepseek.com/v1"))
        assert r.status_code == 200
        assert f"LLM_API_KEY={FULL_KEY}" in app_config_env_path().read_text(encoding="utf-8")

    @pytest.mark.parametrize(
        "bad_url",
        [
            "http://169.254.169.254/latest/meta-data/",
            "http://100.100.100.200/latest/meta-data/",
            "http://100.64.0.1/v1",
            "http://metadata.google.internal/computeMetadata/v1/",
        ],
    )
    def test_save_rejects_metadata_base_url(self, tmp_path: Path, bad_url: str):
        r = self._client(tmp_path).post("/api/settings", json=self._payload(llm_base_url=bad_url))
        assert r.status_code == 400

    def test_save_rejects_metadata_image_base_url(self, tmp_path: Path):
        r = self._client(tmp_path).post(
            "/api/settings",
            json=self._payload(image_base_url="http://100.100.100.200/v1", image_api_key="img-key-1234567"),
        )
        assert r.status_code == 400

    def test_loopback_ollama_still_allowed(self, tmp_path: Path):
        c = self._client(tmp_path)
        for url in ("http://127.0.0.1:11434/v1", "http://localhost:11434/v1"):
            r = c.post("/api/settings", json=self._payload(llm_base_url=url, llm_api_key="ollama-key"))
            assert r.status_code == 200, r.text

    def test_switching_to_loopback_without_key_does_not_reuse_remote_key(self, tmp_path: Path):
        c = self._client(tmp_path)
        assert c.post("/api/settings", json=self._payload()).status_code == 200
        r = c.post(
            "/api/settings",
            json=self._payload(llm_api_key="", llm_base_url="http://127.0.0.1:11434/v1"),
        )
        assert r.status_code == 200
        env = app_config_env_path().read_text(encoding="utf-8")
        assert FULL_KEY not in env
        assert "LLM_BASE_URL=http://127.0.0.1:11434/v1" in env

    def test_image_base_url_host_change_requires_key_or_clear(self, tmp_path: Path):
        c = self._client(tmp_path)
        r1 = c.post(
            "/api/settings",
            json=self._payload(
                image_base_url="https://img1.example.com/v1",
                image_api_key="img-secret-12345678",
            ),
        )
        assert r1.status_code == 200

        # Changing image host without new key or __CLEAR__ -> 400
        r_bad = c.post(
            "/api/settings",
            json=self._payload(
                image_base_url="https://img2.example.com/v1",
                image_api_key="",
            ),
        )
        assert r_bad.status_code == 400

        # Changing image host with explicit __CLEAR__ -> 200 and clears key
        r_clear = c.post(
            "/api/settings",
            json=self._payload(
                image_base_url="https://img2.example.com/v1",
                image_api_key="__CLEAR__",
            ),
        )
        assert r_clear.status_code == 200
        env = app_config_env_path().read_text(encoding="utf-8")
        assert "img-secret-12345678" not in env
        assert "IMAGE_BASE_URL=https://img2.example.com/v1" in env


# ---------------------------------------------------------------------------
# 6. Token injection only for loopback
# ---------------------------------------------------------------------------


class TestTokenInjectionLoopbackOnly:
    def _scope(self, client, headers=()):
        return {"type": "http", "client": client, "headers": [(k.encode(), v.encode()) for k, v in headers]}

    def test_scope_classification(self):
        assert _is_loopback_client_scope(self._scope(("127.0.0.1", 5)))
        assert _is_loopback_client_scope(self._scope(("::1", 5)))
        assert _is_loopback_client_scope(self._scope(("testclient", 5)))
        assert not _is_loopback_client_scope(self._scope(("192.0.2.10", 5)))
        assert not _is_loopback_client_scope(self._scope(None))
        assert not _is_loopback_client_scope(
            self._scope(("127.0.0.1", 5), [("x-forwarded-for", "203.0.113.9")])
        )
        assert not _is_loopback_client_scope(
            self._scope(("127.0.0.1", 5), [("x-real-ip", "10.0.0.9")])
        )
        assert not _is_loopback_client_scope(
            self._scope(("127.0.0.1", 5), [("forwarded", "for=198.51.100.2;proto=https")])
        )

    def _app(self, tmp_path: Path):
        (tmp_path / "index.html").write_text("<html><head></head><body></body></html>", encoding="utf-8")
        app = FastAPI()
        app.state.api_token = "tok-secret-123"
        app.mount("/", TokenInjectingStatic(StaticFiles(directory=str(tmp_path), html=True), tmp_path / "index.html"))
        return app

    def test_testclient_gets_token(self, tmp_path: Path, monkeypatch):
        monkeypatch.delenv("RA_DISABLE_HTML_TOKEN_INJECTION", raising=False)
        with TestClient(self._app(tmp_path)) as c:
            assert "tok-secret-123" in c.get("/").text

    def test_forwarded_remote_gets_no_token(self, tmp_path: Path, monkeypatch):
        monkeypatch.delenv("RA_DISABLE_HTML_TOKEN_INJECTION", raising=False)
        monkeypatch.delenv("RA_ALLOW_REMOTE_TOKEN_INJECTION", raising=False)
        with TestClient(self._app(tmp_path)) as c:
            text = c.get("/", headers={"X-Forwarded-For": "198.51.100.7"}).text
        assert "tok-secret-123" not in text
        assert "__RA_API_TOKEN__" not in text

    def test_remote_opt_in_env(self, tmp_path: Path, monkeypatch):
        monkeypatch.delenv("RA_DISABLE_HTML_TOKEN_INJECTION", raising=False)
        monkeypatch.setenv("RA_ALLOW_REMOTE_TOKEN_INJECTION", "1")
        with TestClient(self._app(tmp_path)) as c:
            text = c.get("/", headers={"X-Forwarded-For": "198.51.100.7"}).text
        assert "tok-secret-123" in text

    def test_disable_env_overrides_remote_opt_in(self, tmp_path: Path, monkeypatch):
        monkeypatch.setenv("RA_DISABLE_HTML_TOKEN_INJECTION", "1")
        monkeypatch.setenv("RA_ALLOW_REMOTE_TOKEN_INJECTION", "1")
        with TestClient(self._app(tmp_path)) as c:
            text = c.get("/").text
        assert "tok-secret-123" not in text

    def test_app_comment_sanitized_no_internal_ip(self):
        app_src = (
            Path(__file__).resolve().parent.parent / "research_assistant" / "web" / "app.py"
        ).read_text(encoding="utf-8")
        assert "10.88.112.46" not in app_src
        assert "192.0.2.10" in app_src


# ---------------------------------------------------------------------------
# 7. Deploy script
# ---------------------------------------------------------------------------


def test_deploy_script_hardening():
    text = (Path(__file__).resolve().parent.parent / ".deploy" / "deploy-tumu.sh").read_text(encoding="utf-8")
    assert 'chmod 600 "$INSTALL_DIR/.env"' in text
    assert 'BIND_ADDR="${BIND_ADDR:-127.0.0.1}"' in text
    assert '"${BIND_ADDR}:${PORT}:8000"' in text
    assert "10.88.112.46" not in text
