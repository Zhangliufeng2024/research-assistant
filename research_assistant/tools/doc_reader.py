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


def _parse_pdf_sync(path: Path) -> tuple[list[str], str | None]:
    """逐页抽取文本（优先 PyMuPDF ``fitz`` + ``sort=True``，回退 ``pypdf``）；返回 ``(页文本列表, 中文错误)``。"""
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
                        text = (page.get_text("text", sort=True) or "").strip()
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


def _extract_oxml_text(element: Any, *, w_t: str, m_t: str, w_tab: str, w_br: str) -> str:
    """Extract inline text and OMML equation text from an OOXML element in document order."""
    parts: list[str] = []
    for node in element.iter():
        tag = node.tag
        if tag in (w_t, m_t):
            if node.text:
                parts.append(node.text)
        elif tag == w_tab:
            parts.append("\t")
        elif tag == w_br:
            parts.append("\n")
    return "".join(parts).strip()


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
            comments = list(getattr(doc, "comments", ()) or ())
        except Exception:  # noqa: BLE001 — 损坏的批注部件不影响正文抽取
            comments = []
        comment_lines: list[str] = []
        for comment in comments:
            ctext = (getattr(comment, "text", None) or "").strip()
            if not ctext:
                continue
            author = (getattr(comment, "author", None) or "").strip()
            cid = getattr(comment, "comment_id", None)
            if author and cid is not None:
                label = f"{author} #{cid}"
            elif author:
                label = author
            elif cid is not None:
                label = f"#{cid}"
            else:
                label = "批注"
            comment_lines.append(f"- [{label}] {ctext}")
        if comment_lines:
            blocks.append("[批注]\n" + "\n".join(comment_lines))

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
    path = _resolve_target(file_path, sandbox, write_anchor=write_anchor)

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
