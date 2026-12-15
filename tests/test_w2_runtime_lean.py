"""Wave 2 runtime & web leanness, schema v13, async SQLite, and telemetry tests."""

from __future__ import annotations

import ast
import sqlite3
import time
from collections import deque
from contextlib import closing
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from research_assistant.runtime.platform_schema import SCHEMA_VERSION
from research_assistant.runtime.platform_store import PlatformStore
from research_assistant.web import chat_state
from research_assistant.web.routes import router as api_router


def test_schema_v13_fresh_and_legacy_migration(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.sqlite3"
    # Simulate a pre-v13 DB missing source_session_id index and project_id/usage_json cols.
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.executescript(
            """
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE projects (id TEXT PRIMARY KEY, root TEXT NOT NULL UNIQUE, name TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL);
            CREATE TABLE tasks (id TEXT PRIMARY KEY, project_id TEXT NOT NULL, query TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL, output_dir TEXT, metadata_json TEXT NOT NULL DEFAULT '{}', error TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, updated_at REAL NOT NULL, started_at REAL, finished_at REAL);
            CREATE TABLE task_steps (task_id TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL, depends_on_json TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'pending', started_at REAL, finished_at REAL, error TEXT NOT NULL DEFAULT '', PRIMARY KEY(task_id, id));
            CREATE TABLE job_queue (id TEXT PRIMARY KEY, project_id TEXT NOT NULL, task_id TEXT, workflow_id TEXT NOT NULL, payload_json TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 3, run_after REAL NOT NULL, lease_until REAL, last_error TEXT NOT NULL DEFAULT '', priority INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL);
            CREATE TABLE session_meta (session_id TEXT PRIMARY KEY, pinned INTEGER NOT NULL DEFAULT 0, archived INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL);
            CREATE TABLE artifacts (session_id TEXT NOT NULL, path TEXT NOT NULL, name TEXT NOT NULL, ext TEXT NOT NULL DEFAULT '', size INTEGER NOT NULL DEFAULT 0, mtime REAL NOT NULL DEFAULT 0, PRIMARY KEY(session_id, path));
            INSERT INTO session_meta(session_id, pinned, archived, updated_at) VALUES('s1', 1, 0, 1.0);
            """
        )

    PlatformStore(db_path)
    assert SCHEMA_VERSION >= 13
    with closing(sqlite3.connect(db_path)) as conn, conn:
        ver = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
        assert ver == str(SCHEMA_VERSION)
        indexes = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        assert "idx_tasks_source_session" in indexes
        assert "idx_session_meta_project" in indexes
        assert "idx_artifacts_project" in indexes
        sm_cols = {row[1] for row in conn.execute("PRAGMA table_info(session_meta)").fetchall()}
        art_cols = {row[1] for row in conn.execute("PRAGMA table_info(artifacts)").fetchall()}
        assert {"project_id", "usage_json"} <= sm_cols
        assert "project_id" in art_cols
        # Existing row preserved across migration.
        row = conn.execute("SELECT pinned FROM session_meta WHERE session_id='s1'").fetchone()
        assert row is not None and row[0] == 1


def test_ghost_routes_pruned_while_active_routes_kept(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    app = FastAPI()
    app.include_router(api_router, prefix="/api")
    app.state.platform_store = store
    app.state.project = project
    app.state.cwd = tmp_path

    with TestClient(app) as client:
        for method, path in (
            ("GET", "/api/threads"),
            ("POST", "/api/threads"),
            ("GET", "/api/scheduler/triggers"),
            ("POST", "/api/scheduler/triggers"),
            ("GET", "/api/scheduler/jobs"),
            ("GET", "/api/research/claims"),
            ("GET", "/api/research/runs"),
            ("GET", "/api/research/provenance"),
            ("GET", "/api/agent-runs"),
            ("GET", "/api/project/search?q=x"),
            ("GET", "/api/project/activity"),
            ("GET", "/api/project/usage"),
            ("GET", "/api/runs/search"),
        ):
            resp = client.request(method, path)
            assert resp.status_code in {404, 405}, f"{method} {path} returned {resp.status_code}"

        assert client.get("/api/project/home").status_code == 200
        assert client.get("/api/tasks").status_code == 200
        assert client.get("/api/research/rebuttal").status_code == 200


def test_like_wildcards_escaped_in_search_methods(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    pid = project["id"]

    # Artifacts search
    (tmp_path / "100%_real.txt").write_text("a", encoding="utf-8")
    (tmp_path / "1000_fake.txt").write_text("b", encoding="utf-8")
    store.upsert_artifact("s1", tmp_path / "100%_real.txt", workspace=tmp_path, project_id=pid)
    store.upsert_artifact("s1", tmp_path / "1000_fake.txt", workspace=tmp_path, project_id=pid)
    hits = store.search_artifacts("100%")
    assert [h["name"] for h in hits] == ["100%_real.txt"]

    # Runs search & project search
    store.create_task(task_id="t1", project_id=pid, query="50%_drop", mode="single")
    store.create_task(task_id="t2", project_id=pid, query="500_drop", mode="single")
    run_hits = store.search_runs(pid, query="50%")
    assert [r["id"] for r in run_hits["items"]] == ["t1"]
    proj_hits = store.search_project(pid, "50%")
    assert [r["id"] for r in proj_hits] == ["t1"]


def test_single_transaction_for_project_home_create_steps_and_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    pid = project["id"]
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    for i in range(5):
        (out_dir / f"f{i}.md").write_text(f"content {i}", encoding="utf-8")

    real_connect = sqlite3.connect
    connect_calls = 0

    def _counting_connect(*args, **kwargs):
        nonlocal connect_calls
        connect_calls += 1
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", _counting_connect)

    store.create_task(task_id="t1", project_id=pid, query="q", mode="pipeline", output_dir=str(out_dir))
    connect_calls = 0
    store.create_steps("t1", [{"id": f"s{i}", "title": f"S{i}", "role": "writer"} for i in range(6)])
    assert connect_calls == 1

    connect_calls = 0
    indexed = store.index_task_artifacts(project_id=pid, output_dir=out_dir, task_id="t1")
    assert len(indexed) == 5
    assert connect_calls == 2  # 1 for project root lookup + 1 for transaction

    connect_calls = 0
    home = store.project_home(pid)
    assert home["project"]["id"] == pid
    assert connect_calls == 1


def test_session_lru_and_ttl_eviction() -> None:
    reg = chat_state._ScopedSessionDict(max_inactive=3, ttl_seconds=60.0)
    ws = "ws-test"
    old_handle = chat_state._TurnHandle(status="complete")
    old_handle.frames.append({"type": "text", "delta": "hi"})
    reg.set_scoped(ws, "s-old", {"last": old_handle})

    # Active handle must survive eviction even when capacity exceeded.
    active_handle = chat_state._TurnHandle(status="running", observers=1)
    reg.set_scoped(ws, "s-active", {"last": active_handle})

    for i in range(4):
        h = chat_state._TurnHandle(status="complete")
        h.frames = deque([{"seq": i}])
        reg.set_scoped(ws, f"s-{i}", {"last": h})

    assert reg.has_scoped(ws, "s-active")
    assert not reg.has_scoped(ws, "s-old")
    assert len(old_handle.frames) == 0  # frame ring cleared on eviction

    # TTL eviction
    evicted = reg.evict_inactive(now=time.monotonic() + 120.0)
    assert evicted == 3
    assert reg.has_scoped(ws, "s-active")


def test_chat_usage_telemetry_and_flags_preservation(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    pid = project["id"]

    store.record_chat_usage(
        project_id=pid, session_id="chat-1", cost_usd=0.05, total_tokens=1200,
        turns=1, elapsed_seconds=2.5, model="gpt-4o",
    )
    store.record_chat_usage(
        project_id=pid, session_id="chat-1", cost_usd=0.03, total_tokens=800,
        turns=1, elapsed_seconds=1.5, model="gpt-4o",
    )
    # Toggling pin must not wipe accumulated usage_json.
    flags = store.set_session_flags("chat-1", pinned=True, project_id=pid)
    assert flags["pinned"] is True

    usage = store.resource_usage(pid)
    assert usage["summary"]["cost_usd"] == pytest.approx(0.08, abs=1e-4)
    assert usage["summary"]["total_tokens"] == 2000
    assert usage["summary"]["turns"] == 2
    assert any(r["role"] == "chat" and r["total_tokens"] == 2000 for r in usage["by_role"])


def test_reconcile_startup_state(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    pid = project["id"]

    stuck = store.create_analysis_run(project_id=pid, script_path="a.py")
    done = store.create_analysis_run(project_id=pid, script_path="b.py")
    store.finish_analysis_run(done["id"], status="complete")

    pending_ap = store.create_agent_approval(project_id=pid, tool_name="run_python", summary="run")
    resolved_ap = store.create_agent_approval(project_id=pid, tool_name="write_file", summary="write")
    store.resolve_agent_approval(resolved_ap["id"], pid, approved=True)

    counts = store.reconcile_startup_state()
    assert counts["analysis_runs"] == 1
    assert counts["agent_approvals"] == 1

    runs = {r["id"]: r for r in store.list_analysis_runs(pid)}
    assert runs[stuck["id"]]["status"] == "interrupted"
    assert runs[stuck["id"]]["finished_at"] is not None
    assert runs[done["id"]]["status"] == "complete"

    approvals = {a["id"]: a for a in store.list_agent_approvals(pid, status=None)}
    assert approvals[pending_ap["id"]]["status"] == "expired"
    assert approvals[pending_ap["id"]]["resolved_at"] is not None
    assert approvals[resolved_ap["id"]]["status"] == "approved"


def test_ws_chat_refactored_and_keeps_functions_lean() -> None:
    chat_src = Path("research_assistant/web/chat.py").read_text(encoding="utf-8")
    assert "build_workflow_extension" not in chat_src
    tree = ast.parse(chat_src)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name != "build_idea_brief":
            loc = (node.end_lineno or node.lineno) - node.lineno + 1
            assert loc <= 150, f"{node.name} is {loc} LOC (>150)"
