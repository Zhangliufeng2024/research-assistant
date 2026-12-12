"""Tests for Phase 4: Word comment reading, native Track Changes export, and fix_bibtex."""

from __future__ import annotations

import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import qn

from research_assistant.docgen.docx_diff import export_tracked_changes_docx
from research_assistant.tools.citation_verify import (
    CitationResult,
    VerificationReport,
    fix_bibtex,
)
from research_assistant.tools.doc_reader import read_document
from research_assistant.tools.registry import TOOL_DEFINITIONS, ToolRegistry

# ---------------------------------------------------------------------------
# 1. Word comments extraction (zipfile + xml.etree.ElementTree)
# ---------------------------------------------------------------------------


async def test_doc_reader_comment_reference_fallback_without_range_markers(tmp_path: Path) -> None:
    """When only w:commentReference exists (no rangeStart/End), anchor falls back to paragraph."""
    doc = Document()
    doc.add_paragraph("第一段正常正文。")
    p2 = doc.add_paragraph("第二段需要补充消融实验。")
    doc.save(str(tmp_path / "base.docx"))

    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    comments_xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:comments xmlns:w="{w_ns}">'
        f'  <w:comment w:id="7" w:author="Reviewer B" w:date="2026-03-10T08:00:00Z">'
        f'    <w:p><w:r><w:t>请增加对比基线。</w:t></w:r></w:p>'
        f'  </w:comment>'
        f'</w:comments>'
    ).encode()

    patched = tmp_path / "ref_only.docx"
    with zipfile.ZipFile(tmp_path / "base.docx", "r") as zin, zipfile.ZipFile(patched, "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "word/document.xml":
                root = ET.fromstring(data)
                paras = root.findall(f".//{{{w_ns}}}p")
                r = ET.SubElement(paras[1], f"{{{w_ns}}}r")
                ref = ET.SubElement(r, f"{{{w_ns}}}commentReference")
                ref.set(f"{{{w_ns}}}id", "7")
                data = ET.tostring(root, encoding="utf-8", xml_declaration=True)
            zout.writestr(item, data)
        zout.writestr("word/comments.xml", comments_xml)

    assert len(p2.text) > 0
    out = await read_document(str(patched), sandbox=str(tmp_path))
    assert "[批注]" in out
    assert "#7" in out
    assert "Reviewer B" in out
    assert "2026-03-10T08:00:00Z" in out
    assert "第二段需要补充消融实验。" in out
    assert "请增加对比基线。" in out


# ---------------------------------------------------------------------------
# 2. Native Track Changes export (preserve headers, OMML, tables)
# ---------------------------------------------------------------------------


def test_export_tracked_changes_preserves_header_omml_and_marks_edits(tmp_path: Path) -> None:
    old_doc = Document()
    old_doc.sections[0].header.paragraphs[0].text = "CONFIDENTIAL HEADER"
    p_eq = old_doc.add_paragraph("Energy equation: ")
    omath = parse_xml(
        '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
        "<m:r><m:t>E=mc^2</m:t></m:r>"
        "</m:oMath>"
    )
    p_eq._p.append(omath)
    old_doc.add_paragraph("This paragraph will be deleted.")
    old_doc.add_paragraph("The accuracy is 85 percent.")
    old_path = tmp_path / "old.docx"
    old_doc.save(str(old_path))

    new_doc = Document()
    new_doc.sections[0].header.paragraphs[0].text = "CONFIDENTIAL HEADER"
    new_doc.add_paragraph("Energy equation: ")
    new_doc.add_paragraph("The accuracy is 92 percent.")
    new_doc.add_paragraph("Newly inserted conclusion.")
    new_path = tmp_path / "new.docx"
    new_doc.save(str(new_path))

    out_path = tmp_path / "sub" / "tracked.docx"
    res_path = export_tracked_changes_docx(
        old_path, new_path, out_path, author="CoAuthor", date_iso="2026-06-01T00:00:00Z",
    )
    assert Path(res_path).exists()

    out_doc = Document(res_path)
    assert out_doc.sections[0].header.paragraphs[0].text == "CONFIDENTIAL HEADER"

    # OMML preserved on unchanged paragraph
    m_tag = "{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath"
    assert len(list(out_doc.element.body.iter(m_tag))) == 1

    ins_joined = " ".join(
        "".join(t.text or "" for t in ins.iter(qn("w:t")))
        for ins in out_doc.element.body.iter(qn("w:ins"))
    )
    del_joined = " ".join(
        "".join(t.text or "" for t in dt.iter(qn("w:delText")))
        for dt in out_doc.element.body.iter(qn("w:del"))
    )
    assert "92" in ins_joined
    assert "Newly" in ins_joined and "inserted" in ins_joined and "conclusion" in ins_joined
    assert "85" in del_joined
    assert "This" in del_joined and "deleted" in del_joined

    # Gold-standard invariant: accepting all revisions yields new_doc text;
    # rejecting all revisions yields old_doc text.
    w_r = qn("w:r")
    w_ins = qn("w:ins")
    w_del = qn("w:del")
    w_t = qn("w:t")
    w_del_text = qn("w:delText")
    accepted_paras = []
    rejected_paras = []
    for p in out_doc.paragraphs:
        acc_parts: list[str] = []
        rej_parts: list[str] = []
        for child in p._p:
            if child.tag == w_r:
                txt = "".join(t.text or "" for t in child.iter(w_t))
                acc_parts.append(txt)
                rej_parts.append(txt)
            elif child.tag == w_ins:
                acc_parts.append("".join(t.text or "" for t in child.iter(w_t)))
            elif child.tag == w_del:
                rej_parts.append("".join(t.text or "" for t in child.iter(w_del_text)))
        accepted_paras.append("".join(acc_parts))
        rejected_paras.append("".join(rej_parts))
    assert accepted_paras == [p.text for p in new_doc.paragraphs]
    assert rejected_paras == [p.text for p in old_doc.paragraphs]


# ---------------------------------------------------------------------------
# 3. fix_bibtex: dry_run, atomic write + .bak, preprint upgrade, registry
# ---------------------------------------------------------------------------


_SAMPLE_BIB = """% Sample bibliography
@article{smith2023,
  author = {Smith, John},
  title = {Deep Learning for Materials},
  year = {2023},
}

@misc{arxiv2024,
  author = {Doe, Jane},
  title = {Preprint Study on Catalysts},
  year = {2024},
  doi = {10.48550/arXiv.2401.00001},
  howpublished = {arXiv:2401.00001},
}

@article{ghost2025,
  author = {Nobody, N.},
  title = {Unverified Entry},
  year = {2025},
}
"""


def _mock_report(bib_file: Path) -> VerificationReport:
    return VerificationReport(
        bib_path=str(bib_file),
        total=3,
        verified=2,
        unverified=1,
        results=[
            CitationResult(
                key="smith2023",
                title="Deep Learning for Materials",
                doi="",
                year=2023,
                authors="Smith, John",
                status="verified",
                confidence=0.95,
                matched_title="Deep Learning for Materials",
                matched_doi="10.1038/s41586-023-00001-1",
                matched_journal="Nature",
                matched_volume="615",
                matched_issue="7950",
                matched_pages="12-20",
                matched_year=2023,
                source="crossref_title",
            ),
            CitationResult(
                key="arxiv2024",
                title="Preprint Study on Catalysts",
                doi="10.48550/arXiv.2401.00001",
                year=2024,
                authors="Doe, Jane",
                status="verified",
                confidence=0.92,
                matched_title="Preprint Study on Catalysts",
                matched_doi="10.48550/arXiv.2401.00001",
                published_version_doi="10.1021/jacs.4c00001",
                source="crossref_doi",
            ),
            CitationResult(
                key="ghost2025",
                title="Unverified Entry",
                doi="",
                year=2025,
                authors="Nobody, N.",
                status="unverified",
                confidence=0.0,
            ),
        ],
    )


def _mock_published_crossref() -> CitationResult:
    return CitationResult(
        key="",
        title="Preprint Study on Catalysts",
        doi="10.1021/jacs.4c00001",
        year=2024,
        authors="Doe, Jane",
        status="verified",
        confidence=0.98,
        matched_title="Preprint Study on Catalysts",
        matched_doi="10.1021/jacs.4c00001",
        matched_journal="Journal of the American Chemical Society",
        matched_volume="146",
        matched_issue="12",
        matched_pages="8100-8112",
        matched_year=2025,
        source="crossref_doi",
    )


async def test_fix_bibtex_dry_run_and_apply_with_backup(tmp_path: Path) -> None:
    bib_file = tmp_path / "refs.bib"
    bib_file.write_text(_SAMPLE_BIB, encoding="utf-8")

    with (
        patch(
            "research_assistant.tools.citation_verify.verify_bibtex_file",
            new=AsyncMock(return_value=_mock_report(bib_file)),
        ),
        patch(
            "research_assistant.tools.citation_verify._crossref_doi",
            new=AsyncMock(return_value=_mock_published_crossref()),
        ),
    ):
        preview = await fix_bibtex(str(bib_file), dry_run=True, sandbox=str(tmp_path))
        assert "Dry-Run Preview" in preview
        assert "10.1038/s41586-023-00001-1" in preview
        assert "10.1021/jacs.4c00001" in preview
        assert bib_file.read_text(encoding="utf-8") == _SAMPLE_BIB
        assert not (tmp_path / "refs.bib.bak").exists()

        applied = await fix_bibtex(str(bib_file), dry_run=False, sandbox=str(tmp_path))
        assert "BibTeX Updated" in applied
        backup = tmp_path / "refs.bib.bak"
        assert backup.exists()
        assert backup.read_text(encoding="utf-8") == _SAMPLE_BIB

        updated = bib_file.read_text(encoding="utf-8")
        assert "% Sample bibliography" in updated
        assert "doi = {10.1038/s41586-023-00001-1}" in updated
        assert "journal = {Nature}" in updated
        assert "volume = {615}" in updated
        assert "issue = {7950}" in updated
        assert "pages = {12-20}" in updated
        assert "@article{arxiv2024," in updated
        assert "doi = {10.1021/jacs.4c00001}" in updated
        assert "Journal of the American Chemical Society" in updated
        # Unverified entry remains unchanged
        assert "@article{ghost2025," in updated


async def test_fix_bibtex_registry_sandbox_and_write_anchor(tmp_path: Path) -> None:
    assert "fix_bibtex" in {td["name"] for td in TOOL_DEFINITIONS}

    anchor = tmp_path / "outputs" / "s1"
    anchor.mkdir(parents=True)
    bib_file = anchor / "refs.bib"
    bib_file.write_text(_SAMPLE_BIB, encoding="utf-8")

    outside = tmp_path.parent / "outside_bib_escape"
    outside.mkdir(exist_ok=True)
    (outside / "refs.bib").write_text("% forged", encoding="utf-8")

    registry = ToolRegistry(work_dir=str(tmp_path), write_anchor=str(anchor))

    with (
        patch(
            "research_assistant.tools.citation_verify.verify_bibtex_file",
            new=AsyncMock(return_value=_mock_report(bib_file)),
        ),
        patch(
            "research_assistant.tools.citation_verify._crossref_doi",
            new=AsyncMock(return_value=_mock_published_crossref()),
        ),
    ):
        # Forged write_anchor must be ignored in favor of registry.write_anchor
        res = await registry.execute(
            "fix_bibtex",
            {"bib_path": "refs.bib", "dry_run": True, "write_anchor": str(outside)},
        )
        assert "Dry-Run Preview" in res

    with pytest.raises(ValueError):
        await fix_bibtex("../../outside.bib", sandbox=str(tmp_path), write_anchor=str(anchor))
