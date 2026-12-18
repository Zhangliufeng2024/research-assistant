"""T1 审稿返修闭环：审稿意见文件导入、Response_Letter.docx 导出与 Word 修订版导出。"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest
from docx import Document

from research_assistant.runtime.platform_store import PlatformStore
from research_assistant.web import routes as routes_mod
from research_assistant.web import routes_rebuttal

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _make_app(tmp_path: Path) -> tuple[FastAPI, PlatformStore, dict]:
    store = PlatformStore(tmp_path / "platform.db")
    project = store.ensure_project(tmp_path, name="rebuttal-closure")
    app = FastAPI()
    app.include_router(routes_mod.router, prefix="/api")
    app.state.cwd = tmp_path
    app.state.platform_store = store
    app.state.project = project
    return app, store, project


def _make_docx_bytes(paragraphs: list[str]) -> bytes:
    doc = Document()
    for paragraph in paragraphs:
        doc.add_paragraph(paragraph)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_pdf_bytes(lines: list[str]) -> bytes:
    text_ops = (
        "BT /F1 12 Tf 72 720 Td 14 TL\n"
        + "\n".join(f"({line}) Tj T*" for line in lines)
        + "\nET"
    )
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            "/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(text_ops)} >>\nstream\n{text_ops}\nendstream",
    ]
    out = "%PDF-1.4\n"
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n{obj}\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
    for offset in offsets[1:]:
        out += f"{offset:010d} 00000 n \n"
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    )
    return out.encode("latin-1")


def _make_zip_bomb_docx_bytes(payload_size: int) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr(
            "word/document.xml",
            "<w:document><w:body>" + ("A" * payload_size) + "</w:body></w:document>",
        )
    return buf.getvalue()


class TestRebuttalStoreBatch:
    def test_batch_validation_is_atomic_and_preserves_order(self, tmp_path: Path) -> None:
        store = PlatformStore(tmp_path / "platform.db")
        project = store.ensure_project(tmp_path, name="batch-proj")
        project_id = project["id"]

        with pytest.raises(ValueError):
            store.create_rebuttal_comments_batch(
                project_id=project_id,
                comments=[
                    {"reviewer": "R1", "comment": "Valid comment"},
                    {"reviewer": "R1", "comment": "   "},
                ],
            )
        assert store.list_rebuttal_comments(project_id) == []

        created = store.create_rebuttal_comments_batch(
            project_id=project_id,
            comments=[
                {
                    "reviewer": "R2",
                    "severity": "Minor",
                    "comment": "First comment",
                    "metadata": {"source_file": "review.txt"},
                },
                {
                    "reviewer": "R1",
                    "severity": "Major",
                    "comment": "Second comment",
                },
            ],
        )
        assert [item["comment"] for item in created] == ["First comment", "Second comment"]
        assert created[0]["metadata"] == {"source_file": "review.txt"}
        assert len(store.list_rebuttal_comments(project_id)) == 2


class TestReviewFileImport:
    def test_import_txt_parses_entries_and_reports_unrecognized_text(self, tmp_path: Path) -> None:
        app, store, project = _make_app(tmp_path)
        text = (
            "Response to Reviewers\n"
            "Unrecognized preamble line with details.\n\n"
            "Reviewer 1\n"
            "Major Comments:\n"
            "1. Please add an ablation study on alpha.\n"
            "Continuation line for the first comment.\n"
            "2. (Minor) Fix typo in Eq. (3).\n\n"
            "Minor comments:\n"
            "-\n"
            "Reviewer 2:\n"
            "3. Clarify the dataset split.\n"
        )
        with TestClient(app) as client:
            resp = client.post(
                "/api/research/rebuttal/import",
                files={"file": ("review_comments.txt", text.encode("utf-8"), "text/plain")},
            )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["ok"] is True
        assert body["imported"] == 3
        assert body["counts"] == {"total": 3, "major": 2, "minor": 1}
        entries = body["entries"]
        assert [(e["reviewer"], e["severity"]) for e in entries] == [
            ("R1", "Major"),
            ("R1", "Minor"),
            ("R2", "Major"),
        ]
        assert "Continuation line for the first comment." in entries[0]["comment"]
        assert entries[0]["metadata"]["source_file"] == "review_comments.txt"
        assert entries[0]["metadata"]["source_line"] == 6
        assert entries[0]["metadata"]["core_concern"].startswith("Please add an ablation study")
        warnings = "\n".join(body["warnings"])
        assert "条目标记后缺少内容" in warnings
        assert "未能归入任何审稿条目" in warnings
        assert "Unrecognized preamble line" in warnings

        saved = tmp_path / body["path"]
        assert saved.is_file()
        assert saved.parent == (tmp_path / "reviews" / "uploads").resolve()
        assert len(store.list_rebuttal_comments(project["id"])) == 3

    def test_import_markdown_chinese_sections(self, tmp_path: Path) -> None:
        app, _store, _project = _make_app(tmp_path)
        md = (
            "## 审稿人1\n"
            "主要问题：\n"
            "1. 请补充消融实验。\n"
            "次要问题：\n"
            "2. 公式 (3) 存在笔误。\n"
        )
        with TestClient(app) as client:
            resp = client.post(
                "/api/research/rebuttal/import",
                files={"file": ("review.md", md.encode("utf-8"), "text/markdown")},
            )
        assert resp.status_code == 200, resp.text
        entries = resp.json()["entries"]
        assert [(e["reviewer"], e["severity"]) for e in entries] == [
            ("R1", "Major"),
            ("R1", "Minor"),
        ]
        assert entries[0]["comment"] == "请补充消融实验。"

    def test_import_docx_and_pdf(self, tmp_path: Path) -> None:
        app, _store, _project = _make_app(tmp_path)
        docx_bytes = _make_docx_bytes([
            "Reviewer 1",
            "Major comments:",
            "1. Add a baseline comparison.",
            "2. Minor: fix the figure caption.",
        ])
        pdf_bytes = _make_pdf_bytes([
            "Reviewer 2",
            "Major comments:",
            "1. Please add ablation study.",
        ])
        with TestClient(app) as client:
            r_docx = client.post(
                "/api/research/rebuttal/import",
                files={"file": ("reviews.docx", docx_bytes, DOCX_MIME)},
            )
            r_pdf = client.post(
                "/api/research/rebuttal/import",
                files={"file": ("reviews.pdf", pdf_bytes, "application/pdf")},
            )
        assert r_docx.status_code == 200, r_docx.text
        docx_entries = r_docx.json()["entries"]
        assert [(e["reviewer"], e["severity"]) for e in docx_entries] == [
            ("R1", "Major"),
            ("R1", "Minor"),
        ]
        assert r_pdf.status_code == 200, r_pdf.text
        pdf_entries = r_pdf.json()["entries"]
        assert len(pdf_entries) == 1
        assert pdf_entries[0]["reviewer"] == "R2"
        assert "ablation study" in pdf_entries[0]["comment"]

    def test_import_rejects_unsupported_extension_and_non_multipart(self, tmp_path: Path) -> None:
        app, _store, _project = _make_app(tmp_path)
        with TestClient(app) as client:
            r_ext = client.post(
                "/api/research/rebuttal/import",
                files={"file": ("review.exe", b"binary", "application/octet-stream")},
            )
            assert r_ext.status_code == 415
            r_json = client.post("/api/research/rebuttal/import", json={"text": "hi"})
            assert r_json.status_code == 415
            r_missing = client.post(
                "/api/research/rebuttal/import",
                files={"other": ("note.txt", b"", "text/plain")},
            )
            # 任意上传字段名均接受，但空文件无法提取文本 -> 422
            assert r_missing.status_code == 422

    def test_import_enforces_upload_size_limit(self, tmp_path: Path, monkeypatch) -> None:
        app, store, project = _make_app(tmp_path)
        monkeypatch.setattr(routes_rebuttal, "MAX_REBUTTAL_UPLOAD_BYTES", 512)
        with TestClient(app) as client:
            resp = client.post(
                "/api/research/rebuttal/import",
                files={"file": ("big.txt", b"x" * 1024, "text/plain")},
            )
        assert resp.status_code == 413
        assert "文件过大" in resp.json()["detail"]
        assert store.list_rebuttal_comments(project["id"]) == []
        uploads = tmp_path / "reviews" / "uploads"
        assert not uploads.exists() or list(uploads.iterdir()) == []

    def test_import_blocks_zip_bomb_docx_and_removes_upload(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        app, store, project = _make_app(tmp_path)
        monkeypatch.setattr(routes_rebuttal, "MAX_REBUTTAL_DOCX_UNCOMPRESSED_BYTES", 256 * 1024)
        bomb = _make_zip_bomb_docx_bytes(2 * 1024 * 1024)
        with TestClient(app) as client:
            resp = client.post(
                "/api/research/rebuttal/import",
                files={"file": ("bomb.docx", bomb, DOCX_MIME)},
            )
        assert resp.status_code == 413
        assert "压缩包炸弹" in resp.json()["detail"]
        assert store.list_rebuttal_comments(project["id"]) == []
        uploads = tmp_path / "reviews" / "uploads"
        assert not uploads.exists() or list(uploads.iterdir()) == []

    def test_import_corrupt_docx_and_empty_content(self, tmp_path: Path) -> None:
        app, store, project = _make_app(tmp_path)
        with TestClient(app) as client:
            r_bad = client.post(
                "/api/research/rebuttal/import",
                files={"file": ("broken.docx", b"not a zip", DOCX_MIME)},
            )
            assert r_bad.status_code == 422
            assert "损坏" in r_bad.json()["detail"] or "无效" in r_bad.json()["detail"]

            r_empty = client.post(
                "/api/research/rebuttal/import",
                files={"file": ("empty.txt", b"Dear Editor,\n\nThanks.", "text/plain")},
            )
            assert r_empty.status_code == 422
            assert "未能从文件中识别" in r_empty.json()["detail"]
        assert store.list_rebuttal_comments(project["id"]) == []

    def test_import_sanitizes_traversal_filename(self, tmp_path: Path) -> None:
        app, _store, _project = _make_app(tmp_path)
        content = "Reviewer 1\n1. Please clarify the experimental setup.\n"
        with TestClient(app) as client:
            resp = client.post(
                "/api/research/rebuttal/import",
                files={"file": ("../../evil_review.txt", content.encode(), "text/plain")},
            )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["path"].startswith("reviews/uploads/")
        assert "evil_review.txt" in body["path"]
        assert not (tmp_path.parent / "evil_review.txt").exists()
        assert not (tmp_path / "evil_review.txt").exists()
        assert (tmp_path / body["path"]).resolve().is_file()


class TestResponseLetterExport:
    def test_export_response_letter_docx_contains_table_and_letter(self, tmp_path: Path) -> None:
        app, _store, _project = _make_app(tmp_path)
        with TestClient(app) as client:
            for payload in (
                {
                    "reviewer": "R1",
                    "severity": "Major",
                    "comment": "请补充消融实验。",
                    "change_summary": "Section 4.2, Table 2",
                    "response": "我们已在 Section 4.2 增加消融实验。",
                },
                {
                    "reviewer": "R2",
                    "severity": "Minor",
                    "comment": "Fix typo in Eq. (3).",
                    "change_summary": "Eq. (3)",
                    "response": "Fixed.",
                },
            ):
                assert client.post("/api/research/rebuttal", json=payload).status_code == 200

            resp = client.get(
                "/api/research/rebuttal/response-letter.docx",
                params={"manuscript_title": "Test Manuscript", "journal": "Test Journal"},
            )
        assert resp.status_code == 200, resp.text
        assert "wordprocessingml.document" in resp.headers["content-type"]
        assert "Response_Letter.docx" in resp.headers["content-disposition"]

        doc = Document(io.BytesIO(resp.content))
        all_paragraphs = "\n".join(p.text for p in doc.paragraphs)
        assert "Response to Reviewers" in all_paragraphs
        assert "Test Manuscript" in all_paragraphs
        assert "Reviewer R1" in all_paragraphs
        assert "Reviewer R2" in all_paragraphs
        assert len(doc.tables) == 1
        table = doc.tables[0]
        header_cells = [cell.text for cell in table.rows[0].cells]
        assert header_cells == ["序号", "审稿人", "级别", "审稿意见", "修改位置", "作者回复"]
        rows = [
            [cell.text for cell in row.cells]
            for row in table.rows[1:]
        ]
        assert len(rows) == 2
        assert rows[0][1:3] == ["R1", "Major"]
        assert rows[0][3] == "请补充消融实验。"
        assert rows[0][4] == "Section 4.2, Table 2"
        assert rows[0][5] == "我们已在 Section 4.2 增加消融实验。"
        assert rows[1][1:3] == ["R2", "Minor"]
        assert rows[1][5] == "Fixed."
        assert "Detailed Point-by-Point Responses" in all_paragraphs

    def test_export_response_letter_requires_entries(self, tmp_path: Path) -> None:
        app, _store, _project = _make_app(tmp_path)
        with TestClient(app) as client:
            resp = client.get("/api/research/rebuttal/response-letter.docx")
        assert resp.status_code == 404


class TestRedlineExport:
    def test_redline_requires_two_docx_and_emits_native_track_changes(self, tmp_path: Path) -> None:
        app, _store, _project = _make_app(tmp_path)
        old_bytes = _make_docx_bytes(["Introduction", "Original result is 10."])
        new_bytes = _make_docx_bytes(
            ["Introduction", "Updated result is 15.", "New conclusion."]
        )
        with TestClient(app) as client:
            r_missing = client.post(
                "/api/research/rebuttal/redline",
                files={"original": ("draft.docx", old_bytes, DOCX_MIME)},
            )
            assert r_missing.status_code == 422
            assert "不支持单文件自动修订" in r_missing.json()["detail"]

            r_bad_ext = client.post(
                "/api/research/rebuttal/redline",
                files={
                    "original": ("draft.txt", b"old", "text/plain"),
                    "revised": ("draft_new.docx", new_bytes, DOCX_MIME),
                },
            )
            assert r_bad_ext.status_code == 415

            r_bad_docx = client.post(
                "/api/research/rebuttal/redline",
                files={
                    "original": ("draft.docx", old_bytes, DOCX_MIME),
                    "revised": ("broken.docx", b"not a zip", DOCX_MIME),
                },
            )
            assert r_bad_docx.status_code == 422

            r_ok = client.post(
                "/api/research/rebuttal/redline",
                files={
                    "original": ("draft.docx", old_bytes, DOCX_MIME),
                    "revised": ("draft_revised.docx", new_bytes, DOCX_MIME),
                },
            )
        assert r_ok.status_code == 200, r_ok.text
        assert "wordprocessingml.document" in r_ok.headers["content-type"]
        disposition = r_ok.headers["content-disposition"]
        assert "draft_" in disposition
        assert "%E4%BF%AE%E8%AE%A2%E7%89%88" in disposition

        with zipfile.ZipFile(io.BytesIO(r_ok.content)) as archive:
            doc_xml = archive.read("word/document.xml").decode("utf-8")
            settings_xml = archive.read("word/settings.xml").decode("utf-8")
        assert "w:ins" in doc_xml
        assert "w:del" in doc_xml
        assert "w:trackRevisions" in settings_xml

    def test_redline_blocks_zip_bomb(self, tmp_path: Path, monkeypatch) -> None:
        app, _store, _project = _make_app(tmp_path)
        monkeypatch.setattr(routes_rebuttal, "MAX_REBUTTAL_DOCX_UNCOMPRESSED_BYTES", 256 * 1024)
        old_bytes = _make_docx_bytes(["Introduction"])
        bomb = _make_zip_bomb_docx_bytes(2 * 1024 * 1024)
        with TestClient(app) as client:
            resp = client.post(
                "/api/research/rebuttal/redline",
                files={
                    "original": ("draft.docx", old_bytes, DOCX_MIME),
                    "revised": ("bomb.docx", bomb, DOCX_MIME),
                },
            )
        assert resp.status_code == 413
        assert "压缩包炸弹" in resp.json()["detail"]
