"""Phase 3 tests: PyMuPDF two-column PDF reading, FTS5-only offline retrieval, and OMML macros."""

from __future__ import annotations

import logging
import sqlite3
import sys

import fitz
from docx.oxml.ns import qn

import build as build_script
import research_assistant.context.sources as sources_module
from research_assistant.context.sources import SourceStore, _chunk_units
from research_assistant.docgen.omml import latex_to_omml_element
from research_assistant.tools.doc_reader import read_document


def _make_two_column_pdf(path):
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    # Left column (x=50)
    page.insert_text((50, 100), "LEFT_COL_LINE_1")
    page.insert_text((50, 130), "LEFT_COL_LINE_2")
    # Right column (x=320) at the same y-coordinates
    page.insert_text((320, 100), "RIGHT_COL_LINE_1")
    page.insert_text((320, 130), "RIGHT_COL_LINE_2")
    doc.save(str(path))
    doc.close()


def _make_table_pdf(path):
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((50, 40), "Experimental results summary.")
    page.draw_rect(fitz.Rect(50, 60, 270, 120))
    page.draw_line((160, 60), (160, 120))
    page.draw_line((50, 90), (270, 90))
    page.insert_text((60, 80), "Metric")
    page.insert_text((170, 80), "Score")
    page.insert_text((60, 110), "F1")
    page.insert_text((170, 110), "94.5")
    doc.save(str(path))
    doc.close()


async def test_doc_reader_pdf_preserves_two_column_order_with_fitz(tmp_path, monkeypatch):
    pdf_path = tmp_path / "two_col.pdf"
    _make_two_column_pdf(pdf_path)

    sort_flags: list[bool] = []
    orig_get_text = fitz.Page.get_text

    def _wrapped_get_text(self, *g_args, **g_kwargs):
        sort_flags.append(bool(g_kwargs.get("sort")))
        return orig_get_text(self, *g_args, **g_kwargs)

    monkeypatch.setattr(fitz.Page, "get_text", _wrapped_get_text)
    result = await read_document(str(pdf_path), sandbox=str(tmp_path))

    assert sort_flags and sort_flags[0] is True
    assert "LEFT_COL_LINE_1" in result
    assert "LEFT_COL_LINE_2" in result
    assert "RIGHT_COL_LINE_1" in result
    assert "RIGHT_COL_LINE_2" in result
    assert "[共 1 页，已显示 1-1]" in result


async def test_doc_reader_pdf_extracts_tables_with_fitz(tmp_path):
    pdf_path = tmp_path / "table.pdf"
    _make_table_pdf(pdf_path)

    result = await read_document(str(pdf_path), sandbox=str(tmp_path))

    assert "Experimental results summary." in result
    assert "[表 1]" in result
    assert "Metric | Score" in result
    assert "F1 | 94.5" in result


async def test_doc_reader_pdf_falls_back_to_pypdf_when_fitz_missing(tmp_path, monkeypatch):
    pdf_path = tmp_path / "fallback.pdf"
    _make_two_column_pdf(pdf_path)
    monkeypatch.setitem(sys.modules, "fitz", None)

    result = await read_document(str(pdf_path), sandbox=str(tmp_path))

    assert "LEFT_COL_LINE_1" in result
    assert "RIGHT_COL_LINE_1" in result


def test_build_keeps_pymupdf_and_fitz():
    assert "pymupdf" not in build_script.EXCLUDES
    assert "fitz" not in build_script.EXCLUDES
    assert "fitz" in build_script.HIDDEN_IMPORTS
    assert "pymupdf" in build_script.HIDDEN_IMPORTS


def test_sources_removed_128_dim_pseudo_vector_and_uses_fts_mode(tmp_path, monkeypatch):
    assert not hasattr(sources_module, "_embedding")
    assert not hasattr(sources_module, "EMBEDDING_DIMENSIONS")

    monkeypatch.setattr(sources_module, "_get_embedder", lambda: None)
    doc = tmp_path / "paper.txt"
    doc.write_text("钙钛矿太阳能电池光电转换效率研究", encoding="utf-8")
    store = SourceStore(tmp_path / "sources.sqlite3")
    store.ingest_file(doc)

    with sqlite3.connect(store.path) as conn:
        rows = conn.execute("SELECT embedding_json FROM source_chunks").fetchall()
    assert rows == [("",)]

    hits = store.search("太阳能电池", mode="hybrid")
    assert hits
    assert hits[0]["mode"] == "fts"


def test_chunk_units_preserves_heading_context_and_cross_page_span():
    p1 = "# 2. Experimental Setup\n" + ("Alpha measurement details. " * 45)
    p2 = ("Beta calibration details across pages. " * 30) + "\n## 2.1 Thermal Test\n" + ("Gamma. " * 10)
    chunks = _chunk_units([(1, p1), (2, p2)])

    assert len(chunks) >= 2
    first_start, first_end, first_text = chunks[0]
    assert first_start == 1
    assert first_end in (1, 2)
    assert "# 2. Experimental Setup" in first_text

    # Subsequent chunk(s) before a new heading keep the heading context
    second_start, second_end, second_text = chunks[1]
    assert second_start in (1, 2)
    assert second_end == 2
    assert "# 2. Experimental Setup" in second_text


def test_source_store_records_cross_page_anchor_and_context_block(tmp_path, monkeypatch):
    monkeypatch.setattr(sources_module, "_get_embedder", lambda: None)
    doc = tmp_path / "cross.txt"
    doc.write_text("placeholder", encoding="utf-8")
    store = SourceStore(tmp_path / "sources.sqlite3")
    # Inject a multi-page PDF via fitz
    pdf_path = tmp_path / "multipage.pdf"
    pdf = fitz.open()
    for page_no, body in ((1, "Section 1 Introduction\n" + ("word1 " * 120)), (2, "word2 " * 120)):
        page = pdf.new_page()
        page.insert_text((50, 70), f"Page {page_no} content {body[:200]}")
    pdf.save(str(pdf_path))
    pdf.close()

    store.ingest_file(pdf_path)
    hits = store.search("Page 2 content", mode="hybrid")
    assert hits
    anchor = hits[0]["anchor"]
    assert anchor["page"] == 1
    assert anchor["page_end"] == 2
    block = store.export_context_block(["Page 2 content"])
    assert "p.1-2" in block


def test_omml_scientific_macros_and_unknown_command_warning(caplog):
    # Bold macros: \boldsymbol, \bm, \mathbf
    for tex in (r"\boldsymbol{x}", r"\bm{v}", r"\mathbf{A}"):
        omath = latex_to_omml_element(tex)
        stys = [el.get(qn("m:val")) for el in omath.iter(qn("m:sty"))]
        assert "b" in stys, f"{tex} should emit bold style"

    # Upright macros: \operatorname, \mathrm, \text
    for tex in (r"\operatorname{argmin}", r"\mathrm{d}", r"\text{max}"):
        omath = latex_to_omml_element(tex)
        stys = [el.get(qn("m:val")) for el in omath.iter(qn("m:sty"))]
        assert "p" in stys, f"{tex} should emit plain/upright style"

    # Calligraphic \mathcal
    omath_cal = latex_to_omml_element(r"\mathcal{L}")
    scrs = [el.get(qn("m:val")) for el in omath_cal.iter(qn("m:scr"))]
    assert "script" in scrs

    # \xrightarrow[below]{above}
    omath_xarrow = latex_to_omml_element(r"A \xrightarrow[n \to \infty]{f} B")
    assert list(omath_xarrow.iter(qn("m:limUpp")))
    assert list(omath_xarrow.iter(qn("m:limLow")))

    # \underbrace{a+b}_{n}
    omath_ub = latex_to_omml_element(r"\underbrace{a+b}_{n}")
    assert list(omath_ub.iter(qn("m:groupChr")))
    chrs = [el.get(qn("m:val")) for el in omath_ub.iter(qn("m:chr"))]
    assert "\u23df" in chrs

    # \stackrel{?}{=}
    omath_stack = latex_to_omml_element(r"\stackrel{?}{=}")
    assert list(omath_stack.iter(qn("m:limUpp")))

    # Unknown command logs a warning instead of being silently swallowed
    with caplog.at_level(logging.WARNING, logger="research_assistant.docgen.omml"):
        omath_unk = latex_to_omml_element(r"\totallyUnknownMacro + x")
    assert any("totallyUnknownMacro" in rec.message for rec in caplog.records)
    texts = [el.text for el in omath_unk.iter(qn("m:t")) if el.text]
    assert "totallyUnknownMacro" in "".join(texts)
