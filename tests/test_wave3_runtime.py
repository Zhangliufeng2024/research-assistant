"""Wave 3.2a regression tests: scheduler resilience, lease alignment, non-blocking reads,
manifest array/rebuttal integrity, and SQLite ResourceWarning elimination.
"""

from __future__ import annotations

import asyncio
import gc
import inspect
import sqlite3
import threading
import time
import warnings
from pathlib import Path
from typing import Any

import pytest

from research_assistant.runtime import DurableScheduler, PlatformStore

# ---------------------------------------------------------------------------
# 1. Scheduler run() transient exception recovery & exponential backoff
# ---------------------------------------------------------------------------


def test_scheduler_run_recovers_from_transient_sqlite_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def main() -> None:
        with PlatformStore(tmp_path / ".ra" / "platform.sqlite3") as store:
            project = store.ensure_project(tmp_path)
            store.enqueue_job(project_id=project["id"], workflow_id="wf")

            real_claim = store.claim_job
            attempts = 0

            def flaky_claim(*, worker_id: str, lease_seconds: float = 300):
                nonlocal attempts
                attempts += 1
                if attempts <= 2:
                    raise sqlite3.OperationalError("database is locked")
                return real_claim(worker_id=worker_id, lease_seconds=lease_seconds)

            monkeypatch.setattr(store, "claim_job", flaky_claim)

            wait_timeouts: list[float | None] = []
            real_wait_for = asyncio.wait_for

            async def recording_wait_for(aw: Any, timeout: float | None = None) -> Any:
                wait_timeouts.append(timeout)
                return await real_wait_for(aw, timeout=timeout)

            monkeypatch.setattr(asyncio, "wait_for", recording_wait_for)

            sched = DurableScheduler(store, worker_id="w-resilient", poll_seconds=0.25)
            ran = asyncio.Event()

            async def dispatcher(_job: dict[str, Any]) -> None:
                ran.set()

            sched.register("wf", dispatcher)
            sched.start()
            await real_wait_for(ran.wait(), timeout=5.0)
            await sched.stop(drain=True)

            assert attempts >= 3
            assert wait_timeouts[:2] == [0.25, 0.5]
            rows = store.list_jobs(project["id"])
            assert rows[0]["status"] == "complete"

    asyncio.run(main())


# ---------------------------------------------------------------------------
# 2. Resource lease & job lease duration alignment (300s)
# ---------------------------------------------------------------------------


def test_resource_and_job_lease_defaults_aligned_to_300s(tmp_path: Path) -> None:
    with PlatformStore(tmp_path / ".ra" / "platform.sqlite3") as store:
        assert inspect.signature(store.claim_job).parameters["lease_seconds"].default == 300
        assert inspect.signature(store.renew_job_lease).parameters["lease_seconds"].default == 300
        assert inspect.signature(store.acquire_resource_lease).parameters["lease_seconds"].default == 300.0
        assert inspect.signature(store.renew_resource_lease).parameters["lease_seconds"].default == 300.0

        project = store.ensure_project(tmp_path)
        job = store.enqueue_job(project_id=project["id"], workflow_id="wf")
        now = time.time()
        claimed = store.claim_job(worker_id="w1")
        assert claimed is not None
        lease = store.acquire_resource_lease(
            resource_key="provider:default",
            worker_id="w1",
            job_id=job["id"],
            max_slots=1,
        )
        assert lease is not None
        assert 290.0 <= (claimed["lease_until"] - now) <= 310.0
        assert 290.0 <= (lease["lease_until"] - now) <= 310.0


def test_scheduler_passes_aligned_lease_seconds_to_resource_lease() -> None:
    class _LeaseRecordingStore:
        def __init__(self) -> None:
            self.acquired_kwargs: list[dict[str, Any]] = []
            self.renewed_resource_args: list[float] = []
            self.completed: list[str] = []

        def acquire_resource_lease(self, **kwargs: Any) -> dict[str, Any]:
            self.acquired_kwargs.append(kwargs)
            return {"id": "rl-1"}

        def renew_job_lease(self, _job_id: str, *, worker_id: str | None = None, lease_seconds: float = 300) -> bool:
            return True

        def renew_resource_lease(self, _lease_id: str, *, lease_seconds: float = 300.0) -> bool:
            self.renewed_resource_args.append(lease_seconds)
            return True

        def release_resource_lease(self, _lease_id: str) -> bool:
            return True

        def complete_job(self, job_id: str, worker_id: str | None = None) -> bool:
            self.completed.append(job_id)
            return True

    async def main() -> None:
        store = _LeaseRecordingStore()
        sched = DurableScheduler(store, worker_id="w-align")  # type: ignore[arg-type]

        async def dispatcher(_job: dict[str, Any]) -> None:
            await asyncio.sleep(0.35)

        sched.register("wf", dispatcher)
        await sched._run_claimed({"id": "j-align", "workflow_id": "wf", "payload": {"_lease_seconds": 0.6}})
        assert store.acquired_kwargs[0]["lease_seconds"] == 0.6
        assert store.renewed_resource_args and all(v == 0.6 for v in store.renewed_resource_args)
        assert store.completed == ["j-align"]

    asyncio.run(main())


# ---------------------------------------------------------------------------
# 3. renew() transient exception tolerance (bounded retries, no single-blip kill)
# ---------------------------------------------------------------------------


def test_renew_survives_transient_exceptions_and_aborts_on_repeated_failure() -> None:
    class _FlakyRenewStore:
        def __init__(self, *, fail_count: int) -> None:
            self.fail_count = fail_count
            self.calls = 0
            self.completed: list[str] = []
            self.failed: list[str] = []
            self.released: list[str] = []

        def acquire_resource_lease(self, **_kwargs: Any) -> dict[str, Any]:
            return {"id": "lease-flaky"}

        def renew_job_lease(self, _job_id: str, *, worker_id: str | None = None, lease_seconds: float = 300) -> bool:
            self.calls += 1
            if self.calls <= self.fail_count:
                raise sqlite3.OperationalError("transient busy")
            return True

        def renew_resource_lease(self, _lease_id: str, *, lease_seconds: float = 300.0) -> bool:
            return True

        def release_resource_lease(self, lease_id: str) -> bool:
            self.released.append(lease_id)
            return True

        def complete_job(self, job_id: str, worker_id: str | None = None) -> bool:
            self.completed.append(job_id)
            return True

        def fail_job(self, job_id: str, *, error: str, retry_delay: float = 30.0, worker_id: str | None = None) -> None:
            self.failed.append(job_id)

    async def main() -> None:
        # 2 consecutive transient errors (< 3) must recover and complete job.
        s_ok = _FlakyRenewStore(fail_count=2)
        sched_ok = DurableScheduler(s_ok, worker_id="w1")  # type: ignore[arg-type]

        async def slow_ok(_job: dict[str, Any]) -> None:
            await asyncio.sleep(0.75)

        sched_ok.register("wf", slow_ok)
        await sched_ok._run_claimed({"id": "j-ok", "workflow_id": "wf", "payload": {"_lease_seconds": 0.6}})
        assert s_ok.calls >= 3
        assert s_ok.completed == ["j-ok"]
        assert s_ok.failed == []
        assert s_ok.released == ["lease-flaky"]

        # 3 consecutive failures (>= 3) must trigger lease_lost abort without write-back.
        s_dead = _FlakyRenewStore(fail_count=10)
        sched_dead = DurableScheduler(s_dead, worker_id="w2")  # type: ignore[arg-type]
        aborted = asyncio.Event()

        async def slow_abort(_job: dict[str, Any]) -> None:
            try:
                await asyncio.sleep(5.0)
            except asyncio.CancelledError:
                aborted.set()
                raise

        sched_dead.register("wf", slow_abort)
        await asyncio.wait_for(
            sched_dead._run_claimed({"id": "j-dead", "workflow_id": "wf", "payload": {"_lease_seconds": 0.6}}),
            timeout=3.0,
        )
        assert aborted.is_set()
        assert s_dead.calls == 3
        assert s_dead.completed == []
        assert s_dead.failed == []
        assert s_dead.released == ["lease-flaky"]

    asyncio.run(main())


# ---------------------------------------------------------------------------
# 4. project_home() non-write-lock read_transaction & non-blocking writes
# ---------------------------------------------------------------------------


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
        real_overview = store.research_overview

        def slow_overview(project_id: str) -> dict[str, Any]:
            entered_home.set()
            assert allow_home_finish.wait(timeout=3.0), "writer did not unblock reader in time"
            return real_overview(project_id)

        monkeypatch.setattr(store, "research_overview", slow_overview)

        reader_result: dict[str, Any] = {}

        def run_reader() -> None:
            reader_result["home"] = store.project_home(pid)

        reader = threading.Thread(target=run_reader)
        reader.start()
        assert entered_home.wait(timeout=2.0)

        # Streaming write in another thread must succeed immediately without waiting
        # for project_home() to finish its 11+ sub-queries.
        seq = store.append_event("t-stream", {"type": "delta", "text": "hello"})
        assert seq == 1

        allow_home_finish.set()
        reader.join(timeout=3.0)
        assert reader_result["home"]["project"]["id"] == pid


# ---------------------------------------------------------------------------
# 5. export/import_project_manifest: list preservation & rebuttal_comments
# ---------------------------------------------------------------------------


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


def test_import_manifest_preserves_rebuttal_comments_on_claim_conflict(tmp_path: Path) -> None:
    with PlatformStore(tmp_path / ".ra" / "platform.sqlite3") as store:
        p1 = store.ensure_project(tmp_path / "p1")
        p2 = store.ensure_project(tmp_path / "p2")

        claim = store.create_claim(project_id=p1["id"], text="Claim A")
        r_linked = store.create_rebuttal_comment(
            project_id=p1["id"], comment="Need ablation", linked_claim_id=claim["id"],
        )
        r_unlinked = store.create_rebuttal_comment(
            project_id=p1["id"], comment="Minor typo", linked_claim_id="",
        )

        # 1) Full manifest cross-project import remaps linked_claim_id to p2's new claim.
        full_manifest = store.export_project_manifest(p1["id"])
        inserted_full = store.import_project_manifest(p2["id"], full_manifest)
        assert inserted_full.get("rebuttal_comments") == 2
        p2_claims = store.list_claims(p2["id"])
        p2_rebuttals = {r["comment"]: r for r in store.list_rebuttal_comments(p2["id"])}
        assert p2_rebuttals["Need ablation"]["linked_claim_id"] == p2_claims[0]["id"]
        assert p2_rebuttals["Minor typo"]["linked_claim_id"] == ""

        # 2) Partial/conflicting manifest where linked_claim_id belongs to p1 (not in manifest)
        #    or is None must fall back to "" instead of silently dropping the row via NOT NULL.
        p3 = store.ensure_project(tmp_path / "p3")
        partial_manifest = {
            "project": {"id": p1["id"]},
            "rebuttal_comments": [
                {
                    **{k: v for k, v in r_linked.items() if k != "metadata"},
                    "id": "reb-conflict-1",
                    "linked_claim_id": claim["id"],
                    "metadata": {},
                },
                {
                    **{k: v for k, v in r_unlinked.items() if k != "metadata"},
                    "id": "reb-null-1",
                    "linked_claim_id": None,
                    "metadata": {},
                },
            ],
        }
        inserted_partial = store.import_project_manifest(p3["id"], partial_manifest)
        assert inserted_partial.get("rebuttal_comments") == 2
        p3_rebuttals = {r["comment"]: r for r in store.list_rebuttal_comments(p3["id"])}
        assert p3_rebuttals["Need ablation"]["linked_claim_id"] == ""
        assert p3_rebuttals["Minor typo"]["linked_claim_id"] == ""


# ---------------------------------------------------------------------------
# 6. PlatformStore close() & context manager emit zero ResourceWarning
# ---------------------------------------------------------------------------


def test_platform_store_close_and_context_manager_no_resource_warning(tmp_path: Path) -> None:
    db_path = tmp_path / ".ra" / "platform.sqlite3"
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)

        with PlatformStore(db_path) as store:
            proj = store.ensure_project(tmp_path)
            store.create_task(task_id="t1", project_id=proj["id"], query="q", mode="single")
            store.project_home(proj["id"])

        # Explicit close() when a transaction/connection is open must also stay clean.
        store2 = PlatformStore(db_path)
        with store2.read_transaction():
            store2.close()

        gc.collect()

    db_warnings = [
        w for w in caught
        if issubclass(w.category, ResourceWarning) and "unclosed database" in str(w.message).lower()
    ]
    assert db_warnings == []
