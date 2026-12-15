"""Tests for workspace .docx diffing and native OOXML Track Changes redline export API."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

from docx import Document
from fastapi import FastAPI
from fastapi.testclient import TestClient

from research_assistant.artifacts import ArtifactVersionStore
from research_assistant.web.workspace import router


def _make_docx_bytes(paragraphs: list[str]) -> bytes:
    doc = Document()
    for p in paragraphs:
        doc.add_paragraph(p)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_client(tmp_path: Path) -> TestClient:
    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.state.cwd = tmp_path
    return TestClient(app)


def test_workspace_changes_path_filter_and_docx_redline_export(tmp_path: Path) -> None:
    vstore = ArtifactVersionStore(tmp_path)
    docx_target = tmp_path / "outputs" / "s1" / "draft.docx"
    docx_target.parent.mkdir(parents=True, exist_ok=True)

    before_bytes = _make_docx_bytes(["Introduction", "Original result is 10."])
    after_bytes = _make_docx_bytes(["Introduction", "Updated result is 15.", "New conclusion."])
    docx_target.write_bytes(after_bytes)

    rec = vstore.record(docx_target, before_bytes, after_bytes, tool="run_python")
    assert rec is not None

    other_txt = tmp_path / "notes" / "readme.txt"
    other_txt.parent.mkdir(parents=True, exist_ok=True)
    other_txt.write_text("hello", encoding="utf-8")
    txt_rec = vstore.record(other_txt, b"old", b"hello", tool="write_file")
    assert txt_rec is not None

    new_docx = tmp_path / "outputs" / "s1" / "brand_new.docx"
    new_docx.write_bytes(after_bytes)
    new_rec = vstore.record(new_docx, None, after_bytes, tool="run_python")
    assert new_rec is not None

    client = _make_client(tmp_path)

    # Path filter narrows to outputs/s1
    filtered = client.get("/api/workspace/changes?path=outputs/s1").json()
    assert [c["id"] for c in filtered] == [new_rec["id"], rec["id"]]

    # Structured .docx diff metadata
    detail = client.get(f"/api/workspace/changes/{rec['id']}").json()
    assert detail["binary"] is True
    assert detail["docx_redline_available"] is True
    assert detail["docx_has_changes"] is True
    assert "Updated result is 15." in detail["docx_diff"]

    # Native Track Changes .docx download
    resp = client.get(f"/api/workspace/changes/{rec['id']}/redline")
    assert resp.status_code == 200
    assert "wordprocessingml.document" in resp.headers["content-type"]
    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8")
        settings_xml = zf.read("word/settings.xml").decode("utf-8")
        assert "w:ins" in doc_xml
        assert "w:del" in doc_xml
        assert "w:trackRevisions" in settings_xml

    # Error paths: non-docx (400), newly created docx without before.bin (409), missing (404)
    assert client.get(f"/api/workspace/changes/{txt_rec['id']}/redline").status_code == 400
    assert client.get(f"/api/workspace/changes/{new_rec['id']}/redline").status_code == 409
    assert client.get("/api/workspace/changes/nonexistent/redline").status_code == 404
