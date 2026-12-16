"""Structured diffing and highlighted revision export for Word (.docx) files."""

from __future__ import annotations

import copy
import difflib
import io
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE as RT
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
    r"[\u4e00-\u9fff]|[A-Za-z0-9_]+(?:[-'][A-Za-z0-9_]+)*|\s+|\S"
)
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
_M_OMATH = "{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath"
_M_OMATH_PARA = "{http://schemas.openxmlformats.org/officeDocument/2006/math}oMathPara"
_SPECIAL_RUN_CHILD_TAGS: frozenset[str] = frozenset({
    qn("w:drawing"),
    qn("w:pict"),
    qn("w:object"),
    qn("w:commentReference"),
    qn("w:footnoteReference"),
    qn("w:endnoteReference"),
    qn("w:fldChar"),
    qn("w:instrText"),
    _M_OMATH,
    _M_OMATH_PARA,
})
_REL_ATTRS: tuple[str, ...] = (qn("r:embed"), qn("r:link"), qn("r:id"))
_RANGE_MARKER_TAGS: frozenset[str] = frozenset({
    qn("w:bookmarkStart"),
    qn("w:bookmarkEnd"),
    qn("w:commentRangeStart"),
    qn("w:commentRangeEnd"),
})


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


@dataclass
class _RevCtx:
    """Shared revision metadata and relationship cache for tracked-change export."""

    id_gen: _RevisionIdGen
    author: str
    date_iso: str
    src_part: Any = None
    dst_part: Any = None
    rid_map: dict[str, str] = field(default_factory=dict)

    def rev_wrapper(self, tag: str) -> Any:
        return _make_rev_wrapper(
            tag, rev_id=self.id_gen.next_id(), author=self.author, date_iso=self.date_iso,
        )

    def rev_node(self, tag: str, text: str, *, rpr_template: Any = None) -> Any:
        return _make_rev_node(
            tag,
            text,
            rev_id=self.id_gen.next_id(),
            author=self.author,
            date_iso=self.date_iso,
            rpr_template=rpr_template,
        )


def _set_rev_attrs(el: Any, *, rev_id: str, author: str, date_iso: str) -> Any:
    el.set(qn("w:id"), rev_id)
    el.set(qn("w:author"), author)
    el.set(qn("w:date"), date_iso)
    return el


def _make_rev_wrapper(tag: str, *, rev_id: str, author: str, date_iso: str) -> Any:
    return _set_rev_attrs(OxmlElement(tag), rev_id=rev_id, author=author, date_iso=date_iso)


def _make_rev_node(
    tag: str,
    text: str,
    *,
    rev_id: str,
    author: str,
    date_iso: str,
    rpr_template: Any = None,
) -> Any:
    el = _make_rev_wrapper(tag, rev_id=rev_id, author=author, date_iso=date_iso)
    el.append(_make_run(text, deleted=(tag == "w:del"), rpr_template=rpr_template))
    return el


def _run_has_media_or_math(r_el: Any) -> bool:
    return any(child.tag in _SPECIAL_RUN_CHILD_TAGS for child in r_el)


def _first_text_rpr(p_el: Any) -> Any:
    w_r, w_rpr = qn("w:r"), qn("w:rPr")
    for child in p_el:
        if child.tag == w_r and not _run_has_media_or_math(child):
            rpr = child.find(w_rpr)
            if rpr is not None:
                return rpr
    return None


def _remap_relationships(
    el: Any,
    src_part: Any | None,
    dst_part: Any | None,
    *,
    rid_map: dict[str, str] | None = None,
) -> None:
    """Copy referenced images/external links from *src_part* into *dst_part*."""
    if src_part is None or dst_part is None or src_part is dst_part:
        return
    cache = rid_map if rid_map is not None else {}
    for node in el.iter():
        for attr in _REL_ATTRS:
            old_rid = node.get(attr)
            if not old_rid:
                continue
            if old_rid in cache:
                node.set(attr, cache[old_rid])
                continue
            rel = src_part.rels.get(old_rid)
            if rel is None:
                continue
            if rel.is_external:
                new_rid = dst_part.relate_to(rel.target_ref, rel.reltype, is_external=True)
            elif rel.reltype == RT.IMAGE:
                new_rid, _ = dst_part.get_or_add_image(io.BytesIO(rel.target_part.blob))
            else:
                new_rid = dst_part.relate_to(rel.target_part, rel.reltype)
            cache[old_rid] = new_rid
            node.set(attr, new_rid)


def _convert_run_to_deleted(r_el: Any) -> Any:
    """Convert ``w:t`` / ``w:instrText`` inside *r_el* into deleted equivalents."""
    w_t, w_instr = qn("w:t"), qn("w:instrText")
    for child in list(r_el):
        if child.tag in (w_t, w_instr):
            repl = OxmlElement("w:delText" if child.tag == w_t else "w:delInstrText")
            for k, v in child.attrib.items():
                repl.set(k, v)
            repl.text = child.text
            r_el.replace(child, repl)
    return r_el


def _ensure_prop_rev(
    parent_el: Any, prop_tag: str, rev_tag: str, ctx: _RevCtx, *, inside_rpr: bool = False,
) -> None:
    """Add a ``w:ins`` / ``w:del`` marker to ``w:pPr/w:rPr`` or ``w:trPr``."""
    prop = parent_el.find(qn(prop_tag))
    if prop is None:
        prop = OxmlElement(prop_tag)
        parent_el.insert(0, prop)
    target = prop
    if inside_rpr:
        w_rpr = qn("w:rPr")
        target = prop.find(w_rpr)
        if target is None:
            target = OxmlElement("w:rPr")
            prop.append(target)
    if target.find(qn(rev_tag)) is None:
        target.append(ctx.rev_wrapper(rev_tag))


def _wrap_children_tracked(
    parent_el: Any, rev_tag: str, children: list[Any], ctx: _RevCtx, *, recurse: bool = True,
) -> bool:
    """Wrap *children* into ``w:ins`` or ``w:del`` inside *parent_el*."""
    w_r, w_ins, w_del = qn("w:r"), qn("w:ins"), qn("w:del")
    w_hyperlink, w_fld_simple = qn("w:hyperlink"), qn("w:fldSimple")
    is_del = rev_tag == "w:del"
    pending: Any | None = None
    had_content = False

    def _flush() -> None:
        nonlocal pending
        if pending is not None:
            parent_el.append(pending)
            pending = None

    def _ensure() -> Any:
        nonlocal pending
        if pending is None:
            pending = ctx.rev_wrapper(rev_tag)
        return pending

    for child in children:
        if child.tag == w_r:
            if is_del:
                _convert_run_to_deleted(child)
            _ensure().append(child)
            had_content = True
        elif child.tag in (_M_OMATH, _M_OMATH_PARA):
            _ensure().append(child)
            had_content = True
        elif recurse and child.tag in (w_hyperlink, w_fld_simple):
            _flush()
            sub_children = list(child)
            for sc in sub_children:
                child.remove(sc)
            _wrap_children_tracked(child, rev_tag, sub_children, ctx, recurse=False)
            parent_el.append(child)
            had_content = True
        elif is_del and child.tag == w_ins:
            for sub in list(child):
                if sub.tag == w_r:
                    _convert_run_to_deleted(sub)
                    _ensure().append(sub)
                    had_content = True
                elif sub.tag in (_M_OMATH, _M_OMATH_PARA):
                    _ensure().append(sub)
                    had_content = True
        elif child.tag in (w_ins, w_del):
            _flush()
            parent_el.append(child)
            had_content = True
        else:
            _flush()
            parent_el.append(child)
    _flush()
    return had_content


def _apply_inline_tracked_diff(
    p_el: Any, old_text: str, new_text: str, ctx: _RevCtx,
) -> None:
    """Rewrite a paragraph's text runs in-place using ``w:ins`` / ``w:del``."""
    fallback_rpr = _first_text_rpr(p_el)
    w_ppr, w_r, w_rpr, w_hyperlink = qn("w:pPr"), qn("w:r"), qn("w:rPr"), qn("w:hyperlink")

    max_len = len(old_text)
    char_rprs: list[Any] = []
    anchors_at: dict[int, list[Any]] = {}
    span_nodes: dict[int, tuple[int, Any]] = {}
    cursor = 0

    for child in list(p_el):
        if child.tag == w_ppr:
            continue
        if child.tag == w_r and not _run_has_media_or_math(child):
            txt = child.text or ""
            char_rprs.extend([child.find(w_rpr)] * len(txt))
            cursor += len(txt)
        elif child.tag in (w_hyperlink, w_r):
            node_txt = child.text or ""
            start_pos, end_pos = min(cursor, max_len), min(cursor + len(node_txt), max_len)
            if end_pos > start_pos:
                span_nodes[start_pos] = (end_pos, child)
            else:
                anchors_at.setdefault(start_pos, []).append(child)
            rpr = None if child.tag == w_hyperlink else child.find(w_rpr)
            char_rprs.extend([rpr] * len(node_txt))
            cursor += len(node_txt)
        else:
            anchors_at.setdefault(min(cursor, max_len), []).append(child)
        p_el.remove(child)

    old_tokens = _TOKEN_RE.findall(old_text)
    new_tokens = _TOKEN_RE.findall(new_text)
    old_offsets = [0]
    for tok in old_tokens:
        old_offsets.append(old_offsets[-1] + len(tok))

    sm = difflib.SequenceMatcher(None, old_tokens, new_tokens)
    flushed_positions: set[int] = set()

    def _flush_anchors(pos: int) -> None:
        if pos not in flushed_positions:
            flushed_positions.add(pos)
            for node in anchors_at.get(pos, ()):
                p_el.append(node)

    def _ins_rpr_at(pos: int) -> Any:
        if pos > 0 and pos - 1 < len(char_rprs) and char_rprs[pos - 1] is not None:
            return char_rprs[pos - 1]
        if pos < len(char_rprs) and char_rprs[pos] is not None:
            return char_rprs[pos]
        return fallback_rpr

    def _emit_old_span(seg_start: int, seg_end: int, *, deleted: bool) -> None:
        pos = seg_start
        while pos < seg_end:
            _flush_anchors(pos)
            span_entry = span_nodes.get(pos)
            if span_entry is not None and span_entry[0] <= seg_end:
                end_pos, node = span_entry
                if deleted:
                    _wrap_children_tracked(p_el, "w:del", [node], ctx)
                else:
                    p_el.append(node)
                pos = end_pos
                continue

            rpr = char_rprs[pos] if pos < len(char_rprs) else fallback_rpr
            next_pos = pos + 1
            while next_pos < seg_end:
                if next_pos in anchors_at:
                    break
                nxt_span = span_nodes.get(next_pos)
                if nxt_span is not None and nxt_span[0] <= seg_end:
                    break
                nxt_rpr = char_rprs[next_pos] if next_pos < len(char_rprs) else fallback_rpr
                if nxt_rpr is not rpr:
                    break
                next_pos += 1
            chunk = old_text[pos:next_pos]
            p_el.append(
                ctx.rev_node("w:del", chunk, rpr_template=rpr)
                if deleted
                else _make_run(chunk, rpr_template=rpr)
            )
            pos = next_pos

    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            _emit_old_span(old_offsets[i1], old_offsets[i2], deleted=False)
        elif tag == "delete":
            _emit_old_span(old_offsets[i1], old_offsets[i2], deleted=True)
        elif tag == "insert":
            pos = old_offsets[i1]
            _flush_anchors(pos)
            seg = "".join(new_tokens[j1:j2])
            if seg:
                p_el.append(ctx.rev_node("w:ins", seg, rpr_template=_ins_rpr_at(pos)))
        else:  # replace
            start_off, end_off = old_offsets[i1], old_offsets[i2]
            _emit_old_span(start_off, end_off, deleted=True)
            ins_seg = "".join(new_tokens[j1:j2])
            if ins_seg:
                p_el.append(ctx.rev_node("w:ins", ins_seg, rpr_template=_ins_rpr_at(start_off)))

    for pos in sorted(anchors_at):
        _flush_anchors(pos)


def _mark_paragraph_deleted(p_el: Any, text: str, ctx: _RevCtx) -> None:
    """Convert an existing paragraph (including OMML & media) into a tracked deletion."""
    w_ppr = qn("w:pPr")
    children = [c for c in list(p_el) if c.tag != w_ppr]
    for c in children:
        p_el.remove(c)
    had_content = _wrap_children_tracked(p_el, "w:del", children, ctx)
    if not had_content and text:
        p_el.append(ctx.rev_node("w:del", text))
    _ensure_prop_rev(p_el, "w:pPr", "w:del", ctx, inside_rpr=True)


def _wrap_paragraph_el_inserted(p_el: Any, ctx: _RevCtx) -> None:
    """Wrap all runs, OMML, media, and containers in *p_el* inside ``w:ins``."""
    _ensure_prop_rev(p_el, "w:pPr", "w:ins", ctx, inside_rpr=True)
    w_ppr = qn("w:pPr")
    children = [c for c in list(p_el) if c.tag != w_ppr]
    for c in children:
        p_el.remove(c)
    _wrap_children_tracked(p_el, "w:ins", children, ctx)


def _build_inserted_paragraph(new_p: Any, ctx: _RevCtx) -> Any:
    """Create a deep-copied ``w:p`` element with all content wrapped in ``w:ins``."""
    p_el = copy.deepcopy(new_p._p)
    _remap_relationships(p_el, ctx.src_part, ctx.dst_part, rid_map=ctx.rid_map)
    _wrap_paragraph_el_inserted(p_el, ctx)
    return p_el


def _mark_row_deleted(tr_el: Any, ctx: _RevCtx) -> None:
    """Mark a table row and all its cell paragraphs as deleted."""
    _ensure_prop_rev(tr_el, "w:trPr", "w:del", ctx)
    for p_el in tr_el.iter(qn("w:p")):
        _mark_paragraph_deleted(p_el, "", ctx)


def _wrap_row_inserted(tr_el: Any, ctx: _RevCtx) -> Any:
    """Clone a table row and mark the row and all cell paragraphs as inserted."""
    cloned_tr = copy.deepcopy(tr_el)
    _remap_relationships(cloned_tr, ctx.src_part, ctx.dst_part, rid_map=ctx.rid_map)
    _ensure_prop_rev(cloned_tr, "w:trPr", "w:ins", ctx)
    for p_el in cloned_tr.iter(qn("w:p")):
        _wrap_paragraph_el_inserted(p_el, ctx)
    return cloned_tr


def _wrap_table_inserted(tbl_el: Any, ctx: _RevCtx) -> Any:
    """Clone a table and mark all rows and cell paragraphs as inserted."""
    cloned_tbl = copy.deepcopy(tbl_el)
    _remap_relationships(cloned_tbl, ctx.src_part, ctx.dst_part, rid_map=ctx.rid_map)
    for tr_el in cloned_tbl.findall(qn("w:tr")):
        _ensure_prop_rev(tr_el, "w:trPr", "w:ins", ctx)
    for p_el in cloned_tbl.iter(qn("w:p")):
        _wrap_paragraph_el_inserted(p_el, ctx)
    return cloned_tbl


def _diff_paragraph_sequences(
    old_paras: list[Any], new_paras: list[Any], *, insert_before_fn: Any, ctx: _RevCtx,
) -> dict[int, Any]:
    """Align *old_paras* against *new_paras* and apply tracked changes in-place."""
    old_texts = [p.text for p in old_paras]
    new_texts = [p.text for p in new_paras]
    new_to_old: dict[int, Any] = {}
    if old_texts == new_texts:
        for op, np in zip(old_paras, new_paras, strict=True):
            new_to_old[id(np._p)] = op._p
        return new_to_old

    def _insert_range(j_start: int, j_end: int, anchor: Any | None) -> None:
        for nj in range(j_start, j_end):
            ins_p = _build_inserted_paragraph(new_paras[nj], ctx)
            insert_before_fn(ins_p, anchor)
            new_to_old[id(new_paras[nj]._p)] = ins_p

    sm = difflib.SequenceMatcher(None, old_texts, new_texts)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for off in range(i2 - i1):
                new_to_old[id(new_paras[j1 + off]._p)] = old_paras[i1 + off]._p
        elif tag == "delete":
            for oi in range(i1, i2):
                _mark_paragraph_deleted(old_paras[oi]._p, old_texts[oi], ctx)
        elif tag == "insert":
            _insert_range(j1, j2, old_paras[i1]._p if i1 < len(old_paras) else None)
        else:  # replace
            pairs = min(i2 - i1, j2 - j1)
            for k in range(pairs):
                oi, nj = i1 + k, j1 + k
                new_to_old[id(new_paras[nj]._p)] = old_paras[oi]._p
                if old_texts[oi] != new_texts[nj]:
                    _apply_inline_tracked_diff(
                        old_paras[oi]._p, old_texts[oi], new_texts[nj], ctx,
                    )
            for oi in range(i1 + pairs, i2):
                _mark_paragraph_deleted(old_paras[oi]._p, old_texts[oi], ctx)
            if j2 - j1 > pairs:
                _insert_range(j1 + pairs, j2, old_paras[i2]._p if i2 < len(old_paras) else None)
    return new_to_old


def _diff_table_replace(old_tbl: Any, new_tbl: Any, ctx: _RevCtx) -> None:
    """Align rows and multi-paragraph cells inside a replaced table."""
    old_rows_list, new_rows_list = list(old_tbl.rows), list(new_tbl.rows)
    old_row_sigs = [tuple(c.text.strip() for c in r.cells) for r in old_rows_list]
    new_row_sigs = [tuple(c.text.strip() for c in r.cells) for r in new_rows_list]
    row_sm = difflib.SequenceMatcher(None, old_row_sigs, new_row_sigs)

    def _insert_rows(nj_start: int, nj_end: int, anchor_tr: Any | None) -> None:
        for rnj in range(nj_start, nj_end):
            ins_tr = _wrap_row_inserted(new_rows_list[rnj]._tr, ctx)
            if anchor_tr is not None:
                anchor_tr.addprevious(ins_tr)
            else:
                old_tbl._tbl.append(ins_tr)

    def _diff_row_pair(old_row: Any, new_row: Any) -> None:
        seen_tcs: set[int] = set()
        seen_new_tcs: set[int] = set()
        old_cells, new_cells = list(old_row.cells), list(new_row.cells)
        for col_idx in range(min(len(old_cells), len(new_cells))):
            old_c, new_c = old_cells[col_idx], new_cells[col_idx]
            seen_new_tcs.add(id(new_c._tc))
            if id(old_c._tc) in seen_tcs:
                continue
            seen_tcs.add(id(old_c._tc))
            tc_el = old_c._tc
            _diff_paragraph_sequences(
                list(old_c.paragraphs),
                list(new_c.paragraphs),
                insert_before_fn=lambda el, anc, tc=tc_el: (
                    anc.addprevious(el) if anc is not None else tc.append(el)
                ),
                ctx=ctx,
            )
        for col_idx in range(len(new_cells), len(old_cells)):
            extra_c = old_cells[col_idx]
            if id(extra_c._tc) in seen_tcs:
                continue
            seen_tcs.add(id(extra_c._tc))
            for p in extra_c.paragraphs:
                _mark_paragraph_deleted(p._p, p.text, ctx)
        for col_idx in range(len(old_cells), len(new_cells)):
            extra_new_c = new_cells[col_idx]
            if id(extra_new_c._tc) in seen_new_tcs:
                continue
            seen_new_tcs.add(id(extra_new_c._tc))
            cloned_tc = copy.deepcopy(extra_new_c._tc)
            _remap_relationships(cloned_tc, ctx.src_part, ctx.dst_part, rid_map=ctx.rid_map)
            for p_el in cloned_tc.iter(qn("w:p")):
                _wrap_paragraph_el_inserted(p_el, ctx)
            old_row._tr.append(cloned_tc)

    for r_tag, ri1, ri2, rj1, rj2 in row_sm.get_opcodes():
        if r_tag == "equal":
            continue
        if r_tag == "delete":
            for roi in range(ri1, ri2):
                _mark_row_deleted(old_rows_list[roi]._tr, ctx)
        elif r_tag == "insert":
            _insert_rows(rj1, rj2, old_rows_list[ri1]._tr if ri1 < len(old_rows_list) else None)
        else:  # replace
            r_pairs = min(ri2 - ri1, rj2 - rj1)
            for rk in range(r_pairs):
                _diff_row_pair(old_rows_list[ri1 + rk], new_rows_list[rj1 + rk])
            for roi in range(ri1 + r_pairs, ri2):
                _mark_row_deleted(old_rows_list[roi]._tr, ctx)
            if rj2 - rj1 > r_pairs:
                _insert_rows(
                    rj1 + r_pairs, rj2, old_rows_list[ri2]._tr if ri2 < len(old_rows_list) else None,
                )

    old_grid = old_tbl._tbl.find(qn("w:tblGrid"))
    new_grid = new_tbl._tbl.find(qn("w:tblGrid"))
    if old_grid is not None and new_grid is not None:
        old_cols = old_grid.findall(qn("w:gridCol"))
        new_cols = new_grid.findall(qn("w:gridCol"))
        for extra_gc in new_cols[len(old_cols):]:
            old_grid.append(copy.deepcopy(extra_gc))


def _insert_cloned_table(
    body: Any,
    new_tbl: Any,
    ctx: _RevCtx,
    new_para_to_old: dict[int, Any],
    new_tbl_to_old: dict[int, Any],
) -> None:
    """Clone *new_tbl*, mark as inserted, and place at its aligned position."""
    cloned_tbl = _wrap_table_inserted(new_tbl._tbl, ctx)
    anchor_el: Any | None = None
    sib = new_tbl._tbl.getnext()
    while sib is not None:
        anchor_el = new_para_to_old.get(id(sib)) or new_tbl_to_old.get(id(sib))
        if anchor_el is not None:
            break
        sib = sib.getnext()
    if anchor_el is not None:
        anchor_el.addprevious(cloned_tbl)
    else:
        prev_el: Any | None = None
        prev_sib = new_tbl._tbl.getprevious()
        while prev_sib is not None:
            prev_el = new_para_to_old.get(id(prev_sib)) or new_tbl_to_old.get(id(prev_sib))
            if prev_el is not None:
                break
            prev_sib = prev_sib.getprevious()
        if prev_el is not None:
            prev_el.addnext(cloned_tbl)
        else:
            _insert_paragraph_before(body, cloned_tbl, None)
    new_tbl_to_old[id(new_tbl._tbl)] = cloned_tbl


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
    ctx = _RevCtx(
        id_gen=_RevisionIdGen(old_doc),
        author=author,
        date_iso=rev_date,
        src_part=new_doc.part,
        dst_part=old_doc.part,
    )

    settings_el = old_doc.settings.element
    if settings_el.find(qn("w:trackRevisions")) is None:
        settings_el.append(OxmlElement("w:trackRevisions"))

    body = old_doc.element.body
    new_para_to_old = _diff_paragraph_sequences(
        list(old_doc.paragraphs),
        list(new_doc.paragraphs),
        insert_before_fn=lambda el, anc: _insert_paragraph_before(body, el, anc),
        ctx=ctx,
    )

    table_hunks = _diff_tables(_extract_tables(old_doc), _extract_tables(new_doc))
    new_tbl_to_old: dict[int, Any] = {
        id(new_doc.tables[th.new_index]._tbl): old_doc.tables[th.old_index]._tbl
        for th in table_hunks
        if th.op in ("equal", "replace") and th.old_index is not None and th.new_index is not None
    }

    for th in table_hunks:
        if th.op == "delete" and th.old_index is not None:
            for row in old_doc.tables[th.old_index].rows:
                _mark_row_deleted(row._tr, ctx)
        elif th.op == "insert" and th.new_index is not None:
            _insert_cloned_table(
                body, new_doc.tables[th.new_index], ctx, new_para_to_old, new_tbl_to_old,
            )
        elif th.op == "replace" and th.old_index is not None and th.new_index is not None:
            _diff_table_replace(old_doc.tables[th.old_index], new_doc.tables[th.new_index], ctx)

    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    old_doc.save(str(dest))
    return str(dest.resolve())
