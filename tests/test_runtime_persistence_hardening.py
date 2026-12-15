"""Regression tests for DD-04 runtime persistence and versioning hardening."""

from __future__ import annotations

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
from research_assistant.runtime import PlatformStore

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

        task = store.create_task(
            task_id="task-src-1", project_id=p1["id"], query="study", mode="single",
        )
        store.create_steps(task["id"], [{"id": "plan", "title": "Plan"}])
        agent_run = store.list_agent_runs(project_id=p1["id"])[0]
        research_run = store.create_research_run(project_id=p1["id"], task_id=task["id"], workflow_id="single")
        analysis_run = store.create_analysis_run(
            project_id=p1["id"], research_run_id=research_run["id"], task_id=task["id"],
        )
        review = store.review_artifact(
            project_id=p1["id"], artifact_path="out/report.md", status="pending",
            task_id=task["id"], run_id=research_run["id"],
        )
        qitem = store.create_quality_item(
            project_id=p1["id"], object_type="artifact", object_id=review["id"],
            gate="citation", message="check",
        )
        approval = store.create_agent_approval(
            approval_id="apr-1", project_id=p1["id"], task_id=task["id"], tool_name="write_file",
        )
        rebuttal = store.create_rebuttal_comment(
            project_id=p1["id"], comment="Clarify baseline", change_summary="Sec 3",
        )

        manifest = store.export_project_manifest(p1["id"])
        inserted = store.import_project_manifest(p2["id"], manifest)

        assert inserted.get("tasks") == 1
        assert inserted.get("task_steps") == 1
        assert inserted.get("agent_runs") == 1
        assert inserted.get("research_runs") == 1
        assert inserted.get("analysis_runs") == 1
        assert inserted.get("artifact_reviews") == 1
        assert inserted.get("quality_items") == 1
        assert inserted.get("agent_approvals") == 1
        assert inserted.get("rebuttal_comments") == 1

        p2_tasks = store.list_tasks(p2["id"])
        assert len(p2_tasks) == 1
        p2_task_id = p2_tasks[0]["id"]
        assert p2_task_id != task["id"]
        assert [s["id"] for s in store.list_steps(p2_task_id)] == ["plan"]

        p2_agent_runs = store.list_agent_runs(project_id=p2["id"])
        assert len(p2_agent_runs) == 1
        assert p2_agent_runs[0]["id"] != agent_run["id"]
        assert p2_agent_runs[0]["task_id"] == p2_task_id

        p2_reviews = store.list_artifact_reviews(p2["id"])
        assert len(p2_reviews) == 1
        p2_rev = p2_reviews[0]
        assert p2_rev["id"] != review["id"]
        assert p2_rev["task_id"] == p2_task_id
        assert p2_rev["run_id"] != research_run["id"]

        with store._connect() as conn:
            p2_analysis = conn.execute(
                "SELECT * FROM analysis_runs WHERE project_id = ?", (p2["id"],),
            ).fetchone()
            assert p2_analysis is not None
            assert p2_analysis["id"] != analysis_run["id"]
            assert p2_analysis["task_id"] == p2_task_id
            assert p2_analysis["research_run_id"] == p2_rev["run_id"]

        p2_q = store.list_quality_items(p2["id"])
        assert len(p2_q) == 1
        assert p2_q[0]["id"] != qitem["id"]
        assert p2_q[0]["object_id"] == p2_rev["id"]

        p2_approvals = store.list_agent_approvals(p2["id"])
        assert len(p2_approvals) == 1
        assert p2_approvals[0]["id"] != approval["id"]
        assert p2_approvals[0]["task_id"] == p2_task_id

        p2_rebuttals = store.list_rebuttal_comments(p2["id"])
        assert len(p2_rebuttals) == 1
        assert p2_rebuttals[0]["id"] != rebuttal["id"]

    def test_reimport_into_same_project_remaps_colliding_ids(self, tmp_path: Path) -> None:
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        p1 = store.ensure_project(tmp_path / "p1")
        store.create_rebuttal_comment(project_id=p1["id"], comment="Original comment")

        manifest = store.export_project_manifest(p1["id"])
        inserted = store.import_project_manifest(p1["id"], manifest)
        assert inserted.get("rebuttal_comments") == 1
        assert len(store.list_rebuttal_comments(p1["id"])) == 2

    def test_import_prevents_cross_project_dangling_fk_links(self, tmp_path: Path) -> None:
        store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
        p1 = store.ensure_project(tmp_path / "p1")
        p2 = store.ensure_project(tmp_path / "p2")
        p1_task = store.create_task(task_id="p1-only-task", project_id=p1["id"], query="q", mode="single")

        # Crafted manifest attempts to link p2 rows directly to p1's existing task ID.
        now = time.time()
        crafted_manifest = {
            "artifact_reviews": [
                {
                    "id": "p2-rev-1",
                    "artifact_path": "out/a.md",
                    "status": "pending",
                    "task_id": p1_task["id"],
                    "created_at": now,
                    "updated_at": now,
                },
            ],
        }
        inserted = store.import_project_manifest(p2["id"], crafted_manifest)
        assert inserted.get("artifact_reviews") == 1
        imported_rev = store.list_artifact_reviews(p2["id"])[0]
        assert imported_rev["task_id"] is None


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
