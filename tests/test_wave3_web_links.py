"""Wave 3.1 regression tests for Web UI-backend links and .docx editing mode."""

from __future__ import annotations

import asyncio
import io
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

import research_assistant.web.chat as chat_mod  # noqa: E402
from research_assistant.config import app_config_env_path  # noqa: E402
from research_assistant.constants import MANUSCRIPT_EXTENSIONS, SOURCE_EXTENSIONS  # noqa: E402
from research_assistant.context import SourceStore  # noqa: E402
from research_assistant.core import (  # noqa: E402
    create_data_context_message,
    get_manuscript_extensions,
    get_source_extensions,
    process_data_files,
)
from research_assistant.runtime import PlatformStore  # noqa: E402
from research_assistant.web import routes, routes_analysis, workspace  # noqa: E402
from research_assistant.web.chat_stream import _ChatSessionConn  # noqa: E402
from research_assistant.web.settings import router as settings_router  # noqa: E402


def _make_docx_bytes(paragraphs: list[str], *, image_name: str | None = None) -> bytes:
    from docx import Document

    doc = Document()
    doc.add_heading("Wave 3 Study", level=1)
    for p in paragraphs:
        doc.add_paragraph(p)
    buf = io.BytesIO()
    doc.save(buf)
    raw = buf.getvalue()
    if image_name is None:
        return raw
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw), "r") as zin, zipfile.ZipFile(out, "w") as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr(f"word/media/{image_name}", b"\x89PNG\r\n\x1a\nfake")
    return out.getvalue()


# ---------------------------------------------------------------------------
# 1. Settings image models endpoint contract
# ---------------------------------------------------------------------------


def test_settings_models_image_target_requires_image_fields(
    tmp_path: Path, isolated_appdata: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    app = FastAPI()
    app.include_router(settings_router, prefix="/api")
    app.state.cwd = tmp_path
    app.state.env_file = app_config_env_path()

    seen: list[tuple[str, dict[str, str]]] = []

    class _FakeHttpClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeHttpClient:
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

        async def get(self, url: str, headers: dict[str, str] | None = None) -> httpx.Response:
            seen.append((url, dict(headers or {})))
            return httpx.Response(
                200,
                json={"data": [{"id": "gpt-image-1"}, {"id": "gpt-4o"}]},
            )

    monkeypatch.setattr(httpx, "AsyncClient", _FakeHttpClient)
    with TestClient(app) as client:
        # Sending llm_base_url/llm_api_key without image_base_url must fail 422
        bad = client.post(
            "/api/settings/models",
            json={
                "target": "image",
                "llm_base_url": "https://img.example.com/v1",
                "llm_api_key": "sk-img-test",
            },
        )
        assert bad.status_code == 422

        ok = client.post(
            "/api/settings/models",
            json={
                "target": "image",
                "image_base_url": "https://img.example.com/v1",
                "image_api_key": "sk-img-test",
            },
        )
        assert ok.status_code == 200
        body = ok.json()
        assert body["ok"] is True
        assert body["image_models"] == ["gpt-image-1"]
        assert seen == [
            ("https://img.example.com/v1/models", {"Authorization": "Bearer sk-img-test"})
        ]


# ---------------------------------------------------------------------------
# 2. PDF @[source:paper.pdf#p3] page-accurate mention resolution
# ---------------------------------------------------------------------------


def test_resolve_mention_context_strips_page_suffix_and_injects_target_page(
    tmp_path: Path,
) -> None:
    import fitz

    pdf_path = tmp_path / "paper.pdf"
    doc = fitz.open()
    for page_text in (
        "Page one abstract introduction text.",
        "Page two related work comparison.",
        "Page three ablation shows accuracy reaches 94.7%.",
    ):
        page = doc.new_page()
        page.insert_text((72, 72), page_text)
    doc.save(str(pdf_path))
    doc.close()

    store = SourceStore(tmp_path / "sources.db")
    src = store.ingest_file(pdf_path, file_rel_path="paper.pdf")
    assert src["id"]

    ctx = chat_mod._resolve_mention_context(
        "请总结 @[source:paper.pdf#p3] 的实验结论",
        cwd=tmp_path,
        source_store=store,
        platform_store=None,
        project_id=None,
    )
    assert "### @[source:paper.pdf#p3]" in ctx
    assert "[p.3]" in ctx
    assert "accuracy reaches 94.7%" in ctx
    assert "Page one abstract" not in ctx


# ---------------------------------------------------------------------------
# 3. /ws/chat outbox pump failure closes WS + connected active status
# ---------------------------------------------------------------------------


def test_chat_stream_pump_closes_ws_and_notifies_on_send_error(tmp_path: Path) -> None:
    class _FakeWS:
        def __init__(self) -> None:
            self.closed_calls: list[tuple[int, str]] = []
            self.app = type("App", (), {"state": type("S", (), {})()})()

        async def send_json(self, frame: dict[str, Any]) -> None:
            raise ConnectionResetError("broken pipe")

        async def close(self, code: int = 1000, reason: str = "") -> None:
            self.closed_calls.append((code, reason))

    async def _run() -> _ChatSessionConn:
        ws = _FakeWS()
        conn = _ChatSessionConn(websocket=ws, cwd=tmp_path, sid="s-pump")  # type: ignore[arg-type]
        conn.make_sink()
        conn.post({"type": "text", "delta": "hello"})
        await conn.pump()
        return conn

    conn = asyncio.run(_run())
    assert conn.ws_closed is True
    assert conn.pump_failed.is_set() is True
    assert isinstance(conn.pump_error, ConnectionResetError)
    assert conn.websocket.closed_calls == [(1011, "outbound send failed")]  # type: ignore[attr-defined]


def test_ws_chat_closes_cleanly_when_pump_send_json_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = FastAPI()
    app.include_router(chat_mod.router, prefix="/api")
    app.include_router(chat_mod.router)
    app.state.cwd = tmp_path
    app.state.model = "test-model"
    app.state.output_folder = tmp_path / "writing_outputs"
    app.state.active_tasks = {}

    orig_send_json = fastapi.WebSocket.send_json
    call_count = 0

    async def _flaky_send_json(self: fastapi.WebSocket, data: Any, mode: str = "text") -> None:
        nonlocal call_count
        call_count += 1
        if call_count >= 2:
            raise RuntimeError("simulated outbound transport failure")
        await orig_send_json(self, data, mode=mode)

    monkeypatch.setattr(fastapi.WebSocket, "send_json", _flaky_send_json)

    with TestClient(app) as client, client.websocket_connect("/ws/chat?session=s-broken") as ws:
        conn_frame = ws.receive_json()
        assert conn_frame["type"] == "connected"
        # Trigger a second outbound frame (command response) whose send_json fails
        ws.send_json({"action": "command", "text": "/help"})
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_chat_stream_connected_frame_exposes_running_status(tmp_path: Path) -> None:
    ws_key = chat_mod._workspace_key(tmp_path)
    sid = "s-active-conn"
    handle = chat_mod._TurnHandle(status="running")
    chat_mod._ACTIVE.set_scoped(ws_key, sid, handle)
    try:
        conn = _ChatSessionConn(
            websocket=object(),  # type: ignore[arg-type]
            cwd=tmp_path,
            ws_key=ws_key,
            sid=sid,
        )
        asyncio.run(conn.send({"type": "connected", "session_id": sid, "outputs_dir": "outputs/s"}))
        frame = conn.outbox.get_nowait()
        assert frame["status"] == "running"
    finally:
        chat_mod._ACTIVE.pop_scoped(ws_key, sid, None)


# ---------------------------------------------------------------------------
# 4. Artifact review .docx preview + Analysis stop + .ra/analysis_runs preview
# ---------------------------------------------------------------------------


def test_artifact_review_preview_renders_docx_markdown_and_corrupt_fallback(
    tmp_path: Path,
) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)

    out_dir = tmp_path / "writing_outputs"
    out_dir.mkdir(parents=True, exist_ok=True)
    good_docx = out_dir / "manuscript.docx"
    good_docx.write_bytes(_make_docx_bytes(["Introduction paragraph", "Results table summary"]))
    bad_docx = out_dir / "corrupt.docx"
    bad_docx.write_bytes(b"not-a-valid-zip")

    rev_good = store.review_artifact(
        project_id=project["id"],
        artifact_path="writing_outputs/manuscript.docx",
        status="pending",
    )
    rev_bad = store.review_artifact(
        project_id=project["id"],
        artifact_path="writing_outputs/corrupt.docx",
        status="pending",
    )

    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    app.state.platform_store = store
    app.state.project = project
    app.state.cwd = tmp_path
    app.state.output_folder = out_dir

    with TestClient(app) as client:
        r1 = client.get(f"/api/artifacts/reviews/{rev_good['id']}/preview")
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["kind"] == "markdown"
        assert d1["path"] == "writing_outputs/manuscript.docx"
        assert "# Wave 3 Study" in d1["content"]
        assert "Introduction paragraph" in d1["content"]

        r2 = client.get(f"/api/artifacts/reviews/{rev_bad['id']}/preview")
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["kind"] == "binary"
        assert "download=1" in d2["url"]


def test_workspace_allows_controlled_analysis_runs_preview_and_blocks_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(workspace, "_root_of", lambda _req: tmp_path.resolve())
    run_dir = tmp_path / ".ra" / "analysis_runs" / "run123"
    run_dir.mkdir(parents=True)
    (run_dir / "summary.txt").write_text("ok-output", encoding="utf-8")
    (run_dir / "plot.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (run_dir / ".env").write_text("SECRET=1", encoding="utf-8")
    (run_dir / "private.pem").write_text("KEY", encoding="utf-8")
    (tmp_path / ".ra" / "platform.sqlite3").write_text("db", encoding="utf-8")

    app = FastAPI()
    app.include_router(workspace.router, prefix="/api")
    with TestClient(app) as client:
        r_txt = client.get("/api/workspace/file", params={"path": ".ra/analysis_runs/run123/summary.txt"})
        assert r_txt.status_code == 200
        assert r_txt.json()["kind"] == "text"
        assert r_txt.json()["content"] == "ok-output"

        r_png = client.get("/api/workspace/file", params={"path": ".ra/analysis_runs/run123/plot.png"})
        assert r_png.status_code == 200
        assert r_png.headers["content-type"] == "image/png"

        assert client.get(
            "/api/workspace/file", params={"path": ".ra/analysis_runs/run123/.env"}
        ).status_code == 403
        assert client.get(
            "/api/workspace/file", params={"path": ".ra/analysis_runs/run123/private.pem"}
        ).status_code == 403
        assert client.get(
            "/api/workspace/file", params={"path": ".ra/platform.sqlite3"}
        ).status_code == 403


def test_analysis_run_stop_endpoint_cancels_running_script(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)

    marker = tmp_path / "started.txt"
    script = tmp_path / "slow.py"
    script.write_text(
        "import time\n"
        f"open({str(marker)!r}, 'w', encoding='utf-8').write('running')\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )

    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    app.state.platform_store = store
    app.state.project = project
    app.state.cwd = tmp_path
    app.state.output_folder = tmp_path / "writing_outputs"

    with TestClient(app) as client:
        start_resp = client.post(
            "/api/analysis/runs/start",
            json={"script_path": "slow.py", "confirm": True},
        )
        assert start_resp.status_code == 200
        run_id = start_resp.json()["run"]["id"]

        deadline = time.monotonic() + 5.0
        while not marker.is_file():
            assert time.monotonic() < deadline, "analysis script did not start"
            time.sleep(0.02)

        stop_resp = client.post(f"/api/analysis/runs/{run_id}/stop", json={})
        assert stop_resp.status_code == 200
        body = stop_resp.json()
        assert body["ok"] is True
        assert body["status"] == "cancelled"
        assert body["run"]["status"] == "cancelled"

        # Stopping a finished/cancelled run returns 409; unknown run returns 404
        assert client.post(f"/api/analysis/runs/{run_id}/stop", json={}).status_code == 409
        assert client.post("/api/analysis/runs/missing-id/stop", json={}).status_code == 404


def test_reproduce_analysis_populates_figures_and_files_for_gallery(tmp_path: Path) -> None:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    pid = store.ensure_project(tmp_path)["id"]
    script = tmp_path / "gen_fig.py"
    script.write_text(
        "import os\n"
        "from pathlib import Path\n"
        "out = Path(os.environ['RA_ANALYSIS_OUTPUT_DIR'])\n"
        "(out / 'chart.png').write_bytes(b'\\x89PNG\\r\\n\\x1a\\n')\n"
        "print('generated chart')\n",
        encoding="utf-8",
    )
    run = store.create_analysis_run(project_id=pid, script_path=str(script))
    asyncio.run(
        routes_analysis._reproduce_analysis(
            store=store,
            run_id=run["id"],
            project_id=pid,
            script=script,
            root=tmp_path,
            inputs={},
            parameters={},
            environment={},
        )
    )
    updated = routes_analysis._get_analysis_run(store, pid, run["id"])
    assert updated is not None
    assert updated["status"] == "complete"
    assert f".ra/analysis_runs/{run['id']}/chart.png" in updated["outputs"]["figures"]
    assert f".ra/analysis_runs/{run['id']}/chart.png" in updated["outputs"]["files"]
    assert "generated chart" in updated["stdout_preview"]


# ---------------------------------------------------------------------------
# 5. Existing .docx manuscript routing into drafts/ & editing mode
# ---------------------------------------------------------------------------


def test_existing_docx_manuscript_enters_drafts_and_editing_mode_while_preserving_sources(
    tmp_path: Path,
) -> None:
    assert ".docx" in MANUSCRIPT_EXTENSIONS
    assert ".docx" in get_manuscript_extensions()
    assert ".docx" in SOURCE_EXTENSIONS
    assert ".docx" in get_source_extensions()

    paper_dir = tmp_path / "paper"
    paper_dir.mkdir()
    docx_file = tmp_path / "manuscript.docx"
    docx_file.write_bytes(_make_docx_bytes(["Existing draft content"], image_name="fig1.png"))
    ref_md = tmp_path / "notes.md"
    ref_md.write_text("Reference note", encoding="utf-8")
    ref_pdf = tmp_path / "ref.pdf"
    ref_pdf.write_bytes(b"%PDF-1.4\n")

    info = process_data_files(tmp_path, [docx_file, ref_md, ref_pdf], str(paper_dir))
    assert info is not None
    assert [f["name"] for f in info["manuscript_files"]] == ["manuscript.docx"]
    assert {f["name"] for f in info["source_files"]} == {"notes.md", "ref.pdf"}
    assert [f["name"] for f in info["image_files"]] == ["fig1.png"]
    assert (paper_dir / "drafts" / "manuscript.docx").is_file()
    assert (paper_dir / "sources" / "notes.md").is_file()
    assert (paper_dir / "sources" / "ref.pdf").is_file()
    assert (paper_dir / "figures" / "fig1.png").is_file()

    ctx = create_data_context_message(info)
    assert "EDITING MODE" in ctx
    assert "manuscript.docx" in ctx
    assert "notes.md" in ctx
