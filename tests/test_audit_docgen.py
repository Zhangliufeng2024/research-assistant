"""Regression tests for docgen audit fixes (docx_diff, builder, templates, bibtex)."""

from __future__ import annotations

import io
import logging
import struct
import zlib
from pathlib import Path

import pytest
from docx import Document
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn

from research_assistant.docgen.bibtex import (
    Reference,
    _apa_author_list,
    _format_apa_intext,
    _gbt_author_list,
    _split_author_entries,
)
from research_assistant.docgen.builder import PaperBuilder
from research_assistant.docgen.docx_diff import export_tracked_changes_docx
from research_assistant.docgen.templates import CrossReferenceManager

_M_OMATH_TAG = "{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath"
_M_OMATH_PARA_TAG = "{http://schemas.openxmlformats.org/officeDocument/2006/math}oMathPara"


def _make_png_bytes(rgb: tuple[int, int, int] = (255, 0, 0)) -> bytes:
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr_data = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    ihdr = (
        struct.pack(">I", 13)
        + b"IHDR"
        + ihdr_data
        + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr_data) & 0xFFFFFFFF)
    )
    raw = bytes([0, rgb[0], rgb[1], rgb[2]])
    idat_data = zlib.compress(raw)
    idat = (
        struct.pack(">I", len(idat_data))
        + b"IDAT"
        + idat_data
        + struct.pack(">I", zlib.crc32(b"IDAT" + idat_data) & 0xFFFFFFFF)
    )
    iend = struct.pack(">I", 0) + b"IEND" + struct.pack(">I", zlib.crc32(b"IEND") & 0xFFFFFFFF)
    return sig + ihdr + idat + iend


def _make_omath(expr: str = "E=mc^2") -> object:
    return parse_xml(
        f'<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
        f"<m:r><m:t>{expr}</m:t></m:r>"
        f"</m:oMath>"
    )


def _make_omath_para(expr: str = "a^2+b^2=c^2") -> object:
    return parse_xml(
        f'<m:oMathPara xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
        f"<m:oMath><m:r><m:t>{expr}</m:t></m:r></m:oMath>"
        f"</m:oMathPara>"
    )


def _add_hyperlink(paragraph, url: str, text: str) -> None:
    part = paragraph.part
    r_id = part.relate_to(
        url,
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
        is_external=True,
    )
    hl = OxmlElement("w:hyperlink")
    hl.set(qn("r:id"), r_id)
    run = OxmlElement("w:r")
    t = OxmlElement("w:t")
    t.text = text
    run.append(t)
    hl.append(run)
    paragraph._p.append(hl)


def _accept_all_paragraph_text(p_el) -> str:
    """Extract text that survives when all tracked changes on *p_el* are accepted."""
    parts: list[str] = []
    w_r, w_ins, w_del = qn("w:r"), qn("w:ins"), qn("w:del")
    w_hl, w_t = qn("w:hyperlink"), qn("w:t")
    for child in p_el:
        if child.tag == w_r:
            parts.append("".join(t.text or "" for t in child.iter(w_t)))
        elif child.tag == w_ins:
            parts.append("".join(t.text or "" for t in child.iter(w_t)))
        elif child.tag == w_hl:
            for sub in child:
                if sub.tag == w_del:
                    continue
                parts.append("".join(t.text or "" for t in sub.iter(w_t)))
    return "".join(parts)


def _reject_all_paragraph_text(p_el) -> str:
    """Extract text that survives when all tracked changes on *p_el* are rejected."""
    parts: list[str] = []
    w_r, w_ins, w_del = qn("w:r"), qn("w:ins"), qn("w:del")
    w_hl, w_t, w_del_t = qn("w:hyperlink"), qn("w:t"), qn("w:delText")
    for child in p_el:
        if child.tag == w_r:
            parts.append("".join(t.text or "" for t in child.iter(w_t)))
        elif child.tag == w_del:
            parts.append("".join(t.text or "" for t in child.iter(w_del_t)))
        elif child.tag == w_hl:
            for sub in child:
                if sub.tag == w_ins:
                    continue
                if sub.tag == w_del:
                    parts.append("".join(t.text or "" for t in sub.iter(w_del_t)))
                else:
                    parts.append("".join(t.text or "" for t in sub.iter(w_t)))
    return "".join(parts)


# ---------------------------------------------------------------------------
# 1. docx_diff: special nodes in-place, deletion, insertion, tables
# ---------------------------------------------------------------------------


def test_docx_diff_preserves_inline_special_nodes_in_place(tmp_path: Path) -> None:
    old_doc = Document()
    p = old_doc.add_paragraph("Before ")
    p._p.append(_make_omath("x=1"))
    p.add_run(" middle ")
    r_bold = p.add_run("bold")
    r_bold.bold = True
    p.add_run(" oldend.")

    p_rich = old_doc.add_paragraph("See ")
    _add_hyperlink(p_rich, "https://example.com", "ExampleSite")
    p_rich.add_run(" ")
    bm_start = parse_xml(f'<w:bookmarkStart {nsdecls("w")} w:id="0" w:name="bm1"/>')
    bm_end = parse_xml(f'<w:bookmarkEnd {nsdecls("w")} w:id="0"/>')
    fld = parse_xml(
        f'<w:fldSimple {nsdecls("w")} w:instr=" PAGE "><w:r><w:t>1</w:t></w:r></w:fldSimple>'
    )
    crs = parse_xml(f'<w:commentRangeStart {nsdecls("w")} w:id="1"/>')
    cre = parse_xml(f'<w:commentRangeEnd {nsdecls("w")} w:id="1"/>')
    cref = parse_xml(f'<w:r {nsdecls("w")}><w:commentReference w:id="1"/></w:r>')
    p_rich._p.append(bm_start)
    p_rich._p.append(bm_end)
    p_rich._p.append(fld)
    p_rich._p.append(crs)
    p_rich._p.append(cre)
    p_rich._p.append(cref)
    p_rich.add_run("oldtail.")

    p_img = old_doc.add_paragraph("Fig ")
    p_img.add_run().add_picture(io.BytesIO(_make_png_bytes()))
    p_img.add_run(" oldcaption.")

    old_path = tmp_path / "old.docx"
    old_doc.save(str(old_path))

    new_doc = Document()
    new_doc.add_paragraph("Before  middle bold newend.")
    new_doc.add_paragraph("See ExampleSite newtail.")
    new_doc.add_paragraph("Fig  newcaption.")
    new_path = tmp_path / "new.docx"
    new_doc.save(str(new_path))

    out_path = tmp_path / "tracked.docx"
    export_tracked_changes_docx(old_path, new_path, out_path)
    out_doc = Document(str(out_path))

    # 1) m:oMath stays at offset 7 (right after "Before ", before " middle "), not at end
    p0_children = [c for c in out_doc.paragraphs[0]._p if c.tag != qn("w:pPr")]
    p0_tags = [c.tag for c in p0_children]
    assert _M_OMATH_TAG in p0_tags
    omath_idx = p0_tags.index(_M_OMATH_TAG)
    assert 0 < omath_idx < len(p0_tags) - 1
    before_text = "".join(
        t.text or "" for c in p0_children[:omath_idx] for t in c.iter(qn("w:t"))
    )
    assert before_text == "Before "
    assert _accept_all_paragraph_text(out_doc.paragraphs[0]._p) == "Before  middle bold newend."
    assert _reject_all_paragraph_text(out_doc.paragraphs[0]._p) == "Before  middle bold oldend."
    # Bold rPr preserved on untouched "bold" run
    bold_runs = [
        c for c in out_doc.paragraphs[0]._p
        if c.tag == qn("w:r") and "bold" in "".join(t.text or "" for t in c.iter(qn("w:t")))
    ]
    assert bold_runs and bold_runs[0].find(qn("w:rPr")) is not None

    # 2) Hyperlink, bookmarks, fldSimple, commentRange* preserved in-place
    p1_el = out_doc.paragraphs[1]._p
    p1_tags = [c.tag for c in p1_el]
    assert qn("w:hyperlink") in p1_tags
    assert qn("w:bookmarkStart") in p1_tags
    assert qn("w:bookmarkEnd") in p1_tags
    assert qn("w:fldSimple") in p1_tags
    assert qn("w:commentRangeStart") in p1_tags
    assert qn("w:commentRangeEnd") in p1_tags
    assert list(p1_el.iter(qn("w:commentReference")))
    # Hyperlink must appear BEFORE the diffed tail
    assert p1_tags.index(qn("w:hyperlink")) < p1_tags.index(qn("w:del"))
    assert _accept_all_paragraph_text(p1_el) == "See ExampleSite newtail."
    assert _reject_all_paragraph_text(p1_el) == "See ExampleSite oldtail."

    # 3) Drawing run stays between "Fig " and " newcaption."
    p2_children = [c for c in out_doc.paragraphs[2]._p if c.tag != qn("w:pPr")]
    draw_idx = next(i for i, c in enumerate(p2_children) if list(c.iter(qn("w:drawing"))))
    assert 0 < draw_idx < len(p2_children) - 1
    assert _accept_all_paragraph_text(out_doc.paragraphs[2]._p) == "Fig  newcaption."
    assert _reject_all_paragraph_text(out_doc.paragraphs[2]._p) == "Fig  oldcaption."


def test_docx_diff_whole_paragraph_deletion_wraps_math_and_media_in_w_del(tmp_path: Path) -> None:
    old_doc = Document()
    old_doc.add_paragraph("Keep me.")
    p_del = old_doc.add_paragraph("Delete equation ")
    p_del._p.append(_make_omath("a+b=c"))
    p_del.add_run().add_picture(io.BytesIO(_make_png_bytes()))
    p_del_para = old_doc.add_paragraph()
    p_del_para._p.append(_make_omath_para("x=y"))
    old_path = tmp_path / "old.docx"
    old_doc.save(str(old_path))

    new_doc = Document()
    new_doc.add_paragraph("Keep me.")
    new_path = tmp_path / "new.docx"
    new_doc.save(str(new_path))

    out_path = tmp_path / "tracked.docx"
    export_tracked_changes_docx(old_path, new_path, out_path)
    out_doc = Document(str(out_path))

    # Neither deleted paragraph should leave w:r, m:oMath, m:oMathPara, or w:drawing outside w:del
    for idx in (1, 2):
        p_el = out_doc.paragraphs[idx]._p
        direct_tags = {c.tag for c in p_el}
        assert qn("w:r") not in direct_tags
        assert _M_OMATH_TAG not in direct_tags
        assert _M_OMATH_PARA_TAG not in direct_tags
        assert qn("w:del") in direct_tags
        ppr = p_el.find(qn("w:pPr"))
        assert ppr is not None and ppr.find(qn("w:rPr")) is not None
        assert ppr.find(qn("w:rPr")).find(qn("w:del")) is not None

    # All OMML & drawing elements inside deleted paragraphs live inside w:del
    p1_dels = out_doc.paragraphs[1]._p.findall(qn("w:del"))
    assert any(list(d.iter(_M_OMATH_TAG)) for d in p1_dels)
    assert any(list(d.iter(qn("w:drawing"))) for d in p1_dels)
    p2_dels = out_doc.paragraphs[2]._p.findall(qn("w:del"))
    assert any(list(d.iter(_M_OMATH_PARA_TAG)) for d in p2_dels)


def test_docx_diff_inserted_paragraph_preserves_math_media_formatting(tmp_path: Path) -> None:
    old_doc = Document()
    old_doc.add_paragraph("Intro.")
    old_doc.add_picture(io.BytesIO(_make_png_bytes((0, 0, 255))))
    old_path = tmp_path / "old.docx"
    old_doc.save(str(old_path))

    new_doc = Document()
    new_doc.add_paragraph("Intro.")
    new_doc.add_picture(io.BytesIO(_make_png_bytes((0, 0, 255))))
    p_eq = new_doc.add_paragraph()
    p_eq._p.append(_make_omath_para("F=ma"))
    p_img = new_doc.add_paragraph()
    p_img.add_run().add_picture(io.BytesIO(_make_png_bytes((0, 255, 0))))
    p_rich = new_doc.add_paragraph()
    r1 = p_rich.add_run("Bold ")
    r1.bold = True
    r2 = p_rich.add_run("Italic ")
    r2.italic = True
    _add_hyperlink(p_rich, "https://openai.com", "OpenAI")
    new_path = tmp_path / "new.docx"
    new_doc.save(str(new_path))

    out_path = tmp_path / "tracked.docx"
    export_tracked_changes_docx(old_path, new_path, out_path)
    out_doc = Document(str(out_path))

    assert len(out_doc.paragraphs) == 5
    # Inserted formula-only paragraph preserved inside w:ins
    eq_p = out_doc.paragraphs[2]._p
    assert any(list(ins.iter(_M_OMATH_PARA_TAG)) for ins in eq_p.findall(qn("w:ins")))
    # Inserted image-only paragraph preserved inside w:ins with valid relationship
    img_p = out_doc.paragraphs[3]._p
    drawings = [d for ins in img_p.findall(qn("w:ins")) for d in ins.iter(qn("w:drawing"))]
    assert drawings
    blip = next(img_p.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}blip"))
    embed_rid = blip.get(qn("r:embed"))
    assert embed_rid in out_doc.part.rels
    # Inserted rich paragraph preserves per-run bold/italic & hyperlink inside w:ins
    rich_p = out_doc.paragraphs[4]._p
    ins_runs = [r for ins in rich_p.findall(qn("w:ins")) for r in ins.findall(qn("w:r"))]
    assert len(ins_runs) >= 2
    assert ins_runs[0].find(qn("w:rPr")).find(qn("w:b")) is not None
    assert ins_runs[1].find(qn("w:rPr")).find(qn("w:i")) is not None
    hl = rich_p.find(qn("w:hyperlink"))
    assert hl is not None and hl.find(qn("w:ins")) is not None
    assert hl.get(qn("r:id")) in out_doc.part.rels


def test_docx_diff_tables_insert_and_delete_hunks(tmp_path: Path) -> None:
    old_doc = Document()
    old_doc.add_paragraph("Before tables")
    t_del = old_doc.add_table(rows=1, cols=2)
    t_del.cell(0, 0).text = "OldDelA"
    t_del.cell(0, 1).text = "OldDelB"
    t_same = old_doc.add_table(rows=1, cols=2)
    t_same.cell(0, 0).text = "SharedA"
    t_same.cell(0, 1).text = "SharedB"
    old_doc.add_paragraph("After tables")
    old_path = tmp_path / "old.docx"
    old_doc.save(str(old_path))

    new_doc = Document()
    new_doc.add_paragraph("Before tables")
    t_same_new = new_doc.add_table(rows=1, cols=2)
    t_same_new.cell(0, 0).text = "SharedA"
    t_same_new.cell(0, 1).text = "SharedB"
    t_ins = new_doc.add_table(rows=1, cols=2)
    t_ins.cell(0, 0).text = "NewTblA"
    t_ins.cell(0, 1).text = "NewTblB"
    new_doc.add_paragraph("After tables")
    new_path = tmp_path / "new.docx"
    new_doc.save(str(new_path))

    out_path = tmp_path / "tracked.docx"
    export_tracked_changes_docx(old_path, new_path, out_path)
    out_doc = Document(str(out_path))

    assert len(out_doc.tables) == 3

    # Deleted table (index 0)
    del_tbl = out_doc.tables[0]
    assert del_tbl.rows[0]._tr.find(qn("w:trPr")).find(qn("w:del")) is not None
    for cell in del_tbl.rows[0].cells:
        for p in cell.paragraphs:
            assert p._p.find(qn("w:del")) is not None

    # Shared table (index 1) untouched
    assert out_doc.tables[1].cell(0, 0).text == "SharedA"
    assert out_doc.tables[1].rows[0]._tr.find(qn("w:trPr")) is None

    # Inserted table (index 2)
    ins_tbl = out_doc.tables[2]
    assert ins_tbl.rows[0]._tr.find(qn("w:trPr")).find(qn("w:ins")) is not None
    assert _accept_all_paragraph_text(ins_tbl.rows[0].cells[0].paragraphs[0]._p) == "NewTblA"
    assert _reject_all_paragraph_text(ins_tbl.rows[0].cells[0].paragraphs[0]._p) == ""


def test_docx_diff_table_replace_row_ops_and_multiparagraph_cells(tmp_path: Path) -> None:
    old_doc = Document()
    t_rep = old_doc.add_table(rows=4, cols=2)
    t_rep.cell(0, 0).text = "Header1"
    t_rep.cell(0, 1).text = "Header2"
    c10 = t_rep.cell(1, 0)
    c10.paragraphs[0].text = "Line A"
    c10.add_paragraph("Line B")
    c10.add_paragraph("Line C")
    c11 = t_rep.cell(1, 1)
    c11.paragraphs[0].text = "Val1"
    c11.add_paragraph("Val2 drop")
    t_rep.cell(2, 0).text = "RowToDelete"
    t_rep.cell(2, 1).text = "DropMe"
    t_rep.cell(3, 0).text = "RowKeep"
    t_rep.cell(3, 1).text = "KeepVal"
    old_path = tmp_path / "old.docx"
    old_doc.save(str(old_path))

    new_doc = Document()
    t_new_rep = new_doc.add_table(rows=4, cols=2)
    t_new_rep.cell(0, 0).text = "Header1"
    t_new_rep.cell(0, 1).text = "Header2"
    nc10 = t_new_rep.cell(1, 0)
    nc10.paragraphs[0].text = "Line A"
    nc10.add_paragraph("Line B edited")
    nc10.add_paragraph("Line D")
    nc10.add_paragraph("Line E extra")
    t_new_rep.cell(1, 1).text = "Val1"
    t_new_rep.cell(2, 0).text = "RowKeep"
    t_new_rep.cell(2, 1).text = "KeepVal"
    t_new_rep.cell(3, 0).text = "AddedRow"
    t_new_rep.cell(3, 1).text = "NewVal"
    new_path = tmp_path / "new.docx"
    new_doc.save(str(new_path))

    out_path = tmp_path / "tracked.docx"
    export_tracked_changes_docx(old_path, new_path, out_path)
    out_doc = Document(str(out_path))

    rep_tbl = out_doc.tables[0]
    cell_paras = rep_tbl.rows[1].cells[0].paragraphs
    # Paragraph 0 ("Line A") unchanged
    assert cell_paras[0].text == "Line A"
    assert cell_paras[0]._p.find(qn("w:ins")) is None and cell_paras[0]._p.find(qn("w:del")) is None
    # Paragraph 1 ("Line B" -> "Line B edited") inline diffed
    assert _accept_all_paragraph_text(cell_paras[1]._p) == "Line B edited"
    assert _reject_all_paragraph_text(cell_paras[1]._p) == "Line B"
    # Paragraph 2 ("Line C" -> "Line D") inline diffed
    assert _accept_all_paragraph_text(cell_paras[2]._p) == "Line D"
    assert _reject_all_paragraph_text(cell_paras[2]._p) == "Line C"
    # Paragraph 3 ("Line E extra") inserted (NOT duplicated!)
    assert _accept_all_paragraph_text(cell_paras[3]._p) == "Line E extra"
    assert _reject_all_paragraph_text(cell_paras[3]._p) == ""
    assert len(cell_paras) == 4

    # Cell (1, 1) had extra paragraph "Val2 drop" deleted cleanly
    c11_out = rep_tbl.rows[1].cells[1].paragraphs
    assert len(c11_out) == 2
    assert c11_out[0].text == "Val1"
    assert _accept_all_paragraph_text(c11_out[1]._p) == ""
    assert _reject_all_paragraph_text(c11_out[1]._p) == "Val2 drop"

    # Row deletion & row insertion inside rep_tbl
    row_del_trprs = [
        r._tr.find(qn("w:trPr"))
        for r in rep_tbl.rows
        if r._tr.find(qn("w:trPr")) is not None and r._tr.find(qn("w:trPr")).find(qn("w:del")) is not None
    ]
    row_ins_trprs = [
        r._tr.find(qn("w:trPr"))
        for r in rep_tbl.rows
        if r._tr.find(qn("w:trPr")) is not None and r._tr.find(qn("w:trPr")).find(qn("w:ins")) is not None
    ]
    assert len(row_del_trprs) == 1
    assert len(row_ins_trprs) == 1


# ---------------------------------------------------------------------------
# 2. builder.add_table: pad headers when rows exceed len(headers)
# ---------------------------------------------------------------------------


def test_builder_add_table_pads_headers_and_warns_on_wide_rows(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    pb = PaperBuilder("Wide Table Paper")
    with caplog.at_level(logging.WARNING, logger="research_assistant.docgen.builder"):
        pb.add_table(
            ["Col1", "Col2"],
            [["a", "b", "extra1", "extra2"], ["c", "d"]],
        )
    assert any("exceeding headers length" in rec.message for rec in caplog.records)
    out = pb.save(str(tmp_path / "wide_table.docx"))
    doc = Document(out)
    tbl = doc.tables[0]
    assert len(tbl.columns) == 4
    assert [c.text for c in tbl.rows[0].cells] == ["Col1", "Col2", "", ""]
    assert [c.text for c in tbl.rows[1].cells] == ["a", "b", "extra1", "extra2"]


# ---------------------------------------------------------------------------
# 3. CrossReferenceManager: unresolved tracking, warning log, strict mode
# ---------------------------------------------------------------------------


def test_cross_reference_manager_unresolved_tracking_and_strict(
    caplog: pytest.LogCaptureFixture,
) -> None:
    refs = CrossReferenceManager()
    assert refs.unresolved == []
    assert refs.format_ref("fig:missing") == "[??fig:missing]"
    assert refs.format_ref("fig:missing") == "[??fig:missing]"
    assert refs.unresolved == ["fig:missing"]

    with caplog.at_level(logging.WARNING, logger="research_assistant.docgen.templates"):
        out = refs.resolve("See {ref:fig:missing} and {ref:tab:missing2}.")
    assert out == "See [??fig:missing] and [??tab:missing2]."
    assert refs.unresolved == ["fig:missing", "tab:missing2"]
    assert any("Unresolved cross-reference label: fig:missing" in r.message for r in caplog.records)
    assert any("Unresolved cross-reference label: tab:missing2" in r.message for r in caplog.records)

    with pytest.raises(KeyError, match="tab:missing2"):
        refs.resolve("Check {ref:tab:missing2}.", strict=True)

    refs.register("fig:missing", "Figure", 1)
    assert "fig:missing" not in refs.unresolved
    assert refs.resolve("Now {ref:fig:missing} works.", strict=True) == "Now Figure 1 works."


# ---------------------------------------------------------------------------
# 4. bibtex: clean stripping of `and others`
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_authors", "expected_apa", "expected_gbt", "expected_intext"),
    [
        ("Smith, John and others", "Smith, J., et al.", "Smith J, et al.", "Smith et al., 2023"),
        ("John Smith and others", "Smith, J., et al.", "Smith J, et al.", "Smith et al., 2023"),
        ("Smith, John, and others", "Smith, J., et al.", "Smith J, et al.", "Smith et al., 2023"),
        ("Smith, John; and others", "Smith, J., et al.", "Smith J, et al.", "Smith et al., 2023"),
    ],
)
def test_bibtex_and_others_cleanly_stripped(
    raw_authors: str,
    expected_apa: str,
    expected_gbt: str,
    expected_intext: str,
) -> None:
    entries, has_et_al = _split_author_entries(raw_authors)
    assert has_et_al is True
    assert len(entries) == 1
    assert "and" not in entries[0][0].lower()
    assert _apa_author_list(raw_authors) == expected_apa
    assert _gbt_author_list(raw_authors) == expected_gbt
    ref = Reference(key="k2023", authors=raw_authors, title="Test", year="2023")
    assert _format_apa_intext(ref) == expected_intext
