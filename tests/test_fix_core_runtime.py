"""Regression tests for CORE-01..09, RUN-01..11, and BASE-03 fixes."""

from __future__ import annotations

import asyncio
import gc
import json
import os
import sqlite3
import sys
import time
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from research_assistant.agent_schema import AgentResult, _parse_and_validate_output
from research_assistant.agent_supervision import _llm_call_with_retry
from research_assistant.artifacts.versioning import ArtifactVersionStore
from research_assistant.context.sources import SourceStore
from research_assistant.context.zotero import _open_zotero_readonly_copy
from research_assistant.kernel.approval import ToolApprovalRequest
from research_assistant.kernel.memory import _PATH_LOCKS, MemoryStore, _canonical_lock_key
from research_assistant.llm.base import LLMResponse
from research_assistant.llm.fallback import FallbackLLMClient
from research_assistant.mcp_client import McpServerConnection
from research_assistant.runtime.analysis import schema_for_file
from research_assistant.runtime.approval_push import push_platform_approval
from research_assistant.runtime.janitor import (
    JanitorConfig,
    _rotate_audit,
    _rotate_events,
    _session_age_days,
    _sweep_tmp,
)
from research_assistant.runtime.platform_store import PlatformStore
from research_assistant.runtime.stage_rerun import start_paper_stage_rerun
from research_assistant.runtime.task_hub import BackgroundTaskHub
from research_assistant.session.store import SessionStore


# ---------------------------------------------------------------------------
# CORE-01: ArtifactVersionStore._append_event trailing multi-byte UTF-8
# ---------------------------------------------------------------------------
def test_core01_artifact_version_store_trailing_utf8_no_newline(tmp_path: Path) -> None:
    store = ArtifactVersionStore(tmp_path)
    store.index_path.parent.mkdir(parents=True, exist_ok=True)
    store.index_path.write_text("[]", encoding="utf-8")
    # Write a valid line followed by a multi-byte UTF-8 character without trailing newline.
    valid = json.dumps({"op": "record", "id": "v1"}, ensure_ascii=False)
    store.events_path.write_bytes((valid + "\n" + '{"note":"中文').encode("utf-8"))

    # Should not raise UnicodeDecodeError when appending.
    store._append_event({"op": "record", "id": "v2", "note": "测试"})
    raw = store.events_path.read_bytes()
    assert raw.endswith(b"\n")
    lines = raw.decode("utf-8", errors="replace").splitlines()
    assert json.loads(lines[-1])["id"] == "v2"


# ---------------------------------------------------------------------------
# CORE-02: SessionStore.read_events truncated UTF-8 resilience
# ---------------------------------------------------------------------------
def test_core02_session_store_read_events_truncated_utf8(tmp_path: Path) -> None:
    store = SessionStore.create(tmp_path, query="q", model="m", mode="single")
    store.log_event("run_start", {"ok": True})
    with open(store._path(store.EVENTS_FILE), "ab") as fh:
        fh.write(b'{"kind":"bad","data":"' + b"\xe4\xb8" + b"\n")

    events = store.read_events()
    assert len(events) >= 1
    assert events[0]["kind"] == "run_start"


# ---------------------------------------------------------------------------
# CORE-03: McpServerConnection._send serializes write + drain with _send_lock
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_core03_mcp_send_serializes_concurrent_drain() -> None:
    conn = McpServerConnection("test-mcp", "echo")
    in_drain = False
    overlap_detected = False

    class FakeStdin:
        def write(self, data: bytes) -> None:
            pass

        async def drain(self) -> None:
            nonlocal in_drain, overlap_detected
            if in_drain:
                overlap_detected = True
            in_drain = True
            await asyncio.sleep(0.02)
            in_drain = False

    class FakeProc:
        stdin = FakeStdin()

    conn._proc = FakeProc()  # type: ignore[assignment]
    await asyncio.gather(
        conn._send({"jsonrpc": "2.0", "id": 1}),
        conn._send({"jsonrpc": "2.0", "id": 2}),
    )
    assert not overlap_detected


# ---------------------------------------------------------------------------
# CORE-04: _llm_call_with_retry starts from FallbackLLMClient.active_index
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_core04_fallback_starts_from_active_index() -> None:
    calls: list[str] = []

    class FakeClient:
        def __init__(self, name: str, fail: bool = False) -> None:
            self.name = name
            self.fail = fail

        async def chat(self, *args, **kwargs):
            calls.append(self.name)
            if self.fail:
                raise RuntimeError(f"{self.name} down")
            return LLMResponse(content=f"ok:{self.name}")

    c0 = FakeClient("primary", fail=True)
    c1 = FakeClient("secondary", fail=False)
    fb = FallbackLLMClient([c0, c1], labels=["primary", "secondary"])
    fb.active_index = 1

    resp = await _llm_call_with_retry(
        fb,
        messages=[{"role": "user", "content": "hi"}],
        system="",
        tools=None,
        temperature=0.0,
        max_tokens=100,
        heartbeat_timeout=10.0,
        max_retries=0,
        base_delay=0.01,
    )
    assert resp.content == "ok:secondary"
    assert calls == ["secondary"]


# ---------------------------------------------------------------------------
# CORE-05 & CORE-06: desktop.py tray.notify guard & timeout shutdown
# ---------------------------------------------------------------------------
def test_core05_core06_desktop_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from research_assistant import desktop

    monkeypatch.chdir(Path.cwd())

    shutdown_calls: list[tuple] = []
    monkeypatch.setattr(
        desktop,
        "_graceful_shutdown_server",
        lambda srv, th, **kw: shutdown_calls.append((srv, th, kw)),
    )
    monkeypatch.setattr(desktop, "gui_error", lambda *a, **kw: None)
    monkeypatch.setattr(desktop, "acquire_single_instance_lock", lambda _p: MagicMock(acquired=True))
    monkeypatch.setattr(desktop, "setup_logging", lambda _p: tmp_path / "app.log")
    monkeypatch.setattr(desktop, "close_logging", lambda: None)
    monkeypatch.setattr(desktop, "remember_workspace", lambda _p: None)
    monkeypatch.setattr(desktop, "migrate_legacy_config", lambda: None)
    monkeypatch.setattr(desktop, "webview2_runtime_missing", lambda: False)

    fake_webview = types.SimpleNamespace()
    monkeypatch.setitem(sys.modules, "webview", fake_webview)

    class NeverStartServer:
        started = False

        def __init__(self, config) -> None:
            self.config = config

        def run(self) -> None:
            time.sleep(0.2)

    fake_uvicorn = types.SimpleNamespace(
        Server=NeverStartServer,
        Config=lambda *a, **kw: None,
    )
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.setattr(desktop.time, "sleep", lambda _s: None)
    ticks = iter([0.0, 100.0])
    monkeypatch.setattr(desktop.time, "time", lambda: next(ticks, 100.0))

    # Avoid heavy app creation
    import research_assistant.web.app as web_app

    monkeypatch.setattr(web_app, "create_app", lambda: object())
    monkeypatch.setattr(desktop, "_free_port", lambda: 18999)
    monkeypatch.setattr(sys, "argv", ["desktop", str(tmp_path)])

    rc = desktop.main()
    assert rc == 1
    assert len(shutdown_calls) == 1


# ---------------------------------------------------------------------------
# CORE-07: cli.py terminal status & conversation_history
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_core07_cli_records_status_and_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from research_assistant import cli

    recorded_finishes: list[str] = []
    orig_finish = SessionStore.finish

    def tracked_finish(self: SessionStore, status: str, budget_snapshot: dict | None = None) -> None:
        recorded_finishes.append(status)
        orig_finish(self, status, budget_snapshot)

    monkeypatch.setattr(SessionStore, "finish", tracked_finish)

    results = iter([
        AgentResult(success=True, stop_reason="completed", text_output="answer-1"),
        AgentResult(success=False, stop_reason="cancelled", text_output=""),
        AgentResult(success=False, stop_reason="max_turns", text_output=""),
    ])
    seen_initial_lengths: list[int] = []

    async def fake_run_agent(*, config, **kwargs):
        seen_initial_lengths.append(len(config.initial_messages or []))
        return next(results)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "get_api_key", lambda: "test-key")
    monkeypatch.setattr(cli, "setup_claude_skills", lambda *_a: None)
    monkeypatch.setattr(cli, "run_agent", fake_run_agent)
    monkeypatch.setattr(cli, "build_llm_client", lambda *_a, **_kw: MagicMock(close=lambda: asyncio.sleep(0)))
    monkeypatch.setattr(cli, "load_system_instructions", lambda *_a, **_kw: "sys")

    class FakeRegistry:
        _mcp_connections: list = []
        extensions: dict = {}

        async def close(self) -> None:
            pass

    async def fake_build_registry(*_a, **_kw):
        return FakeRegistry()

    monkeypatch.setattr(cli, "build_tool_registry_async", fake_build_registry)

    prompts = iter(["q1", "q2", "q3", "exit"])
    monkeypatch.setattr("builtins.input", lambda _p="": next(prompts))

    await cli.main()
    assert recorded_finishes == ["complete", "interrupted", "error"]
    # Turn 1 had 0 prior messages; Turn 2 & 3 had 2 messages (q1 + answer-1) since Turn 2 was cancelled.
    assert seen_initial_lengths == [0, 2, 2]


# ---------------------------------------------------------------------------
# CORE-08: _parse_and_validate_output continues past invalid candidate
# ---------------------------------------------------------------------------
def test_core08_parse_and_validate_output_scans_subsequent_candidates() -> None:
    schema = {
        "type": "object",
        "required": ["ok", "count"],
        "properties": {"ok": {"type": "boolean"}, "count": {"type": "integer"}},
    }
    text = 'First block:\n```json\n{"wrong": 1}\n```\nSecond block:\n```json\n{"ok": true, "count": 3}\n```'
    parsed, errors = _parse_and_validate_output(text, schema)
    assert errors == []
    assert parsed == {"ok": True, "count": 3}


# ---------------------------------------------------------------------------
# CORE-09: MemoryStore lock cache is weak and embedder runs outside lock
# ---------------------------------------------------------------------------
def test_core09_memory_store_weak_locks_and_unlock_before_embed(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path)
    key = _canonical_lock_key(store.path)
    lock_held_during_embed = False

    class CheckingEmbedder:
        model = "fake"

        def embed(self, text: str) -> list[float]:
            nonlocal lock_held_during_embed
            lock = _PATH_LOCKS.get(key)
            if lock is not None:
                # If another thread holds the lock, acquire(blocking=False) fails;
                # in the same thread RLock._is_owned() tells us if it's currently held.
                if hasattr(lock, "_is_owned") and lock._is_owned():  # type: ignore[attr-defined]
                    lock_held_during_embed = True
            return [1.0, 0.0]

        def embed_many(self, texts: list[str]) -> list[list[float]]:
            return [self.embed(t) for t in texts]

    store.embedder = CheckingEmbedder()
    store.add("first memory entry")
    assert not lock_held_during_embed
    hits = store.recall("memory")
    assert not lock_held_during_embed
    assert len(hits) == 1

    # Verify weak lock eviction after MemoryStore and local refs are gone.
    temp_ws = tmp_path / "ephemeral_ws"
    temp_ws.mkdir()
    ephemeral_key = _canonical_lock_key(temp_ws / ".ra" / "memory.json")
    s2 = MemoryStore(temp_ws)
    del s2
    gc.collect()
    assert ephemeral_key not in _PATH_LOCKS


# ---------------------------------------------------------------------------
# RUN-01 & RUN-09: TaskHub queued cancel handle leak & start() DB failure
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_run01_run09_task_hub_handle_cleanup(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / "platform.db")
    proj = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store, max_concurrency=1)

    started = asyncio.Event()
    release = asyncio.Event()

    async def blocker_runner(_handle):
        started.set()
        await release.wait()
        yield {"type": "text", "content": "done"}

    async def queued_runner(_handle):
        yield {"type": "text", "content": "never"}

    h1 = hub.start(project_id=proj["id"], query="t1", mode="single", runner_factory=blocker_runner)
    await started.wait()

    h2 = hub.start(project_id=proj["id"], query="t2", mode="single", runner_factory=queued_runner)
    assert hub.stop(h2.task_id, grace_seconds=0.05)
    assert h2.task is not None
    try:
        await asyncio.wait_for(h2.task, timeout=2.0)
    except asyncio.CancelledError:
        pass
    assert h2.task_id not in hub.handles
    row = store.get_task(h2.task_id)
    assert row is not None and row["status"] == "cancelled"

    release.set()
    await h1.task

    # RUN-09: start() pops handle if DB insert raises.
    bad_store = MagicMock()
    bad_store.create_task.side_effect = RuntimeError("db disk full")
    bad_hub = BackgroundTaskHub(bad_store, max_concurrency=1)
    with pytest.raises(RuntimeError, match="db disk full"):
        bad_hub.start(project_id="p1", query="q", mode="single", runner_factory=queued_runner)
    assert bad_hub.handles == {}


# ---------------------------------------------------------------------------
# RUN-02 & RUN-07: reconcile_startup_state + append_event inside transaction
# ---------------------------------------------------------------------------
def test_run02_run07_store_tasks_reconcile_and_append_event(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / "platform.db")
    proj = store.ensure_project(tmp_path)
    store.create_task(task_id="t1", project_id=proj["id"], query="q", mode="single")
    store.create_steps("t1", [{"id": "s1", "title": "Step 1"}])
    store.update_step("t1", "s1", status="running")

    # RUN-07: append_event inside store.transaction() should not raise OperationalError.
    with store.transaction():
        seq = store.append_event("t1", {"type": "status", "message": "ok"})
    assert seq == 1

    # RUN-02: reconcile_startup_state transitions running steps and agent_runs.
    summary = store.reconcile_startup_state()
    assert summary["task_steps"] == 1
    assert summary["agent_runs"] == 1
    steps = store.list_steps("t1")
    assert steps[0]["status"] == "interrupted"
    assert steps[0]["finished_at"] is not None
    runs = store.list_agent_runs(proj["id"], task_id="t1")
    assert runs[0]["agent_id"] == "s1"
    assert runs[0]["status"] == "interrupted"
    assert runs[0]["finished_at"] is not None


# ---------------------------------------------------------------------------
# RUN-03: push_platform_approval persistence order & sync fallback publish
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_run03_push_platform_approval_no_overwrite_and_sync_publish(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / "platform.db")
    proj = store.ensure_project(tmp_path)
    store.create_task(task_id="t1", project_id=proj["id"], query="q", mode="single")
    hub = BackgroundTaskHub(store, max_concurrency=1)

    # Create a live handle manually to test approve immediately after push.
    from research_assistant.runtime.task_hub import TaskHandle

    handle = TaskHandle(task_id="t1", query="q", project_id=proj["id"])
    handle.status = "running"
    fut = asyncio.get_running_loop().create_future()
    handle.pending_approvals["req-1"] = fut
    hub.handles["t1"] = handle

    req = ToolApprovalRequest(
        request_id="req-1", tool_name="bash", arguments={"cmd": "ls"},
        reason="test",
    )
    push_platform_approval(
        store=store, hub=hub, handle=handle,
        project_id=proj["id"], task_metadata={}, request=req,
    )
    assert hub.approve("t1", True, request_id="req-1")
    await asyncio.sleep(0.05)

    approvals = store.list_agent_approvals(proj["id"], status=None)
    assert approvals[0]["id"] == "req-1"
    assert approvals[0]["status"] == "approved"


def test_run03_sync_fallback_publishes_frame(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / "platform.db")
    proj = store.ensure_project(tmp_path)
    store.create_task(task_id="t2", project_id=proj["id"], query="q", mode="single")
    hub = BackgroundTaskHub(store, max_concurrency=1)

    from research_assistant.runtime.task_hub import TaskHandle

    handle = TaskHandle(task_id="t2", query="q", project_id=proj["id"])
    hub.handles["t2"] = handle
    req = ToolApprovalRequest(
        request_id="req-sync", tool_name="write_file", arguments={},
        reason="test",
    )
    # Called outside an event loop (sync fallback).
    push_platform_approval(
        store=store, hub=hub, handle=handle,
        project_id=proj["id"], task_metadata={}, request=req,
    )
    events = store.read_events("t2")
    assert any(ev["type"] == "approval_request" for ev in events)


# ---------------------------------------------------------------------------
# RUN-04: Zotero WAL sidecar copy when ?mode=ro fails
# ---------------------------------------------------------------------------
def test_run04_zotero_copies_wal_when_ro_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "zotero.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE items (title TEXT)")
    conn.execute("INSERT INTO items VALUES ('checkpointed')")
    conn.commit()
    # Keep a second connection writing an uncheckpointed row into -wal.
    conn2 = sqlite3.connect(str(db_path))
    conn2.execute("INSERT INTO items VALUES ('wal_only_row')")
    conn2.commit()

    orig_connect = sqlite3.connect

    def fake_connect(target, *args, **kwargs):
        if isinstance(target, str) and "?mode=ro" in target:
            raise sqlite3.OperationalError("database is locked")
        return orig_connect(target, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", fake_connect)
    try:
        with _open_zotero_readonly_copy(tmp_path) as ro_conn:
            titles = [r[0] for r in ro_conn.execute("SELECT title FROM items").fetchall()]
        assert "checkpointed" in titles
        assert "wal_only_row" in titles
    finally:
        conn2.close()
        conn.close()


# ---------------------------------------------------------------------------
# RUN-05 & RUN-10: Janitor os.replace, non-dict run.json, nested tmp mtime
# ---------------------------------------------------------------------------
def test_run05_run10_janitor_rotation_and_mtime(tmp_path: Path) -> None:
    cfg = JanitorConfig(audit_keep=2, audit_rotate_mb=0.00001, events_rotate_mb=0.00001, events_keep=2, tmp_days=1)
    audit_dir = tmp_path / ".ra"
    audit_dir.mkdir()
    (audit_dir / "janitor_audit.jsonl").write_text("x" * 100, encoding="utf-8")
    (audit_dir / "janitor_audit.jsonl.1").write_text("old1", encoding="utf-8")
    (audit_dir / "janitor_audit.jsonl.2").write_text("old2", encoding="utf-8")
    stats = {"audit_rotated": 0, "rotated": 0, "tmp_removed": 0}
    _rotate_audit(tmp_path, cfg, stats)
    assert stats["audit_rotated"] == 1
    assert (audit_dir / "janitor_audit.jsonl.1").read_text(encoding="utf-8") == "x" * 100

    sess = audit_dir / "sessions" / "s1"
    sess.mkdir(parents=True)
    (sess / "events.jsonl").write_text("e" * 100, encoding="utf-8")
    (sess / "events.jsonl.1").write_text("e1", encoding="utf-8")
    _rotate_events(tmp_path, cfg, stats)
    assert stats["rotated"] == 1

    # RUN-10: non-dict run.json should not raise AttributeError.
    (sess / "run.json").write_text("[]", encoding="utf-8")
    assert _session_age_days(sess) >= 0.0

    # RUN-10: _sweep_tmp preserves dir with fresh nested file.
    tmp_dir = tmp_path / "tmp" / "nested_dir"
    tmp_dir.mkdir(parents=True)
    nested_file = tmp_dir / "fresh.txt"
    nested_file.write_text("hi", encoding="utf-8")
    old_ts = time.time() - 10 * 86400.0
    os.utime(tmp_dir, (old_ts, old_ts))
    _sweep_tmp(tmp_path, cfg, stats)
    assert nested_file.exists()
    assert stats["tmp_removed"] == 0


# ---------------------------------------------------------------------------
# RUN-06: stage_rerun uses hub.has_active_output_dir and preserves metadata
# ---------------------------------------------------------------------------
def test_run06_stage_rerun_delegates_and_preserves_metadata(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / "platform.db")
    proj = store.ensure_project(tmp_path)
    out_dir = tmp_path / "writing_outputs" / "paper1"
    out_dir.mkdir(parents=True)

    hub = MagicMock()
    hub.has_active_output_dir.return_value = None

    task_record = {
        "id": "orig-1",
        "query": "write paper",
        "output_dir": str(out_dir),
        "metadata": {
            "model": "gpt-4o",
            "provider": "openai",
            "permission_mode": "supervised",
            "title": "My Paper",
        },
    }
    start_paper_stage_rerun(
        cwd=tmp_path,
        store=store,
        hub=hub,
        project=proj,
        task_record=task_record,
        start_from_stage="assemble",
    )
    hub.has_active_output_dir.assert_called_once_with(out_dir)
    call_kw = hub.start.call_args.kwargs
    assert call_kw["metadata"]["model"] == "gpt-4o"
    assert call_kw["metadata"]["provider"] == "openai"
    assert call_kw["metadata"]["permission_mode"] == "supervised"

    hub.has_active_output_dir.return_value = "other-task"
    with pytest.raises(RuntimeError, match="正在运行的任务"):
        start_paper_stage_rerun(
            cwd=tmp_path,
            store=store,
            hub=hub,
            project=proj,
            task_record=task_record,
            start_from_stage="assemble",
        )


# ---------------------------------------------------------------------------
# RUN-08 & RUN-11: SourceStore LIKE escaping + GB18030 + analysis workbook close
# ---------------------------------------------------------------------------
def test_run08_run11_sources_and_analysis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ss = SourceStore(tmp_path / "sources.db")
    gb_file = tmp_path / "gb.txt"
    gb_file.write_bytes("混凝土抗压强度试验报告".encode("gb18030"))
    rec = ss.ingest_file(gb_file)
    assert rec["chunks"] >= 1

    # Literal '%' should not match unrelated chunks in LIKE fallback.
    hits = ss.search("%")
    assert hits == []

    # RUN-11: schema_for_file closes openpyxl workbook even when reading fails.
    import openpyxl

    closed = False

    class FakeWorkbook:
        sheetnames = ["Sheet1"]

        def __getitem__(self, _name: str):
            raise RuntimeError("corrupt sheet")

        def close(self) -> None:
            nonlocal closed
            closed = True

    monkeypatch.setattr(openpyxl, "load_workbook", lambda *_a, **_kw: FakeWorkbook())
    xlsx = tmp_path / "bad.xlsx"
    xlsx.write_bytes(b"PK\x03\x04")
    with pytest.raises(RuntimeError, match="corrupt sheet"):
        schema_for_file(xlsx)
    assert closed
