"""Regression tests for WEB-01, WEB-02, and WEB-06."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from research_assistant.runtime import BackgroundTaskHub, PlatformStore
from research_assistant.web import app as app_mod
from research_assistant.web import chat as chat_mod
from research_assistant.web import chat_mentions as mentions_mod
from research_assistant.web import chat_state as state_mod
from research_assistant.web import ws as ws_mod


@pytest.fixture()
def _clear_tombstones():
    state_mod._TOMBSTONES.clear()
    yield
    state_mod._TOMBSTONES.clear()


def _make_chat_app(tmp_path: Path) -> FastAPI:
    app = FastAPI()
    app.include_router(chat_mod.rest_router, prefix="/api")
    app.include_router(mentions_mod.router, prefix="/api")
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    app.state.cwd = tmp_path
    app.state.platform_store = store
    app.state.project = store.ensure_project(tmp_path)
    app.state.task_hub = BackgroundTaskHub(store)
    return app


def _seed_session(tmp_path: Path, session_id: str) -> Path:
    run_dir = tmp_path / ".ra" / "sessions" / session_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "history.json").write_text(
        json.dumps([{"role": "user", "content": "hello"}]),
        encoding="utf-8",
    )
    (run_dir / "run.json").write_text(
        json.dumps({"session_id": session_id, "query": "test session"}),
        encoding="utf-8",
    )
    return run_dir


# ---------------------------------------------------------------------------
# WEB-01: tombstoned session must return 404 across all session endpoints
# ---------------------------------------------------------------------------


def test_web01_tombstoned_session_returns_404(tmp_path: Path, _clear_tombstones) -> None:
    sid = "sess_web01_tombstone"
    _seed_session(tmp_path, sid)
    app = _make_chat_app(tmp_path)
    client = TestClient(app)

    # Sanity: before tombstoning, GET session succeeds
    assert client.get(f"/api/chat/sessions/{sid}").status_code == 200

    # Mark tombstoned while directory still exists on disk (settle window)
    state_mod._add_tombstone(tmp_path, sid)

    r_get = client.get(f"/api/chat/sessions/{sid}")
    assert r_get.status_code == 404

    r_flags = client.post(f"/api/chat/sessions/{sid}/flags", json={"pinned": True})
    assert r_flags.status_code == 404

    r_manifest = client.get(f"/api/chat/sessions/{sid}/manifest")
    assert r_manifest.status_code == 404

    r_promote = client.post(f"/api/chat/sessions/{sid}/promote", json={"prompt": "go"})
    assert r_promote.status_code == 404


# ---------------------------------------------------------------------------
# WEB-02: ws_chat & ws_generate cancel background senders before error send
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_web02_ws_chat_cancels_tasks_before_error_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _clear_tombstones
) -> None:
    app = _make_chat_app(tmp_path)
    class _DummyTools:
        async def close(self) -> None:
            return None

    async def _fake_build_tools(**kwargs):
        return _DummyTools()

    monkeypatch.setattr(chat_mod, "_build_chat_tools", _fake_build_tools)

    events: list[tuple[str, Any]] = []
    heartbeat_started = asyncio.Event()

    class FakeWebSocket:
        def __init__(self) -> None:
            self.app = app
            self._recv_count = 0

        async def accept(self) -> None:
            return None

        async def close(self, code: int = 1000, reason: str = "") -> None:
            return None

        async def receive_json(self) -> dict[str, Any]:
            self._recv_count += 1
            await asyncio.sleep(0.01)
            raise RuntimeError("boom-chat")

        async def send_json(self, payload: dict[str, Any]) -> None:
            events.append((payload.get("type", ""), payload))

    # Patch heartbeat to signal when it starts and sleep until cancelled
    orig_heartbeat = chat_mod._ChatSessionConn.heartbeat

    async def fake_heartbeat(self) -> None:
        heartbeat_started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            events.append(("heartbeat_cancelled", None))
            raise

    monkeypatch.setattr(chat_mod._ChatSessionConn, "heartbeat", fake_heartbeat)
    try:
        fake_ws = FakeWebSocket()
        await chat_mod.ws_chat(fake_ws, session="sess_web02_chat")
    finally:
        monkeypatch.setattr(chat_mod._ChatSessionConn, "heartbeat", orig_heartbeat)

    error_idx = next(i for i, (kind, _) in enumerate(events) if kind == "error")
    hb_cancel_idx = next(
        i for i, (kind, _) in enumerate(events) if kind == "heartbeat_cancelled"
    )
    assert hb_cancel_idx < error_idx
    assert events[error_idx][1]["message"] == "boom-chat"


@pytest.mark.asyncio
async def test_web02_ws_generate_cancels_tasks_before_error_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = FastAPI()
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    app.state.cwd = tmp_path
    app.state.platform_store = store
    app.state.project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)
    app.state.task_hub = hub

    # Create a completed task so `observe` subscribes and enters the main loop
    rec = store.create_task(
        task_id="task-web02",
        project_id=app.state.project["id"],
        query="q",
        mode="single",
        output_dir=str(tmp_path / "out"),
    )
    task_id = rec["id"]

    # Force hub.subscribe to return a queue that never yields on its own,
    # and make receive_json fail inside _pump? Wait: if _pump fails it catches Exception.
    # Instead, make event_queue.get() raise RuntimeError inside the main loop!
    class FailingQueue:
        async def get(self) -> dict[str, Any]:
            await asyncio.sleep(0.02)
            raise RuntimeError("boom-generate")

    monkeypatch.setattr(hub, "subscribe", lambda tid, after=0: FailingQueue())
    monkeypatch.setattr(ws_mod, "_WS_HEARTBEAT_INTERVAL_S", 0.01)

    events: list[tuple[str, Any]] = []
    hb_saw_send = asyncio.Event()

    class FakeWebSocket:
        def __init__(self) -> None:
            self.app = app
            self._first = True

        async def accept(self) -> None:
            return None

        async def receive_json(self) -> dict[str, Any]:
            if self._first:
                self._first = False
                return {"action": "observe", "task_id": task_id}
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                events.append(("pump_cancelled", None))
                raise
            return {}

        async def send_json(self, payload: dict[str, Any]) -> None:
            if payload.get("type") == "heartbeat":
                hb_saw_send.set()
            events.append((payload.get("type", ""), payload))

    fake_ws = FakeWebSocket()
    await ws_mod.ws_generate(fake_ws)

    error_idx = next(i for i, (kind, _) in enumerate(events) if kind == "error")
    pump_cancel_idx = next(
        i for i, (kind, _) in enumerate(events) if kind == "pump_cancelled"
    )
    assert pump_cancel_idx < error_idx
    assert events[error_idx][1]["message"] == "boom-generate"


# ---------------------------------------------------------------------------
# WEB-06: _parse_extra_origins strips :port from bare host:port entries
# ---------------------------------------------------------------------------


def test_web06_parse_extra_origins_strips_port_and_preserves_ipv6(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "RA_EXTRA_ORIGINS",
        "myhost.local:8443, [::1]:8443, [2001:db8::1]:9000, [2001:db8::2], 2001:db8::3, https://example.com:8443",
    )
    hosts, origins = app_mod._parse_extra_origins()
    assert hosts == frozenset({
        "myhost.local",
        "::1",
        "2001:db8::1",
        "2001:db8::2",
        "2001:db8::3",
    })
    assert origins == frozenset({("https", "example.com", 8443)})

    assert app_mod._is_valid_allowed_host("myhost.local:8443") is True
    assert app_mod._is_valid_allowed_host("myhost.local") is True
    assert app_mod._is_valid_allowed_host("[2001:db8::1]:9000") is True
    assert app_mod._is_valid_allowed_host("[2001:db8::2]") is True
    assert "myhost.local" in app_mod._allowed_origin_hosts()
    assert "2001:db8::1" in app_mod._allowed_origin_hosts()
