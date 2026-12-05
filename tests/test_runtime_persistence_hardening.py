"""Regression tests for DD-04 runtime persistence and versioning hardening."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from research_assistant.artifacts.versioning import (
    _INDEX_LOCK,
    ArtifactVersionStore,
    VersionIndexError,
)
from research_assistant.runtime import DurableScheduler, PlatformStore


def _expire_leases(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("UPDATE job_queue SET lease_until = ?", (time.time() - 5.0,))
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 1. SQLite queue worker_id ownership (store_queue.py & scheduler.py)
# ---------------------------------------------------------------------------


class TestQueueWorkerOwnership:
    def test_complete_fail_defer_reject_mismatched_worker(self, tmp_path: Path) -> None:
        db = tmp_path / ".ra" / "platform.sqlite3"
        store = PlatformStore(db)
        project = store.ensure_project(tmp_path)
        job = store.enqueue_job(project_id=project["id"], workflow_id="single", max_attempts=3)

        claimed1 = store.claim_job(worker_id="w1", lease_seconds=10)
        assert claimed1 is not None

        # Simulate lease expiration and reclaim by w2.
        _expire_leases(db)
        claimed2 = store.claim_job(worker_id="w2", lease_seconds=30)
        assert claimed2 is not None
        assert claimed2["payload"]["_worker_id"] == "w2"
        assert claimed2["attempts"] == 2

        # Stale worker w1 cannot complete, fail, or defer w2's job.
        assert store.complete_job(job["id"], worker_id="w1") is False
        assert store.fail_job(job["id"], error="stale fail", worker_id="w1") is None
        assert store.defer_job(job["id"], delay=1.0, reason="stale defer", worker_id="w1") is None

        current = store.list_jobs(project["id"])[0]
        assert current["status"] == "running"
        assert current["attempts"] == 2
        assert current["last_error"] == ""
        assert current["payload"]["_worker_id"] == "w2"

        # Current owner w2 can defer, reclaim, fail (retry), and finally complete.
        deferred = store.defer_job(job["id"], delay=0.25, reason="busy", worker_id="w2")
        assert deferred is not None
        assert deferred["status"] == "queued"
        assert deferred["attempts"] == 1

        # Calling defer/complete/fail with worker_id while queued must be rejected.
        assert store.complete_job(job["id"], worker_id="w2") is False
        assert store.fail_job(job["id"], error="not running", worker_id="w2") is None
        assert store.defer_job(job["id"], reason="not running", worker_id="w2") is None

        with store._connect() as conn:
            conn.execute("UPDATE job_queue SET run_after = 0 WHERE id = ?", (job["id"],))
        reclaimed = store.claim_job(worker_id="w2", lease_seconds=30)
        assert reclaimed is not None and reclaimed["attempts"] == 2

        failed = store.fail_job(job["id"], error="transient", retry_delay=0.25, worker_id="w2")
        assert failed is not None and failed["status"] == "queued"

        with store._connect() as conn:
            conn.execute("UPDATE job_queue SET run_after = 0 WHERE id = ?", (job["id"],))
        reclaimed2 = store.claim_job(worker_id="w3", lease_seconds=30)
        assert reclaimed2 is not None
        assert store.complete_job(job["id"], worker_id="w2") is False
        assert store.complete_job(job["id"], worker_id="w3") is True
        assert store.list_jobs(project["id"])[0]["status"] == "complete"

    def test_scheduler_passes_worker_id_on_complete_fail_and_defer(self) -> None:
        class _RecordingStore:
            def __init__(self, *, allow_lease: bool = True) -> None:
                self.allow_lease = allow_lease
                self.calls: list[tuple[str, str, str | None]] = []

            def acquire_resource_lease(self, **_kwargs: Any) -> dict[str, Any] | None:
                return {"id": "lease-1"} if self.allow_lease else None

            def renew_job_lease(self, _job_id: str, *, worker_id: str | None = None, lease_seconds: float = 300) -> bool:
                return True

            def renew_resource_lease(self, _lease_id: str, *, lease_seconds: float = 3600) -> bool:
                return True

            def release_resource_lease(self, _lease_id: str) -> bool:
                return True

            def complete_job(self, job_id: str, worker_id: str | None = None) -> bool:
                self.calls.append(("complete", str(job_id), worker_id))
                return True

            def fail_job(
                self, job_id: str, *, error: str, retry_delay: float = 30.0,
                worker_id: str | None = None,
            ) -> dict[str, Any]:
                self.calls.append(("fail", str(job_id), worker_id))
                return {"id": job_id, "status": "failed"}

            def defer_job(
                self, job_id: str, *, delay: float = 2.0, reason: str = "",
                worker_id: str | None = None,
            ) -> dict[str, Any]:
                self.calls.append(("defer", str(job_id), worker_id))
                return {"id": job_id, "status": "queued"}

        async def main() -> None:
            # 1. complete_job path
            s_ok = _RecordingStore(allow_lease=True)
            sched_ok = DurableScheduler(s_ok, worker_id="worker-alpha")

            async def ok_dispatch(_job: dict[str, Any]) -> None:
                return None

            sched_ok.register("wf", ok_dispatch)
            await sched_ok._run_claimed({"id": "j1", "workflow_id": "wf", "payload": {}})
            assert s_ok.calls == [("complete", "j1", "worker-alpha")]

            # 2. fail_job (dispatcher exception) & missing dispatcher path
            s_fail = _RecordingStore(allow_lease=True)
            sched_fail = DurableScheduler(s_fail, worker_id="worker-beta")

            async def boom_dispatch(_job: dict[str, Any]) -> None:
                raise RuntimeError("boom")

            sched_fail.register("wf", boom_dispatch)
            await sched_fail._run_claimed({"id": "j2", "workflow_id": "wf", "payload": {}})
            await sched_fail._run_claimed({"id": "j3", "workflow_id": "missing", "payload": {}})
            assert s_fail.calls == [
                ("fail", "j2", "worker-beta"),
                ("fail", "j3", "worker-beta"),
            ]

            # 3. defer_job (resource contention) path
            s_defer = _RecordingStore(allow_lease=False)
            sched_defer = DurableScheduler(s_defer, worker_id="worker-gamma")
            await sched_defer._run_claimed({"id": "j4", "workflow_id": "wf", "payload": {}})
            assert s_defer.calls == [("defer", "j4", "worker-gamma")]

        asyncio.run(main())


# ---------------------------------------------------------------------------
# 2. Nested transaction SAVEPOINT & WAL once at _initialize() (store_base.py)
# ---------------------------------------------------------------------------


class TestNestedTransactionSavepoints:
    def test_nested_transaction_reuses_connection_and_isolates_rollback(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        project = store.ensure_project(tmp_path)

        connect_calls = 0
        real_connect = PlatformStore._connect

        @contextmanager
        def counting_connect(self: PlatformStore):
            nonlocal connect_calls
            connect_calls += 1
            with real_connect(self) as conn:
                yield conn

        monkeypatch.setattr(PlatformStore, "_connect", counting_connect)

        with store.transaction() as outer_conn:
            outer_conn.execute(
                "INSERT INTO tasks(id, project_id, query, mode, status, created_at, updated_at) "
                "VALUES(?, ?, ?, ?, ?, ?, ?)",
                ("task-outer", project["id"], "q-outer", "single", "queued", 1.0, 1.0),
            )
            # Inner transaction rolls back via SAVEPOINT without breaking outer.
            with pytest.raises(RuntimeError, match="inner abort"):
                with store.transaction() as inner_conn:
                    assert inner_conn is outer_conn
                    inner_conn.execute(
                        "INSERT INTO tasks(id, project_id, query, mode, status, created_at, updated_at) "
                        "VALUES(?, ?, ?, ?, ?, ?, ?)",
                        ("task-rolled-back", project["id"], "q-bad", "single", "queued", 1.0, 1.0),
                    )
                    raise RuntimeError("inner abort")

            # Triple-nested savepoint that succeeds.
            with store.transaction() as mid_conn:
                assert mid_conn is outer_conn
                with store.transaction() as deep_conn:
                    assert deep_conn is outer_conn
                    deep_conn.execute(
                        "INSERT INTO tasks(id, project_id, query, mode, status, created_at, updated_at) "
                        "VALUES(?, ?, ?, ?, ?, ?, ?)",
                        ("task-inner-ok", project["id"], "q-inner", "single", "queued", 1.0, 1.0),
                    )

        assert connect_calls == 1
        assert store.get_task("task-outer") is not None
        assert store.get_task("task-inner-ok") is not None
        assert store.get_task("task-rolled-back") is None

    def test_wal_enabled_at_init_not_per_connect(self, tmp_path: Path) -> None:
        db = tmp_path / ".ra" / "platform.sqlite3"
        store = PlatformStore(db)
        executed_sql: list[str] = []
        with store._connect() as conn:
            conn.set_trace_callback(executed_sql.append)
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"
        assert not any("journal_mode = WAL" in stmt for stmt in executed_sql)


# ---------------------------------------------------------------------------
# 3. import_project_manifest PK remapping & FK updates (store_research.py)
# ---------------------------------------------------------------------------


class TestImportProjectManifestRemap:
    def test_cross_project_import_in_same_db_remaps_pks_and_fks(self, tmp_path: Path) -> None:
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        p1 = store.ensure_project(tmp_path / "p1", name="proj1")
        p2 = store.ensure_project(tmp_path / "p2", name="proj2")

        root_thread = store.create_thread(
            project_id=p1["id"], title="Root", kind="task",
        )
        turn = store.create_turn(thread_id=root_thread["id"], project_id=p1["id"], user_input="hello")
        task = store.create_task(
            task_id="task-src-1", project_id=p1["id"], query="study", mode="single",
            metadata={"thread_id": root_thread["id"], "turn_id": turn["id"]},
        )
        store.create_steps(task["id"], [{"id": "plan", "title": "Plan"}])
        child_thread = store.create_thread(
            project_id=p1["id"], title="Fork", kind="agent",
            parent_thread_id=root_thread["id"], source_task_id=task["id"],
        )
        item = store.append_agent_item(
            thread_id=root_thread["id"], project_id=p1["id"], item_type="message",
            turn_id=turn["id"], content={"text": "hi"},
        )
        agent_run = store.list_agent_runs(project_id=p1["id"])[0]
        claim = store.create_claim(project_id=p1["id"], text="Claim 1")
        evidence = store.create_evidence(project_id=p1["id"], excerpt="Evidence 1")
        store.link_evidence(project_id=p1["id"], claim_id=claim["id"], evidence_id=evidence["id"])
        research_run = store.create_research_run(project_id=p1["id"], task_id=task["id"], workflow_id="single")
        analysis_run = store.create_analysis_run(
            project_id=p1["id"], research_run_id=research_run["id"], task_id=task["id"],
        )
        review = store.review_artifact(
            project_id=p1["id"], artifact_path="out/report.md", status="pending",
            task_id=task["id"], run_id=research_run["id"], thread_id=root_thread["id"],
        )
        edge1 = store.add_provenance_edge(
            project_id=p1["id"], from_type="claim", from_id=claim["id"],
            to_type="evidence", to_id=evidence["id"], relation="supported_by",
        )
        edge2 = store.add_provenance_edge(
            project_id=p1["id"], from_type="task", from_id=task["id"],
            to_type="artifact_review", to_id=review["id"], relation="produced",
        )
        qitem = store.create_quality_item(
            project_id=p1["id"], object_type="artifact", object_id=review["id"],
            gate="citation", message="check",
        )
        approval = store.create_agent_approval(
            approval_id="apr-1", project_id=p1["id"], task_id=task["id"],
            thread_id=root_thread["id"], turn_id=turn["id"], tool_name="write_file",
        )
        job = store.enqueue_job(project_id=p1["id"], workflow_id="single", task_id=task["id"])

        manifest = store.export_project_manifest(p1["id"])
        inserted = store.import_project_manifest(p2["id"], manifest)

        assert inserted.get("tasks") == 1
        assert inserted.get("task_steps") == 1
        assert inserted.get("threads") == 2
        assert inserted.get("turns") == 1
        assert inserted.get("agent_items") == 1
        assert inserted.get("agent_runs") == 1
        assert inserted.get("claims") == 1
        assert inserted.get("evidence") == 1
        assert inserted.get("evidence_links") == 1
        assert inserted.get("research_runs") == 1
        assert inserted.get("analysis_runs") == 1
        assert inserted.get("artifact_reviews") == 1
        assert inserted.get("provenance_edges") == 3
        assert inserted.get("quality_items") == 1
        assert inserted.get("agent_approvals") == 1
        assert inserted.get("job_queue") == 1

        p2_tasks = store.list_tasks(p2["id"])
        assert len(p2_tasks) == 1
        p2_task_id = p2_tasks[0]["id"]
        assert p2_task_id != task["id"]
        assert [s["id"] for s in store.list_steps(p2_task_id)] == ["plan"]

        p2_threads = store.list_threads(p2["id"])
        assert len(p2_threads) == 2
        p2_root = next(t for t in p2_threads if t["title"] == "Root")
        p2_fork = next(t for t in p2_threads if t["title"] == "Fork")
        assert p2_root["id"] != root_thread["id"]
        assert p2_fork["id"] != child_thread["id"]
        assert p2_fork["parent_thread_id"] == p2_root["id"]
        assert p2_fork["source_task_id"] == p2_task_id

        p2_items = store.list_thread_items(p2_root["id"])
        assert len(p2_items) == 1
        assert p2_items[0]["id"] != item["id"]
        assert p2_items[0]["turn_id"] != turn["id"]

        p2_agent_runs = store.list_agent_runs(project_id=p2["id"])
        assert len(p2_agent_runs) == 1
        assert p2_agent_runs[0]["id"] != agent_run["id"]
        assert p2_agent_runs[0]["task_id"] == p2_task_id
        assert p2_agent_runs[0]["thread_id"] == p2_root["id"]
        assert p2_agent_runs[0]["turn_id"] == p2_items[0]["turn_id"]

        p2_claims = store.list_claims(p2["id"])
        p2_ev = store.list_evidence(p2["id"])
        assert len(p2_claims) == 1 and p2_claims[0]["id"] != claim["id"]
        assert len(p2_ev) == 1 and p2_ev[0]["id"] != evidence["id"]
        assert p2_claims[0]["evidence_links"][0]["evidence_id"] == p2_ev[0]["id"]

        p2_reviews = store.list_artifact_reviews(p2["id"])
        assert len(p2_reviews) == 1
        p2_rev = p2_reviews[0]
        assert p2_rev["id"] != review["id"]
        assert p2_rev["task_id"] == p2_task_id
        assert p2_rev["thread_id"] == p2_root["id"]
        assert p2_rev["run_id"] != research_run["id"]

        with store._connect() as conn:
            p2_analysis = conn.execute(
                "SELECT * FROM analysis_runs WHERE project_id = ?", (p2["id"],),
            ).fetchone()
            assert p2_analysis is not None
            assert p2_analysis["id"] != analysis_run["id"]
            assert p2_analysis["task_id"] == p2_task_id
            assert p2_analysis["research_run_id"] == p2_rev["run_id"]

            p2_edges = conn.execute(
                "SELECT * FROM provenance_edges WHERE project_id = ?", (p2["id"],),
            ).fetchall()
            edge_pairs = {(r["from_type"], r["from_id"], r["to_type"], r["to_id"]) for r in p2_edges}
            assert ("claim", p2_claims[0]["id"], "evidence", p2_ev[0]["id"]) in edge_pairs
            assert ("task", p2_task_id, "artifact_review", p2_rev["id"]) in edge_pairs
            assert ("task", p2_task_id, "agent_run", p2_agent_runs[0]["id"]) in edge_pairs
            assert all(r["id"] not in {edge1["id"], edge2["id"]} for r in p2_edges)

        p2_q = store.list_quality_items(p2["id"])
        assert len(p2_q) == 1
        assert p2_q[0]["id"] != qitem["id"]
        assert p2_q[0]["object_id"] == p2_rev["id"]

        p2_approvals = store.list_agent_approvals(p2["id"])
        assert len(p2_approvals) == 1
        assert p2_approvals[0]["id"] != approval["id"]
        assert p2_approvals[0]["task_id"] == p2_task_id
        assert p2_approvals[0]["thread_id"] == p2_root["id"]

        p2_jobs = store.list_jobs(p2["id"])
        assert len(p2_jobs) == 1
        assert p2_jobs[0]["id"] != job["id"]
        assert p2_jobs[0]["task_id"] == p2_task_id

    def test_reimport_into_same_project_remaps_colliding_ids(self, tmp_path: Path) -> None:
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        p1 = store.ensure_project(tmp_path / "p1")
        claim = store.create_claim(project_id=p1["id"], text="Original claim")
        ev = store.create_evidence(project_id=p1["id"], excerpt="Original evidence")
        store.link_evidence(project_id=p1["id"], claim_id=claim["id"], evidence_id=ev["id"])

        manifest = store.export_project_manifest(p1["id"])
        inserted = store.import_project_manifest(p1["id"], manifest)
        assert inserted.get("claims") == 1
        assert inserted.get("evidence") == 1
        assert inserted.get("evidence_links") == 1
        assert len(store.list_claims(p1["id"])) == 2

    def test_import_prevents_cross_project_dangling_fk_links(self, tmp_path: Path) -> None:
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        p1 = store.ensure_project(tmp_path / "p1")
        p2 = store.ensure_project(tmp_path / "p2")
        p1_task = store.create_task(task_id="p1-only-task", project_id=p1["id"], query="q", mode="single")
        p1_thread = store.create_thread(project_id=p1["id"], title="p1 thread")

        # Crafted manifest attempts to link p2 rows directly to p1's existing IDs.
        now = time.time()
        crafted_manifest = {
            "threads": [
                {
                    "id": "p2-new-thread",
                    "title": "child",
                    "source_task_id": p1_task["id"],
                    "created_at": now,
                    "updated_at": now,
                },
            ],
            "turns": [
                {
                    "id": "p2-orphan-turn",
                    "thread_id": p1_thread["id"],
                    "user_input": "sneaky",
                    "created_at": now,
                },
            ],
        }
        inserted = store.import_project_manifest(p2["id"], crafted_manifest)
        assert inserted.get("threads") == 1
        assert inserted.get("turns", 0) == 0
        imported_thread = store.get_thread("p2-new-thread", p2["id"])
        assert imported_thread is not None
        assert imported_thread["source_task_id"] is None


# ---------------------------------------------------------------------------
# 4. ArtifactVersionStore._load() error safety & _INDEX_LOCK (versioning.py)
# ---------------------------------------------------------------------------


class TestVersioningIndexSafetyAndLocking:
    def test_load_returns_empty_only_when_missing_and_raises_on_corrupt_or_oserror(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store = ArtifactVersionStore(tmp_path)
        assert store.list() == []  # FileNotFoundError -> []

        target = tmp_path / "note.txt"
        target.write_text("v1", encoding="utf-8")
        rec = store.record(target, None, b"v1", tool="write_file")
        assert rec is not None
        original_index_bytes = store.index_path.read_bytes()

        # Corrupt index.json -> must raise RuntimeError/VersionIndexError and NOT wipe index.json.
        corrupt_text = "{not valid json"
        store.index_path.write_text(corrupt_text, encoding="utf-8")
        with pytest.raises(VersionIndexError):
            store.list()
        with pytest.raises(RuntimeError):
            store.record(target, b"v1", b"v2", tool="edit_file")
        with pytest.raises(RuntimeError):
            store.discard_snapshot(rec["id"], "after")
        with pytest.raises(RuntimeError):
            store.reconcile_snapshots()
        assert store.index_path.read_text(encoding="utf-8") == corrupt_text

        # Non-list JSON -> must raise without overwriting.
        store.index_path.write_text('{"unexpected": true}', encoding="utf-8")
        with pytest.raises(VersionIndexError):
            store.record(target, b"v1", b"v2", tool="edit_file")
        assert store.index_path.read_text(encoding="utf-8") == '{"unexpected": true}'

        # Restore valid index, then simulate PermissionError on read_text.
        store.index_path.write_bytes(original_index_bytes)
        real_read_text = Path.read_text

        def failing_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
            if self == store.index_path:
                raise PermissionError("locked by AV")
            return real_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", failing_read_text)
        with pytest.raises(VersionIndexError):
            store.record(target, b"v1", b"v2", tool="edit_file")
        monkeypatch.undo()
        assert store.index_path.read_bytes() == original_index_bytes

    def test_read_diff_restore_record_tree_acquire_index_lock(self, tmp_path: Path) -> None:
        store = ArtifactVersionStore(tmp_path)
        target = tmp_path / "doc.txt"
        target.write_text("hello", encoding="utf-8")
        rec = store.record(target, b"", b"hello", tool="write_file")
        assert rec is not None

        # Run operations from a worker thread while another thread holds _INDEX_LOCK
        # to verify read/diff/restore/record_tree all block on _INDEX_LOCK.
        acquired = threading.Event()
        release = threading.Event()

        def hold_lock() -> None:
            with _INDEX_LOCK:
                acquired.set()
                release.wait(timeout=5.0)

        holder = threading.Thread(target=hold_lock)
        holder.start()
        assert acquired.wait(timeout=2.0)

        completed: list[str] = []

        def run_protected() -> None:
            assert store.list()
            assert store.get(rec["id"]) is not None
            assert store.diff(rec["id"])["diff"]
            store.restore(rec["id"], "before")
            (tmp_path / "tree_dir").mkdir(exist_ok=True)
            (tmp_path / "tree_dir" / "a.txt").write_text("a", encoding="utf-8")
            store.record_tree(tmp_path / "tree_dir", tool="analysis:r1")
            completed.append("done")

        worker = threading.Thread(target=run_protected)
        worker.start()
        time.sleep(0.1)
        # Worker must still be blocked while _INDEX_LOCK is held by holder.
        assert completed == []

        release.set()
        holder.join(timeout=5.0)
        worker.join(timeout=5.0)
        assert completed == ["done"]
