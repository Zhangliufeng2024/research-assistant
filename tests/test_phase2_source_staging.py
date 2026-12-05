"""Phase 2 regressions: source_store forwarding, full-query export, and upload staging."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from research_assistant import api as api_module
from research_assistant.pipeline import runner as pipeline_runner
from research_assistant.pipeline.context_staging import stage_prior_chat_sources
from research_assistant.runtime import BackgroundTaskHub, PlatformStore
from research_assistant.runtime import scheduler_dispatcher as dispatcher_module
from research_assistant.runtime.scheduler_dispatcher import build_scheduler_dispatcher
from research_assistant.runtime.stage_rerun import start_paper_stage_rerun

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from research_assistant.web.ws import router as ws_router  # noqa: E402


class _RecordingSourceStore:
    """Minimal SourceStore stub recording export_context_block query lists."""

    def __init__(self, block: str = "# Stub Context\n- [doc.pdf p.1] hit") -> None:
        self.calls: list[list[str]] = []
        self._block = block

    def export_context_block(self, queries: list[str], per_query: int = 3) -> str:
        self.calls.append(list(queries))
        return self._block


def _collect_until(ws: Any, stop_types: tuple[str, ...], limit: int = 32) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for _ in range(limit):
        frame = ws.receive_json()
        frames.append(frame)
        if frame.get("type") in stop_types:
            break
    return frames


# ---------------------------------------------------------------------------
# 1. generate_paper -> run_pipeline forwards source_store
# ---------------------------------------------------------------------------


def test_generate_paper_forwards_source_store_to_run_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    sentinel_store = object()

    async def fake_run_pipeline(**kwargs: Any):
        captured.update(kwargs)
        yield {"type": "result", "status": "success", "output_dir": str(kwargs["output_dir"])}

    monkeypatch.setattr(api_module, "get_api_key", lambda key=None: "test-key")
    monkeypatch.setattr(api_module, "setup_claude_skills", lambda *a, **k: None)
    monkeypatch.setattr(pipeline_runner, "run_pipeline", fake_run_pipeline)

    async def _run() -> list[dict[str, Any]]:
        return [
            frame
            async for frame in api_module.generate_paper(
                query="analyze wind tunnel pressure coefficients",
                cwd=str(tmp_path),
                output_dir=str(tmp_path / "writing_outputs" / "run_1"),
                multi_agent=True,
                use_pipeline=True,
                source_store=sentinel_store,
            )
        ]

    frames = asyncio.run(_run())
    assert frames[-1]["status"] == "success"
    assert captured["source_store"] is sentinel_store


# ---------------------------------------------------------------------------
# 2. ws.py / scheduler_dispatcher.py / stage_rerun.py full query + source_store
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("multi_agent", [True, False])
def test_ws_generate_passes_full_query_and_source_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, multi_agent: bool,
) -> None:
    (tmp_path / "writing_outputs").mkdir()
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)
    source_store = _RecordingSourceStore()

    captured: dict[str, Any] = {}

    async def fake_generate_paper(**kwargs: Any):
        captured.update(kwargs)
        yield {"type": "progress", "stage": "initialization", "message": "ok"}
        yield {"type": "result", "status": "success", "output_dir": kwargs.get("output_dir")}

    monkeypatch.setattr("research_assistant.web.ws.generate_paper", fake_generate_paper)

    app = FastAPI()
    app.include_router(ws_router)
    app.state.cwd = tmp_path
    app.state.output_folder = tmp_path / "writing_outputs"
    app.state.platform_store = store
    app.state.project = project
    app.state.task_hub = hub
    app.state.source_store = source_store

    long_query = "   impact of structural sealant aging on curtain wall wind load resistance   "
    with TestClient(app) as client:
        with client.websocket_connect("/ws/generate") as ws:
            ws.send_json({"action": "start", "query": long_query, "multi_agent": multi_agent})
            assert ws.receive_json()["type"] == "connected"
            frames = _collect_until(ws, ("done",))

    assert not any(f.get("type") == "error" for f in frames), frames
    assert source_store.calls == [[long_query.strip()]]
    assert captured["source_store"] is source_store
    assert "# Stub Context" in str(captured["retrieval_block"])


@pytest.mark.parametrize("workflow_id", ["paper", "single"])
def test_scheduler_dispatcher_passes_full_query_and_source_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workflow_id: str,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_generate_paper(**kwargs: Any):
        captured.update(kwargs)
        yield {"type": "progress", "stage": "initialization", "message": "ok"}
        yield {"type": "result", "status": "success", "output_dir": kwargs.get("output_dir")}

    monkeypatch.setattr(dispatcher_module, "generate_paper", fake_generate_paper)

    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)
    source_store = _RecordingSourceStore()
    _dispatchers, dispatch = build_scheduler_dispatcher(
        store=store,
        hub=hub,
        cwd=tmp_path,
        project=project,
        source_store=source_store,
        default_model="test-model",
    )

    long_query = "  quantify photovoltaic degradation rate under desert thermal cycling  "
    job = store.enqueue_job(
        project_id=project["id"],
        workflow_id=workflow_id,
        payload={"query": long_query},
    )
    claimed = store.claim_job(worker_id="test")
    assert claimed and claimed["id"] == job["id"]

    asyncio.run(dispatch(claimed))
    assert source_store.calls == [[long_query.strip()]]
    assert captured["source_store"] is source_store
    assert "# Stub Context" in str(captured["retrieval_block"])


def test_stage_rerun_passes_full_query_and_source_store(tmp_path: Path) -> None:
    paper_dir = tmp_path / "writing_outputs" / "paper_rerun"
    paper_dir.mkdir(parents=True)

    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    hub = BackgroundTaskHub(store)
    source_store = _RecordingSourceStore()
    captured: dict[str, Any] = {}

    async def fake_generate_fn(**kwargs: Any):
        captured.update(kwargs)
        yield {"type": "progress", "stage": "assemble", "message": "ok"}
        yield {"type": "result", "status": "success", "output_dir": kwargs.get("output_dir")}

    long_query = "  evaluate nonlinear buckling sensitivity for composite cylindrical shells  "
    task_record = {
        "id": "task-prev",
        "output_dir": str(paper_dir),
        "query": long_query,
        "metadata": {"model": "test-model"},
    }

    async def _run() -> None:
        handle = start_paper_stage_rerun(
            hub=hub,
            store=store,
            project=project,
            cwd=tmp_path,
            task_record=task_record,
            start_from_stage="assemble",
            source_store=source_store,
            generate_fn=fake_generate_fn,
        )
        assert handle.task is not None
        await asyncio.wait_for(handle.task, timeout=3.0)

    asyncio.run(_run())
    assert source_store.calls == [[long_query.strip()]]
    assert captured["source_store"] is source_store
    assert "# Stub Context" in str(captured["retrieval_block"])


# ---------------------------------------------------------------------------
# 3. stage_prior_chat_sources stages uploads/ even when sources/ is missing
# ---------------------------------------------------------------------------


def test_stage_prior_chat_sources_stages_uploads_without_sources_dir(tmp_path: Path) -> None:
    uploads_dir = tmp_path / ".ra" / "outputs" / "sess_upload_only" / "uploads"
    uploads_dir.mkdir(parents=True)
    (uploads_dir / "measurements.csv").write_text("x,y\n1,2\n", encoding="utf-8")
    (uploads_dir / "appendix.pdf").write_bytes(b"%PDF-1.4 stub")

    out_dir = tmp_path / "writing_outputs" / "run_upload_only"
    out_dir.mkdir(parents=True)

    block = stage_prior_chat_sources(tmp_path, out_dir, "sess_upload_only")
    staged_uploads = out_dir / "sources" / "prior_chat" / "uploads"
    assert (staged_uploads / "measurements.csv").is_file()
    assert (staged_uploads / "appendix.pdf").is_file()

    index_file = out_dir / "sources" / "prior_chat" / "INDEX.md"
    assert index_file.is_file()
    index_text = index_file.read_text(encoding="utf-8")
    assert "sources/prior_chat/uploads/measurements.csv" in index_text
    assert "sources/prior_chat/uploads/appendix.pdf" in index_text
    assert "2 prior literature files" in block
    assert "INDEX.md" in block


def test_stage_prior_chat_sources_returns_empty_when_both_missing(tmp_path: Path) -> None:
    out_dir = tmp_path / "writing_outputs" / "run_empty"
    out_dir.mkdir(parents=True)

    block = stage_prior_chat_sources(tmp_path, out_dir, "sess_missing")
    assert block == ""
    assert not (out_dir / "sources" / "prior_chat" / "INDEX.md").exists()
