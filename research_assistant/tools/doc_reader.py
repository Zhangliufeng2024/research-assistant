"""结构化文档读取：PDF / DOCX / 纯文本。

``read_file`` 按行读取文本，遇到 ``.docx`` 只会读出 ZIP 容器二进制
（``PK\\x03\\x04...``），遇到 ``.pdf`` 更是一片乱码——审稿 Agent 因此
"看过"却看不到正文（RA-CORE-12 / RA-CORE-21）。本模块把"按格式解析 +
锚点 + 分页"收敛成 ``read_document`` 一个工具：

- ``.pdf``：优先使用 PyMuPDF（``fitz``，启用 ``sort=True`` 保留双栏排版顺序
  并提取表格信息），``fitz`` 不可用时回退 ``pypdf``；每页前加 ``--- p.N ---``；
  ``offset``/``limit`` 作用于**页**。
- ``.docx``：``python-docx`` 读取段落与表格，表格以 ``[表 N]`` 起头、
  单元格行以 ``" | "`` 分隔；``offset``/``limit`` 作用于**段落块**。
- ``.md`` / ``.txt``：回退到 ``read_file``，行为与其完全一致。

安全口径与 ``file_ops.read_file`` 保持一致：路径先剥包裹引号，再经
``safe_resolve`` 落在 ``sandbox`` 内；``sandbox`` 为 ``None`` 时不做围栏。
围栏越界抛 ``ValueError``（调用方据此判定权限失败），而解析库缺失、文件
不存在、格式不支持等**可预期**情况只返回中文错误串，不向上冒泡。
"""

from __future__ import annotations

import asyncio
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from .file_ops import _resolve_anchored_path, read_file

#: 直接回退 ``read_file`` 的纯文本类型。
_TEXT_SUFFIXES = frozenset({".md", ".txt"})

_DEFAULT_LIMIT = 40


def _resolve_target(
    file_path: str,
    sandbox: str | None,
    write_anchor: str | None = None,
) -> Path:
    """按 ``file_ops.read_file`` 的口径解析路径（引号 → anchor/sandbox 围栏 → 绝对化）。

    相对路径在设置了 ``write_anchor`` 时优先检查 ``<write_anchor>/<file_path>``，
    命中则读取该副本，否则回退到 ``<sandbox>/<file_path>``；所有候选路径均经
    ``safe_resolve`` 严格校验，严禁逃逸工作区边界。

    沙箱越界**必须**抛 ``ValueError``：这是权限判定信号，不能被吞成一条
    普通错误文本，否则调用方（Agent 循环 / 审批钩子）无法区分"路径非法"
    与"文件读不到"。
    """
    return _resolve_anchored_path(
        file_path, sandbox, write_anchor, prefer_anchor=False,
    )


def _window(offset: Any, limit: Any) -> tuple[int, int]:
    """把模型传入的 offset/limit 归一成非负整数窗口（垃圾值回默认）。"""
    try:
        start = max(0, int(offset))
    except (TypeError, ValueError):
        start = 0
    try:
        count = int(limit)
    except (TypeError, ValueError):
        count = _DEFAULT_LIMIT
    return start, max(0, count)


def _stat_line(unit: str, total: int, start: int, shown: int) -> str:
    """末尾统计行：``[共 N 页/段，已显示 a-b]``（1 基闭区间）。"""
    if shown <= 0:
        return f"[共 {total} {unit}，已显示 0-0]"
    return f"[共 {total} {unit}，已显示 {start + 1}-{start + shown}]"


def _extract_pdf_page_tables_fitz(page: Any) -> list[str]:
    """Extract tables from a PyMuPDF page formatted as ``[表 N]`` blocks."""
    if not hasattr(page, "find_tables"):
        return []
    try:
        found = page.find_tables()
    except Exception:  # noqa: BLE001 — 表格识别失败不影响正文抽取
        return []
    table_blocks: list[str] = []
    for table_idx, table in enumerate(getattr(found, "tables", ()) or (), start=1):
        try:
            raw_rows = table.extract() or []
        except Exception:  # noqa: BLE001
            continue
        rows: list[str] = []
        for row in raw_rows:
            if not row:
                continue
            cells = [(str(cell).strip() if cell is not None else "") for cell in row]
            if any(cells):
                rows.append(" | ".join(cells))
        if rows:
            table_blocks.append(f"[表 {table_idx}]\n" + "\n".join(rows))
    return table_blocks


def _extract_pdf_page_text_fitz(page: Any) -> str:
    """Extract PDF page text preserving two-column reading order without cross-column interleaving."""
    text_units: list[tuple[float, float, float, float, str]] = []
    try:
        raw_dict = page.get_text("dict")
    except Exception:  # noqa: BLE001
        raw_dict = None

    if isinstance(raw_dict, dict) and isinstance(raw_dict.get("blocks"), list):
        for block in raw_dict["blocks"]:
            if not isinstance(block, dict) or block.get("type", 0) != 0:
                continue
            for line in block.get("lines") or ():
                if not isinstance(line, dict):
                    continue
                spans = [s for s in (line.get("spans") or ()) if isinstance(s, dict) and str(s.get("text") or "")]
                if not spans:
                    continue
                # Split a line if PyMuPDF grouped two distant column spans into one line.
                groups: list[list[dict[str, Any]]] = [[spans[0]]]
                for sp in spans[1:]:
                    prev_bbox = groups[-1][-1].get("bbox")
                    cur_bbox = sp.get("bbox")
                    if (
                        isinstance(prev_bbox, (list, tuple))
                        and isinstance(cur_bbox, (list, tuple))
                        and len(prev_bbox) >= 4
                        and len(cur_bbox) >= 4
                        and float(cur_bbox[0]) - float(prev_bbox[2]) > 40.0
                    ):
                        groups.append([sp])
                    else:
                        groups[-1].append(sp)
                for grp in groups:
                    txt = "".join(str(s.get("text") or "") for s in grp).strip()
                    if not txt:
                        continue
                    bboxes: list[tuple[float, float, float, float]] = []
                    for sp in grp:
                        bb = sp.get("bbox")
                        if isinstance(bb, (list, tuple)) and len(bb) >= 4:
                            bboxes.append((float(bb[0]), float(bb[1]), float(bb[2]), float(bb[3])))
                    if bboxes:
                        x0 = min(bb[0] for bb in bboxes)
                        y0 = min(bb[1] for bb in bboxes)
                        x1 = max(bb[2] for bb in bboxes)
                        y1 = max(bb[3] for bb in bboxes)
                    else:
                        lbb = line.get("bbox") or block.get("bbox") or (0.0, 0.0, 0.0, 0.0)
                        x0, y0, x1, y1 = float(lbb[0]), float(lbb[1]), float(lbb[2]), float(lbb[3])
                    text_units.append((x0, y0, x1, y1, txt))

    if not text_units:
        try:
            raw_blocks = page.get_text("blocks")
        except Exception:  # noqa: BLE001
            raw_blocks = None
        if isinstance(raw_blocks, (list, tuple)):
            for block in raw_blocks:
                if not isinstance(block, (list, tuple)) or len(block) < 5:
                    continue
                if len(block) >= 7 and int(block[6]) != 0:
                    continue
                txt = str(block[4] or "").strip()
                if not txt:
                    continue
                text_units.append((float(block[0]), float(block[1]), float(block[2]), float(block[3]), txt))

    if not text_units:
        return (page.get_text("text") or "").strip()

    rect = getattr(page, "rect", None)
    rect_w = float(getattr(rect, "width", 0.0) or 0.0)
    page_width = rect_w if rect_w > 0.0 else max(b[2] for b in text_units)
    mid_x = page_width / 2.0
    gutter_tol = max(4.0, page_width * 0.02)

    left: list[tuple[float, float, float, float, str]] = []
    right: list[tuple[float, float, float, float, str]] = []
    span: list[tuple[float, float, float, float, str]] = []
    for blk in text_units:
        x0, _y0, x1, _y1, _txt = blk
        x_mid = (x0 + x1) / 2.0
        if x1 <= mid_x + gutter_tol and x_mid <= mid_x:
            left.append(blk)
        elif x0 >= mid_x - gutter_tol and x_mid > mid_x:
            right.append(blk)
        else:
            span.append(blk)

    span.sort(key=lambda b: (b[1], b[0]))
    ordered: list[tuple[float, float, float, float, str]] = []

    def _emit_band(
        band_left: list[tuple[float, float, float, float, str]],
        band_right: list[tuple[float, float, float, float, str]],
    ) -> None:
        if not band_left and not band_right:
            return
        if band_left and band_right:
            has_overlap = any(
                lb[1] < rb[3] and rb[1] < lb[3]
                for lb in band_left
                for rb in band_right
            )
            if has_overlap or (len(band_left) >= 2 and len(band_right) >= 2):
                ordered.extend(sorted(band_left, key=lambda b: (b[1], b[0])))
                ordered.extend(sorted(band_right, key=lambda b: (b[1], b[0])))
                return
        ordered.extend(sorted(band_left + band_right, key=lambda b: (b[1], b[0])))

    prev_y = float("-inf")
    for sblk in span:
        band_top = prev_y
        band_bottom = sblk[1]
        _emit_band(
            [b for b in left if band_top <= (b[1] + b[3]) / 2.0 < band_bottom],
            [b for b in right if band_top <= (b[1] + b[3]) / 2.0 < band_bottom],
        )
        ordered.append(sblk)
        prev_y = max(prev_y, sblk[3])

    _emit_band(
        [b for b in left if (b[1] + b[3]) / 2.0 >= prev_y],
        [b for b in right if (b[1] + b[3]) / 2.0 >= prev_y],
    )
    return "\n".join(b[4] for b in ordered)


def _parse_pdf_sync(path: Path) -> tuple[list[str], str | None]:
    """逐页抽取文本（优先 PyMuPDF ``fitz`` 分栏块排序，回退 ``pypdf``）；返回 ``(页文本列表, 中文错误)``。"""
    try:
        import fitz
    except ImportError:
        fitz = None

    if fitz is not None:
        try:
            pages: list[str] = []
            with fitz.open(str(path)) as doc:
                for page in doc:
                    try:
                        text = _extract_pdf_page_text_fitz(page)
                        table_blocks = _extract_pdf_page_tables_fitz(page)
                        if table_blocks:
                            combined = "\n\n".join([text, *table_blocks] if text else table_blocks)
                        else:
                            combined = text
                        pages.append(combined)
                    except Exception:  # noqa: BLE001 — 单页损坏不应拖垮整份文档
                        pages.append("")
            return pages, None
        except Exception as e:  # noqa: BLE001 — 加密/损坏 PDF 给出可读中文错误
            return [], f"解析 PDF 失败: {e}"

    try:
        from pypdf import PdfReader
    except ImportError:
        return [], "未安装 PyMuPDF (fitz) 或 pypdf，无法读取 PDF。请先安装 pymupdf 或 pypdf 后重试。"
    try:
        reader = PdfReader(str(path))
        pages = []
        for page in reader.pages:
            try:
                pages.append(page.extract_text() or "")
            except Exception:  # noqa: BLE001 — 单页损坏不应拖垮整份文档
                pages.append("")
        return pages, None
    except Exception as e:  # noqa: BLE001 — 加密/损坏 PDF 给出可读中文错误
        return [], f"解析 PDF 失败: {e}"


_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
_MAX_COMMENT_ANCHOR_CHARS = 160


def _m_tag(local: str) -> str:
    return f"{{{_M_NS}}}{local}"


_OMML_SSUP = _m_tag("sSup")
_OMML_SSUB = _m_tag("sSub")
_OMML_SSUBSUP = _m_tag("sSubSup")
_OMML_SPRE = _m_tag("sPre")
_OMML_FRAC = _m_tag("f")
_OMML_RAD = _m_tag("rad")
_OMML_NARY = _m_tag("nary")
_OMML_LIM_LOW = _m_tag("limLow")
_OMML_LIM_UPP = _m_tag("limUpp")
_OMML_DELIM = _m_tag("d")
_OMML_MATRIX = _m_tag("m")
_OMML_EQ_ARR = _m_tag("eqArr")
_OMML_E = _m_tag("e")
_OMML_SUP = _m_tag("sup")
_OMML_SUB = _m_tag("sub")
_OMML_NUM = _m_tag("num")
_OMML_DEN = _m_tag("den")
_OMML_DEG = _m_tag("deg")
_OMML_LIM = _m_tag("lim")
_OMML_MR = _m_tag("mr")
_OMML_NARY_PR = _m_tag("naryPr")
_OMML_D_PR = _m_tag("dPr")
_OMML_CHR = _m_tag("chr")
_OMML_BEG_CHR = _m_tag("begChr")
_OMML_END_CHR = _m_tag("endChr")
_OMML_VAL = _m_tag("val")


def _extract_oxml_text(element: Any, *, w_t: str, m_t: str, w_tab: str, w_br: str) -> str:
    """Extract inline text and semantic OMML equation text from an OOXML element."""

    def _child_text(parent: Any, child_tag: str) -> str:
        child = parent.find(child_tag)
        return _render(child) if child is not None else ""

    def _render(node: Any) -> str:
        tag = node.tag
        if tag in (w_t, m_t):
            return node.text or ""
        if tag == w_tab:
            return "\t"
        if tag == w_br:
            return "\n"
        if isinstance(tag, str) and tag.endswith("Pr"):
            return ""
        if tag == _OMML_SSUP:
            base = _child_text(node, _OMML_E)
            sup = _child_text(node, _OMML_SUP)
            return f"{base}^{{{sup}}}" if sup else base
        if tag == _OMML_SSUB:
            base = _child_text(node, _OMML_E)
            sub = _child_text(node, _OMML_SUB)
            return f"{base}_{{{sub}}}" if sub else base
        if tag == _OMML_SSUBSUP:
            base = _child_text(node, _OMML_E)
            sub = _child_text(node, _OMML_SUB)
            sup = _child_text(node, _OMML_SUP)
            out = base
            if sub:
                out += f"_{{{sub}}}"
            if sup:
                out += f"^{{{sup}}}"
            return out
        if tag == _OMML_SPRE:
            sub = _child_text(node, _OMML_SUB)
            sup = _child_text(node, _OMML_SUP)
            base = _child_text(node, _OMML_E)
            prefix = (f"_{{{sub}}}" if sub else "") + (f"^{{{sup}}}" if sup else "")
            return f"{prefix}{base}"
        if tag == _OMML_FRAC:
            num = _child_text(node, _OMML_NUM)
            den = _child_text(node, _OMML_DEN)
            return f"({num})/({den})"
        if tag == _OMML_RAD:
            deg = _child_text(node, _OMML_DEG)
            expr = _child_text(node, _OMML_E)
            return f"sqrt[{deg}]({expr})" if deg else f"sqrt({expr})"
        if tag == _OMML_NARY:
            nary_pr = node.find(_OMML_NARY_PR)
            chr_el = nary_pr.find(_OMML_CHR) if nary_pr is not None else None
            sym = (chr_el.get(_OMML_VAL) if chr_el is not None else None) or "\u2211"
            sub = _child_text(node, _OMML_SUB)
            sup = _child_text(node, _OMML_SUP)
            expr = _child_text(node, _OMML_E)
            out = sym
            if sub:
                out += f"_{{{sub}}}"
            if sup:
                out += f"^{{{sup}}}"
            if expr:
                out += f" {expr}"
            return out
        if tag == _OMML_LIM_LOW:
            base = _child_text(node, _OMML_E)
            lim = _child_text(node, _OMML_LIM)
            return f"{base}_{{{lim}}}" if lim else base
        if tag == _OMML_LIM_UPP:
            base = _child_text(node, _OMML_E)
            lim = _child_text(node, _OMML_LIM)
            return f"{base}^{{{lim}}}" if lim else base
        if tag == _OMML_DELIM:
            d_pr = node.find(_OMML_D_PR)
            beg_el = d_pr.find(_OMML_BEG_CHR) if d_pr is not None else None
            end_el = d_pr.find(_OMML_END_CHR) if d_pr is not None else None
            beg = beg_el.get(_OMML_VAL, "(") if beg_el is not None else "("
            end = end_el.get(_OMML_VAL, ")") if end_el is not None else ")"
            items = [_render(c) for c in node if c.tag == _OMML_E]
            return f"{beg}{', '.join(items)}{end}"
        if tag == _OMML_MATRIX:
            rows = [
                ", ".join(_render(e) for e in mr.findall(_OMML_E))
                for mr in node.findall(_OMML_MR)
            ]
            return "; ".join(rows)
        if tag == _OMML_EQ_ARR:
            items = [_render(c) for c in node if c.tag == _OMML_E]
            return "; ".join(item for item in items if item)
        return "".join(_render(child) for child in node)

    return _render(element).strip()


def _extract_docx_comment_anchors(doc_xml_bytes: bytes) -> dict[str, str]:
    """Parse ``word/document.xml`` to map comment IDs to anchored body text."""
    root = ET.fromstring(doc_xml_bytes)
    w_p = f"{{{_W_NS}}}p"
    w_t = f"{{{_W_NS}}}t"
    m_t = f"{{{_M_NS}}}t"
    w_tab = f"{{{_W_NS}}}tab"
    w_br = f"{{{_W_NS}}}br"
    w_start = f"{{{_W_NS}}}commentRangeStart"
    w_end = f"{{{_W_NS}}}commentRangeEnd"
    w_ref = f"{{{_W_NS}}}commentReference"
    w_id = f"{{{_W_NS}}}id"

    active_ids: set[str] = set()
    range_parts: dict[str, list[str]] = {}
    ref_para_text: dict[str, str] = {}

    def _walk(node: ET.Element, current_para_text: str) -> None:
        tag = node.tag
        if tag == w_p:
            current_para_text = _extract_oxml_text(
                node, w_t=w_t, m_t=m_t, w_tab=w_tab, w_br=w_br,
            )
            for cid in active_ids:
                if range_parts.get(cid):
                    range_parts[cid].append(" ")
        elif tag == w_start:
            cid = (node.get(w_id) or "").strip()
            if cid:
                active_ids.add(cid)
                range_parts.setdefault(cid, [])
        elif tag == w_end:
            cid = (node.get(w_id) or "").strip()
            if cid:
                active_ids.discard(cid)
        elif tag == w_ref:
            cid = (node.get(w_id) or "").strip()
            if cid and current_para_text and cid not in ref_para_text:
                ref_para_text[cid] = current_para_text
        elif tag in (w_t, m_t) and node.text and active_ids:
            for cid in active_ids:
                range_parts.setdefault(cid, []).append(node.text)
        elif tag == w_tab and active_ids:
            for cid in active_ids:
                range_parts.setdefault(cid, []).append("\t")
        elif tag == w_br and active_ids:
            for cid in active_ids:
                range_parts.setdefault(cid, []).append(" ")

        for child in node:
            _walk(child, current_para_text)

    _walk(root, "")

    anchors: dict[str, str] = {}
    for cid in set(range_parts) | set(ref_para_text):
        snippet = "".join(range_parts.get(cid, ())).strip() or ref_para_text.get(cid, "").strip()
        if snippet:
            snippet = " ".join(snippet.split())
            if len(snippet) > _MAX_COMMENT_ANCHOR_CHARS:
                snippet = snippet[: _MAX_COMMENT_ANCHOR_CHARS - 3].rstrip() + "..."
            anchors[cid] = snippet
    return anchors


def _parse_docx_comments_zip(path: Path) -> list[str]:
    """Extract structured reviewer/advisor comments from a ``.docx`` ZIP archive."""
    w_comment = f"{{{_W_NS}}}comment"
    w_p = f"{{{_W_NS}}}p"
    w_t = f"{{{_W_NS}}}t"
    m_t = f"{{{_M_NS}}}t"
    w_tab = f"{{{_W_NS}}}tab"
    w_br = f"{{{_W_NS}}}br"
    w_id = f"{{{_W_NS}}}id"
    w_author = f"{{{_W_NS}}}author"
    w_date = f"{{{_W_NS}}}date"

    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        if "word/comments.xml" not in names:
            return []
        comments_root = ET.fromstring(zf.read("word/comments.xml"))
        anchors: dict[str, str] = {}
        if "word/document.xml" in names:
            try:
                anchors = _extract_docx_comment_anchors(zf.read("word/document.xml"))
            except ET.ParseError:
                anchors = {}

    lines: list[str] = []
    for comment_el in comments_root.findall(w_comment):
        para_texts = [
            _extract_oxml_text(p, w_t=w_t, m_t=m_t, w_tab=w_tab, w_br=w_br)
            for p in comment_el.findall(w_p)
        ]
        ctext = "\n".join(t for t in para_texts if t).strip()
        if not ctext:
            ctext = _extract_oxml_text(
                comment_el, w_t=w_t, m_t=m_t, w_tab=w_tab, w_br=w_br,
            )
        if not ctext:
            continue

        cid = (comment_el.get(w_id) or "").strip()
        author = (comment_el.get(w_author) or "").strip()
        date = (comment_el.get(w_date) or "").strip()

        meta_parts: list[str] = []
        if cid:
            meta_parts.append(f"#{cid}")
        if author:
            meta_parts.append(f"作者: {author}")
        if date:
            meta_parts.append(f"日期: {date}")
        label = " | ".join(meta_parts) if meta_parts else "批注"
        anchor = anchors.get(cid, "")
        if anchor:
            lines.append(f'- [{label}] 锚定原文: "{anchor}" | 批注内容: {ctext}')
        else:
            lines.append(f"- [{label}] 批注内容: {ctext}")
    return lines


def _parse_docx_sync(path: Path) -> tuple[list[str], str | None]:
    """按文档原始顺序抽取段落、表格、OMML 公式与批注；返回 ``(块列表, 中文错误)``。"""
    try:
        from docx import Document
        from docx.oxml.ns import qn
        from docx.table import Table
    except ImportError:
        return [], (
            "未安装 python-docx，无法读取 DOCX。"
            "请先安装 python-docx（pip install python-docx）后重试。"
        )
    try:
        doc = Document(str(path))
        blocks: list[str] = []
        p_tag = qn("w:p")
        tbl_tag = qn("w:tbl")
        m_omath_tag = "{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath"
        m_omath_para_tag = "{http://schemas.openxmlformats.org/officeDocument/2006/math}oMathPara"
        w_t = qn("w:t")
        m_t = "{http://schemas.openxmlformats.org/officeDocument/2006/math}t"
        w_tab = qn("w:tab")
        w_br = qn("w:br")

        table_index = 0
        for child in doc.element.body:
            if child.tag in (p_tag, m_omath_tag, m_omath_para_tag):
                text = _extract_oxml_text(child, w_t=w_t, m_t=m_t, w_tab=w_tab, w_br=w_br)
                if text:
                    blocks.append(text)
            elif child.tag == tbl_tag:
                table = Table(child, doc)
                rows: list[str] = []
                for row in table.rows:
                    cells = [
                        _extract_oxml_text(cell._tc, w_t=w_t, m_t=m_t, w_tab=w_tab, w_br=w_br)
                        for cell in row.cells
                    ]
                    if any(cells):
                        rows.append(" | ".join(cells))
                if rows:
                    table_index += 1
                    blocks.append(f"[表 {table_index}]\n" + "\n".join(rows))

        try:
            comment_lines = _parse_docx_comments_zip(path)
        except Exception:  # noqa: BLE001 — 损坏的批注部件不影响正文抽取
            comment_lines = []
        if comment_lines:
            blocks.append("[批注] 导师/审稿人批注列表\n" + "\n".join(comment_lines))

        return blocks, None
    except Exception as e:  # noqa: BLE001 — 损坏/非 docx 容器给出可读中文错误
        return [], f"解析 DOCX 失败: {e}"


async def _read_pdf(path: Path, offset: Any, limit: Any) -> str:
    pages, error = await asyncio.to_thread(_parse_pdf_sync, path)
    if error is not None:
        return f"Error: {error}"
    start, count = _window(offset, limit)
    selected = pages[start: start + count]
    parts = [
        f"--- p.{start + index + 1} ---\n{text.strip()}"
        for index, text in enumerate(selected)
    ]
    if not any(text.strip() for text in selected) and pages:
        parts.insert(0, "（所选页未抽取到文本，可能是扫描版 PDF）")
    parts.append(_stat_line("页", len(pages), start, len(selected)))
    return "\n\n".join(parts)


async def _read_docx(path: Path, offset: Any, limit: Any) -> str:
    blocks, error = await asyncio.to_thread(_parse_docx_sync, path)
    if error is not None:
        return f"Error: {error}"
    start, count = _window(offset, limit)
    selected = blocks[start: start + count]
    parts = list(selected)
    parts.append(_stat_line("段", len(blocks), start, len(selected)))
    return "\n\n".join(parts)


async def read_document(
    file_path: str,
    *,
    offset: int = 0,
    limit: int = _DEFAULT_LIMIT,
    sandbox: str | None = None,
    write_anchor: str | None = None,
) -> str:
    """读取 PDF / DOCX / 文本，返回带页码或段落锚点的内容。

    Args:
        file_path: 文件路径（可带两端包裹引号；相对路径按 ``write_anchor``/``sandbox`` 解析）。
        offset: PDF 为起始页序号，DOCX 为起始段落块序号（均 0 基）。
        limit: 最多返回的页数 / 段落块数，默认 40。
        sandbox: 设置时限制在该目录树内；``None`` 表示不做围栏。
        write_anchor: 相对路径优先锚点目录（与 ``file_ops.read_file`` 口径一致，须位于 ``sandbox`` 内）。

    Raises:
        ValueError: 解析后的路径逃出 ``sandbox``。
    """
    from .permissions import reject_sensitive_credential_path

    if denied := reject_sensitive_credential_path(file_path):
        return denied
    path = _resolve_target(file_path, sandbox, write_anchor=write_anchor)
    if denied := reject_sensitive_credential_path(path):
        return denied

    if not path.exists():
        return f"Error: 文件不存在: {file_path}"
    if path.is_dir():
        return f"Error: 路径是目录而不是文件: {file_path}"

    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return await _read_pdf(path, offset, limit)
    if suffix == ".docx":
        return await _read_docx(path, offset, limit)
    if suffix in _TEXT_SUFFIXES:
        # 行为与 read_file 一致：行号 + 超限提示。offset/limit 这里作用于
        # 行——与 read_file 语义相同，先归一以防模型传入字符串等垃圾值。
        start, count = _window(offset, limit)
        return await read_file(
            str(path),
            offset=start,
            limit=count,
            sandbox=sandbox,
            write_anchor=write_anchor,
        )
    shown = suffix or "（无扩展名）"
    return (
        f"Error: read_document 不支持的文件类型 {shown}。"
        "支持的类型：.pdf（按页）、.docx（按段落块）、.md / .txt（纯文本）。"
        "其他二进制格式请先转换后再读取。"
    )
