"""Generate a formal Word response letter (``Response_Letter.docx``) from the Rebuttal matrix.

该模块独立于 :class:`research_assistant.docgen.builder.PaperBuilder`，直接使用
``python-docx`` 构造原生 Word 文档：包含正式的回复信抬头与正文、逐条审稿意见 /
修改位置 / 作者回复对照表，以及按审稿人分组的详细逐条回复。
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt

from .omml_split import sanitize_xml_text

_CJK_RE = re.compile(r"[一-鿿]")
_PENDING_ZH = "（待补充）"
_PENDING_EN = "(To be completed)"


def _clean(value: Any) -> str:
    return sanitize_xml_text(str(value or "")).strip()


def normalize_rebuttal_entry(row: dict[str, Any]) -> dict[str, str]:
    """Normalize a persisted rebuttal row (snake_case or camelCase) for letter rendering."""
    severity = str(row.get("severity") or "Major").strip()
    if severity not in {"Major", "Minor"}:
        severity = "Major"
    status = str(row.get("status") or "open").strip() or "open"
    change_summary = row.get("change_summary")
    if change_summary is None:
        change_summary = row.get("changeSummary")
    return {
        "id": str(row.get("id") or ""),
        "reviewer": str(row.get("reviewer") or "R1").strip() or "R1",
        "severity": severity,
        "status": status,
        "comment": _clean(row.get("comment")),
        "change_summary": _clean(change_summary),
        "response": _clean(row.get("response")),
    }


def _reviewer_sort_key(reviewer: str) -> tuple[int, int, str]:
    text = reviewer.strip()
    numeric = re.fullmatch(r"R(\d+)", text, re.IGNORECASE)
    if numeric:
        return (0, int(numeric.group(1)), text)
    if text.upper() == "AE":
        return (2, 0, text)
    letter = re.fullmatch(r"R([A-Za-z])", text)
    if letter:
        return (1, ord(letter.group(1).upper()), text)
    return (1, 999, text)


def _ordered_entries(rebuttals: list[dict[str, Any]]) -> list[dict[str, str]]:
    normalized = [
        normalize_rebuttal_entry(item)
        for item in rebuttals
        if isinstance(item, dict)
    ]
    normalized = [item for item in normalized if item["comment"]]
    indexed = list(enumerate(normalized))
    indexed.sort(key=lambda pair: (_reviewer_sort_key(pair[1]["reviewer"]), pair[0]))
    return [item for _idx, item in indexed]


def _set_style_font(
    style: Any,
    *,
    latin: str,
    east_asia: str,
    size_pt: float | None = None,
    bold: bool | None = None,
) -> None:
    try:
        style.font.name = latin
        if size_pt is not None:
            style.font.size = Pt(size_pt)
        if bold is not None:
            style.font.bold = bold
        rpr = style.element.get_or_add_rPr()
    except AttributeError:
        return
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    rfonts.set(qn("w:ascii"), latin)
    rfonts.set(qn("w:hAnsi"), latin)
    rfonts.set(qn("w:eastAsia"), east_asia)


def _configure_styles(doc: Any) -> None:
    for name, size, bold in (
        ("Normal", 10.5, None),
        ("Title", 18.0, True),
        ("Heading 1", 14.0, True),
        ("Heading 2", 12.5, True),
        ("Heading 3", 11.0, True),
    ):
        try:
            style = doc.styles[name]
        except KeyError:
            continue
        _set_style_font(
            style,
            latin="Times New Roman",
            east_asia="宋体" if name in {"Normal", "Title"} else "黑体",
            size_pt=size,
            bold=bold,
        )


def _shade_cell(cell: Any, fill: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shading = OxmlElement("w:shd")
    shading.set(qn("w:val"), "clear")
    shading.set(qn("w:color"), "auto")
    shading.set(qn("w:fill"), fill)
    tc_pr.append(shading)


def _add_paragraphs(doc: Any, text: str) -> None:
    for chunk in text.split("\n\n"):
        cleaned = chunk.strip()
        if cleaned:
            doc.add_paragraph(cleaned)


def build_response_letter_document(
    rebuttals: list[dict[str, Any]],
    *,
    manuscript_title: str = "",
    journal: str = "",
    date_text: str = "",
    include_table: bool = True,
) -> Any:
    """Build the response-letter ``Document`` object from rebuttal matrix rows."""
    entries = _ordered_entries(rebuttals)
    is_zh = any(
        _CJK_RE.search(item["comment"] + item["response"] + item["change_summary"])
        for item in entries
    )
    pending = _PENDING_ZH if is_zh else _PENDING_EN

    doc = Document()
    _configure_styles(doc)

    title_text = "Response to Reviewers（审稿意见回复信）" if is_zh else "Response to Reviewers"
    title_para = doc.add_paragraph(style="Title")
    title_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title_run = title_para.add_run(title_text)
    title_run.bold = True

    meta_lines: list[str] = []
    cleaned_title = _clean(manuscript_title)
    cleaned_journal = _clean(journal)
    if cleaned_title:
        meta_lines.append(
            f"稿件标题 / Manuscript: {cleaned_title}"
            if is_zh
            else f"Manuscript: {cleaned_title}"
        )
    if cleaned_journal:
        meta_lines.append(f"期刊 / Journal: {cleaned_journal}" if is_zh else f"Journal: {cleaned_journal}")
    meta_lines.append(
        f"日期 / Date: {_clean(date_text) or date.today().isoformat()}"
        if is_zh
        else f"Date: {_clean(date_text) or date.today().isoformat()}"
    )
    for line in meta_lines:
        meta_para = doc.add_paragraph(line)
        meta_para.alignment = WD_ALIGN_PARAGRAPH.CENTER

    if is_zh:
        intro = (
            "尊敬的编辑与各位审稿人：\n\n"
            "感谢您对本文稿的认真审阅与宝贵意见。我们已逐条研读全部审稿意见，并据此对稿件进行了相应修改。"
            "以下为逐条回复：审稿意见以原文摘录呈现，随后说明稿件中的具体修改位置与作者回复。"
        )
    else:
        intro = (
            "Dear Editor and Reviewers,\n\n"
            "We sincerely thank you for your careful reading of our manuscript and for your constructive "
            "comments and suggestions. We have addressed each comment point by point and revised the "
            "manuscript accordingly. Reviewer comments are quoted below, followed by the corresponding "
            "changes in the manuscript and our responses."
        )
    _add_paragraphs(doc, intro)

    if include_table and entries:
        doc.add_heading("Point-by-Point Response Table / 逐条审稿意见与修改位置对照表", level=2)
        headers = (
            ["序号", "审稿人", "级别", "审稿意见", "修改位置", "作者回复"]
            if is_zh
            else [
                "No.",
                "Reviewer",
                "Severity",
                "Reviewer Comment",
                "Manuscript Change",
                "Author Response",
            ]
        )
        table = doc.add_table(rows=1, cols=len(headers))
        try:
            table.style = "Table Grid"
        except (KeyError, ValueError):
            pass
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        header_cells = table.rows[0].cells
        for idx, label in enumerate(headers):
            cell = header_cells[idx]
            cell.text = ""
            run = cell.paragraphs[0].add_run(label)
            run.bold = True
            _shade_cell(cell, "D9E2F3")
        for idx, item in enumerate(entries, 1):
            row_cells = table.add_row().cells
            values = [
                str(idx),
                item["reviewer"],
                item["severity"],
                item["comment"],
                item["change_summary"] or "—",
                item["response"] or pending,
            ]
            for cell, value in zip(row_cells, values, strict=True):
                cell.text = ""
                cell.paragraphs[0].add_run(value)

    doc.add_heading("Detailed Point-by-Point Responses / 逐条详细回复", level=2)
    grouped: dict[str, list[dict[str, str]]] = {}
    for item in entries:
        grouped.setdefault(item["reviewer"], []).append(item)

    for reviewer in sorted(grouped, key=_reviewer_sort_key):
        doc.add_heading(f"Reviewer {reviewer}", level=3)
        for idx, item in enumerate(grouped[reviewer], 1):
            comment_para = doc.add_paragraph()
            comment_para.add_run(f"Comment {idx} ({item['severity']}): ").bold = True
            comment_para.add_run(item["comment"]).italic = True

            response_para = doc.add_paragraph()
            response_para.add_run("作者回复：" if is_zh else "Response: ").bold = True
            response_para.add_run(item["response"] or pending)

            if item["change_summary"]:
                change_para = doc.add_paragraph()
                change_para.add_run(
                    "稿件修改位置：" if is_zh else "Changes in the manuscript: "
                ).bold = True
                change_para.add_run(item["change_summary"])

    doc.add_paragraph()
    doc.add_paragraph("此致" if is_zh else "Sincerely,")
    doc.add_paragraph("全体作者" if is_zh else "The Authors")
    return doc


def export_response_letter_docx(
    rebuttals: list[dict[str, Any]],
    out_path: str | Path,
    *,
    manuscript_title: str = "",
    journal: str = "",
    date_text: str = "",
) -> str:
    """Write a ``Response_Letter.docx`` from *rebuttals* and return its absolute path."""
    doc = build_response_letter_document(
        rebuttals,
        manuscript_title=manuscript_title,
        journal=journal,
        date_text=date_text,
    )
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(dest))
    return str(dest.resolve())
