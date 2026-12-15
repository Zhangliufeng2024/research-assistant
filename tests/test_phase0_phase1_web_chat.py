"""Phase 0 & Phase 1 regressions for web, workspace, settings, chat, and ws."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

import research_assistant.web.chat as chat_mod  # noqa: E402
from research_assistant.agent import AgentResult  # noqa: E402
from research_assistant.config import app_config_env_path  # noqa: E402
from research_assistant.kernel.approval import ToolApprovalRequest  # noqa: E402
from research_assistant.llm.base import LLMResponse  # noqa: E402
from research_assistant.runtime import BackgroundTaskHub, PlatformStore, TaskHandle  # noqa: E402
from research_assistant.web.app import create_app  # noqa: E402
from research_assistant.web.settings import router as settings_router  # noqa: E402
from research_assistant.web.workspace import router as workspace_router  # noqa: E402
from research_assistant.web.ws import router as ws_router  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_chat_registries():
    for reg in (
        chat_mod._TOMBSTONES,
        chat_mod._LIVE,
        chat_mod._SINKS,
        chat_mod._SESSIONS,
        chat_mod._ACTIVE,
    ):
        reg.clear()
    yield
    for reg in (
        chat_mod._TOMBSTONES,
        chat_mod._LIVE,
        chat_mod._SINKS,
        chat_mod._SESSIONS,
        chat_mod._ACTIVE,
    ):
        reg.clear()


class _FakeLLMClient:
    model = "fake-model"

    async def chat(self, messages, **kwargs) -> LLMResponse:
        return LLMResponse(content="ok")

    async def close(self) -> None:
        pass


def _make_chat_app(cwd: Path) -> FastAPI:
    app = FastAPI()
    app.include_router(chat_mod.router, prefix="/api")
    app.include_router(chat_mod.router)
    app.state.cwd = cwd
    app.state.model = "test-model"
    app.state.output_folder = cwd / "writing_outputs"
    app.state.active_tasks = {}
    return app


def _collect_until(ws, stop_types: tuple[str, ...], cap: int = 200) -> list[dict]:
    frames: list[dict] = []
    for _ in range(cap):
        frame = ws.receive_json()
        frames.append(frame)
        if frame.get("type") in stop_types:
            return frames
    raise AssertionError(f"Did not receive {stop_types} within {cap} frames: {frames}")


# ---------------------------------------------------------------------------
# 1. /healthz
# ---------------------------------------------------------------------------


def test_healthz_returns_ok_and_exempt_from_api_token(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RA_DISABLE_API_TOKEN", raising=False)
    app = create_app()
    with TestClient(app) as client:
        assert app.state.api_token
        assert client.get("/api/workspace").status_code == 401
        resp = client.get("/healthz")
        assert resp.status_code == 200
        assert resp.json() == {"ok": True}


# ---------------------------------------------------------------------------
# 2. Protected key/cert suffixes in workspace file guard
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("rel_path", [
    "server.pem",
    "certs/private.key",
    "bundle.p12",
    "export.pfx",
    "UPPER.PEM",
    "nonexistent.key",
    "missing/cert.pfx",
])
def test_workspace_file_rejects_protected_suffixes(tmp_path, rel_path):
    root = tmp_path / "ws"
    root.mkdir()
    for existing in ("server.pem", "certs/private.key", "bundle.p12", "export.pfx", "UPPER.PEM"):
        p = root / existing
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("SECRET", encoding="utf-8")
    (root / "notes.md").write_text("ok", encoding="utf-8")

    app = FastAPI()
    app.include_router(workspace_router, prefix="/api")
    app.state.cwd = root.resolve()
    client = TestClient(app)

    assert client.get("/api/workspace/file", params={"path": rel_path}).status_code == 403
    assert client.get("/api/workspace/file", params={"path": "notes.md"}).status_code == 200


# ---------------------------------------------------------------------------
# 3. switch_workspace_root rollback on init failure + reconcile warning + lock
# ---------------------------------------------------------------------------


def test_switch_workspace_root_does_not_cancel_old_janitor_on_init_failure(
    tmp_path, monkeypatch,
):
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_a.mkdir()
    ws_b.mkdir()

    class _FakeJanitorTask:
        def __init__(self) -> None:
            self.cancel_calls = 0

        def cancel(self) -> None:
            self.cancel_calls += 1

        def __await__(self):
            async def _noop():
                return None
            return _noop().__await__()

    old_janitor = _FakeJanitorTask()
    old_store = object()

    app = FastAPI()
    app.include_router(workspace_router, prefix="/api")
    app.state.cwd = ws_a.resolve()
    app.state.output_folder = ws_a / "writing_outputs"
    app.state.active_tasks = {}
    app.state.janitor_task = old_janitor
    app.state.platform_store = old_store

    def _boom(*args, **kwargs):
        raise RuntimeError("task hub init failed")

    monkeypatch.setattr("research_assistant.runtime.BackgroundTaskHub", _boom)

    client = TestClient(app, raise_server_exceptions=False)
    resp = client.post("/api/workspace/root", json={"path": str(ws_b)})
    assert resp.status_code == 500
    assert old_janitor.cancel_calls == 0
    assert app.state.cwd == ws_a.resolve()
    assert app.state.janitor_task is old_janitor
    assert app.state.platform_store is old_store


def test_switch_workspace_root_logs_reconcile_warning_and_serializes(
    tmp_path, monkeypatch, caplog,
):
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_a.mkdir()
    ws_b.mkdir()

    class _DummyJanitorTask:
        def __init__(self) -> None:
            self.cancelled = False

        def done(self) -> bool:
            return False

        def cancel(self) -> None:
            self.cancelled = True

        def __await__(self):
            async def _noop():
                return None
            return _noop().__await__()

    old_janitor = _DummyJanitorTask()
    app = FastAPI()
    app.include_router(workspace_router, prefix="/api")
    app.state.cwd = ws_a.resolve()
    app.state.output_folder = ws_a / "writing_outputs"
    app.state.active_tasks = {}
    app.state.janitor_task = old_janitor

    monkeypatch.setattr(
        "research_assistant.artifacts.ArtifactVersionStore.reconcile_snapshots",
        lambda self: (_ for _ in ()).throw(OSError("corrupt index")),
    )

    with caplog.at_level(logging.WARNING, logger="research_assistant.web.workspace"):
        with TestClient(app) as client:
            resp = client.post("/api/workspace/root", json={"path": str(ws_b)})

    assert resp.status_code == 200
    assert old_janitor.cancelled is True
    assert any("reconcile_snapshots 失败" in rec.message for rec in caplog.records)
    if getattr(app.state, "janitor_task", None) is not None:
        app.state.janitor_task.cancel()


# ---------------------------------------------------------------------------
# 4. settings rejects nan / inf / -inf
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_val", ["nan", "NaN", "inf", "-inf", "Infinity", "-Infinity"])
def test_settings_rejects_non_finite_numbers(tmp_path, bad_val):
    app = FastAPI()
    app.include_router(settings_router, prefix="/api")
    app.state.cwd = tmp_path
    app.state.env_file = app_config_env_path()
    client = TestClient(app)

    resp = client.post(
        "/api/settings",
        json={
            "llm_api_key": "sk-test-1234567890",
            "llm_base_url": "https://api.example.com",
            "llm_model": "gpt-4o",
            "llm_provider": "openai",
            "ra_max_cost_usd": bad_val,
        },
    )
    assert resp.status_code == 400
    assert "有限数字" in resp.json()["detail"]
    assert not app_config_env_path().exists()


# ---------------------------------------------------------------------------
# 5. Tombstone re-open survival (P0-2)
# ---------------------------------------------------------------------------


def test_reopening_deleted_session_rejected_and_tombstones_workspace_isolated(
    tmp_path, monkeypatch,
):
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_a.mkdir()
    ws_b.mkdir()

    async def _happy(kw):
        await kw["on_text"]("reply-b")
        return AgentResult(text_output="reply-b", turns=1, stop_reason="completed")

    monkeypatch.setattr(chat_mod, "run_agent", lambda **kw: _happy(kw))
    monkeypatch.setattr(chat_mod, "build_llm_client", lambda model=None: _FakeLLMClient())

    client_a = TestClient(_make_chat_app(ws_a))
    client_b = TestClient(_make_chat_app(ws_b))
    sid = client_a.post("/api/chat/sessions", json={"title": "orig"}).json()["id"]
    assert client_a.delete(f"/api/chat/sessions/{sid}").json() == {"ok": True}
    assert chat_mod._is_tombstoned(ws_a, sid)
    assert not chat_mod._is_tombstoned(ws_b, sid)

    # Stale reconnect to tombstoned sid in ws_a must be rejected (4002), not resurrected
    with client_a.websocket_connect(f"/ws/chat?session={sid}") as ws_a_sock:
        err = ws_a_sock.receive_json()
        assert err["type"] == "error"
        assert "删除" in err["message"]
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws_a_sock.receive_json()
        assert exc_info.value.code == 4002
    assert chat_mod._is_tombstoned(ws_a, sid)
    assert not (ws_a / ".ra" / "sessions" / sid).exists()

    # Same sid in ws_b is NOT tombstoned and remains isolated/usable
    with client_b.websocket_connect(f"/ws/chat?session={sid}") as ws_b_sock:
        hello = ws_b_sock.receive_json()
        assert hello["session_id"] == sid
        ws_b_sock.send_json({"action": "user", "text": "hello in b"})
        _collect_until(ws_b_sock, ("result",))

    hist_b = json.loads(
        (ws_b / ".ra" / "sessions" / sid / "history.json").read_text(encoding="utf-8")
    )
    assert [m["content"] for m in hist_b["messages"]] == ["hello in b", "reply-b"]
    assert (ws_b / ".ra" / "sessions" / sid / "run.json").is_file()


# ---------------------------------------------------------------------------
# 6. Concurrent subagent approvals resolved out of order (P1-2)
# ---------------------------------------------------------------------------


def test_concurrent_approvals_resolve_by_request_id(tmp_path, monkeypatch):
    decisions: dict[str, bool] = {}

    async def _concurrent_approvals(kw):
        approver = kw["config"].approver
        req1 = ToolApprovalRequest(tool_name="run_python", request_id="req-1", agent_id="sub-1")
        req2 = ToolApprovalRequest(tool_name="write_file", request_id="req-2", agent_id="sub-2")
        res1, res2 = await asyncio.gather(approver(req1), approver(req2))
        decisions["req-1"] = res1.approved
        decisions["req-2"] = res2.approved
        await kw["on_text"]("both done")
        return AgentResult(text_output="both done", turns=1, stop_reason="completed")

    monkeypatch.setattr(chat_mod, "run_agent", lambda **kw: _concurrent_approvals(kw))
    monkeypatch.setattr(chat_mod, "build_llm_client", lambda model=None: _FakeLLMClient())

    with TestClient(_make_chat_app(tmp_path)) as client:
        with client.websocket_connect("/ws/chat?session=conc-approve") as ws:
            assert ws.receive_json()["type"] == "connected"
            ws.send_json({"action": "user", "text": "run both"})
            seen_ids: list[str] = []
            while len(seen_ids) < 2:
                frame = ws.receive_json()
                if frame.get("type") == "approval_request":
                    seen_ids.append(frame["id"])
            assert set(seen_ids) == {"req-1", "req-2"}

            # Answer req-1 first even though req-2 overwrote ask_state["current"]
            ws.send_json({"action": "approval", "id": "req-1", "approved": True})
            ws.send_json({"action": "approval", "id": "req-2", "approved": False})
            _collect_until(ws, ("result",))

    assert decisions == {"req-1": True, "req-2": False}


# ---------------------------------------------------------------------------
# 7. Workspace isolation across _LIVE / _SINKS / _SESSIONS / _ACTIVE
# ---------------------------------------------------------------------------


def test_chat_runtime_registries_isolated_across_workspaces(tmp_path, monkeypatch):
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_a.mkdir()
    ws_b.mkdir()
    shared_sid = "20260101_000000_shared"

    gate_a = asyncio.Event()
    started_a = asyncio.Event()

    async def _behavior(kw):
        prompt = kw["prompt"]
        if prompt == "turn-a":
            started_a.set()
            await gate_a.wait()
            await kw["on_text"]("reply-a")
            return AgentResult(text_output="reply-a", turns=1, stop_reason="completed")
        await kw["on_text"]("reply-b")
        return AgentResult(text_output="reply-b", turns=1, stop_reason="completed")

    monkeypatch.setattr(chat_mod, "run_agent", lambda **kw: _behavior(kw))
    monkeypatch.setattr(chat_mod, "build_llm_client", lambda model=None: _FakeLLMClient())

    client_a = TestClient(_make_chat_app(ws_a))
    client_b = TestClient(_make_chat_app(ws_b))

    with client_a.websocket_connect(f"/ws/chat?session={shared_sid}") as sock_a:
        assert sock_a.receive_json()["type"] == "connected"
        sock_a.send_json({"action": "user", "text": "turn-a"})
        deadline = time.time() + 3.0
        while not started_a.is_set() and time.time() < deadline:
            time.sleep(0.01)
        assert started_a.is_set()

        # Connecting & running in ws_b with the same sid must NOT kick sock_a or steer ws_a
        with client_b.websocket_connect(f"/ws/chat?session={shared_sid}") as sock_b:
            assert sock_b.receive_json()["type"] == "connected"
            sock_b.send_json({"action": "user", "text": "turn-b"})
            b_frames = _collect_until(sock_b, ("result",))
            assert any(f.get("type") == "text" and f.get("delta") == "reply-b" for f in b_frames)

            # History truncate in ws_b is NOT blocked by ws_a's active turn
            trunc = client_b.post(f"/api/chat/sessions/{shared_sid}/truncate", json={"keep": 1})
            assert trunc.status_code == 200

        gate_a.set()
        a_frames = _collect_until(sock_a, ("result",))
        assert any(f.get("type") == "text" and f.get("delta") == "reply-a" for f in a_frames)


# ---------------------------------------------------------------------------
# 8. ws_generate same-output_dir concurrency guard & defensive app.state capture
# ---------------------------------------------------------------------------


def test_ws_generate_blocks_concurrent_same_output_dir(tmp_path):
    out_dir = tmp_path / "writing_outputs" / "run_same"
    out_dir.mkdir(parents=True)
    (out_dir / "run.json").write_text(
        json.dumps({"query": "existing paper"}), encoding="utf-8",
    )

    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)
    hub.handles["t-active"] = TaskHandle(
        task_id="t-active",
        query="existing paper",
        project_id=project["id"],
        output_dir=str(out_dir),
        status="running",
    )

    app = FastAPI()
    app.include_router(ws_router)
    app.state.cwd = tmp_path
    app.state.output_folder = tmp_path / "writing_outputs"
    app.state.platform_store = store
    app.state.project = project
    app.state.task_hub = hub
    # Deliberately omit app.state.active_tasks to verify defensive handling

    with TestClient(app) as client:
        with client.websocket_connect("/ws/generate") as ws:
            ws.send_json({"action": "start", "resume_run": "run_same"})
            frame = ws.receive_json()
            assert frame["type"] == "error"
            assert "已有正在运行的任务" in frame["message"]


def test_ws_generate_without_active_tasks_and_mid_run_state_swap(tmp_path, monkeypatch):
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_a.mkdir()
    ws_b.mkdir()
    (ws_a / "writing_outputs").mkdir()

    store_a = PlatformStore(ws_a / ".ra" / "platform.sqlite3")
    project_a = store_a.ensure_project(ws_a)
    project_a["instructions"] = "ALWAYS_A"
    hub_a = BackgroundTaskHub(store_a)

    captured: dict = {}

    async def fake_generate(**kwargs):
        captured.update(kwargs)
        await asyncio.sleep(0.05)
        yield {"type": "progress", "stage": "initialization", "message": "ok"}

    monkeypatch.setattr("research_assistant.web.ws.generate_paper", fake_generate)

    app = FastAPI()
    app.include_router(ws_router)
    app.state.cwd = ws_a
    app.state.output_folder = ws_a / "writing_outputs"
    app.state.platform_store = store_a
    app.state.project = project_a
    app.state.task_hub = hub_a
    # No app.state.active_tasks set at all!

    with TestClient(app) as client:
        with client.websocket_connect("/ws/generate") as ws:
            ws.send_json({"action": "start", "query": "test paper"})
            assert ws.receive_json()["type"] == "connected"
            # Simulate mid-run workspace switch mutating app.state
            app.state.cwd = ws_b
            app.state.project = {"id": "proj-b", "instructions": "WRONG_B"}
            frames = _collect_until(ws, ("done",))

    assert not any(f.get("type") == "error" for f in frames), frames
    assert captured["project_instructions"] == "ALWAYS_A"
    assert Path(captured["cwd"]) == ws_a
