"""Real create_app() end-to-end research journey integration tests (Wave 1 gate)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from research_assistant.web.app import create_app


def _make_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, Path]:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(ws)
    app = create_app()
    client = TestClient(app)
    return client, ws


def test_source_retention_download_and_project_library_bib(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, ws = _make_client(tmp_path, monkeypatch)
    with client:
        token = getattr(client.app.state, "api_token", "")
        if token:
            client.headers.update({"X-RA-Token": token})

        # 1. Upload a source file and verify original is retained & downloadable
        resp = client.post(
            "/api/sources/upload",
            files={"file": ("paper_alpha.txt", b"Transformer attention mechanism evidence.", "text/plain")},
        )
        assert resp.status_code == 200, resp.text
        items = resp.json()["sources"]
        assert len(items) == 1
        src_id = items[0]["id"]
        assert items[0]["file_path"].startswith("sources/uploads/")

        dl = client.get(f"/api/sources/{src_id}/file")
        assert dl.status_code == 200
        assert b"Transformer attention mechanism evidence." in dl.content

        # 2. Import paper metadata -> writes project_library.bib
        imp = client.post(
            "/api/sources/import-paper",
            json={
                "title": "Attention Is All You Need",
                "authors": ["Vaswani, Ashish"],
                "year": 2017,
                "venue": "NeurIPS",
                "doi": "10.5555/3295222.3295349",
            },
        )
        assert imp.status_code == 200, imp.text
        proj_bib = ws / "references" / "project_library.bib"
        assert proj_bib.is_file()
        assert "Attention Is All You Need" in proj_bib.read_text(encoding="utf-8")


def test_workspace_file_fence_allows_plan_and_chat_outputs_blocks_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, ws = _make_client(tmp_path, monkeypatch)
    sid = "sess_valid_01"
    (ws / ".ra" / "outputs" / sid).mkdir(parents=True, exist_ok=True)
    (ws / ".ra" / "outputs" / sid / "plot.txt").write_text("plot-ok", encoding="utf-8")

    plan_dir = ws / "writing_outputs" / "run_1" / ".ra" / "artifacts"
    plan_dir.mkdir(parents=True, exist_ok=True)
    (plan_dir / "plan.json").write_text('{"title": "Test"}', encoding="utf-8")

    (ws / ".ra" / "sessions" / sid).mkdir(parents=True, exist_ok=True)
    (ws / ".ra" / "sessions" / sid / "history.json").write_text("[]", encoding="utf-8")
    (ws / ".env").write_text("ANTHROPIC_API_KEY=secret", encoding="utf-8")

    with client:
        token = getattr(client.app.state, "api_token", "")
        if token:
            client.headers.update({"X-RA-Token": token})

        r_out = client.get("/api/workspace/file", params={"path": f".ra/outputs/{sid}/plot.txt"})
        assert r_out.status_code == 200, r_out.text
        assert r_out.json()["content"] == "plot-ok"

        r_plan = client.get("/api/workspace/file", params={"path": "writing_outputs/run_1/.ra/artifacts/plan.json"})
        assert r_plan.status_code == 200, r_plan.text
        assert '"Test"' in r_plan.json()["content"]

        for forbidden in (".ra/platform.sqlite3", f".ra/sessions/{sid}/history.json", ".env"):
            r_bad = client.get("/api/workspace/file", params={"path": forbidden})
            assert r_bad.status_code == 403, f"expected 403 for {forbidden}, got {r_bad.status_code}"


@pytest.mark.asyncio
async def test_data_analysis_workflow_writes_output_dir_and_records_analysis_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from research_assistant.agent import AgentResult
    from research_assistant.runtime.platform_store import PlatformStore
    from research_assistant.workflows.registry import get_workflow_registry
    from research_assistant.workflows.runner import run_registered_workflow

    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    out_dir = ws / "writing_outputs" / "da_run"
    out_dir.mkdir(parents=True, exist_ok=True)
    store = PlatformStore(ws / ".ra" / "platform.sqlite3")
    proj = store.ensure_project(ws)

    async def fake_run_agent(*_args: Any, **kwargs: Any) -> AgentResult:
        registry = kwargs.get("tools")
        if registry is not None:
            names = {s.get("name") for s in registry.get_schemas()}
            if "run_python" in names:
                await registry.execute("run_python", {"code": "print('metric=0.95')"})
        return AgentResult(text_output="step complete", stop_reason="completed")

    monkeypatch.setattr("research_assistant.workflows.runner.run_agent", fake_run_agent)
    wf = get_workflow_registry().get_workflow("data_analysis")
    assert wf is not None

    frames = []
    async for frame in run_registered_workflow(
        wf,
        query="Analyze dataset",
        model="test-model",
        work_dir=ws,
        output_dir=out_dir,
        api_key="test-key",
        analysis_project_id=proj["id"],
    ):
        frames.append(frame)

    assert any(f.get("type") == "result" and f.get("status") == "success" for f in frames)
    runs = store.list_analysis_runs(proj["id"])
    assert len(runs) >= 1
    assert any(r.get("status") == "complete" for r in runs)
