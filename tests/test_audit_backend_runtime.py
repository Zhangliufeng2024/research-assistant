"""Regression tests for backend & runtime P1 audit fixes."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from research_assistant.artifacts.versioning import ArtifactVersionStore
from research_assistant.context.sources import SourceStore
from research_assistant.context.zotero import _open_zotero_readonly_copy
from research_assistant.kernel.approval import ToolApprovalRequest
from research_assistant.kernel.memory import _PATH_LOCKS, MemoryStore, _canonical_lock_key
from research_assistant.mcp_client import McpServerConnection, connect_mcp_servers
from research_assistant.pipeline.artifacts import ArtifactStore
from research_assistant.runtime import PlatformStore
from research_assistant.runtime.approval_push import _BACKGROUND_TASKS, push_platform_approval
from research_assistant.runtime.evidence_trace import generate_evidence_trace
from research_assistant.tools import browser_automation as ba_mod
from research_assistant.tools import citation_import as ci_mod
from research_assistant.tools.browser_automation import BrowserAutomation
from research_assistant.tools.registry import ToolRegistry

# ---------------------------------------------------------------------------
# 1. pipeline/artifacts.py — per-item resilience
# ---------------------------------------------------------------------------


def test_artifact_store_skips_only_corrupt_entries(tmp_path: Path) -> None:
    good_file = tmp_path / "good.txt"
    good_file.write_text("ok", encoding="utf-8")
    store = ArtifactStore(tmp_path)
    entry = store.register("good", good_file, stage="plan")

    manifest_path = tmp_path / ".ra" / "artifacts" / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "artifacts": [
                    entry.to_dict(),
                    {"key": "missing_fields"},
                    "not-a-dict",
                    {"key": "", "path": "x", "sha256": "y", "stage": "plan"},
                ]
            }
        ),
        encoding="utf-8",
    )

    reloaded = ArtifactStore(tmp_path)
    assert reloaded.is_valid("good")
    assert reloaded.get("missing_fields") is None

    manifest_path.write_text("[]", encoding="utf-8")
    assert ArtifactStore(tmp_path).get("good") is None


# ---------------------------------------------------------------------------
# 2. artifacts/versioning.py — fsync + corrupt events.jsonl recovery
# ---------------------------------------------------------------------------


def test_versioning_append_fsync_and_corrupt_event_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    fsync_calls: list[int] = []
    real_fsync = os.fsync

    def spy_fsync(fd: int) -> None:
        fsync_calls.append(fd)
        real_fsync(fd)

    monkeypatch.setattr("research_assistant.artifacts.versioning.os.fsync", spy_fsync)

    store = ArtifactVersionStore(tmp_path)
    f = tmp_path / "doc.txt"
    f.write_text("v1", encoding="utf-8")
    rec1 = store.record(f, None, b"v1", tool="write_file")
    assert rec1 is not None

    f.write_text("v2", encoding="utf-8")
    rec2 = store.record(f, b"v1", b"v2", tool="edit_file")
    assert rec2 is not None
    assert len(fsync_calls) >= 1

    # Append a crash-torn trailing line WITHOUT newline and a non-dict JSON line
    with store.events_path.open("a", encoding="utf-8") as fh:
        fh.write("[1, 2, 3]\n")
        fh.write('{"op":"record","record":{"id":"torn"')  # no trailing newline

    reloaded = ArtifactVersionStore(tmp_path)
    items = reloaded.list()
    ids = {item["id"] for item in items}
    assert rec1["id"] in ids
    assert rec2["id"] in ids
    backups = list(store.root.glob("events.jsonl.corrupt.*"))
    assert len(backups) == 1

    # Appending another event after recovery must succeed cleanly
    f.write_text("v3", encoding="utf-8")
    rec3 = reloaded.record(f, b"v2", b"v3", tool="edit_file")
    assert rec3 is not None
    assert rec3["id"] in {item["id"] for item in ArtifactVersionStore(tmp_path).list()}


# ---------------------------------------------------------------------------
# 3. kernel/memory.py — process-wide path lock registry
# ---------------------------------------------------------------------------


def test_memory_store_process_wide_locks_prevent_concurrent_loss(tmp_path: Path) -> None:
    n_threads = 6
    barrier = threading.Barrier(n_threads)
    errors: list[BaseException] = []
    user_mem = tmp_path / "user_memory.json"

    def worker(idx: int) -> None:
        try:
            store = MemoryStore(tmp_path, include_user=True, user_path=user_mem)
            barrier.wait(timeout=5.0)
            store.add(f"workspace fact {idx}")
            store.add(f"user fact {idx}", scope="user")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)

    assert not errors
    final = MemoryStore(tmp_path, include_user=True, user_path=user_mem)
    assert len(final.all_entries()) == n_threads * 2
    ws_key = _canonical_lock_key(tmp_path / ".ra" / "memory.json")
    assert ws_key in _PATH_LOCKS


# ---------------------------------------------------------------------------
# 4. runtime/approval_push.py — tracked background tasks & exception logging
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_approval_push_tracks_tasks_and_logs_failures(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _FailingStore:
        def create_agent_approval(self, **_kw: Any) -> None:
            raise RuntimeError("db unavailable")

    class _DummyHub:
        async def publish(self, _task_id: str, _frame: dict[str, Any]) -> None:
            return None

    handle = type("Handle", (), {"task_id": "t-1", "approval_request_id": None})()
    req = ToolApprovalRequest(tool_name="bash", arguments={"command": "ls"}, request_id="r-1")

    with caplog.at_level("ERROR"):
        push_platform_approval(
            store=_FailingStore(),
            hub=_DummyHub(),
            handle=handle,
            project_id="p-1",
            task_metadata={},
            request=req,
        )
        assert len(_BACKGROUND_TASKS) >= 1
        await asyncio.sleep(0.05)

    assert not _BACKGROUND_TASKS
    assert any("审批请求持久化或广播失败" in rec.message for rec in caplog.records)


# ---------------------------------------------------------------------------
# 5. store_research.py + evidence_trace.py
# ---------------------------------------------------------------------------


def test_mark_source_stale_atomic_idempotent_and_updates_claims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    pid = store.ensure_project(tmp_path)["id"]
    claim = store.create_claim(project_id=pid, text="Supported claim", status="confirmed")
    ev = store.create_evidence(project_id=pid, source_id="src-1", excerpt="quote")
    store.link_evidence(project_id=pid, claim_id=claim["id"], evidence_id=ev["id"])

    res1 = store.mark_source_stale(project_id=pid, source_id="src-1", reason="source deleted")
    assert res1 == {"claims": 1, "evidence": 1}

    updated_claim = store.list_claims(pid)[0]
    assert updated_claim["status"] == "needs_review"
    assert updated_claim["metadata"]["stale"] is True
    assert updated_claim["metadata"]["stale_reason"] == "source deleted"
    updated_ev = store.list_evidence(pid)[0]
    assert updated_ev["metadata"]["stale"] is True

    # Idempotent on repeated calls: only 1 open quality_item per claim
    res2 = store.mark_source_stale(project_id=pid, source_id="src-1", reason="source updated")
    assert res2 == {"claims": 1, "evidence": 1}
    q_items = store.list_quality_items(pid, status="open", object_type="claim", object_id=claim["id"])
    assert len(q_items) == 1
    assert q_items[0]["message"] == "source updated"

    # Atomicity: if quality_items insert fails mid-transaction, evidence & claim roll back
    claim2 = store.create_claim(project_id=pid, text="Clean claim", status="confirmed")
    ev2 = store.create_evidence(project_id=pid, source_id="src-2", excerpt="quote 2")
    store.link_evidence(project_id=pid, claim_id=claim2["id"], evidence_id=ev2["id"])

    with store._lock, store._connect() as conn:
        conn.execute(
            "CREATE TRIGGER fail_qi_insert BEFORE INSERT ON quality_items "
            f"WHEN NEW.object_id = '{claim2['id']}' "
            "BEGIN SELECT RAISE(ABORT, 'simulated failure'); END;",
        )
    with pytest.raises(sqlite3.IntegrityError, match="simulated failure"):
        store.mark_source_stale(project_id=pid, source_id="src-2", reason="boom")

    clean_claim = next(c for c in store.list_claims(pid) if c["id"] == claim2["id"])
    clean_ev = next(e for e in store.list_evidence(pid) if e["id"] == ev2["id"])
    assert clean_claim["status"] == "confirmed"
    assert "stale" not in clean_claim["metadata"]
    assert "stale" not in clean_ev["metadata"]


def test_evidence_trace_scopes_task_strictly_and_paginates_past_1000(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    pid = store.ensure_project(tmp_path)["id"]
    store.create_task(task_id="task-a", project_id=pid, query="qa", mode="pipeline")
    store.create_task(task_id="task-b", project_id=pid, query="qb", mode="pipeline")

    # Task-scoped claim linked to untagged evidence -> linked evidence MUST appear;
    # untagged claim & untagged orphan evidence MUST NOT appear by default.
    c_a = store.create_claim(project_id=pid, text="Task A Claim", metadata={"task_id": "task-a"})
    c_untagged = store.create_claim(project_id=pid, text="Untagged Claim")
    ev_linked = store.create_evidence(
        project_id=pid, source_id="src-linked", source_anchor="Linked Doc", excerpt="Linked excerpt",
    )
    ev_orphan_untagged = store.create_evidence(
        project_id=pid, source_id="src-orphan", source_anchor="Orphan Doc", excerpt="Orphan excerpt",
    )
    store.link_evidence(project_id=pid, claim_id=c_a["id"], evidence_id=ev_linked["id"])
    run_untagged = store.create_analysis_run(project_id=pid, script_path="untagged.py")
    store.finish_analysis_run(run_untagged["id"], status="complete", exit_code=0)

    out_path = generate_evidence_trace(store, pid, tmp_path / "trace1", task_id="task-a")
    assert out_path is not None
    content = out_path.read_text(encoding="utf-8")
    assert "Task A Claim" in content
    assert "Linked Doc" in content
    assert c_untagged["id"] not in content
    assert "Untagged Claim" not in content
    assert ev_orphan_untagged["id"] not in content
    assert run_untagged["id"] not in content

    # Pagination past 1000 rows
    with store._lock, store._connect() as conn:
        now = time.time()
        conn.executemany(
            "INSERT INTO claims(id, project_id, text, status, metadata_json, created_at, updated_at) "
            "VALUES(?, ?, ?, 'proposed', '{}', ?, ?)",
            [(f"c-bulk-{i:04d}", pid, f"Bulk Claim {i}", now, now) for i in range(1005)],
        )
        conn.executemany(
            "INSERT INTO evidence(id, project_id, source_id, source_anchor, excerpt, kind, metadata_json, created_at, updated_at) "
            "VALUES(?, ?, ?, ?, ?, 'source', '{}', ?, ?)",
            [(f"e-bulk-{i:04d}", pid, f"s-{i}", f"A-{i}", f"Ex-{i}", now, now) for i in range(1005)],
        )

    assert len(store.list_all_claims(pid)) == 1007
    assert len(store.list_all_evidence(pid)) == 1007
    out_all = generate_evidence_trace(store, pid, tmp_path / "trace2")
    assert out_all is not None
    all_text = out_all.read_text(encoding="utf-8")
    assert "**Claims**: 1007 | **Evidence**: 1007" in all_text


# ---------------------------------------------------------------------------
# 6. mcp_client.py — cancellation safety
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mcp_connect_and_connect_servers_cleanup_on_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    echo_server = str(Path(__file__).parent / "fixtures" / "mcp_echo_server.py")

    # 1. Cancel connect() mid-handshake -> subprocess must be closed/cleaned up
    conn = McpServerConnection("slow", sys.executable, [echo_server])

    async def hanging_init() -> None:
        await asyncio.sleep(10)

    monkeypatch.setattr(conn, "_initialize", hanging_init)
    task = asyncio.create_task(conn.connect())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert conn._proc is None

    # 2. Cancel connect_mcp_servers during list_tools on 2nd server -> 1st & 2nd both closed
    closed_names: list[str] = []
    real_close = McpServerConnection.close

    async def spy_close(self: McpServerConnection) -> None:
        closed_names.append(self.name)
        await real_close(self)

    monkeypatch.setattr(McpServerConnection, "close", spy_close)

    real_list_tools = McpServerConnection.list_tools

    async def cancel_on_second(self: McpServerConnection) -> list[dict[str, Any]]:
        if self.name == "srv2":
            raise asyncio.CancelledError()
        return await real_list_tools(self)

    monkeypatch.setattr(McpServerConnection, "list_tools", cancel_on_second)
    servers = [
        {"name": "srv1", "command": sys.executable, "args": [echo_server]},
        {"name": "srv2", "command": sys.executable, "args": [echo_server]},
    ]
    with pytest.raises(asyncio.CancelledError):
        await connect_mcp_servers(ToolRegistry(work_dir=str(Path(__file__).parent)), servers)
    assert set(closed_names) == {"srv1", "srv2"}


# ---------------------------------------------------------------------------
# 7. api.py — finally guard if tool_registry fails after llm_client creation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_api_closes_llm_client_when_tool_registry_init_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_assistant.api as api_mod

    closed = {"llm": False}

    class _DummyLlm:
        async def close(self) -> None:
            closed["llm"] = True

    monkeypatch.setattr(api_mod, "build_llm_client", lambda **_kw: _DummyLlm())

    async def boom_tools(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError("tool init failed")

    monkeypatch.setattr(api_mod, "build_tool_registry_async", boom_tools)

    updates = [
        u
        async for u in api_mod.generate_paper(
            query="test",
            cwd=str(tmp_path),
            api_key="dummy-key",
            multi_agent=False,
        )
    ]
    assert closed["llm"] is True
    assert any(
        u.get("status") == "failed" and "tool init failed" in str(u.get("errors", []))
        for u in updates
    )


# ---------------------------------------------------------------------------
# 8. tools/browser_automation.py — streaming IP-pinned download
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_browser_streaming_download_pins_ip_and_enforces_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("RA_BROWSER_ALLOW_PRIVATE", raising=False)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
    )

    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        if request.url.path == "/ok.bin":
            return httpx.Response(200, content=b"hello-stream")
        if request.url.path == "/huge-header.bin":
            return httpx.Response(200, content=b"x", headers={"Content-Length": "999999"})
        if request.url.path == "/huge-stream.bin":
            return httpx.Response(200, content=b"A" * 100)
        if request.url.path == "/evil-redir":
            return httpx.Response(302, headers={"Location": "http://127.0.0.1/secret"})
        return httpx.Response(404)

    browser = BrowserAutomation(tmp_path)
    monkeypatch.setattr(
        browser,
        "_async_http_client",
        lambda timeout_s: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    monkeypatch.setattr(ba_mod, "_MAX_DOWNLOAD_BYTES", 32)

    saved = await browser._download_via_request("https://example.com/ok.bin", "", 5000)
    assert saved.read_bytes() == b"hello-stream"
    assert seen_requests[0].url.host == "93.184.216.34"
    assert seen_requests[0].headers.get("host") == "example.com"
    assert seen_requests[0].extensions.get("sni_hostname") == "example.com"

    with pytest.raises(RuntimeError, match="大小限制"):
        await browser._download_via_request("https://example.com/huge-header.bin", "", 5000)

    with pytest.raises(RuntimeError, match="大小限制"):
        await browser._download_via_request("https://example.com/huge-stream.bin", "", 5000)
    assert not list((tmp_path / "browser" / "downloads").glob("*.tmp"))

    with pytest.raises(ValueError, match="内网"):
        await browser._download_via_request("https://example.com/evil-redir", "", 5000)


# ---------------------------------------------------------------------------
# 9. tools/citation_import.py — streaming PDF download
# ---------------------------------------------------------------------------


def test_citation_import_streaming_pdf_size_cap_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
    )
    monkeypatch.setattr(ci_mod, "_MAX_PDF_BYTES", 64)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/big-header.pdf":
            return httpx.Response(200, content=b"%PDF-1.4", headers={"Content-Length": "128"})
        if request.url.path == "/big-stream.pdf":
            return httpx.Response(200, content=b"%PDF-1.4\n" + b"0" * 100)
        return httpx.Response(200, content=b"%PDF-1.4\nok")

    uploads = tmp_path / "uploads"
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError, match="exceeds 50 MB"):
            ci_mod.download_oa_pdf("https://example.org/big-header.pdf", uploads, client=client)
        with pytest.raises(ValueError, match="exceeds 50 MB"):
            ci_mod.download_oa_pdf("https://example.org/big-stream.pdf", uploads, client=client)
        ok_path = ci_mod.download_oa_pdf("https://example.org/ok.pdf", uploads, client=client)

    assert ok_path.read_bytes().startswith(b"%PDF-1.4")
    assert not list(uploads.glob("*.tmp"))


# ---------------------------------------------------------------------------
# 10. context/zotero.py — SQLite online backup sees live WAL frames
# ---------------------------------------------------------------------------


def test_zotero_online_backup_reads_uncheckpointed_wal(tmp_path: Path) -> None:
    zotero_dir = tmp_path / "Zotero"
    zotero_dir.mkdir()
    db_path = zotero_dir / "zotero.sqlite"

    live = sqlite3.connect(str(db_path))
    live.execute("PRAGMA journal_mode=WAL")
    live.execute("CREATE TABLE collections (collectionID INTEGER PRIMARY KEY, collectionName TEXT)")
    live.execute("INSERT INTO collections VALUES (1, 'Initial')")
    live.commit()
    # Write a second committed transaction into WAL while live connection stays open
    live.execute("INSERT INTO collections VALUES (2, 'FromLiveWAL')")
    live.commit()

    try:
        with _open_zotero_readonly_copy(zotero_dir) as ro_conn:
            names = [
                r["collectionName"]
                for r in ro_conn.execute(
                    "SELECT collectionName FROM collections ORDER BY collectionID"
                ).fetchall()
            ]
        assert names == ["Initial", "FromLiveWAL"]
    finally:
        live.close()


# ---------------------------------------------------------------------------
# 11. context/sources.py — list_all_sources + parsed-embedding cache
# ---------------------------------------------------------------------------


def test_sources_list_all_and_embedding_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_assistant.context.sources as sources_mod

    store = SourceStore(tmp_path / "sources.sqlite3")
    with store._lock, store._connect() as conn:
        now = time.time()
        conn.executemany(
            "INSERT INTO sources(id, name, kind, created_at, chunk_count, file_path, source_type) "
            "VALUES(?, ?, 'text', ?, 0, '', 'general')",
            [(f"src-{i:04d}", f"doc-{i:04d}.txt", now + i * 0.001) for i in range(520)],
        )

    assert len(store.list_sources(limit=1000)) == 500
    all_sources = store.list_all_sources()
    assert len(all_sources) == 520

    class _FakeEmb:
        model = "fake"

        def embed(self, _text: str) -> list[float]:
            return [1.0, 0.0]

        def embed_many(self, texts: list[str]) -> list[list[float]]:
            return [[1.0, 0.0] for _ in texts]

    monkeypatch.setattr(sources_mod, "_get_embedder", lambda: _FakeEmb())
    doc = tmp_path / "vec.txt"
    doc.write_text("cached embedding test document", encoding="utf-8")
    ingested = store.ingest_file(doc)

    # First search populates _embedding_cache
    hits1 = store.search("unrelated-query", mode="semantic")
    assert hits1
    assert len(store._embedding_cache) == 1

    # Second search must hit cache without calling json.loads on stored vectors
    load_calls = 0
    real_loads = json.loads

    def spy_loads(s: str, *args: Any, **kwargs: Any) -> Any:
        nonlocal load_calls
        load_calls += 1
        return real_loads(s, *args, **kwargs)

    monkeypatch.setattr(sources_mod.json, "loads", spy_loads)
    hits2 = store.search("unrelated-query", mode="semantic")
    assert hits2
    assert load_calls == 0

    # Deleting source invalidates cache
    assert store.delete_source(ingested["id"])
    assert len(store._embedding_cache) == 0
