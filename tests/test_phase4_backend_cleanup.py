"""Phase 4 backend cleanup regression tests: docx Markdown preview & legacy removals."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
from docx import Document  # noqa: E402
from docx.enum.style import WD_STYLE_TYPE  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from research_assistant.web.workspace import (  # noqa: E402
    TEXT_PREVIEW_LIMIT,
    _docx_preview,
)
from research_assistant.web.workspace import router as workspace_router  # noqa: E402


def _make_workspace_client(root: Path) -> TestClient:
    app = FastAPI()
    app.include_router(workspace_router, prefix="/api")
    app.state.cwd = root
    return TestClient(app)


class TestDocxMarkdownPreview:
    def test_ordered_headings_paragraphs_and_gfm_table(self, tmp_path: Path):
        doc = Document()
        doc.add_heading("Introduction", level=1)
        doc.add_paragraph("Opening paragraph.")
        doc.add_paragraph("   ")  # blank paragraph omitted

        table = doc.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "Col|1"
        table.cell(0, 1).text = "Col 2"
        table.cell(1, 0).text = "line1\nline2"
        table.cell(1, 1).text = "val|2"

        doc.add_heading("Methods", level=2)
        zh_style = doc.styles.add_style("标题 3", WD_STYLE_TYPE.PARAGRAPH)
        doc.add_paragraph("实验设置", style=zh_style)
        doc.add_paragraph("Closing paragraph.")

        target = tmp_path / "paper.docx"
        doc.save(str(target))

        result = _docx_preview(target)
        assert isinstance(result, dict)
        assert result["kind"] == "markdown"
        assert result["truncated"] is False
        assert result["size"] == target.stat().st_size

        content = result["content"]
        expected_table = (
            "| Col\\|1 | Col 2 |\n"
            "| --- | --- |\n"
            "| line1 line2 | val\\|2 |"
        )
        assert expected_table in content

        idx_h1 = content.index("# Introduction")
        idx_p1 = content.index("Opening paragraph.")
        idx_tbl = content.index(expected_table)
        idx_h2 = content.index("## Methods")
        idx_h3 = content.index("### 实验设置")
        idx_p2 = content.index("Closing paragraph.")
        assert idx_h1 < idx_p1 < idx_tbl < idx_h2 < idx_h3 < idx_p2

    def test_ragged_table_rows_are_padded_to_column_count(self, tmp_path: Path):
        doc = Document()
        table = doc.add_table(rows=2, cols=3)
        table.cell(0, 0).text = "A"
        table.cell(0, 1).text = "B"
        table.cell(0, 2).text = "C"
        table.cell(1, 0).text = "only_one"
        # Trim the last two <w:tc> elements on the second row to simulate a ragged row.
        row_el = table.rows[1]._tr
        cells = row_el.findall(
            "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}tc"
        )
        for extra in cells[1:]:
            row_el.remove(extra)

        # Also verify non-p/non-tbl body elements like sectPr do not crash traversal.
        assert doc.element.body[-1].tag.endswith("sectPr")

        target = tmp_path / "ragged.docx"
        doc.save(str(target))

        result = _docx_preview(target)
        assert isinstance(result, dict)
        assert result["kind"] == "markdown"
        assert result["content"] == (
            "| A | B | C |\n"
            "| --- | --- | --- |\n"
            "| only_one |  |  |"
        )

    def test_truncation_cap_and_flag(self, tmp_path: Path):
        doc = Document()
        chunk = "A" * 4096
        for _ in range(70):  # 70 * 4096 = 286,720 > 256 KB
            doc.add_paragraph(chunk)

        target = tmp_path / "large.docx"
        doc.save(str(target))

        result = _docx_preview(target)
        assert isinstance(result, dict)
        assert result["kind"] == "markdown"
        assert result["truncated"] is True
        assert len(result["content"].encode("utf-8")) <= TEXT_PREVIEW_LIMIT

    def test_workspace_file_endpoint_returns_markdown_for_docx(self, tmp_path: Path):
        doc = Document()
        doc.add_heading("Results", level=1)
        doc.add_paragraph("Summary text.")
        target = tmp_path / "summary.docx"
        doc.save(str(target))

        client = _make_workspace_client(tmp_path)
        resp = client.get("/api/workspace/file", params={"path": "summary.docx"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["kind"] == "markdown"
        assert data["content"] == "# Results\n\nSummary text."
        assert data["truncated"] is False


class TestPhase4LegacyRemovals:
    def test_tex_gate_removed(self):
        import research_assistant.gates as gates

        assert not hasattr(gates, "TexGate")
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module("research_assistant.gates.tex_gate")

    def test_latex_builder_and_export_latex_removed(self):
        import research_assistant.docgen as docgen

        assert not hasattr(docgen, "export_latex")
        assert not hasattr(docgen, "LatexPaperBuilder")
        assert not hasattr(docgen, "LatexVenueConfig")
        assert not hasattr(docgen, "resolve_latex_venue")
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module("research_assistant.docgen.latex_builder")

    def test_orchestrator_and_launcher_removed(self):
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module("research_assistant.orchestrator")
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module("research_assistant.launcher")

    def test_api_generate_paper_and_gates_import_cleanly(self):
        from research_assistant.api import generate_paper
        from research_assistant.gates import (
            CitationGate,
            DocGate,
            FigureGate,
            Gate,
            GateReport,
            GateResult,
        )

        assert callable(generate_paper)
        assert all(
            obj is not None
            for obj in (CitationGate, DocGate, FigureGate, Gate, GateReport, GateResult)
        )
