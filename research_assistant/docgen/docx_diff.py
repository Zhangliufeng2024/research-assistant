"""Structured diffing and highlighted revision export for Word (.docx) files."""

from __future__ import annotations

import difflib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from docx import Document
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
