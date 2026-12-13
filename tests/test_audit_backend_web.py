"""Regression tests for backend-web P1 security, concurrency, and lifecycle fixes."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import subprocess
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI, WebSocket  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

import research_assistant.tools.citation_import as citation_import_mod  # noqa: E402
import research_assistant.web.chat as chat_mod  # noqa: E402
import research_assistant.web.chat_history as chat_history_mod  # noqa: E402
import research_assistant.web.chat_state as chat_state_mod  # noqa: E402
import research_assistant.web.routes_analysis as routes_analysis_mod  # noqa: E402
import research_assistant.web.routes_export as routes_export_mod  # noqa: E402
import research_assistant.web.routes_sources as routes_sources_mod  # noqa: E402
import research_assistant.web.workspace as workspace_mod  # noqa: E402
from research_assistant.docgen import parse_bibtex  # noqa: E402
from research_assistant.kernel.budget import BudgetGuard  # noqa: E402
from research_assistant.runtime.platform_store import PlatformStore  # noqa: E402
from research_assistant.web.app import (  # noqa: E402
    OriginGuardMiddleware,
    TokenInjectingStatic,
    generate_api_token,
)
from research_assistant.web.chat_stream import _ChatSessionConn  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_chat_state():
    chat_mod._TOMBSTONES.clear()
    chat_mod._LIVE.clear()
    chat_mod._SINKS.clear()
    chat_mod._SESSIONS.clear()
    chat_mod._ACTIVE.clear()
    chat_mod._DELETING_SESSIONS.clear()
    yield
    chat_mod._TOMBSTONES.clear()
    chat_mod._LIVE.clear()
    chat_mod._SINKS.clear()
    chat_mod._SESSIONS.clear()
    chat_mod._ACTIVE.clear()
    chat_mod._DELETING_SESSIONS.clear()


# ---------------------------------------------------------------------------
# 1. app.py: Host allowlist & Sec-Fetch-Site validation
# ---------------------------------------------------------------------------


class TestHostAndSecFetchSiteGuard:
    def _make_static_app(self, tmp_path: Path, token: str) -> FastAPI:
        (tmp_path / "index.html").write_text(
            "<html><head></head><body>ok</body></html>", encoding="utf-8",
        )
        app = FastAPI()
        app.state.api_token = token
        static = StaticFiles(directory=str(tmp_path), html=True)
        app.mount("/", TokenInjectingStatic(static, tmp_path / "index.html"))
        return app

    def _make_guarded_app(self, tmp_path: Path, token: str | None = None) -> FastAPI:
        (tmp_path / "index.html").write_text(
            "<html><head></head><body>ok</body></html>", encoding="utf-8",
        )
        app = FastAPI()
        app.add_middleware(OriginGuardMiddleware)
        if token is not None:
            app.state.api_token = token

        @app.get("/api/ping")
        async def ping():
            return {"ok": True}

        @app.websocket("/ws/chat")
        async def ws_chat(websocket: WebSocket):
            await websocket.accept()
            await websocket.send_json({"type": "connected"})
            await websocket.close()

        static = StaticFiles(directory=str(tmp_path), html=True)
        app.mount("/", TokenInjectingStatic(static, tmp_path / "index.html"))
        return app

    @pytest.mark.parametrize(
        "host_header",
        ["127.0.0.1:8765", "localhost:8000", "[::1]:8000", "::1", "testserver"],
    )
    def test_token_injected_for_allowed_hosts(self, tmp_path: Path, host_header: str):
        token = generate_api_token()
        app = self._make_static_app(tmp_path, token)
        with TestClient(app) as client:
            resp = client.get("/", headers={"Host": host_header})
        assert resp.status_code == 200
        assert f'window.__RA_API_TOKEN__="{token}"' in resp.text

    @pytest.mark.parametrize(
        "bad_host",
        ["evil.example", "evil.example:8765", "127.0.0.1.evil.com", "evil@127.0.0.1", ""],
    )
    def test_token_not_injected_for_disallowed_host(self, tmp_path: Path, bad_host: str):
        token = generate_api_token()
        app = self._make_static_app(tmp_path, token)
        with TestClient(app) as client:
            resp = client.get("/", headers={"Host": bad_host})
        assert resp.status_code == 200
        assert token not in resp.text
        assert "__RA_API_TOKEN__" not in resp.text

    def test_token_not_injected_for_cross_site_sec_fetch(self, tmp_path: Path):
        token = generate_api_token()
        app = self._make_static_app(tmp_path, token)
        with TestClient(app) as client:
            cross = client.get("/", headers={"Host": "127.0.0.1:8765", "Sec-Fetch-Site": "cross-site"})
            same = client.get("/", headers={"Host": "127.0.0.1:8765", "Sec-Fetch-Site": "same-origin"})
        assert token not in cross.text
        assert "__RA_API_TOKEN__" not in cross.text
        assert f'window.__RA_API_TOKEN__="{token}"' in same.text

    def test_origin_guard_rejects_evil_host_and_cross_site_fetch(self, tmp_path: Path):
        app = self._make_guarded_app(tmp_path)
        with TestClient(app) as client:
            assert client.get("/api/ping", headers={"Host": "evil.example"}).status_code == 403
            assert client.get(
                "/api/ping",
                headers={"Host": "127.0.0.1:8765", "Sec-Fetch-Site": "cross-site"},
            ).status_code == 403
            assert client.get("/api/ping", headers={"Host": "testserver"}).status_code == 200
            assert client.get("/api/ping", headers={"Host": "[::1]:8000"}).status_code == 200

            with pytest.raises(WebSocketDisconnect) as exc_host:
                with client.websocket_connect("/ws/chat", headers={"Host": "evil.example"}):
                    pass
            assert exc_host.value.code == 1008

            with pytest.raises(WebSocketDisconnect) as exc_sfs:
                with client.websocket_connect(
                    "/ws/chat",
                    headers={"Host": "127.0.0.1:8765", "Sec-Fetch-Site": "cross-site"},
                ):
                    pass
            assert exc_sfs.value.code == 1008

    def test_extra_origins_host_allowed_when_configured(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ):
        monkeypatch.setenv("RA_EXTRA_ORIGINS", "research.example.com")
        monkeypatch.setenv("RA_ALLOW_REMOTE_TOKEN_INJECTION", "1")
        token = generate_api_token()
        app = self._make_guarded_app(tmp_path, token=token)
        with TestClient(app) as client:
            html_resp = client.get("/", headers={"Host": "research.example.com"})
            assert html_resp.status_code == 200
            assert f'window.__RA_API_TOKEN__="{token}"' in html_resp.text


# ---------------------------------------------------------------------------
# 2. routes_export.py: staging/rollback before manifest commit + list_all_sources
# ---------------------------------------------------------------------------


class TestRoutesExportHardening:
    def _make_zip(self, path: Path, entries: dict[str, bytes]) -> Path:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in entries.items():
                zf.writestr(name, data)
        return path

    def test_import_stages_and_rolls_back_before_manifest_commit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ):
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "existing.txt").write_text("original", encoding="utf-8")
        store = PlatformStore(ws / ".ra" / "platform.sqlite3")
        project = store.ensure_project(ws)

        manifest_payload = {"project": {"name": "demo"}, "research_items": [{"id": "r1"}]}
        pkg = self._make_zip(
            tmp_path / "pkg.zip",
            {
                "research_manifest.json": json.dumps(manifest_payload).encode("utf-8"),
                "workspace/existing.txt": b"new-content",
                "workspace/second.txt": b"second-file",
            },
        )

        called_manifest = False

        def spy_import_manifest(pid: str, manifest: dict) -> dict:
            nonlocal called_manifest
            called_manifest = True
            return {"research_items": 1}

        monkeypatch.setattr(store, "import_project_manifest", spy_import_manifest)

        real_replace = routes_export_mod.os.replace
        replace_count = 0

        def fail_second_replace(src, dst):
            nonlocal replace_count
            replace_count += 1
            if replace_count == 3:
                raise OSError("simulated disk error")
            return real_replace(src, dst)

        monkeypatch.setattr(routes_export_mod.os, "replace", fail_second_replace)

        with pytest.raises(OSError, match="simulated disk error"):
            routes_export_mod._execute_project_import(
                pkg,
                root=ws,
                conflict="overwrite",
                platform_store=store,
                project_id=project["id"],
                source_store=None,
            )

        assert not called_manifest
        assert (ws / "existing.txt").read_text(encoding="utf-8") == "original"
        assert not (ws / "second.txt").exists()
        assert not list((ws / ".ra").glob(".import_stage_*"))

    def test_import_extracts_all_files_before_manifest_commit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ):
        ws = tmp_path / "ws"
        ws.mkdir()
        store = PlatformStore(ws / ".ra" / "platform.sqlite3")
        project = store.ensure_project(ws)
        pkg = self._make_zip(
            tmp_path / "good.zip",
            {
                "research_manifest.json": json.dumps({"project": {"name": "demo"}}).encode("utf-8"),
                "workspace/a.txt": b"alpha",
                "workspace/sub/b.txt": b"beta",
            },
        )

        files_seen_at_commit: list[bool] = []

        def spy_import_manifest(pid: str, manifest: dict) -> dict:
            files_seen_at_commit.append((ws / "a.txt").is_file() and (ws / "sub" / "b.txt").is_file())
            return {}

        monkeypatch.setattr(store, "import_project_manifest", spy_import_manifest)
        res = routes_export_mod._execute_project_import(
            pkg,
            root=ws,
            conflict="overwrite",
            platform_store=store,
            project_id=project["id"],
            source_store=None,
        )
        assert res["ok"] is True
        assert files_seen_at_commit == [True]

    def test_export_uses_list_all_sources_with_fallback(self, tmp_path: Path):
        ws = tmp_path / "ws"
        ws.mkdir()
        store = PlatformStore(ws / ".ra" / "platform.sqlite3")
        project = store.ensure_project(ws)

        class _FullSourceStore:
            def list_all_sources(self):
                return [{"name": f"src_{i}.md"} for i in range(520)]

            def list_sources(self, limit: int = 100):
                raise AssertionError("list_sources should not be called when list_all_sources exists")

        app = FastAPI()
        app.include_router(routes_export_mod.router, prefix="/api")
        app.state.platform_store = store
        app.state.project = project
        app.state.cwd = ws
        app.state.source_store = _FullSourceStore()

        with TestClient(app) as client:
            resp = client.get("/api/project/export")
        assert resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            sources_json = json.loads(zf.read("sources.json").decode("utf-8"))
        assert len(sources_json) == 520

        class _LegacyStub:
            def list_sources(self, limit: int = 100):
                return [{"name": "legacy.md", "limit": limit}]

        fallback = routes_export_mod._list_all_sources(_LegacyStub())
        assert fallback == [{"name": "legacy.md", "limit": 500}]


# ---------------------------------------------------------------------------
# 3. routes_sources.py: single shared BibTeX lock
# ---------------------------------------------------------------------------


def test_sync_project_bib_shares_single_write_lock_with_citation_import(tmp_path: Path):
    assert routes_sources_mod._BIB_SYNC_LOCK is citation_import_mod._BIB_WRITE_LOCK

    bib_path = tmp_path / "references" / "project_library.bib"
    bib_path.parent.mkdir(parents=True)

    def _run_sync_project(idx: int) -> tuple[str, bool]:
        return routes_sources_mod._sync_project_bib(
            bib_path,
            bib_key=f"alpha2025p{idx}",
            doi=f"10.1000/a.{idx}",
            entry_text=f"@article{{alpha2025p{idx},\n  title = {{Alpha {idx}}},\n  year = {{2025}},\n  doi = {{10.1000/a.{idx}}}\n}}",
            title=f"Alpha {idx}",
            year=2025,
        )

    def _run_sync_entries(idx: int) -> list[tuple[str, bool]]:
        return citation_import_mod.sync_entries_to_bib(
            bib_path,
            [{
                "title": f"Beta {idx}",
                "authors": ["Wei Chen"],
                "year": 2025,
                "doi": f"10.1000/b.{idx}",
                "bib_key": f"beta2025p{idx}",
            }],
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = []
        for i in range(6):
            futs.append(pool.submit(_run_sync_project, i))
            futs.append(pool.submit(_run_sync_entries, i))
        for fut in futs:
            fut.result()

    refs = parse_bibtex(str(bib_path))
    assert len(refs) == 12


# ---------------------------------------------------------------------------
# 4. routes_analysis.py: subprocess termination on cancellation
# ---------------------------------------------------------------------------


def test_run_reproduce_script_kills_subprocess_on_task_cancel(tmp_path: Path):
    marker = tmp_path / "started.txt"
    script = tmp_path / "sleep_forever.py"
    script.write_text(
        f"import time\nopen({str(marker)!r}, 'w', encoding='utf-8').write('1')\ntime.sleep(60)\n",
        encoding="utf-8",
    )

    async def _scenario() -> subprocess.Popen | None:
        ctx = {"cancel_event": asyncio.Event(), "proc": None}
        tok = routes_analysis_mod._ANALYSIS_RUN_CTX.set(ctx)
        captured_proc: subprocess.Popen | None = None
        try:
            task = asyncio.create_task(
                routes_analysis_mod._run_reproduce_script(
                    script=script, cwd=tmp_path, env={}, timeout=60,
                )
            )
            deadline = time.monotonic() + 5.0
            while not marker.is_file() or ctx["proc"] is None:
                assert time.monotonic() < deadline
                await asyncio.sleep(0.02)
            captured_proc = ctx["proc"]
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert ctx["proc"] is None
        finally:
            routes_analysis_mod._ANALYSIS_RUN_CTX.reset(tok)
        return captured_proc

    proc = asyncio.run(_scenario())
    assert proc is not None
    assert proc.poll() is not None


# ---------------------------------------------------------------------------
# 5. chat_stream.py: _last_persisted_snap updated only after record_fn succeeds
# ---------------------------------------------------------------------------


def test_persist_turn_usage_leaves_snapshot_untouched_on_failure(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
):
    calls: list[dict] = []
    should_fail = True

    class _FakeStore:
        def record_chat_usage(self, **kwargs):
            if should_fail:
                raise RuntimeError("sqlite busy")
            calls.append(kwargs)

    budget = BudgetGuard(model="gpt-4o")
    budget.state.input_tokens = 120
    budget.state.cost_usd = 0.25

    conn = _ChatSessionConn(websocket=SimpleNamespace())
    conn.sid = "s-usage-1"
    conn.budget = budget
    conn.platform_store = _FakeStore()
    conn.project_id = "proj-1"

    with caplog.at_level(logging.WARNING, logger="ra.web.chat"):
        asyncio.run(conn._persist_turn_usage(model_now="gpt-4o", elapsed_seconds=1.2, turns_used=1))

    assert getattr(budget, "_last_persisted_snap", None) is None
    assert calls == []
    assert any("记录对话用量失败" in r.message for r in caplog.records)

    should_fail = False
    budget.state.input_tokens = 200
    budget.state.cost_usd = 0.40
    asyncio.run(conn._persist_turn_usage(model_now="gpt-4o", elapsed_seconds=2.0, turns_used=1))

    assert len(calls) == 1
    assert calls[0]["total_tokens"] == 200
    assert calls[0]["cost_usd"] == pytest.approx(0.40)
    assert budget._last_persisted_snap == {"cost_usd": 0.40, "total_tokens": 200}


# ---------------------------------------------------------------------------
# 6. chat_history.py: TOCTOU fix & per-session lock
# ---------------------------------------------------------------------------


class TestChatHistoryToctouAndLock:
    def _make_app(self, tmp_path: Path) -> FastAPI:
        app = FastAPI()
        app.include_router(chat_mod.rest_router, prefix="/api")
        app.state.cwd = tmp_path
        return app

    @pytest.mark.parametrize(
        ("method", "path_suffix", "payload"),
        [
            ("post", "truncate", {"keep": 1}),
            ("patch", "messages/0", {"text": "mutated"}),
        ],
    )
    def test_active_turn_appearing_during_json_await_returns_409(
        self, tmp_path: Path, method: str, path_suffix: str, payload: dict,
    ):
        sid = "20261213_000000_toctou"
        run_dir = tmp_path / ".ra" / "sessions" / sid
        run_dir.mkdir(parents=True)
        chat_mod._write_history(
            run_dir,
            [{"role": "user", "content": "orig"}, {"role": "assistant", "content": "ans"}],
        )
        ws_key = chat_state_mod._workspace_key(tmp_path)

        class _FakeReq:
            def __init__(self) -> None:
                self.app = SimpleNamespace(state=SimpleNamespace(cwd=tmp_path))

            async def json(self):
                await asyncio.sleep(0)
                # Simulate turn starting while request.json() was awaiting
                chat_mod._ACTIVE.set_scoped(ws_key, sid, SimpleNamespace(task=None))
                return payload

        async def _run():
            if method == "post":
                return await chat_history_mod.truncate_history(sid, _FakeReq())  # type: ignore[arg-type]
            return await chat_history_mod.edit_user_message(sid, 0, _FakeReq())  # type: ignore[arg-type]

        with pytest.raises(fastapi.HTTPException) as exc_info:
            asyncio.run(_run())
        assert exc_info.value.status_code == 409
        msgs = chat_mod._read_history(run_dir)
        assert [m["content"] for m in msgs] == ["orig", "ans"]


# ---------------------------------------------------------------------------
# 7. chat.py: rmtree offloaded & tombstoned ws reconnect rejected
# ---------------------------------------------------------------------------


class TestChatDeleteAndTombstoneHardening:
    def _make_app(self, tmp_path: Path) -> FastAPI:
        app = FastAPI()
        app.include_router(chat_mod.router, prefix="/api")
        app.include_router(chat_mod.router)
        app.state.cwd = tmp_path
        app.state.model = "test-model"
        app.state.output_folder = tmp_path / "writing_outputs"
        app.state.active_tasks = {}
        return app

    def test_delete_session_offloads_rmtree_and_rejects_tombstoned_ws_reconnect(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ):
        app = self._make_app(tmp_path)
        on_loop_flags: list[bool] = []
        orig_rmtree = chat_mod.shutil.rmtree

        def spy_rmtree(path, *args, **kwargs):
            try:
                asyncio.get_running_loop()
                on_loop_flags.append(True)
            except RuntimeError:
                on_loop_flags.append(False)
            return orig_rmtree(path, *args, **kwargs)

        monkeypatch.setattr(chat_mod.shutil, "rmtree", spy_rmtree)

        with TestClient(app) as client:
            sid = client.post("/api/chat/sessions", json={"title": "gone"}).json()["id"]
            (tmp_path / "outputs" / sid).mkdir(parents=True, exist_ok=True)
            del_resp = client.delete(f"/api/chat/sessions/{sid}")
            assert del_resp.status_code == 200
            assert on_loop_flags and all(not flag for flag in on_loop_flags)
            assert chat_mod._is_tombstoned(tmp_path, sid)

            # Reconnecting to a tombstoned session must reject instead of resurrecting
            with client.websocket_connect(f"/ws/chat?session={sid}") as ws:
                err = ws.receive_json()
                assert err["type"] == "error"
                assert "删除" in err["message"]
                with pytest.raises(WebSocketDisconnect) as exc_info:
                    ws.receive_json()
                assert exc_info.value.code == 4002

            assert chat_mod._is_tombstoned(tmp_path, sid)
            assert not (tmp_path / ".ra" / "sessions" / sid).exists()

            # Explicit fresh session creation still succeeds
            with client.websocket_connect("/ws/chat") as ws_new:
                conn = ws_new.receive_json()
                assert conn["type"] == "connected"
                assert conn["session_id"] != sid

    def test_prepare_ws_session_runs_safe_resolve_before_mkdir(self, tmp_path: Path):
        with pytest.raises(ValueError):
            chat_mod._prepare_ws_session_sync(tmp_path, "../escape")
        assert not (tmp_path / ".ra" / "escape").exists()


# ---------------------------------------------------------------------------
# 8. workspace.py: switch_workspace_root offloads sync bootstrap
# ---------------------------------------------------------------------------


def test_switch_workspace_root_offloads_bootstrap_and_reconfigure_logging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_appdata: Path,
):
    from research_assistant import desktop as desktop_mod

    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_a.mkdir()
    ws_b.mkdir()

    loop_flags: dict[str, list[bool]] = {
        "setup_claude_skills": [],
        "ensure_output_folder": [],
        "load_project_env": [],
        "reconcile_snapshots": [],
        "reconfigure_logging": [],
    }

    def _spy(owner, attr: str, key: str):
        orig = getattr(owner, attr)

        def wrapped(*args, **kwargs):
            try:
                asyncio.get_running_loop()
                loop_flags[key].append(True)
            except RuntimeError:
                loop_flags[key].append(False)
            return orig(*args, **kwargs)

        monkeypatch.setattr(owner, attr, wrapped)

    _spy(workspace_mod, "setup_claude_skills", "setup_claude_skills")
    _spy(workspace_mod, "ensure_output_folder", "ensure_output_folder")
    _spy(workspace_mod, "load_project_env", "load_project_env")
    _spy(workspace_mod.ArtifactVersionStore, "reconcile_snapshots", "reconcile_snapshots")
    _spy(desktop_mod, "reconfigure_logging", "reconfigure_logging")

    app = FastAPI()
    app.include_router(workspace_mod.router, prefix="/api")
    app.state.cwd = ws_a.resolve()
    app.state.output_folder = ws_a / "writing_outputs"
    app.state.active_tasks = {}

    with TestClient(app) as client:
        resp = client.post("/api/workspace/root", json={"path": str(ws_b)})
    assert resp.status_code == 200
    if getattr(app.state, "scheduler", None) is not None:
        asyncio.run(app.state.scheduler.stop(drain=False))

    for key, flags in loop_flags.items():
        assert flags and all(not f for f in flags), f"{key} ran on event loop: {flags}"
