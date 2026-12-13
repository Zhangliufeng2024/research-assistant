"""Regression tests for DD-05 WebSocket and TaskHub lifecycle hardening."""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import threading
import time
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

import research_assistant.web.chat as chat_mod  # noqa: E402
import research_assistant.web.chat_state as chat_state_mod  # noqa: E402
import research_assistant.web.ws as ws_mod  # noqa: E402
from research_assistant.agent import AgentResult  # noqa: E402
from research_assistant.llm.base import LLMResponse  # noqa: E402
from research_assistant.runtime.platform_store import PlatformStore  # noqa: E402
from research_assistant.runtime.task_hub import BackgroundTaskHub, TaskHandle  # noqa: E402


def _make_ws_app(tmp_path: Path) -> FastAPI:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    proj = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)
    app = FastAPI()
    app.include_router(ws_mod.router)
    app.state.cwd = tmp_path
    app.state.output_folder = tmp_path / "writing_outputs"
    app.state.platform_store = store
    app.state.project = proj
    app.state.task_hub = hub
    app.state.active_tasks = {}
    return app


def _make_chat_app(tmp_path: Path) -> FastAPI:
    app = FastAPI()
    app.include_router(chat_mod.router, prefix="/api")
    app.include_router(chat_mod.router)
    app.state.cwd = tmp_path
    app.state.model = "test-model"
    app.state.output_folder = tmp_path / "writing_outputs"
    app.state.active_tasks = {}
    return app


class _FakeLLMClient:
    model = "fake-model"

    async def chat(self, messages, **kwargs) -> LLMResponse:
        return LLMResponse(content="ok")

    async def close(self) -> None:
        pass


def _install_chat_fakes(monkeypatch, behavior) -> None:
    monkeypatch.setattr(chat_mod, "run_agent", lambda **kw: behavior(kw))
    monkeypatch.setattr(chat_mod, "build_llm_client", lambda model=None: _FakeLLMClient())


@pytest.fixture(autouse=True)
def _clean_chat_registries():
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
# 1. ws.py: _runner cleanup on early error/cancel & observe full-queue done
# ---------------------------------------------------------------------------


def _receive_until_done(
    ws, *, max_frames: int = 100, timeout: float = 5.0,
) -> list[dict]:
    """Read JSON WebSocket frames until ``type == 'done'`` with bounded frame cap and timeout."""
    frames: list[dict] = []
    deadline = time.monotonic() + timeout
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        for _ in range(max_frames):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError(
                    f"Timed out after {timeout}s waiting for 'done' frame "
                    f"(received {len(frames)} frames)"
                )
            fut = executor.submit(ws.receive_json)
            try:
                frame = fut.result(timeout=remaining)
            except concurrent.futures.TimeoutError as exc:
                raise AssertionError(
                    f"Timed out after {timeout}s waiting for 'done' frame "
                    f"(received {len(frames)} frames)"
                ) from exc
            frames.append(frame)
            if frame.get("type") == "done":
                return frames
        raise AssertionError(
            f"Exceeded max_frames={max_frames} without receiving 'done' frame"
        )
    finally:
        executor.shutdown(wait=False)


class TestWsGenerateHardening:
    def test_runner_early_error_cleans_active_tasks(self, tmp_path, monkeypatch):
        app = _make_ws_app(tmp_path)

        def boom(*args, **kwargs):
            raise RuntimeError("early boom before generation")

        monkeypatch.setattr(ws_mod, "generate_paper", boom)

        with TestClient(app) as client, client.websocket_connect("/ws/generate") as ws:
            ws.send_json({"action": "start", "query": "early fail test"})
            conn = ws.receive_json()
            assert conn["type"] == "connected"
            task_id = conn["task_id"]
            frames = _receive_until_done(ws, max_frames=50, timeout=5.0)

        assert frames[-1]["status"] == "failed"
        assert task_id not in app.state.active_tasks

    def test_runner_early_cancellation_cleans_active_tasks(self, tmp_path, monkeypatch):
        app = _make_ws_app(tmp_path)
        entered = threading.Event()
        release = threading.Event()

        def slow_stage(*args, **kwargs):
            entered.set()
            release.wait(timeout=5.0)
            return ""

        monkeypatch.setattr(ws_mod, "_stage_prior_chat_sources", slow_stage)

        with TestClient(app) as client, client.websocket_connect("/ws/generate") as ws:
            ws.send_json({"action": "start", "query": "cancel early"})
            conn = ws.receive_json()
            task_id = conn["task_id"]
            assert entered.wait(timeout=3.0)
            ws.send_json({"action": "stop"})
            release.set()
            _receive_until_done(ws, max_frames=50, timeout=5.0)

        assert task_id not in app.state.active_tasks

    def test_observe_terminal_task_full_queue_evicts_oldest_and_delivers_done(
        self, tmp_path, monkeypatch,
    ):
        app = _make_ws_app(tmp_path)
        store: PlatformStore = app.state.platform_store
        proj = app.state.project
        task = store.create_task(
            task_id="t-full-4096",
            project_id=proj["id"],
            query="many events",
            mode="single",
        )
        store.update_task(task["id"], status="complete")
        assert app.state.task_hub.live_task(task["id"]) is None

        # Simulate 4096 replayed events without a "done" frame so subscribe() queue (maxsize=4096) is full
        monkeypatch.setattr(
            store,
            "read_events",
            lambda tid, after=0: [
                {"type": "progress", "stage": "work", "n": i, "seq": i + 1}
                for i in range(4096)
            ],
        )

        received: list[dict] = []
        with TestClient(app) as client, client.websocket_connect("/ws/generate") as ws:
            ws.send_json({"action": "observe", "task_id": task["id"], "after": 0})
            conn = ws.receive_json()
            assert conn["type"] == "connected"
            assert conn["status"] == "complete"
            while True:
                frame = ws.receive_json()
                received.append(frame)
                if frame.get("type") == "done":
                    break

        # 4095 replayed progress events + 1 done event = 4096
        assert len(received) == 4096
        assert received[0]["n"] == 1  # oldest (n=0) was evicted
        assert received[-1]["type"] == "done"
        assert received[-1]["status"] == "complete"


# ---------------------------------------------------------------------------
# 2. chat.py: _DELETING_SESSIONS guard & sink_fn=_post + resync_gap notice
# ---------------------------------------------------------------------------


class TestChatLifecycleHardening:
    def test_ws_rejects_reconnect_while_real_delete_session_awaits(self, tmp_path, monkeypatch):
        app = _make_chat_app(tmp_path)
        ws_key = chat_state_mod._workspace_key(tmp_path)
        turn_entered = threading.Event()
        allow_finish = threading.Event()

        async def slow_turn(kw):
            turn_entered.set()
            while not allow_finish.is_set():
                await asyncio.sleep(0.01)
            return AgentResult(text_output="done", stop_reason="cancelled")

        _install_chat_fakes(monkeypatch, slow_turn)

        with TestClient(app) as client:
            sid = client.post("/api/chat/sessions", json={"title": "concurrent-del"}).json()["id"]
            with client.websocket_connect(f"/ws/chat?session={sid}") as ws_orig:
                assert ws_orig.receive_json()["type"] == "connected"
                ws_orig.send_json({"action": "user", "text": "run"})
                assert turn_entered.wait(timeout=3.0)

                del_result: dict = {}

                def run_delete():
                    del_result["resp"] = client.delete(f"/api/chat/sessions/{sid}")

                t = threading.Thread(target=run_delete)
                t.start()
                deadline = time.monotonic() + 3.0
                while (ws_key, sid) not in chat_mod._DELETING_SESSIONS:
                    if time.monotonic() > deadline:
                        allow_finish.set()
                        t.join(timeout=3.0)
                        raise AssertionError("_DELETING_SESSIONS guard was not entered")
                    time.sleep(0.005)

                with client.websocket_connect(f"/ws/chat?session={sid}") as ws_reconn:
                    err = ws_reconn.receive_json()
                    assert err["type"] == "error"
                    with pytest.raises(WebSocketDisconnect) as exc_info:
                        ws_reconn.receive_json()
                    assert exc_info.value.code == 4002

                allow_finish.set()
                t.join(timeout=5.0)
                assert del_result["resp"].json() == {"ok": True}

        assert (ws_key, sid) not in chat_mod._DELETING_SESSIONS
        assert not (tmp_path / ".ra" / "sessions" / sid).exists()

    def test_ws_rejects_reconnect_while_delete_session_in_flight(self, tmp_path, monkeypatch):
        app = _make_chat_app(tmp_path)
        _install_chat_fakes(monkeypatch, lambda kw: AgentResult(text_output="ok"))
        sid = "20261205_000000_deleting"
        ws_key = chat_state_mod._workspace_key(tmp_path)

        with TestClient(app) as client:
            resp = client.post("/api/chat/sessions", json={"title": "del"})
            assert resp.status_code == 200
            sid = resp.json()["id"]
            run_dir = tmp_path / ".ra" / "sessions" / sid

            # Simulate delete_session in-flight (awaiting live.close / _settle_active_turn)
            chat_mod._add_tombstone(tmp_path, sid)
            chat_mod._DELETING_SESSIONS.add((ws_key, sid))
            try:
                with client.websocket_connect(f"/ws/chat?session={sid}") as ws:
                    err = ws.receive_json()
                    assert err["type"] == "error"
                    assert "删除" in err["message"]
                    with pytest.raises(WebSocketDisconnect) as exc_info:
                        ws.receive_json()
                    assert exc_info.value.code == 4002

                # Must not have cleared tombstone or re-registered socket
                assert chat_state_mod._is_tombstoned(tmp_path, sid)
                assert not chat_mod._LIVE.has_scoped(ws_key, sid)
                assert not chat_mod._SINKS.has_scoped(ws_key, sid)
            finally:
                chat_mod._DELETING_SESSIONS.discard((ws_key, sid))

            # Verify directory was not resurrected if removed before reconnect
            if run_dir.exists():
                assert client.delete(f"/api/chat/sessions/{sid}").json() == {"ok": True}
            assert (ws_key, sid) not in chat_mod._DELETING_SESSIONS

    def test_delete_session_clears_deleting_guard_even_on_error(self, tmp_path, monkeypatch):
        app = _make_chat_app(tmp_path)
        ws_key = chat_state_mod._workspace_key(tmp_path)

        async def exploding_settle(handle):
            raise RuntimeError("settle boom")

        monkeypatch.setattr(chat_mod, "_settle_active_turn", exploding_settle)

        with TestClient(app, raise_server_exceptions=False) as client:
            sid = client.post("/api/chat/sessions", json={"title": "boom"}).json()["id"]
            chat_mod._ACTIVE.set_scoped(ws_key, sid, chat_mod._TurnHandle())
            resp = client.delete(f"/api/chat/sessions/{sid}")
            assert resp.status_code == 500
            assert (ws_key, sid) not in chat_mod._DELETING_SESSIONS

    def test_sink_bound_to_post_and_emits_resync_gap_on_seq_drop(self, tmp_path, monkeypatch):
        app = _make_chat_app(tmp_path)
        monkeypatch.setattr(chat_mod, "OUTBOX_MAXSIZE", 2)
        sid = "hardening-outbox"

        async def burst_behavior(kw):
            for i in range(6):
                await kw["on_text"](f"chunk-{i}")
            return AgentResult(text_output="".join(f"chunk-{i}" for i in range(6)), stop_reason="completed")

        _install_chat_fakes(monkeypatch, burst_behavior)

        with TestClient(app) as client:
            with client.websocket_connect(f"/ws/chat?session={sid}") as ws:
                conn = ws.receive_json()
                assert conn["type"] == "connected"
                sink = chat_mod._SINKS[sid]
                assert sink.__name__ == "_post"
                assert sink.__self__ is not None

                # Directly overflow the outbox via sink with sequenced frames while pump hasn't drained
                loop_frames = [{"type": "text", "delta": f"s{i}", "seq": i + 1} for i in range(5)]
                # Saturate via bounded_put semantics through sink
                for fr in loop_frames:
                    sink(dict(fr))

                received: list[dict] = []
                deadline = time.time() + 3.0
                while time.time() < deadline:
                    frame = ws.receive_json()
                    received.append(frame)
                    if frame.get("seq") == 5:
                        break

        gap_frames = [f for f in received if f.get("type") == "resync_gap"]
        assert gap_frames, f"Expected resync_gap frame, got {received}"
        assert gap_frames[0]["resync_required"] is True
        assert gap_frames[0]["dropped"] >= 1
        assert gap_frames[0]["last_dropped_seq"] >= 1

    def test_unsequenced_overflow_does_not_emit_resync_gap(self, tmp_path, monkeypatch):
        app = _make_chat_app(tmp_path)
        monkeypatch.setattr(chat_mod, "OUTBOX_MAXSIZE", 2)
        sid = "hardening-unseq"

        with TestClient(app) as client:
            with client.websocket_connect(f"/ws/chat?session={sid}") as ws:
                assert ws.receive_json()["type"] == "connected"
                sink = chat_mod._SINKS[sid]
                for i in range(4):
                    sink({"type": "heartbeat", "n": i})
                sink({"type": "command", "command": "marker"})
                received: list[dict] = []
                while True:
                    frame = ws.receive_json()
                    received.append(frame)
                    if frame.get("type") == "command":
                        break

        assert not any(f.get("type") == "resync_gap" for f in received)


# ---------------------------------------------------------------------------
# 3. chat_state.py: _sweep_zero_turn_sessions safety
# ---------------------------------------------------------------------------


class TestSweepZeroTurnSafety:
    def _create_stale_session(self, root: Path, sid: str, *, history_text: str | None = None) -> Path:
        run_dir = root / sid
        run_dir.mkdir(parents=True, exist_ok=True)
        stale_ts = time.time() - (chat_state_mod.ZERO_TURN_TTL_S + 600)
        (run_dir / "run.json").write_text(
            json.dumps({"query": sid, "mode": "chat", "updated_at": stale_ts}),
            encoding="utf-8",
        )
        if history_text is not None:
            (run_dir / chat_state_mod.HISTORY_FILE).write_text(history_text, encoding="utf-8")
        return run_dir

    def test_sweep_skips_live_active_and_sessions_registries(self, tmp_path):
        root = tmp_path / ".ra" / "sessions"
        outputs = tmp_path / "outputs"
        ws_key = chat_state_mod._workspace_key(tmp_path)

        d_live = self._create_stale_session(root, "s-live", history_text='{"messages": []}')
        d_active = self._create_stale_session(root, "s-active", history_text='{"messages": []}')
        d_sess = self._create_stale_session(root, "s-sess", history_text='{"messages": []}')
        d_bare = self._create_stale_session(root, "s-bare", history_text='{"messages": []}')
        d_other_ws = self._create_stale_session(root, "s-other-ws", history_text='{"messages": []}')
        d_idle = self._create_stale_session(root, "s-idle", history_text='{"messages": []}')

        chat_state_mod._LIVE.set_scoped(ws_key, "s-live", object())
        chat_state_mod._ACTIVE.set_scoped(ws_key, "s-active", object())
        chat_state_mod._SESSIONS.set_scoped(ws_key, "s-sess", {"budget": None})
        chat_state_mod._LIVE["s-bare"] = object()
        # Different workspace key should NOT protect s-other-ws in this workspace
        chat_state_mod._LIVE.set_scoped("other_workspace_key", "s-other-ws", object())

        chat_state_mod._sweep_zero_turn_sessions(root, outputs)

        assert d_live.exists()
        assert d_active.exists()
        assert d_sess.exists()
        assert d_bare.exists()
        assert not d_other_ws.exists()
        assert not d_idle.exists()

    def test_sweep_preserves_corrupt_json_and_oserror_history(self, tmp_path, monkeypatch):
        root = tmp_path / ".ra" / "sessions"
        outputs = tmp_path / "outputs"

        d_corrupt = self._create_stale_session(root, "s-corrupt", history_text="{not valid json")
        d_oserr = self._create_stale_session(
            root, "s-oserr", history_text='{"messages": [{"role": "user", "content": "hi"}]}',
        )
        d_empty = self._create_stale_session(root, "s-empty", history_text='{"messages": []}')

        orig_read_text = Path.read_text

        def flaky_read_text(self: Path, *args, **kwargs):
            if self == d_oserr / chat_state_mod.HISTORY_FILE:
                raise OSError("simulated file lock")
            return orig_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", flaky_read_text)

        chat_state_mod._sweep_zero_turn_sessions(root, outputs)

        assert d_corrupt.exists()
        assert (d_corrupt / chat_state_mod.HISTORY_FILE).is_file()  # not renamed/deleted
        assert d_oserr.exists()
        assert not d_empty.exists()


# ---------------------------------------------------------------------------
# 4. task_hub.py: subscribe() deduplicates live broadcasts with seq <= replayed_max_seq
# ---------------------------------------------------------------------------


class TestTaskHubSubscribeDedup:
    async def test_subscribe_drops_duplicate_live_broadcasts_after_replay(self, tmp_path):
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        proj = store.ensure_project(tmp_path)
        hub = BackgroundTaskHub(store)
        task = store.create_task(
            task_id="t-dedup-1", project_id=proj["id"], query="q", mode="single",
        )
        handle = TaskHandle(task_id=task["id"], query="q", project_id=proj["id"], status="running")
        hub.handles[task["id"]] = handle

        seq1 = hub._persist_frame(task["id"], {"type": "progress", "n": 1})
        seq2 = hub._persist_frame(task["id"], {"type": "progress", "n": 2})

        q = hub.subscribe(task["id"], after=0)
        assert q is not None
        assert handle.subscriber_watermarks[q] == seq2

        # Simulate stale in-flight broadcasts arriving for already-replayed seqs
        hub._broadcast(handle, {"type": "progress", "n": 1, "seq": seq1})
        hub._broadcast(handle, {"type": "progress", "n": 2, "seq": seq2})
        # And a genuinely new broadcast
        await hub.publish(task["id"], {"type": "progress", "n": 3})

        items = []
        while not q.empty():
            items.append(q.get_nowait())

        assert [item["seq"] for item in items] == [seq1, seq2, seq2 + 1]
        assert [item["n"] for item in items] == [1, 2, 3]

        hub.unsubscribe(task["id"], q)
        assert q not in handle.subscribers
        assert q not in handle.subscriber_watermarks

    async def test_subscribe_during_to_thread_persist_does_not_duplicate(self, tmp_path, monkeypatch):
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        proj = store.ensure_project(tmp_path)
        hub = BackgroundTaskHub(store)

        committed = threading.Event()
        release_thread = threading.Event()

        orig_persist_full = hub._persist_frame_full

        def spy_persist_full(handle_arg, frame_arg):
            seq = orig_persist_full(handle_arg, frame_arg)
            if frame_arg.get("n") == 1:
                committed.set()
                # Hold worker thread after SQLite commit so subscribe() replays seq=1
                # before _drive resumes and broadcasts seq=1.
                release_thread.wait(timeout=5.0)
            return seq

        monkeypatch.setattr(hub, "_persist_frame_full", spy_persist_full)

        async def runner(h):
            yield {"type": "progress", "n": 1}
            yield {"type": "progress", "n": 2}

        handle = hub.start(
            project_id=proj["id"], query="race", mode="single", runner_factory=runner,
        )

        # Yield to event loop so _drive enters to_thread(_persist_frame_full) for n=1
        deadline = time.monotonic() + 3.0
        while not committed.is_set():
            if time.monotonic() > deadline:
                release_thread.set()
                raise AssertionError("timed out waiting for SQLite commit")
            await asyncio.sleep(0.005)

        q = hub.subscribe(handle.task_id, after=0)
        assert q is not None
        assert handle.subscriber_watermarks[q] == 1
        release_thread.set()
        await handle.task

        items = []
        while not q.empty():
            items.append(q.get_nowait())

        seqs = [item["seq"] for item in items if "seq" in item]
        assert len(seqs) == len(set(seqs)), f"Duplicate seqs delivered: {seqs}"
        assert [item["type"] for item in items if item.get("type") in {"progress", "done"}] == [
            "progress", "progress", "done",
        ]
