"""外部 .docx 稿件解析适配层（V2 阶段 2-1）。

把作者/审稿人提供的外部 Word 稿件解析为质量门禁可直接消费的规范化结构：

- 章节标题与正文段落（按文档原始顺序，支持英文/中文标题与手工编号标题）；
- 末尾参考文献表（``[1]`` 编号格式与作者-年份格式，可与外部 ``.bib`` 合并/关联）；
- 表格结构与正文/表格中的关键数值；
- 图 N / 表 N 标题与正文引用映射；
- 无法识别的参考文献条目输出 ``unparsed`` / ``parse_status="unparsed"`` 标记并
  降级为 ``warnings`` 提示，**不会**输出 ``unverified`` 状态，也不直接阻断解析。

安全校验在适配层入口完成（不依赖调用方）：文件大小上限、ZIP 容器/zip 炸弹
与解压总量校验、ZIP 条目路径穿越防护、加密条目拒绝、敏感凭据路径拒绝与可选
``sandbox`` 围栏。
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..docgen.bibtex import Reference, _clean_bibtex_text, parse_bibtex
from .doc_gate import _REFERENCES_HEADINGS, _normalize_heading_text

# ---------------------------------------------------------------------------
# 安全上限常量（可在调用入口按参数覆盖，便于测试与不同场景收紧）
# ---------------------------------------------------------------------------

#: 单个 .docx 文件体积上限（压缩后）。
MAX_MANUSCRIPT_FILE_BYTES = 100 * 1024 * 1024  # 100 MB
#: ZIP 解压后总大小上限。
MAX_MANUSCRIPT_UNCOMPRESSED_BYTES = 300 * 1024 * 1024  # 300 MB
#: 总解压/压缩比上限（正常 .docx 通常 < 50:1）。
MAX_MANUSCRIPT_ZIP_RATIO = 100.0
#: ZIP 条目数量上限。
MAX_MANUSCRIPT_ZIP_ENTRIES = 5000
#: 关键数值提取上限（防止异常稿件产生超大输出）。
MAX_NUMERIC_VALUES = 1000
#: 单条参考文献原始文本最大保留长度。
MAX_REFERENCE_CHARS = 4000

_ZIP_CHUNK_BYTES = 64 * 1024


# ---------------------------------------------------------------------------
# 异常类型
# ---------------------------------------------------------------------------


class ManuscriptError(Exception):
    """稿件解析适配层统一异常基类。"""

    code: str = "manuscript_error"


class ManuscriptFormatError(ManuscriptError):
    """文件不存在、扩展名不支持、ZIP 损坏或缺少 Word 文档部件。"""

    code: str = "format_error"


class ManuscriptSecurityError(ManuscriptError):
    """安全校验失败（路径越界、敏感路径等）。"""

    code: str = "security_error"


class ManuscriptSizeError(ManuscriptSecurityError):
    """文件体积超过上限。"""

    code: str = "file_too_large"


class ManuscriptZipBombError(ManuscriptSecurityError):
    """ZIP 条目数/解压总量/压缩比异常。"""

    code: str = "zip_bomb"


class ManuscriptPathTraversalError(ManuscriptSecurityError):
    """ZIP 条目名称包含路径穿越或绝对路径。"""

    code: str = "path_traversal"


# ---------------------------------------------------------------------------
# 输出数据结构
# ---------------------------------------------------------------------------


@dataclass
class Section:
    """章节标题与归属正文段落索引。"""

    title: str
    level: int
    normalized: str
    paragraph_indices: list[int] = field(default_factory=list)


@dataclass
class ParagraphRecord:
    """按文档顺序记录的段落。"""

    index: int
    text: str
    style: str
    kind: str  # heading | body | caption | reference
    section: int | None = None
    block_index: int = 0


@dataclass
class ParsedReference:
    """规范化后的单条参考文献。

    ``parse_status`` 仅取 ``parsed`` / ``partial`` / ``unparsed``；无法解析的条目
    使用 ``unparsed=True`` 标记并降级为 warnings 提示，绝不标记为 ``unverified``。
    """

    index: int
    key: str
    title: str
    authors: str
    year: int | None
    raw: str
    label: str | None
    parse_format: str  # numbered | author-year | unknown
    confidence: float
    parsed: bool
    unparsed: bool
    parse_status: str  # parsed | partial | unparsed
    unparsed_reason: str = ""
    bib_key: str | None = None
    matched_by: str | None = None
    doi: str = ""


@dataclass
class NumericCell:
    """表格中可完整识别为数值的单元格。"""

    row: int
    col: int
    raw: str
    value: float
    unit: str = ""


@dataclass
class ParsedTable:
    """表格结构、标题与数值单元格。"""

    number: int
    caption: str
    caption_text: str
    caption_paragraph_index: int | None
    block_index: int
    rows: list[list[str]] = field(default_factory=list)
    header: list[str] = field(default_factory=list)
    numeric_cells: list[NumericCell] = field(default_factory=list)


@dataclass
class ParsedFigure:
    """图标题。"""

    number: int
    caption: str
    caption_text: str
    paragraph_index: int


@dataclass
class NumberRef:
    """正文中对图/表的引用位置。"""

    number: int
    paragraph_index: int
    snippet: str


@dataclass
class NumericValue:
    """正文或表格中提取的关键数值。"""

    raw: str
    value: float
    unit: str
    source: str  # text | table
    context: str
    paragraph_index: int | None = None
    table_number: int | None = None
    row: int | None = None
    col: int | None = None


@dataclass
class ManuscriptDocument:
    """解析结果（可直接 ``to_dict()`` 序列化）。"""

    source_path: str
    container: dict[str, Any]
    sections: list[Section]
    paragraphs: list[ParagraphRecord]
    body_text: str
    references: list[ParsedReference]
    references_heading: str | None
    bib: dict[str, Any]
    tables: list[ParsedTable]
    figures: list[ParsedFigure]
    figure_references: list[NumberRef]
    table_references: list[NumberRef]
    numbering: dict[str, Any]
    numeric_values: list[NumericValue]
    warnings: list[str]
    stats: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# 入口安全校验
# ---------------------------------------------------------------------------


def _is_unsafe_zip_name(name: str) -> bool:
    """ZIP 条目名是否包含路径穿越/绝对路径/非法字符。"""
    if not name or "\x00" in name:
        return True
    norm = name.replace("\\", "/")
    if norm.startswith("/"):
        return True
    if re.match(r"^[A-Za-z]:", norm):
        return True
    parts = norm.split("/")
    return any(part == ".." for part in parts)


def validate_docx_container(
    docx_path: str | Path,
    *,
    max_file_bytes: int = MAX_MANUSCRIPT_FILE_BYTES,
    max_uncompressed_bytes: int = MAX_MANUSCRIPT_UNCOMPRESSED_BYTES,
    max_compression_ratio: float = MAX_MANUSCRIPT_ZIP_RATIO,
    max_entries: int = MAX_MANUSCRIPT_ZIP_ENTRIES,
) -> dict[str, Any]:
    """在适配层入口校验 .docx 文件与 ZIP 容器安全性。

    Raises:
        ManuscriptFormatError: 文件不存在/为空/扩展名不支持/ZIP 损坏/缺少
            ``word/document.xml``/包含加密条目。
        ManuscriptSizeError: 文件大小超过 *max_file_bytes*。
        ManuscriptZipBombError: 条目数、解压总量或压缩比超过上限。
        ManuscriptPathTraversalError: 条目名包含 ``..`` 或绝对路径等。
    """
    path = Path(docx_path)
    if not path.exists():
        raise ManuscriptFormatError(f"稿件文件不存在: {path}")
    if path.is_dir():
        raise ManuscriptFormatError(f"路径是目录而不是稿件文件: {path}")
    if path.suffix.lower() != ".docx":
        raise ManuscriptFormatError(
            f"不支持的稿件文件类型 {path.suffix or '（无扩展名）'}；"
            "manuscript_adapter 仅支持 .docx 格式"
        )
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ManuscriptFormatError(f"无法读取稿件文件信息: {exc}") from exc
    if size <= 0:
        raise ManuscriptFormatError(f"稿件文件为空: {path}")
    if size > max_file_bytes:
        raise ManuscriptSizeError(
            f"稿件文件过大: {size} 字节，超过上限 {max_file_bytes} 字节"
        )

    try:
        zf = zipfile.ZipFile(path, "r")
    except zipfile.BadZipFile as exc:
        raise ManuscriptFormatError(f"不是有效的 .docx（ZIP）文件: {exc}") from exc
    except OSError as exc:
        raise ManuscriptFormatError(f"无法打开稿件文件: {exc}") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > max_entries:
            raise ManuscriptZipBombError(
                f"ZIP 条目数过多（{len(infos)} > {max_entries}），疑似压缩包炸弹"
            )
        names: set[str] = set()
        declared_total = 0
        compressed_total = 0
        for info in infos:
            name = info.filename
            if _is_unsafe_zip_name(name):
                raise ManuscriptPathTraversalError(
                    f"ZIP 条目路径非法（疑似路径穿越）: {name!r}"
                )
            if info.flag_bits & 0x1:
                raise ManuscriptFormatError(f"不支持加密的 .docx 条目: {name!r}")
            if info.file_size > max_uncompressed_bytes:
                raise ManuscriptZipBombError(
                    f"ZIP 单条目解压大小 {info.file_size} 字节超过上限 "
                    f"{max_uncompressed_bytes} 字节: {name!r}"
                )
            declared_total += info.file_size
            if declared_total > max_uncompressed_bytes:
                raise ManuscriptZipBombError(
                    f"ZIP 解压后总量超过上限 {max_uncompressed_bytes} 字节"
                    "（疑似压缩包炸弹）"
                )
            compressed_total += info.compress_size
            names.add(name.replace("\\", "/"))

        if compressed_total > 0:
            declared_ratio = declared_total / compressed_total
            if declared_ratio > max_compression_ratio:
                raise ManuscriptZipBombError(
                    f"ZIP 压缩比 {declared_ratio:.1f}:1 超过上限 "
                    f"{max_compression_ratio:.1f}:1（疑似压缩包炸弹）"
                )

        # 防御被伪造的 ZIP 头：流式读取并按实际解压字节数再次设限。
        actual_total = 0
        for info in infos:
            if info.is_dir():
                continue
            try:
                with zf.open(info, "r") as src:
                    while True:
                        chunk = src.read(_ZIP_CHUNK_BYTES)
                        if not chunk:
                            break
                        actual_total += len(chunk)
                        if actual_total > max_uncompressed_bytes:
                            raise ManuscriptZipBombError(
                                f"ZIP 实际解压总量超过上限 {max_uncompressed_bytes} 字节"
                                "（疑似压缩包炸弹）"
                            )
            except ManuscriptError:
                raise
            except (zipfile.BadZipFile, RuntimeError, OSError, EOFError) as exc:
                raise ManuscriptFormatError(
                    f"读取 .docx 容器条目失败（文件可能已损坏）: {exc}"
                ) from exc

        if compressed_total > 0 and actual_total > 0:
            actual_ratio = actual_total / compressed_total
            if actual_ratio > max_compression_ratio:
                raise ManuscriptZipBombError(
                    f"ZIP 实际压缩比 {actual_ratio:.1f}:1 超过上限 "
                    f"{max_compression_ratio:.1f}:1（疑似压缩包炸弹）"
                )

        if "word/document.xml" not in names:
            raise ManuscriptFormatError(
                "不是有效的 Word .docx 稿件：缺少 word/document.xml"
            )

        return {
            "file_size": size,
            "uncompressed_bytes": actual_total,
            "compressed_bytes": compressed_total,
            "entry_count": len(infos),
            "compression_ratio": round(
                actual_total / compressed_total, 2
            ) if compressed_total else 0.0,
        }


def _resolve_entry_path(
    docx_path: str | Path,
    sandbox: str | Path | None,
) -> Path:
    """解析入口路径：敏感凭据拒绝 + 可选 sandbox 围栏（复用现有安全实现）。"""
    from ..core import safe_resolve
    from ..tools.permissions import reject_sensitive_credential_path

    raw = str(docx_path)
    if denied := reject_sensitive_credential_path(raw):
        raise ManuscriptSecurityError(denied)
    path = Path(raw)
    if sandbox is not None:
        try:
            path = safe_resolve(path, Path(sandbox))
        except ValueError as exc:
            raise ManuscriptSecurityError(
                f"稿件路径逃出允许的沙箱目录: {raw}"
            ) from exc
    return path


# ---------------------------------------------------------------------------
# 参考文献解析
# ---------------------------------------------------------------------------

_NUMBERED_REF_RE = re.compile(r"^\s*[\[\(（]\s*(\d+)\s*[\]\)）]\s*(.+)$")
_DOTTED_NUMBER_REF_RE = re.compile(r"^\s*(\d+)[.、．]\s+(.+)$")
_YEAR_PAREN_RE = re.compile(
    r"[\(（]\s*((?:19|20)\d{2})[a-z]?(?:\s*[,;，；][^\)）]{0,40})?\s*[\)）]"
)
_YEAR_TOKEN_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})[a-z]?(?!\d)")
_DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\]\)>，,;；]+", re.IGNORECASE)
_QUOTED_TITLE_RE = re.compile(r"[\"“]([^\"”]{4,300})[\"”]")
_CJK_TYPE_MARK_RE = re.compile(r"\[(?:J|M|C|D|R|S|P|N|G|Z|EB/OL|J/OL|M/OL|C/OL)\]")
_CJK_RE = re.compile(r"[㐀-䶿一-鿿豈-﫿]")
_SENTENCE_SPLIT_RE = re.compile(r"[.。]\s+|[.。](?=[^\d])")


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _extract_title_after(text: str) -> str:
    """从作者-年份后的剩余文本中提取题名。"""
    s = text.strip(" .,:;，。：；")
    if not s:
        return ""
    marker = _CJK_TYPE_MARK_RE.search(s)
    if marker is not None:
        title = s[: marker.start()].strip(" .,:;，。：；")
        if title:
            return title
    m = _SENTENCE_SPLIT_RE.search(s)
    if m is not None:
        return s[: m.start()].strip(" .,:;，。：；")
    return s.strip(" .,:;，。：；")


def _extract_authors_before(text: str) -> str:
    """截取作者部分（去掉末尾的标点与连接词）。"""
    return text.strip(" .,;:，。；：&和")


def _parse_numbered_body(body: str) -> tuple[str, str, int | None]:
    """从编号条目正文中提取 ``(title, authors, year)``。"""
    title = ""
    authors = ""
    quoted = _QUOTED_TITLE_RE.search(body)
    if quoted is not None:
        title = quoted.group(1).strip(" .,;，。；")
        authors = _extract_authors_before(body[: quoted.start()])
    else:
        marker = _CJK_TYPE_MARK_RE.search(body)
        first_period = re.search(r"[.。]\s*", body)
        if marker is not None and first_period is not None and first_period.start() < marker.start():
            authors = _extract_authors_before(body[: first_period.start()])
            title = body[first_period.end(): marker.start()].strip(" .,;:，。；：")
        elif first_period is not None:
            authors = _extract_authors_before(body[: first_period.start()])
            rest = body[first_period.end():]
            title = _extract_title_after(rest)
        else:
            title = body.strip(" .,;，。；")

    year_match = _YEAR_TOKEN_RE.search(body)
    year = int(year_match.group(1)) if year_match is not None else None
    if not title:
        title = ""
    return title, authors, year


def _parse_author_year_body(body: str) -> tuple[str, str, int | None, str]:
    """从作者-年份条目正文中提取 ``(title, authors, year, format)``。"""
    paren = _YEAR_PAREN_RE.search(body)
    if paren is not None:
        year = int(paren.group(1))
        authors = _extract_authors_before(body[: paren.start()])
        title = _extract_title_after(body[paren.end():])
        return title, authors, year, "author-year"

    year_match = _YEAR_TOKEN_RE.search(body)
    if year_match is None:
        return "", "", None, "unknown"

    year = int(year_match.group(1))
    # GB/T 7714 作者-年份变体：作者. 题名[J]. 刊名, 2020, ...
    first_period = re.search(r"[.。]\s*", body)
    if first_period is not None and first_period.start() < year_match.start():
        authors = _extract_authors_before(body[: first_period.start()])
        title = _extract_title_after(body[first_period.end():])
        return title, authors, year, "author-year"
    title = _extract_title_after(body[: year_match.start()])
    return title, "", year, "author-year"


def _synthetic_key(
    number: int | None,
    authors: str,
    year: int | None,
    index: int,
    used: set[str],
) -> str:
    """生成唯一且可读的合成引用键。"""
    base = ""
    if authors:
        surname = _first_author_surname(authors)
        if surname:
            base = f"{surname}{year}" if year else surname
    if not base:
        base = f"ref{number}" if number is not None else f"ref{index}"
    base = re.sub(r"[^0-9a-zA-Z_\-一-鿿]+", "", base) or f"ref{index}"
    key = base
    suffix = 2
    while key.lower() in used:
        key = f"{base}_{suffix}"
        suffix += 1
    used.add(key.lower())
    return key


def _parse_reference_entry(
    raw: str,
    index: int,
    used_keys: set[str],
) -> ParsedReference:
    """解析单条参考文献；无法识别时输出 ``unparsed`` 标记而不抛错。"""
    cleaned = _collapse_ws(raw)[:MAX_REFERENCE_CHARS]
    doi_match = _DOI_RE.search(cleaned)
    doi = doi_match.group(0).rstrip(".,;，。；)）]") if doi_match is not None else ""

    label: str | None = None
    body = cleaned
    numbered = _NUMBERED_REF_RE.match(cleaned)
    if numbered is None:
        numbered = _DOTTED_NUMBER_REF_RE.match(cleaned)
    if numbered is not None:
        label = numbered.group(1)
        body = numbered.group(2).strip()
        number = int(label)
        title, authors, year = _parse_numbered_body(body)
        parse_format = "numbered"
        if not title:
            reason = "编号条目缺少可识别的题名"
            return ParsedReference(
                index=index,
                key=_synthetic_key(number, authors, year, index, used_keys),
                title="",
                authors=authors,
                year=year,
                raw=cleaned,
                label=label,
                parse_format=parse_format,
                confidence=0.0,
                parsed=False,
                unparsed=True,
                parse_status="unparsed",
                unparsed_reason=reason,
                doi=doi,
            )
        has_core = bool(year is not None and authors)
        confidence = 0.95 if has_core else (0.7 if (year is not None or authors) else 0.5)
        status = "parsed" if has_core else "partial"
        return ParsedReference(
            index=index,
            key=_synthetic_key(number, authors, year, index, used_keys),
            title=title,
            authors=authors,
            year=year,
            raw=cleaned,
            label=label,
            parse_format=parse_format,
            confidence=confidence,
            parsed=True,
            unparsed=False,
            parse_status=status,
            doi=doi,
        )

    title, authors, year, fmt = _parse_author_year_body(body)
    if fmt == "unknown" or not title:
        reason = (
            "缺少可识别的出版年份" if fmt == "unknown" else "未能提取题名"
        )
        return ParsedReference(
            index=index,
            key=_synthetic_key(None, authors, year, index, used_keys),
            title=title,
            authors=authors,
            year=year,
            raw=cleaned,
            label=label,
            parse_format="unknown",
            confidence=0.0,
            parsed=False,
            unparsed=True,
            parse_status="unparsed",
            unparsed_reason=reason,
            doi=doi,
        )
    if authors and year is not None:
        confidence = 0.9
        status = "parsed"
    elif year is not None:
        confidence = 0.65
        status = "partial"
    else:
        confidence = 0.45
        status = "partial"
    return ParsedReference(
        index=index,
        key=_synthetic_key(None, authors, year, index, used_keys),
        title=title,
        authors=authors,
        year=year,
        raw=cleaned,
        label=label,
        parse_format=fmt,
        confidence=confidence,
        parsed=True,
        unparsed=False,
        parse_status=status,
        doi=doi,
    )


# ---------------------------------------------------------------------------
# 与外部 .bib 合并/关联
# ---------------------------------------------------------------------------


def _norm_title(text: str) -> str:
    return re.sub(r"[^0-9a-z㐀-䶿一-鿿]+", "", (text or "").lower())


def _first_author_surname(authors: str) -> str:
    s = (authors or "").strip()
    if not s:
        return ""
    s = re.split(r"\band\b|;|；|、|&|等", s, maxsplit=1, flags=re.IGNORECASE)[0]
    s = re.split(r"[,，]", s, maxsplit=1)[0]
    s = s.strip(" .,;:，。；：")
    if _CJK_RE.search(s):
        m = _CJK_RE.search(s)
        return m.group(0)[:2] if m is not None else ""
    tokens = re.findall(r"[A-Za-z]+", s)
    return tokens[-1].lower() if tokens else ""


def _clean_bib_field(value: str, *, is_authors: bool = False) -> str:
    return _clean_bibtex_text(value or "", is_authors=is_authors).strip()


def _match_score(ref: ParsedReference, entry: Reference) -> tuple[int, str]:
    """返回 ``(score, matched_by)``；0 表示不匹配。"""
    bib_doi = (entry.doi or "").strip().lower().rstrip(".,;")
    if ref.doi and bib_doi and ref.doi.lower().rstrip(".,;") == bib_doi:
        return 100, "doi"

    ref_title = _norm_title(ref.title)
    bib_title = _norm_title(_clean_bib_field(entry.title))
    if len(ref_title) >= 6 and len(bib_title) >= 6:
        if ref_title == bib_title:
            return 90, "title"
        shorter, longer = sorted((ref_title, bib_title), key=len)
        if len(shorter) >= 8 and shorter in longer and len(shorter) / len(longer) >= 0.7:
            return 75, "title"

    if ref.year is not None and entry.year and int(entry.year) == int(ref.year):
        ref_surname = _first_author_surname(ref.authors)
        bib_surname = _first_author_surname(
            _clean_bib_field(entry.authors, is_authors=True)
        )
        if ref_surname and bib_surname and (
            ref_surname == bib_surname
            or (len(ref_surname) >= 2 and ref_surname in bib_surname)
            or (len(bib_surname) >= 2 and bib_surname in ref_surname)
        ):
            return 50, "author_year"
    return 0, ""


def _merge_references_with_bib(
    refs: list[ParsedReference],
    bib_path: str | Path,
    warnings: list[str],
) -> dict[str, Any]:
    bib_file = Path(bib_path)
    info: dict[str, Any] = {
        "path": str(bib_file),
        "entry_count": 0,
        "matched_reference_count": 0,
        "unmatched_reference_indices": [],
        "unmatched_bib_keys": [],
    }
    if not bib_file.exists():
        warnings.append(f"外部 .bib 文件不存在，已跳过合并: {bib_file}")
        return info
    try:
        entries = parse_bibtex(str(bib_file))
    except Exception as exc:  # noqa: BLE001 — 外部 .bib 损坏不应阻断稿件解析
        warnings.append(f"解析外部 .bib 失败，已跳过合并: {exc}")
        return info
    info["entry_count"] = len(entries)
    if not entries:
        warnings.append(f"未能从外部 .bib 解析出任何条目: {bib_file}")
        return info

    used_bib: set[int] = set()
    matched_refs = 0
    unmatched_refs: list[int] = []
    for ref in refs:
        best_idx = -1
        best_score = 0
        best_by = ""
        for i, entry in enumerate(entries):
            if i in used_bib:
                continue
            score, matched_by = _match_score(ref, entry)
            if score > best_score:
                best_idx, best_score, best_by = i, score, matched_by
        if best_idx < 0:
            unmatched_refs.append(ref.index)
            continue
        entry = entries[best_idx]
        used_bib.add(best_idx)
        matched_refs += 1
        ref.bib_key = entry.key
        ref.matched_by = best_by
        if not ref.title:
            ref.title = _clean_bib_field(entry.title)
        if not ref.authors:
            ref.authors = _clean_bib_field(entry.authors, is_authors=True)
        if ref.year is None and entry.year:
            ref.year = int(entry.year)
        if not ref.doi and entry.doi:
            ref.doi = entry.doi
        # 命中 .bib 后提升置信度，并依据补全后的字段重判状态。
        ref.confidence = max(ref.confidence, 0.95 if best_score >= 90 else 0.85)
        if ref.title and (ref.authors or ref.year is not None):
            ref.parsed = True
            ref.unparsed = False
            ref.parse_status = "parsed"
            ref.unparsed_reason = ""
        # 用 .bib key 作为规范 key（保持唯一）
        if entry.key:
            ref.key = entry.key

    info["matched_reference_count"] = matched_refs
    info["unmatched_reference_indices"] = unmatched_refs
    info["unmatched_bib_keys"] = [
        entries[i].key for i in range(len(entries)) if i not in used_bib
    ]
    return info


# ---------------------------------------------------------------------------
# 章节 / 标题 / 图表标题识别
# ---------------------------------------------------------------------------

_SECTION_KEYWORDS = frozenset({
    "abstract", "introduction", "methods", "method", "methodology",
    "materials and methods", "results", "discussion", "conclusion", "conclusions",
    "acknowledgements", "acknowledgments", "background", "related work", "appendix",
    "摘要", "引言", "前言", "方法", "结果", "讨论", "结论", "致谢", "参考文献",
})

_REFERENCE_HEADINGS = frozenset(_REFERENCES_HEADINGS) | {"reference", "bibliography"}

_CAPTION_FIGURE_RE = re.compile(
    r"^\s*(?:Figure|Fig\.?|图)\s*(\d+)\s*(?:[:.：、．]\s*|\s+)(.+)$",
    re.IGNORECASE,
)
_CAPTION_TABLE_RE = re.compile(
    r"^\s*(?:Table|Tab\.?|表)\s*(\d+)\s*(?:[:.：、．]\s*|\s+)(.+)$",
    re.IGNORECASE,
)
_CAPTION_REF_VERB_RE = re.compile(
    r"^(?:shows?|illustrates?|presents?|depicts?|gives?|lists?|summari[sz]es?|"
    r"is|are|was|were|and|to|in|of|a|an|the|for|with|compares?|reports?|"
    r"所|展示|给出|显示|表明|说明|列出|为|是|和|与|中|的|及)(?![A-Za-z])",
    re.IGNORECASE,
)
_FIG_REF_RE = re.compile(
    r"(?:图\s*|(?:Figure|Fig\.?)\s*)(\d+)(?:\s*[-–~至]\s*(\d+))?",
    re.IGNORECASE,
)
_TAB_REF_RE = re.compile(
    r"(?:表\s*|(?:Table|Tab\.?)\s*)(\d+)(?:\s*[-–~至]\s*(\d+))?",
    re.IGNORECASE,
)
_CITATION_BRACKET_RE = re.compile(r"\[\s*\d+(?:\s*[-–,，]\s*\d+)*\s*\]")

_UNIT_ALTERNATION = (
    r"(?:%|‰|℃|°C|"
    r"(?:MPa|kPa|GPa|Pa|mm|cm|km|m|kg|mg|μg|µg|g|mL|L|min|h|d|ms|s|"
    r"kN|N|kJ|MJ|J|kW|MW|W|kV|mV|V|mA|A|kHz|MHz|Hz|mol|mmol|ppm|ppb|dB|°)"
    r"(?![A-Za-z]))"
)
_NUMBER_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_.])"
    r"([-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?)"
    r"(?!\d|\.\d)"
    r"(?:\s*(" + _UNIT_ALTERNATION + r"))?"
)
_FULL_CELL_NUMBER_RE = re.compile(
    r"^\s*([-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?)"
    r"\s*(" + _UNIT_ALTERNATION + r")?\s*$"
)


def _heading_level(text: str, style_name: str) -> int:
    """判断段落是否为标题并返回级别（0 表示非标题）。"""
    st = (style_name or "").strip().lower()
    if st.startswith("heading"):
        m = re.search(r"(\d+)", st)
        return int(m.group(1)) if m is not None else 1
    if st.startswith("标题"):
        m = re.search(r"(\d+)", st)
        return int(m.group(1)) if m is not None else 1
    if st in ("title", "subtitle"):
        return 1

    raw = (text or "").strip()
    if not raw or len(raw) > 80:
        return 0
    if _CAPTION_FIGURE_RE.match(raw) or _CAPTION_TABLE_RE.match(raw):
        return 0
    if raw.endswith(("。", ".", "；", ";", "，", ",")):
        return 0
    norm = _normalize_heading_text(raw)
    if norm in _REFERENCE_HEADINGS or norm in _SECTION_KEYWORDS:
        return 1
    m = re.match(r"^(\d+(?:\.\d+)*)[\.、．]?\s+\S", raw)
    if m is not None:
        return m.group(1).count(".") + 1
    if re.match(r"^[一二三四五六七八九十]+[、.．]\s*\S", raw):
        return 1
    if re.match(r"^第[一二三四五六七八九十百\d]+[章节部分]\s*\S", raw):
        return 1
    return 0


def _parse_caption(text: str) -> tuple[str, int, str] | None:
    """识别图/表标题，返回 ``("figure"|"table", number, caption_text)``。"""
    raw = (text or "").strip()
    if not raw or len(raw) > 300:
        return None
    m = _CAPTION_FIGURE_RE.match(raw)
    kind = "figure"
    if m is None:
        m = _CAPTION_TABLE_RE.match(raw)
        kind = "table"
    if m is None:
        return None
    rest = m.group(2).strip()
    if not rest or _CAPTION_REF_VERB_RE.match(rest):
        return None
    return kind, int(m.group(1)), rest


def _is_reference_heading(text: str) -> bool:
    return _normalize_heading_text(text) in _REFERENCE_HEADINGS


# ---------------------------------------------------------------------------
# 数值提取
# ---------------------------------------------------------------------------


def _parse_unit(unit: str | None) -> str:
    if not unit:
        return ""
    return unit.strip()


def _to_float(raw: str) -> float | None:
    try:
        return float(raw.replace(",", ""))
    except (TypeError, ValueError):
        return None


def _extract_text_numeric_values(
    text: str,
    paragraph_index: int,
    out: list[NumericValue],
    warnings: list[str],
) -> None:
    """从正文段落中提取带/不带单位的关键数值。"""
    masked = _CITATION_BRACKET_RE.sub(" ", text)
    masked = _FIG_REF_RE.sub(" ", masked)
    masked = _TAB_REF_RE.sub(" ", masked)
    for m in _NUMBER_TOKEN_RE.finditer(masked):
        if len(out) >= MAX_NUMERIC_VALUES:
            warning = f"关键数值提取达到上限 {MAX_NUMERIC_VALUES}，后续数值已截断"
            if warning not in warnings:
                warnings.append(warning)
            return
        raw_num = m.group(1)
        value = _to_float(raw_num)
        if value is None:
            continue
        unit = _parse_unit(m.group(2))
        start, end = m.start(), m.end()
        context = _collapse_ws(masked[max(0, start - 25): min(len(masked), end + 25)])
        out.append(NumericValue(
            raw=raw_num + ((" " + unit) if unit else ""),
            value=value,
            unit=unit,
            source="text",
            context=context,
            paragraph_index=paragraph_index,
        ))


def _parse_table_cell_number(cell_text: str) -> tuple[str, float, str] | None:
    m = _FULL_CELL_NUMBER_RE.match(cell_text or "")
    if m is None:
        return None
    value = _to_float(m.group(1))
    if value is None:
        return None
    unit = _parse_unit(m.group(2))
    return m.group(1) + ((" " + unit) if unit else ""), value, unit


# ---------------------------------------------------------------------------
# 文档解析主流程
# ---------------------------------------------------------------------------


def _load_document(path: Path) -> Any:
    try:
        from docx import Document
    except ImportError as exc:  # pragma: no cover - python-docx 为声明依赖
        raise ManuscriptFormatError(
            "未安装 python-docx，无法解析 DOCX 稿件"
        ) from exc
    try:
        return Document(str(path))
    except Exception as exc:  # noqa: BLE001 — 损坏/非 Word 内容给出清晰错误
        raise ManuscriptFormatError(f"解析 DOCX 稿件失败: {exc}") from exc


def parse_manuscript(
    docx_path: str | Path,
    *,
    bib_path: str | Path | None = None,
    sandbox: str | Path | None = None,
    max_file_bytes: int = MAX_MANUSCRIPT_FILE_BYTES,
    max_uncompressed_bytes: int = MAX_MANUSCRIPT_UNCOMPRESSED_BYTES,
    max_compression_ratio: float = MAX_MANUSCRIPT_ZIP_RATIO,
    max_entries: int = MAX_MANUSCRIPT_ZIP_ENTRIES,
) -> ManuscriptDocument:
    """解析外部 .docx 稿件为规范化结构。

    Args:
        docx_path: 稿件路径（.docx）。
        bib_path: 可选外部 .bib 文件，用于合并/关联参考文献条目。
        sandbox: 可选沙箱根目录；设置时稿件路径必须落在其内。
        max_file_bytes / max_uncompressed_bytes / max_compression_ratio /
            max_entries: 入口安全上限，默认取模块常量。

    Raises:
        ManuscriptFormatError: 文件不存在/类型不支持/损坏/非 Word 文档。
        ManuscriptSecurityError: 路径越界或敏感路径。
        ManuscriptSizeError: 文件超过大小上限。
        ManuscriptZipBombError: ZIP 条目数/解压总量/压缩比超限。
        ManuscriptPathTraversalError: ZIP 条目路径穿越。
    """
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    from ..tools.doc_reader import _extract_oxml_text

    path = _resolve_entry_path(docx_path, sandbox)
    container = validate_docx_container(
        path,
        max_file_bytes=max_file_bytes,
        max_uncompressed_bytes=max_uncompressed_bytes,
        max_compression_ratio=max_compression_ratio,
        max_entries=max_entries,
    )
    doc = _load_document(path)

    w_t = qn("w:t")
    m_t = "{http://schemas.openxmlformats.org/officeDocument/2006/math}t"
    w_tab = qn("w:tab")
    w_br = qn("w:br")
    p_tag = qn("w:p")
    tbl_tag = qn("w:tbl")
    m_omath_tag = "{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath"
    m_omath_para_tag = "{http://schemas.openxmlformats.org/officeDocument/2006/math}oMathPara"

    def _oxml_text(el: Any) -> str:
        return _extract_oxml_text(el, w_t=w_t, m_t=m_t, w_tab=w_tab, w_br=w_br).strip()

    sections: list[Section] = []
    paragraphs: list[ParagraphRecord] = []
    tables: list[ParsedTable] = []
    figure_captions: list[ParsedFigure] = []
    table_caption_records: list[tuple[int, int, str, str, int]] = []
    # (number, paragraph_index, full_text, caption_text, block_index)

    warnings: list[str] = []
    raw_refs: list[tuple[int, str]] = []
    references_heading: str | None = None
    refs_heading_level = 1
    in_references = False
    current_section: int | None = None
    block_index = 0

    for child in doc.element.body:
        if child.tag in (p_tag, m_omath_tag, m_omath_para_tag):
            para = Paragraph(child, doc)
            text = _oxml_text(child)
            if not text:
                text = (para.text or "").strip()
            style_name = ""
            try:
                style_name = str(getattr(getattr(para, "style", None), "name", "") or "")
            except Exception:  # noqa: BLE001 — 样式缺失不影响正文读取
                style_name = ""
            p_index = len(paragraphs)
            level = _heading_level(text, style_name) if text else 0

            if level > 0 and text:
                norm = _normalize_heading_text(text)
                if norm in _REFERENCE_HEADINGS:
                    in_references = True
                    references_heading = text
                    refs_heading_level = level
                elif in_references and level <= refs_heading_level:
                    in_references = False
                sections.append(Section(title=text, level=level, normalized=norm))
                current_section = len(sections) - 1
                paragraphs.append(ParagraphRecord(
                    index=p_index,
                    text=text,
                    style=style_name,
                    kind="heading",
                    section=current_section,
                    block_index=block_index,
                ))
            elif text and in_references:
                raw_refs.append((p_index, text))
                paragraphs.append(ParagraphRecord(
                    index=p_index,
                    text=text,
                    style=style_name,
                    kind="reference",
                    section=current_section,
                    block_index=block_index,
                ))
            elif text:
                caption = _parse_caption(text)
                if caption is not None:
                    kind_cap, number, cap_text = caption
                    paragraphs.append(ParagraphRecord(
                        index=p_index,
                        text=text,
                        style=style_name,
                        kind="caption",
                        section=current_section,
                        block_index=block_index,
                    ))
                    if kind_cap == "figure":
                        figure_captions.append(ParsedFigure(
                            number=number,
                            caption=text,
                            caption_text=cap_text,
                            paragraph_index=p_index,
                        ))
                    else:
                        table_caption_records.append(
                            (number, p_index, text, cap_text, block_index)
                        )
                else:
                    paragraphs.append(ParagraphRecord(
                        index=p_index,
                        text=text,
                        style=style_name,
                        kind="body",
                        section=current_section,
                        block_index=block_index,
                    ))
                if current_section is not None and sections[current_section].paragraph_indices is not None:
                    sections[current_section].paragraph_indices.append(p_index)
            block_index += 1
        elif child.tag == tbl_tag:
            table = Table(child, doc)
            rows: list[list[str]] = []
            for row in table.rows:
                cells = [_oxml_text(cell._tc) for cell in row.cells]
                if any(cells):
                    rows.append(cells)
            tables.append(ParsedTable(
                number=len(tables) + 1,
                caption="",
                caption_text="",
                caption_paragraph_index=None,
                block_index=block_index,
                rows=rows,
                header=rows[0] if rows else [],
                numeric_cells=[],
            ))
            block_index += 1

    # 图/表标题去重检查
    seen_fig_nums: set[int] = set()
    for fig in figure_captions:
        if fig.number in seen_fig_nums:
            warnings.append(f"图编号重复: 图 {fig.number}")
        seen_fig_nums.add(fig.number)
    seen_tab_cap_nums: set[int] = set()
    for cap in table_caption_records:
        if cap[0] in seen_tab_cap_nums:
            warnings.append(f"表标题编号重复: 表 {cap[0]}")
        seen_tab_cap_nums.add(cap[0])

    # 将表标题匹配到表格
    used_caption_idx: set[int] = set()
    for tbl in tables:
        chosen: int | None = None
        for i, cap in enumerate(table_caption_records):
            if i in used_caption_idx:
                continue
            if cap[0] == tbl.number:
                chosen = i
                break
        if chosen is None:
            for i, cap in enumerate(table_caption_records):
                if i in used_caption_idx:
                    continue
                if abs(cap[4] - tbl.block_index) <= 1:
                    chosen = i
                    break
        if chosen is not None:
            used_caption_idx.add(chosen)
            _, p_idx, full_text, cap_text, _ = table_caption_records[chosen]
            tbl.caption = full_text
            tbl.caption_text = cap_text
            tbl.caption_paragraph_index = p_idx

    # 参考文献解析与 .bib 合并
    used_keys: set[str] = set()
    references = [
        _parse_reference_entry(raw, idx, used_keys)
        for idx, (_p_idx, raw) in enumerate(raw_refs, start=1)
    ]
    bib_info: dict[str, Any] = {
        "path": str(bib_path) if bib_path else None,
        "entry_count": 0,
        "matched_reference_count": 0,
        "unmatched_reference_indices": [],
        "unmatched_bib_keys": [],
    }
    if bib_path is not None:
        bib_info = _merge_references_with_bib(references, bib_path, warnings)

    if not references_heading:
        warnings.append("未找到参考文献章节（References / 参考文献），参考文献列表为空")
    for ref in references:
        if ref.unparsed:
            snippet = ref.raw[:80] + ("..." if len(ref.raw) > 80 else "")
            warnings.append(
                f"未能解析参考文献条目 #{ref.index}（已降级为提示，不阻断）: "
                f"{snippet}（原因: {ref.unparsed_reason}）"
            )

    # 正文图表引用映射
    body_paragraphs = [p for p in paragraphs if p.kind == "body"]
    figure_references: list[NumberRef] = []
    table_references: list[NumberRef] = []
    seen_fig_ref: set[tuple[int, int]] = set()
    seen_tab_ref: set[tuple[int, int]] = set()

    def _collect_refs(
        pattern: re.Pattern[str],
        prec: ParagraphRecord,
        out: list[NumberRef],
        seen: set[tuple[int, int]],
    ) -> None:
        for m in pattern.finditer(prec.text):
            lo = int(m.group(1))
            hi = int(m.group(2)) if m.group(2) else lo
            if hi < lo or hi - lo > 10:
                nums = [lo]
            else:
                nums = list(range(lo, hi + 1))
            for num in nums:
                if num <= 0:
                    continue
                key = (num, prec.index)
                if key in seen:
                    continue
                seen.add(key)
                snippet = _collapse_ws(
                    prec.text[max(0, m.start() - 20): min(len(prec.text), m.end() + 20)]
                )
                out.append(NumberRef(
                    number=num, paragraph_index=prec.index, snippet=snippet
                ))

    for prec in body_paragraphs:
        _collect_refs(_FIG_REF_RE, prec, figure_references, seen_fig_ref)
        _collect_refs(_TAB_REF_RE, prec, table_references, seen_tab_ref)

    fig_caption_nums = sorted({f.number for f in figure_captions})
    fig_ref_nums = sorted({r.number for r in figure_references})
    tab_caption_nums = sorted(
        {cap[0] for cap in table_caption_records}
    )
    tab_ref_nums = sorted({r.number for r in table_references})
    numbering = {
        "figures": {
            "captions": fig_caption_nums,
            "referenced": fig_ref_nums,
            "uncaptioned_refs": sorted(set(fig_ref_nums) - set(fig_caption_nums)),
            "uncited_captions": sorted(set(fig_caption_nums) - set(fig_ref_nums)),
        },
        "tables": {
            "captions": tab_caption_nums,
            "referenced": tab_ref_nums,
            "uncaptioned_refs": sorted(set(tab_ref_nums) - set(tab_caption_nums)),
            "uncited_captions": sorted(set(tab_caption_nums) - set(tab_ref_nums)),
        },
    }
    for n in numbering["figures"]["uncaptioned_refs"]:
        warnings.append(f"正文引用了图 {n}，但未找到对应的图标题")
    for n in numbering["tables"]["uncaptioned_refs"]:
        warnings.append(f"正文引用了表 {n}，但未找到对应的表标题")

    # 数值提取（正文 + 表格）
    numeric_values: list[NumericValue] = []
    for prec in body_paragraphs:
        _extract_text_numeric_values(prec.text, prec.index, numeric_values, warnings)
    for tbl in tables:
        for r_idx, row in enumerate(tbl.rows):
            for c_idx, cell_text in enumerate(row):
                parsed_cell = _parse_table_cell_number(cell_text)
                if parsed_cell is None:
                    continue
                raw_cell, value, unit = parsed_cell
                tbl.numeric_cells.append(NumericCell(
                    row=r_idx, col=c_idx, raw=raw_cell, value=value, unit=unit
                ))
                if len(numeric_values) < MAX_NUMERIC_VALUES:
                    numeric_values.append(NumericValue(
                        raw=raw_cell,
                        value=value,
                        unit=unit,
                        source="table",
                        context=_collapse_ws(
                            f"table {tbl.number} row {r_idx + 1} col {c_idx + 1}: {cell_text}"
                        ),
                        table_number=tbl.number,
                        row=r_idx,
                        col=c_idx,
                    ))
                else:
                    warning = f"关键数值提取达到上限 {MAX_NUMERIC_VALUES}，后续数值已截断"
                    if warning not in warnings:
                        warnings.append(warning)

    body_text = "\n".join(p.text for p in paragraphs if p.kind in ("body", "caption"))
    stats = {
        "paragraph_count": len(paragraphs),
        "body_paragraph_count": len(body_paragraphs),
        "section_count": len(sections),
        "table_count": len(tables),
        "figure_caption_count": len(figure_captions),
        "reference_count": len(references),
        "unparsed_reference_count": sum(1 for r in references if r.unparsed),
        "partial_reference_count": sum(1 for r in references if r.parse_status == "partial"),
        "numeric_value_count": len(numeric_values),
    }

    return ManuscriptDocument(
        source_path=str(path),
        container=container,
        sections=sections,
        paragraphs=paragraphs,
        body_text=body_text,
        references=references,
        references_heading=references_heading,
        bib=bib_info,
        tables=tables,
        figures=figure_captions,
        figure_references=figure_references,
        table_references=table_references,
        numbering=numbering,
        numeric_values=numeric_values,
        warnings=warnings,
        stats=stats,
    )


__all__ = [
    "MAX_MANUSCRIPT_FILE_BYTES",
    "MAX_MANUSCRIPT_UNCOMPRESSED_BYTES",
    "MAX_MANUSCRIPT_ZIP_RATIO",
    "MAX_MANUSCRIPT_ZIP_ENTRIES",
    "ManuscriptError",
    "ManuscriptFormatError",
    "ManuscriptSecurityError",
    "ManuscriptSizeError",
    "ManuscriptZipBombError",
    "ManuscriptPathTraversalError",
    "Section",
    "ParagraphRecord",
    "ParsedReference",
    "NumericCell",
    "ParsedTable",
    "ParsedFigure",
    "NumberRef",
    "NumericValue",
    "ManuscriptDocument",
    "validate_docx_container",
    "parse_manuscript",
]
