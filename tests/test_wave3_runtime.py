"""Wave 3.2a regression tests: non-blocking reads, manifest array/rebuttal integrity,
and SQLite ResourceWarning elimination.
"""

from __future__ import annotations

import gc
import sqlite3
import threading
import warnings
from pathlib import Path
from typing import Any

import pytest

from research_assistant.runtime import PlatformStore


def test_project_home_uses_read_transaction_without_begin_immediate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    with PlatformStore(tmp_path / ".ra" / "platform.sqlite3") as store:
        project = store.ensure_project(tmp_path)
        pid = project["id"]
        store.create_task(task_id="t1", project_id=pid, query="q", mode="single")

        executed_sql: list[str] = []
        connect_calls = 0
        real_connect = sqlite3.connect

        def tracing_connect(*args: Any, **kwargs: Any) -> sqlite3.Connection:
            nonlocal connect_calls
            connect_calls += 1
            conn = real_connect(*args, **kwargs)
            conn.set_trace_callback(executed_sql.append)
            return conn

        monkeypatch.setattr(sqlite3, "connect", tracing_connect)
        home = store.project_home(pid)
        assert home["project"]["id"] == pid
        assert connect_calls == 1
        assert any("BEGIN DEFERRED" in stmt.upper() for stmt in executed_sql)
        assert not any("BEGIN IMMEDIATE" in stmt.upper() for stmt in executed_sql)


def test_project_home_does_not_block_concurrent_stream_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    with PlatformStore(tmp_path / ".ra" / "platform.sqlite3") as store:
        project = store.ensure_project(tmp_path)
        pid = project["id"]
        store.create_task(task_id="t-stream", project_id=pid, query="q", mode="single")

        entered_home = threading.Event()
        allow_home_finish = threading.Event()
        real_rebuttals = store.list_rebuttal_comments

        def slow_rebuttals(project_id: str, *, limit: int = 200) -> list[dict[str, Any]]:
            entered_home.set()
            assert allow_home_finish.wait(timeout=3.0), "writer did not unblock reader in time"
            return real_rebuttals(project_id, limit=limit)

        monkeypatch.setattr(store, "list_rebuttal_comments", slow_rebuttals)

        reader_result: dict[str, Any] = {}

        def run_reader() -> None:
            reader_result["home"] = store.project_home(pid)

        reader = threading.Thread(target=run_reader)
        reader.start()
        assert entered_home.wait(timeout=2.0)

        seq = store.append_event("t-stream", {"type": "delta", "text": "hello"})
        assert seq == 1

        allow_home_finish.set()
        reader.join(timeout=3.0)
        assert reader_result["home"]["project"]["id"] == pid


def test_export_import_manifest_preserves_task_step_depends_on_list(tmp_path: Path) -> None:
    with PlatformStore(tmp_path / ".ra" / "platform.sqlite3") as store:
        p1 = store.ensure_project(tmp_path / "p1")
        p2 = store.ensure_project(tmp_path / "p2")

        task = store.create_task(task_id="t-dag", project_id=p1["id"], query="dag", mode="pipeline")
        store.create_steps(task["id"], [
            {"id": "plan", "title": "Plan", "depends_on": []},
            {"id": "research", "title": "Research", "depends_on": ["plan"]},
            {"id": "assemble", "title": "Assemble", "depends_on": ["plan", "research"]},
        ])

        manifest = store.export_project_manifest(p1["id"])
        exported_steps = {s["id"]: s for s in manifest["task_steps"]}
        assert exported_steps["plan"]["depends_on"] == []
        assert exported_steps["research"]["depends_on"] == ["plan"]
        assert exported_steps["assemble"]["depends_on"] == ["plan", "research"]

        inserted = store.import_project_manifest(p2["id"], manifest)
        assert inserted.get("task_steps") == 3
        p2_tasks = store.list_tasks(p2["id"])
        assert len(p2_tasks) == 1
        p2_steps = {s["id"]: s for s in store.list_steps(p2_tasks[0]["id"])}
        assert p2_steps["plan"]["depends_on"] == []
        assert p2_steps["research"]["depends_on"] == ["plan"]
        assert p2_steps["assemble"]["depends_on"] == ["plan", "research"]


def test_import_manifest_preserves_rebuttal_comments_on_legacy_claim_field(tmp_path: Path) -> None:
    with PlatformStore(tmp_path / ".ra" / "platform.sqlite3") as store:
        p1 = store.ensure_project(tmp_path / "p1")
        p2 = store.ensure_project(tmp_path / "p2")

        r1 = store.create_rebuttal_comment(
            project_id=p1["id"], comment="Need ablation", change_summary="Sec 4",
        )
        r2 = store.create_rebuttal_comment(
            project_id=p1["id"], comment="Minor typo",
        )

        full_manifest = store.export_project_manifest(p1["id"])
        inserted_full = store.import_project_manifest(p2["id"], full_manifest)
        assert inserted_full.get("rebuttal_comments") == 2
        p2_rebuttals = {r["comment"]: r for r in store.list_rebuttal_comments(p2["id"])}
        assert p2_rebuttals["Need ablation"]["change_summary"] == "Sec 4"
        assert p2_rebuttals["Minor typo"]["linked_claim_id"] == ""

        p3 = store.ensure_project(tmp_path / "p3")
        partial_manifest = {
            "project": {"id": p1["id"]},
            "rebuttal_comments": [
                {
                    **{k: v for k, v in r1.items() if k != "metadata"},
                    "id": "reb-legacy-1",
                    "linked_claim_id": "stale-claim-id",
                    "metadata": {},
                },
                {
                    **{k: v for k, v in r2.items() if k != "metadata"},
                    "id": "reb-null-1",
                    "linked_claim_id": None,
                    "metadata": {},
                },
            ],
        }
        inserted_partial = store.import_project_manifest(p3["id"], partial_manifest)
        assert inserted_partial.get("rebuttal_comments") == 2
        p3_rebuttals = {r["comment"]: r for r in store.list_rebuttal_comments(p3["id"])}
        assert p3_rebuttals["Need ablation"]["linked_claim_id"] == "stale-claim-id"
        assert p3_rebuttals["Minor typo"]["linked_claim_id"] == ""


def test_platform_store_close_and_context_manager_no_resource_warning(tmp_path: Path) -> None:
    db_path = tmp_path / ".ra" / "platform.sqlite3"
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)

        with PlatformStore(db_path) as store:
            proj = store.ensure_project(tmp_path)
            store.create_task(task_id="t1", project_id=proj["id"], query="q", mode="single")
            store.project_home(proj["id"])

        store2 = PlatformStore(db_path)
        with store2.read_transaction():
            store2.close()

        gc.collect()

    db_warnings = [
        w for w in caught
        if issubclass(w.category, ResourceWarning) and "unclosed database" in str(w.message).lower()
    ]
    assert db_warnings == []
