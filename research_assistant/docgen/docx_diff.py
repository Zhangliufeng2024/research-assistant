"""Structured diffing and highlighted revision export for Word (.docx) files."""

from __future__ import annotations

import copy
import difflib
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import RGBColor

_COLOR_DELETE = RGBColor(0xB9, 0x1C, 0x1C)
_COLOR_INSERT = RGBColor(0x15, 0x80, 0x3D)


@dataclass(frozen=True)
class ParagraphHunk:
    """A contiguous diff hunk across document paragraphs."""

    op: str  # "equal" | "insert" | "delete" | "replace"
    old_start: int
    old_end: int
    new_start: int
    new_end: int
    old_texts: list[str]
    new_texts: list[str]


@dataclass(frozen=True)
class TableCellDiff:
    """A single changed cell inside a replaced table."""

    row: int
    col: int
    old_text: str
    new_text: str


@dataclass(frozen=True)
class TableHunk:
    """A diff hunk for one table (or aligned pair of tables)."""

    op: str  # "equal" | "insert" | "delete" | "replace"
    old_index: int | None
    new_index: int | None
    old_rows: list[list[str]]
    new_rows: list[list[str]]
    cell_diffs: list[TableCellDiff] = field(default_factory=list)


@dataclass
class DocxDiffResult:
    """Complete structured diff between two ``.docx`` files."""

    old_path: str
    new_path: str
    paragraph_hunks: list[ParagraphHunk]
    table_hunks: list[TableHunk]
    markdown_summary: str
    highlighted_docx_path: str | None = None

    @property
    def has_changes(self) -> bool:
        """True when any paragraph or table differs between old and new."""
        return any(h.op != "equal" for h in self.paragraph_hunks) or any(
            h.op != "equal" for h in self.table_hunks
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize diff result to a JSON-friendly dictionary."""
        return {
            "old_path": self.old_path,
            "new_path": self.new_path,
            "has_changes": self.has_changes,
            "paragraph_hunks": [asdict(h) for h in self.paragraph_hunks],
            "table_hunks": [asdict(h) for h in self.table_hunks],
            "markdown_summary": self.markdown_summary,
            "highlighted_docx_path": self.highlighted_docx_path,
        }


def _extract_tables(doc: Any) -> list[list[list[str]]]:
    tables: list[list[list[str]]] = []
    for tbl in doc.tables:
        rows: list[list[str]] = []
        for row in tbl.rows:
            rows.append([cell.text.strip() for cell in row.cells])
        tables.append(rows)
    return tables


def _compute_cell_diffs(
    old_rows: list[list[str]],
    new_rows: list[list[str]],
) -> list[TableCellDiff]:
    diffs: list[TableCellDiff] = []
    max_r = max(len(old_rows), len(new_rows))
    for r in range(max_r):
        o_row = old_rows[r] if r < len(old_rows) else []
        n_row = new_rows[r] if r < len(new_rows) else []
        max_c = max(len(o_row), len(n_row))
        for c in range(max_c):
            o_val = o_row[c] if c < len(o_row) else ""
            n_val = n_row[c] if c < len(n_row) else ""
            if o_val != n_val:
                diffs.append(TableCellDiff(row=r, col=c, old_text=o_val, new_text=n_val))
    return diffs


def _diff_tables(
    old_tables: list[list[list[str]]],
    new_tables: list[list[list[str]]],
) -> list[TableHunk]:
    old_sigs = [tuple(tuple(r) for r in t) for t in old_tables]
    new_sigs = [tuple(tuple(r) for r in t) for t in new_tables]
    sm = difflib.SequenceMatcher(None, old_sigs, new_sigs)
    hunks: list[TableHunk] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                hunks.append(TableHunk(
                    op="equal",
                    old_index=i1 + offset,
                    new_index=j1 + offset,
                    old_rows=old_tables[i1 + offset],
                    new_rows=new_tables[j1 + offset],
                ))
        elif tag == "delete":
            for oi in range(i1, i2):
                hunks.append(TableHunk(
                    op="delete",
                    old_index=oi,
                    new_index=None,
                    old_rows=old_tables[oi],
                    new_rows=[],
                ))
        elif tag == "insert":
            for nj in range(j1, j2):
                hunks.append(TableHunk(
                    op="insert",
                    old_index=None,
                    new_index=nj,
                    old_rows=[],
                    new_rows=new_tables[nj],
                ))
        else:  # replace
            pairs = min(i2 - i1, j2 - j1)
            for k in range(pairs):
                oi, nj = i1 + k, j1 + k
                hunks.append(TableHunk(
                    op="replace",
                    old_index=oi,
                    new_index=nj,
                    old_rows=old_tables[oi],
                    new_rows=new_tables[nj],
                    cell_diffs=_compute_cell_diffs(old_tables[oi], new_tables[nj]),
                ))
            for oi in range(i1 + pairs, i2):
                hunks.append(TableHunk(
                    op="delete",
                    old_index=oi,
                    new_index=None,
                    old_rows=old_tables[oi],
                    new_rows=[],
                ))
            for nj in range(j1 + pairs, j2):
                hunks.append(TableHunk(
                    op="insert",
                    old_index=None,
                    new_index=nj,
                    old_rows=[],
                    new_rows=new_tables[nj],
                ))
    return hunks


def _build_markdown_summary(
    old_path: str,
    new_path: str,
    para_hunks: list[ParagraphHunk],
    table_hunks: list[TableHunk],
) -> str:
    lines: list[str] = [
        "# DOCX Diff Summary",
        f"- Old: `{old_path}`",
        f"- New: `{new_path}`",
        "",
        "## Paragraphs",
    ]
    changed_paras = [h for h in para_hunks if h.op != "equal"]
    if not changed_paras:
        lines.append("No paragraph changes.")
    else:
        for h in changed_paras:
            lines.append(f"### {h.op.upper()} (old {h.old_start}:{h.old_end} -> new {h.new_start}:{h.new_end})")
            for t in h.old_texts:
                lines.append(f"- `-` {t}")
            for t in h.new_texts:
                lines.append(f"- `+` {t}")
    lines.append("")
    lines.append("## Tables")
    changed_tables = [h for h in table_hunks if h.op != "equal"]
    if not changed_tables:
        lines.append("No table changes.")
    else:
        for th in changed_tables:
            lines.append(f"### Table {th.op.upper()} (old={th.old_index}, new={th.new_index})")
            for cd in th.cell_diffs:
                lines.append(f"- ({cd.row}, {cd.col}): `{cd.old_text}` -> `{cd.new_text}`")
    return "\n".join(lines)


def _export_highlighted_docx(
    output_path: Path,
    para_hunks: list[ParagraphHunk],
    table_hunks: list[TableHunk],
) -> str:
    doc = Document()
    doc.add_heading("Document Revision Diff", level=1)

    for h in para_hunks:
        if h.op == "equal":
            for txt in h.new_texts:
                doc.add_paragraph(txt)
        elif h.op == "delete":
            for txt in h.old_texts:
                p = doc.add_paragraph()
                r = p.add_run(txt)
                r.font.strike = True
                r.font.color.rgb = _COLOR_DELETE
        elif h.op == "insert":
            for txt in h.new_texts:
                p = doc.add_paragraph()
                r = p.add_run(txt)
                r.underline = True
                r.font.color.rgb = _COLOR_INSERT
        else:  # replace
            for txt in h.old_texts:
                p = doc.add_paragraph()
                r = p.add_run(txt)
                r.font.strike = True
                r.font.color.rgb = _COLOR_DELETE
            for txt in h.new_texts:
                p = doc.add_paragraph()
                r = p.add_run(txt)
                r.underline = True
                r.font.color.rgb = _COLOR_INSERT

    changed_tables = [h for h in table_hunks if h.op != "equal"]
    if changed_tables:
        doc.add_heading("Table Changes", level=2)
        for th in changed_tables:
            doc.add_paragraph(f"Table {th.op} (old={th.old_index}, new={th.new_index})")
            for cd in th.cell_diffs:
                p = doc.add_paragraph()
                r_loc = p.add_run(f"Cell ({cd.row}, {cd.col}): ")
                r_loc.bold = True
                r_old = p.add_run(cd.old_text)
                r_old.font.strike = True
                r_old.font.color.rgb = _COLOR_DELETE
                p.add_run(" -> ")
                r_new = p.add_run(cd.new_text)
                r_new.underline = True
                r_new.font.color.rgb = _COLOR_INSERT

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_path))
    return str(output_path.resolve())


def diff_docx(
    old_path: str | Path,
    new_path: str | Path,
    *,
    output_docx_path: str | Path | None = None,
) -> DocxDiffResult:
    """Compare two ``.docx`` files at paragraph and table granularity.

    Args:
        old_path: Path to the baseline ``.docx`` document.
        new_path: Path to the revised ``.docx`` document.
        output_docx_path: Optional path to write a highlighted revision ``.docx``
            (deletions in red strikethrough, insertions in green underline).

    Returns:
        A :class:`DocxDiffResult` containing paragraph hunks, table hunks,
        a Markdown summary, and optional highlighted ``.docx`` path.
    """
    old_doc = Document(str(old_path))
    new_doc = Document(str(new_path))

    old_paras = [p.text for p in old_doc.paragraphs]
    new_paras = [p.text for p in new_doc.paragraphs]
    sm = difflib.SequenceMatcher(None, old_paras, new_paras)
    para_hunks = [
        ParagraphHunk(
            op=tag,
            old_start=i1,
            old_end=i2,
            new_start=j1,
            new_end=j2,
            old_texts=old_paras[i1:i2],
            new_texts=new_paras[j1:j2],
        )
        for tag, i1, i2, j1, j2 in sm.get_opcodes()
    ]

    old_tables = _extract_tables(old_doc)
    new_tables = _extract_tables(new_doc)
    table_hunks = _diff_tables(old_tables, new_tables)

    summary = _build_markdown_summary(
        str(old_path), str(new_path), para_hunks, table_hunks
    )
    highlighted_path: str | None = None
    if output_docx_path is not None:
        highlighted_path = _export_highlighted_docx(
            Path(output_docx_path), para_hunks, table_hunks
        )

    return DocxDiffResult(
        old_path=str(old_path),
        new_path=str(new_path),
        paragraph_hunks=para_hunks,
        table_hunks=table_hunks,
        markdown_summary=summary,
        highlighted_docx_path=highlighted_path,
    )


_TOKEN_RE = re.compile(
    r"[\u4e00-\u9fff]|[A-Za-z0-9_]+(?:[-'][A-Za-z0-9_]+)*|\s+|[^\w\s]"
)
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_M_OMATH = "{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath"
_M_OMATH_PARA = "{http://schemas.openxmlformats.org/officeDocument/2006/math}oMathPara"


class _RevisionIdGen:
    """Monotonic revision ID generator avoiding collisions with existing IDs."""

    def __init__(self, doc: Any) -> None:
        max_id = 0
        w_id = qn("w:id")
        for el in doc.element.body.iter():
            raw = el.get(w_id)
            if raw is not None:
                try:
                    max_id = max(max_id, int(raw))
                except ValueError:
                    pass
        self._next = max_id + 1

    def next_id(self) -> str:
        val = str(self._next)
        self._next += 1
        return val


def _make_run(
    text: str,
    *,
    deleted: bool = False,
    rpr_template: Any = None,
) -> Any:
    r = OxmlElement("w:r")
    if rpr_template is not None:
        r.append(copy.deepcopy(rpr_template))
    t = OxmlElement("w:delText" if deleted else "w:t")
    if text != text.strip() or "\n" in text or "\t" in text:
        t.set(_XML_SPACE, "preserve")
    t.text = text
    r.append(t)
    return r


def _make_rev_node(
    tag: str,
    text: str,
    *,
    rev_id: str,
    author: str,
    date_iso: str,
    rpr_template: Any = None,
) -> Any:
    el = OxmlElement(tag)
    el.set(qn("w:id"), rev_id)
    el.set(qn("w:author"), author)
    el.set(qn("w:date"), date_iso)
    el.append(_make_run(text, deleted=(tag == "w:del"), rpr_template=rpr_template))
    return el


def _run_has_media_or_math(r_el: Any) -> bool:
    w_drawing = qn("w:drawing")
    w_pict = qn("w:pict")
    w_obj = qn("w:object")
    for child in r_el:
        if child.tag in (w_drawing, w_pict, w_obj, _M_OMATH, _M_OMATH_PARA):
            return True
    return False


def _first_text_rpr(p_el: Any) -> Any:
    w_r = qn("w:r")
    w_rpr = qn("w:rPr")
    for child in p_el:
        if child.tag == w_r and not _run_has_media_or_math(child):
            rpr = child.find(w_rpr)
            if rpr is not None:
                return rpr
    return None


def _apply_inline_tracked_diff(
    p_el: Any,
    old_text: str,
    new_text: str,
    *,
    id_gen: _RevisionIdGen,
    author: str,
    date_iso: str,
) -> None:
    """Rewrite a paragraph's text runs in-place using ``w:ins`` / ``w:del``."""
    rpr_template = _first_text_rpr(p_el)
    w_ppr = qn("w:pPr")
    w_r = qn("w:r")

    preserved_special: list[Any] = []
    for child in list(p_el):
        if child.tag == w_ppr:
            continue
        if child.tag in (_M_OMATH, _M_OMATH_PARA) or (
            child.tag == w_r and _run_has_media_or_math(child)
        ):
            preserved_special.append(child)
        p_el.remove(child)

    old_tokens = _TOKEN_RE.findall(old_text)
    new_tokens = _TOKEN_RE.findall(new_text)
    sm = difflib.SequenceMatcher(None, old_tokens, new_tokens)

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            seg = "".join(old_tokens[i1:i2])
            if seg:
                p_el.append(_make_run(seg, rpr_template=rpr_template))
        elif tag == "delete":
            seg = "".join(old_tokens[i1:i2])
            if seg:
                p_el.append(
                    _make_rev_node(
                        "w:del",
                        seg,
                        rev_id=id_gen.next_id(),
                        author=author,
                        date_iso=date_iso,
                        rpr_template=rpr_template,
                    )
                )
        elif tag == "insert":
            seg = "".join(new_tokens[j1:j2])
            if seg:
                p_el.append(
                    _make_rev_node(
                        "w:ins",
                        seg,
                        rev_id=id_gen.next_id(),
                        author=author,
                        date_iso=date_iso,
                        rpr_template=rpr_template,
                    )
                )
        else:  # replace
            del_seg = "".join(old_tokens[i1:i2])
            ins_seg = "".join(new_tokens[j1:j2])
            if del_seg:
                p_el.append(
                    _make_rev_node(
                        "w:del",
                        del_seg,
                        rev_id=id_gen.next_id(),
                        author=author,
                        date_iso=date_iso,
                        rpr_template=rpr_template,
                    )
                )
            if ins_seg:
                p_el.append(
                    _make_rev_node(
                        "w:ins",
                        ins_seg,
                        rev_id=id_gen.next_id(),
                        author=author,
                        date_iso=date_iso,
                        rpr_template=rpr_template,
                    )
                )

    for special in preserved_special:
        p_el.append(special)


def _mark_paragraph_deleted(
    p_el: Any,
    text: str,
    *,
    id_gen: _RevisionIdGen,
    author: str,
    date_iso: str,
) -> None:
    """Convert an existing paragraph into a tracked deletion."""
    _apply_inline_tracked_diff(
        p_el, text, "", id_gen=id_gen, author=author, date_iso=date_iso,
    )
    w_ppr = qn("w:pPr")
    w_rpr = qn("w:rPr")
    ppr = p_el.find(w_ppr)
    if ppr is None:
        ppr = OxmlElement("w:pPr")
        p_el.insert(0, ppr)
    rpr = ppr.find(w_rpr)
    if rpr is None:
        rpr = OxmlElement("w:rPr")
        ppr.append(rpr)
    del_mark = OxmlElement("w:del")
    del_mark.set(qn("w:id"), id_gen.next_id())
    del_mark.set(qn("w:author"), author)
    del_mark.set(qn("w:date"), date_iso)
    rpr.append(del_mark)


def _build_inserted_paragraph(
    new_p: Any,
    *,
    id_gen: _RevisionIdGen,
    author: str,
    date_iso: str,
) -> Any:
    """Create a new ``w:p`` element with its content wrapped in ``w:ins``."""
    p_el = OxmlElement("w:p")
    w_ppr = qn("w:pPr")
    src_ppr = new_p._p.find(w_ppr)
    if src_ppr is not None:
        p_el.append(copy.deepcopy(src_ppr))
    text = new_p.text
    if text:
        p_el.append(
            _make_rev_node(
                "w:ins",
                text,
                rev_id=id_gen.next_id(),
                author=author,
                date_iso=date_iso,
                rpr_template=_first_text_rpr(new_p._p),
            )
        )
    return p_el


def _insert_paragraph_before(body: Any, new_p_el: Any, anchor_el: Any | None) -> None:
    if anchor_el is not None:
        anchor_el.addprevious(new_p_el)
        return
    sect_pr = body.find(qn("w:sectPr"))
    if sect_pr is not None:
        sect_pr.addprevious(new_p_el)
    else:
        body.append(new_p_el)


def export_tracked_changes_docx(
    old_path: str | Path,
    new_path: str | Path,
    out_path: str | Path,
    author: str = "Research Assistant",
    date_iso: str | None = None,
) -> str:
    """Export a ``.docx`` with native OOXML Track Changes (``w:ins`` / ``w:del``).

    Starts from ``old_path`` so original styles, tables, OMML equations,
    images, headers, and footers are preserved, and marks paragraph and
    aligned table-cell edits with standard Word revision elements.

    Args:
        old_path: Path to the baseline ``.docx`` document.
        new_path: Path to the revised ``.docx`` document.
        out_path: Destination path for the tracked-changes ``.docx``.
        author: Revision author attributed in ``w:author``.
        date_iso: Optional ISO-8601 UTC timestamp for ``w:date``; defaults to now.

    Returns:
        Absolute path to the saved ``.docx`` file.
    """
    old_doc = Document(str(old_path))
    new_doc = Document(str(new_path))

    rev_date = date_iso or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    id_gen = _RevisionIdGen(old_doc)

    settings_el = old_doc.settings.element
    if settings_el.find(qn("w:trackRevisions")) is None:
        settings_el.append(OxmlElement("w:trackRevisions"))

    old_paras = list(old_doc.paragraphs)
    new_paras = list(new_doc.paragraphs)
    old_texts = [p.text for p in old_paras]
    new_texts = [p.text for p in new_paras]

    sm = difflib.SequenceMatcher(None, old_texts, new_texts)
    body = old_doc.element.body

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if tag == "delete":
            for oi in range(i1, i2):
                _mark_paragraph_deleted(
                    old_paras[oi]._p,
                    old_texts[oi],
                    id_gen=id_gen,
                    author=author,
                    date_iso=rev_date,
                )
        elif tag == "insert":
            anchor = old_paras[i1]._p if i1 < len(old_paras) else None
            for nj in range(j1, j2):
                ins_p = _build_inserted_paragraph(
                    new_paras[nj], id_gen=id_gen, author=author, date_iso=rev_date,
                )
                _insert_paragraph_before(body, ins_p, anchor)
        else:  # replace
            pairs = min(i2 - i1, j2 - j1)
            for k in range(pairs):
                oi, nj = i1 + k, j1 + k
                if old_texts[oi] != new_texts[nj]:
                    _apply_inline_tracked_diff(
                        old_paras[oi]._p,
                        old_texts[oi],
                        new_texts[nj],
                        id_gen=id_gen,
                        author=author,
                        date_iso=rev_date,
                    )
            for oi in range(i1 + pairs, i2):
                _mark_paragraph_deleted(
                    old_paras[oi]._p,
                    old_texts[oi],
                    id_gen=id_gen,
                    author=author,
                    date_iso=rev_date,
                )
            if j2 - j1 > pairs:
                anchor = old_paras[i2]._p if i2 < len(old_paras) else None
                for nj in range(j1 + pairs, j2):
                    ins_p = _build_inserted_paragraph(
                        new_paras[nj], id_gen=id_gen, author=author, date_iso=rev_date,
                    )
                    _insert_paragraph_before(body, ins_p, anchor)

    old_tables = _extract_tables(old_doc)
    new_tables = _extract_tables(new_doc)
    for th in _diff_tables(old_tables, new_tables):
        if th.op == "replace" and th.old_index is not None and th.cell_diffs:
            tbl = old_doc.tables[th.old_index]
            for cd in th.cell_diffs:
                if cd.row < len(tbl.rows) and cd.col < len(tbl.rows[cd.row].cells):
                    cell = tbl.rows[cd.row].cells[cd.col]
                    if cell.paragraphs:
                        _apply_inline_tracked_diff(
                            cell.paragraphs[0]._p,
                            cd.old_text,
                            cd.new_text,
                            id_gen=id_gen,
                            author=author,
                            date_iso=rev_date,
                        )

    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    old_doc.save(str(dest))
    return str(dest.resolve())
