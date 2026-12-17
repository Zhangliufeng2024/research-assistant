"""Tests for embedded image extraction in .docx live preview and /api/workspace/docx-media."""

from __future__ import annotations

import base64
import re
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from research_assistant.web.workspace import router as workspace_router  # noqa: E402

PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
    "AAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.chdir(tmp_path)
    app = FastAPI()
    app.include_router(workspace_router, prefix="/api")
    app.state.cwd = tmp_path
    app.state.output_folder = tmp_path / "writing_outputs"
    return TestClient(app)


def _make_docx_with_image(docx_path: Path, img_path: Path) -> None:
    from docx import Document
    from docx.shared import Inches

    doc = Document()
    doc.add_heading("Results", level=1)
    doc.add_picture(str(img_path), width=Inches(2.0))
    doc.add_paragraph("图4 多肋叠合板设计-生产-施工-运维五环节数据流")
    doc.save(str(docx_path))


def test_docx_preview_emits_media_markdown_and_serves_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    img_path = tmp_path / "fig4.png"
    img_path.write_bytes(PNG_1PX)
    docx_rel = "writing_outputs/run1/drafts/v1_draft.docx"
    docx_path = tmp_path / docx_rel
    docx_path.parent.mkdir(parents=True, exist_ok=True)
    _make_docx_with_image(docx_path, img_path)

    client = _client(tmp_path, monkeypatch)
    resp = client.get("/api/workspace/file", params={"path": docx_rel})
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["kind"] == "markdown"
    md = payload["content"]
    assert "# Results" in md
    assert "图4 多肋叠合板设计-生产-施工-运维五环节数据流" in md

    match = re.search(
        r"!\[[^\]]*\]\((/api/workspace/docx-media\?path=[^&]+&rel_id=(rId\d+)[^)]*)\)",
        md,
    )
    assert match is not None, f"Expected embedded image markdown in:\n{md}"
    media_url = match.group(1)
    assert md.index(match.group(0)) < md.index("图4 多肋叠合板设计-生产-施工-运维五环节数据流")

    media_resp = client.get(media_url)
    assert media_resp.status_code == 200
    assert media_resp.headers["content-type"].startswith("image/png")
    assert media_resp.content == PNG_1PX


def test_docx_media_security_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    img_path = tmp_path / "fig.png"
    img_path.write_bytes(PNG_1PX)
    docx_path = tmp_path / "draft.docx"
    _make_docx_with_image(docx_path, img_path)
    (tmp_path / "notes.txt").write_text("hello", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=1", encoding="utf-8")

    client = _client(tmp_path, monkeypatch)

    assert client.get("/api/workspace/docx-media", params={"path": "draft.docx", "rel_id": "bad"}).status_code == 400
    assert client.get("/api/workspace/docx-media", params={"path": "draft.docx", "rel_id": "rId9999"}).status_code == 404
    assert client.get("/api/workspace/docx-media", params={"path": "notes.txt", "rel_id": "rId1"}).status_code == 400
    assert client.get("/api/workspace/docx-media", params={"path": "../outside.docx", "rel_id": "rId1"}).status_code == 403
    assert client.get("/api/workspace/docx-media", params={"path": ".env", "rel_id": "rId1"}).status_code == 403
    assert client.get("/api/workspace/docx-media", params={"path": "missing.docx", "rel_id": "rId1"}).status_code == 404
