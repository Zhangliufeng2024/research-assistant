"""SQLite FTS5-backed project source library with stable retrieval anchors.

Files (PDF/DOCX/MD/TXT/BibTeX) are parsed into page/paragraph chunks and made
searchable.  Every chunk carries a stable anchor (file, page, index, hash) so
agents and the UI can cite exactly where evidence came from.

向量检索：配置 ``RA_EMBEDDING_MODEL`` 时使用 OpenAI-compatible 真实向量，
未配置或服务不可用时直接走 SQLite FTS5 + BM25（含中文 bigram 切词），返回 ``mode="fts"``。
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import sqlite3
import threading
import time
import uuid
import zlib
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..core import safe_resolve
from ..kernel.embeddings import EmbeddingProvider, embedding_provider_from_env

logger = logging.getLogger(__name__)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


_MAX_REAL_VECTOR_CANDIDATES = 8_000
_MAX_EMBEDDING_CACHE_ENTRIES = 10_000

_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_MIXED_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]+|[A-Za-z0-9._-]+")
_MD_HEADING_RE = re.compile(r"^#{1,6}\s+\S")
_NUM_HEADING_RE = re.compile(r"^(?:\d+(?:\.\d+)*\.?|[IVXLCDM]+\.)\s+\S")
_ZH_HEADING_RE = re.compile(
    r"^(?:[一二三四五六七八九十]+[、.]|第[一二三四五六七八九十\d]+[章节])\s*\S"
)
_STANDARD_CLAUSE_PATTERNS = (
    re.compile(r"^第\s*(\d+(?:\.\d+)*)\s*条(?:\s*(.*))?$"),
    re.compile(r"^(?:Section|Clause|Art\.?|Article|§)\s*(\d+(?:\.\d+)*)(?:\s*(.*))?$", re.IGNORECASE),
    re.compile(r"^(\d+(?:\.\d+){1,4})(?:\s+(.*)|(?=[\u4e00-\u9fff])(.*)|$)$"),
)
_CLAUSE_QUERY_RE = re.compile(
    r"(?:第\s*(\d+(?:\.\d+)*)\s*条|(?:Section|Clause|Art\.?|Article|§)\s*(\d+(?:\.\d+)*)|\b(\d+(?:\.\d+)+)\b)",
    re.IGNORECASE,
)
_KNOWN_SECTION_TITLES = frozenset({
    "abstract",
    "introduction",
    "related work",
    "background",
    "methods",
    "methodology",
    "materials and methods",
    "experimental",
    "experiments",
    "results",
    "discussion",
    "results and discussion",
    "conclusion",
    "conclusions",
    "acknowledgments",
    "acknowledgements",
    "references",
    "appendix",
    "摘要",
    "引言",
    "研究背景",
    "相关工作",
    "实验方法",
    "材料与方法",
    "方法",
    "结果",
    "讨论",
    "结果与讨论",
    "结论",
    "致谢",
    "参考文献",
})


def _cosine(left: list[float], right: list[float]) -> float:
    return sum(a * b for a, b in zip(left, right, strict=False))


#: 模块级惰性 provider 单例；缓存 ``None`` 表示「未配置」同样只探测一次。
_EMBEDDER_LOCK = threading.Lock()
_EMBEDDER_CACHE: list[EmbeddingProvider | None] = []


def _get_embedder() -> EmbeddingProvider | None:
    """Return the configured real-vector provider, or ``None`` when unconfigured.

    ``embedding_provider_from_env()`` 只在首次调用时执行；初始化异常（缺依赖、
    配置写错等）按「无 provider」缓存，检索直接走 FTS5 + BM25。
    """
    if _EMBEDDER_CACHE:
        return _EMBEDDER_CACHE[0]
    with _EMBEDDER_LOCK:
        if not _EMBEDDER_CACHE:
            try:
                _EMBEDDER_CACHE.append(embedding_provider_from_env())
            except Exception as exc:  # pragma: no cover - 防御性兜底
                logger.warning("向量 provider 初始化失败，降级为 FTS5 检索: %s", exc)
                _EMBEDDER_CACHE.append(None)
    return _EMBEDDER_CACHE[0]


def _reset_embedder_cache() -> None:
    """Clear the cached provider (tests / 运行期切换 embedding 配置时使用)."""
    with _EMBEDDER_LOCK:
        _EMBEDDER_CACHE.clear()


def _embed_texts(texts: list[str]) -> list[list[float]]:
    """批量生成真实 chunk 向量；未配置或调用失败时返回空列表（不写伪向量）。"""
    items = list(texts)
    if not items:
        return []
    embedder = _get_embedder()
    if embedder is None:
        return []
    try:
        vectors = embedder.embed_many(items)
        if len(vectors) == len(items) and all(vector for vector in vectors):
            return [[float(value) for value in vector] for vector in vectors]
        logger.warning("向量服务返回结果数量不匹配，跳过向量写入")
    except Exception as exc:
        logger.warning("批量向量生成失败，跳过向量写入: %s", exc)
    return []


def _query_vector(query: str) -> list[float] | None:
    """生成真实查询向量；未配置或调用失败时返回 ``None``（走 FTS5 + BM25）。"""
    embedder = _get_embedder()
    if embedder is None:
        return None
    try:
        vector = embedder.embed(query)
    except Exception as exc:
        logger.warning("查询向量生成失败，降级为 FTS5 检索: %s", exc)
        return None
    if not vector:
        return None
    return [float(value) for value in vector]


def _best_semantic_score(query_vector: list[float], stored: list[float]) -> float | None:
    """Compute normalized cosine similarity when vector dimensions match."""
    if len(query_vector) != len(stored):
        return None  # 维度不一致（如旧库遗留向量）→ 跳过该候选，避免余弦错配
    stored_norm = math.sqrt(sum(float(value) ** 2 for value in stored))
    query_norm = math.sqrt(sum(value * value for value in query_vector))
    if not stored_norm or not query_norm:
        return None
    return _cosine(query_vector, stored) / (query_norm * stored_norm)


def query_terms(text: str, *, max_terms: int = 24) -> list[str]:
    """切分检索查询：英文按词，中文按 2-gram（单字保留）。

    FTS5 默认分词器不切分中文，``query.split()`` 对整句中文只产出一个
    token，MATCH 几乎必然零命中；这里把中文串拆成 bigram 提升召回率。
    """
    raw = (text or "").strip()
    if not raw:
        return []
    terms: list[str] = []
    for word in raw.split():
        if _CJK_RE.search(word):
            for tok in _MIXED_TOKEN_RE.findall(word):
                if _CJK_RE.fullmatch(tok):
                    if len(tok) == 1:
                        terms.append(tok)
                    else:
                        terms.extend(tok[i : i + 2] for i in range(len(tok) - 1))
                else:
                    cleaned = tok.strip("._-")
                    if cleaned:
                        terms.append(cleaned)
        else:
            # 标点/引号切词：'alpha:"beta"' 应产出 alpha、beta 两个词，
            # 而不是拼成一个必然零命中的 'alphabeta'。
            for cleaned in re.findall(r"[\w\-.]+", word):
                if cleaned:
                    terms.append(cleaned)
    seen: set[str] = set()
    unique: list[str] = []
    for term in terms:
        key = term.lower()
        if key and key not in seen:
            seen.add(key)
            unique.append(term)
    return unique[:max_terms]


def _is_heading(line: str) -> bool:
    """Return True when *line* looks like a section or subsection heading."""
    stripped = line.strip()
    if not stripped or len(stripped) > 100:
        return False
    if _MD_HEADING_RE.match(stripped):
        return True
    if stripped.endswith((".", "。", ";", "；", ",", "，")):
        return False
    if _NUM_HEADING_RE.match(stripped) or _ZH_HEADING_RE.match(stripped):
        return True
    normalized = stripped.rstrip(":：").strip().lower()
    return normalized in _KNOWN_SECTION_TITLES


def _extract_standard_clause(line: str) -> tuple[str, str] | None:
    """Extract ``(clause_id, section_title)`` from an engineering standard line."""
    stripped = line.strip()
    if not stripped:
        return None
    for pattern in _STANDARD_CLAUSE_PATTERNS:
        m = pattern.match(stripped)
        if m:
            clause_id = m.group(1).strip(".")
            title = stripped[:80].strip()
            return clause_id, title
    return None


def _extract_clause_query(query: str) -> str | None:
    """Extract a normalized clause number like ``4.2.3`` from a user query."""
    m = _CLAUSE_QUERY_RE.search(query or "")
    if not m:
        return None
    for grp in m.groups():
        if grp:
            return grp.strip(".")
    return None


def _chunk_units_structured(
    units: list[tuple[int | None, str]],
    *,
    source_type: str = "general",
) -> list[tuple[int | None, int | None, str, str, str]]:
    """Merge paragraph/page units into chunks with heading, section_title, and clause_id."""
    is_standard = str(source_type or "general").strip().lower() == "standard"
    chunks: list[tuple[int | None, int | None, str, str, str]] = []
    buf: list[str] = []
    buf_page_start: int | None = None
    buf_page_end: int | None = None
    current_heading: str | None = None
    current_section_title = ""
    current_clause_id = ""
    chunk_section_title = ""
    chunk_clause_id = ""
    size = 0

    def flush() -> None:
        nonlocal size, buf_page_start, buf_page_end, chunk_section_title, chunk_clause_id
        if buf:
            chunks.append((
                buf_page_start,
                buf_page_end,
                "\n".join(buf),
                chunk_section_title or current_section_title,
                chunk_clause_id or current_clause_id,
            ))
            buf.clear()
            size = 0
            buf_page_start = None
            buf_page_end = None
            chunk_section_title = ""
            chunk_clause_id = ""

    for page, text in units:
        for para in text.split("\n"):
            para = para.strip()
            if not para:
                continue
            clause_info = _extract_standard_clause(para) if is_standard else None
            is_heading = _is_heading(para)

            if clause_info is not None:
                if buf:
                    flush()
                current_clause_id, current_section_title = clause_info
                chunk_clause_id, chunk_section_title = clause_info
                current_heading = current_section_title
            elif size + len(para) > 1500 and size > 0:
                flush()

            if not buf and current_heading and not is_heading and clause_info is None:
                buf.append(current_heading)
                size += len(current_heading)
                chunk_section_title = current_section_title
                chunk_clause_id = current_clause_id
            if page is not None:
                if buf_page_start is None:
                    buf_page_start = page
                buf_page_end = page
            buf.append(para)
            size += len(para)
            if is_heading and clause_info is None:
                current_heading = para
                if not current_section_title:
                    current_section_title = para[:80]
                elif not is_standard:
                    current_section_title = para[:80]
                if not chunk_section_title:
                    chunk_section_title = current_section_title
    flush()
    return chunks


def _chunk_units(
    units: list[tuple[int | None, str]],
) -> list[tuple[int | None, int | None, str]]:
    """Merge paragraph/page units into ~1500-char chunks with heading context and page spans."""
    return [
        (ps, pe, text)
        for ps, pe, text, _sec, _cid in _chunk_units_structured(units, source_type="general")
    ]


def _escape_like(value: str) -> str:
    """Escape SQLite LIKE wildcards (\\, %, _) for ESCAPE '\\'."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _read_text_with_fallback(path: Path) -> str:
    """Read text files trying UTF-8 first, then GB18030, then lossy UTF-8."""
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


class SourceStore:
    """Per-project source library stored next to the platform database."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._embedding_cache: OrderedDict[tuple[int, str, int, int], list[float]] = OrderedDict()
        self._initialize()

    def _get_cached_embedding(
        self,
        chunk_id: int,
        chunk_hash: str,
        raw_json: str,
    ) -> list[float] | None:
        key = (chunk_id, chunk_hash, len(raw_json), zlib.crc32(raw_json.encode("utf-8")))
        cached = self._embedding_cache.get(key)
        if cached is not None:
            self._embedding_cache.move_to_end(key)
            return cached
        parsed = json.loads(raw_json)
        if not isinstance(parsed, list):
            return None
        vec = [float(v) for v in parsed]
        self._embedding_cache[key] = vec
        if len(self._embedding_cache) > _MAX_EMBEDDING_CACHE_ENTRIES:
            self._embedding_cache.popitem(last=False)
        return vec

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        try:
            yield conn
        except BaseException:
            conn.rollback()
            raise
        else:
            conn.commit()
        finally:
            conn.close()

    def _initialize(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sources (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    chunk_count INTEGER NOT NULL DEFAULT 0,
                    file_path TEXT NOT NULL DEFAULT '',
                    source_type TEXT NOT NULL DEFAULT 'general'
                );
                CREATE TABLE IF NOT EXISTS source_chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
                    idx INTEGER NOT NULL,
                    page INTEGER,
                    page_end INTEGER,
                    text TEXT NOT NULL,
                    hash TEXT NOT NULL,
                    embedding_json TEXT NOT NULL DEFAULT '',
                    section_title TEXT NOT NULL DEFAULT '',
                    clause_id TEXT NOT NULL DEFAULT ''
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS source_fts USING fts5(
                    text, source_id UNINDEXED, idx UNINDEXED, page UNINDEXED
                );
                """
            )
            columns = {
                str(row[1]) for row in conn.execute("PRAGMA table_info(source_chunks)")
            }
            if "embedding_json" not in columns:
                conn.execute(
                    "ALTER TABLE source_chunks ADD COLUMN embedding_json TEXT NOT NULL DEFAULT ''"
                )
            if "page_end" not in columns:
                conn.execute(
                    "ALTER TABLE source_chunks ADD COLUMN page_end INTEGER"
                )
            if "section_title" not in columns:
                conn.execute(
                    "ALTER TABLE source_chunks ADD COLUMN section_title TEXT NOT NULL DEFAULT ''"
                )
            if "clause_id" not in columns:
                conn.execute(
                    "ALTER TABLE source_chunks ADD COLUMN clause_id TEXT NOT NULL DEFAULT ''"
                )
            source_columns = {
                str(row[1]) for row in conn.execute("PRAGMA table_info(sources)")
            }
            if "file_path" not in source_columns:
                conn.execute(
                    "ALTER TABLE sources ADD COLUMN file_path TEXT NOT NULL DEFAULT ''"
                )
            if "source_type" not in source_columns:
                conn.execute(
                    "ALTER TABLE sources ADD COLUMN source_type TEXT NOT NULL DEFAULT 'general'"
                )

    # ------------------------------------------------------------------ ingest

    @staticmethod
    def _disambiguate_name(conn: sqlite3.Connection, candidate: str) -> str:
        existing = {
            str(row[0])
            for row in conn.execute("SELECT name FROM sources").fetchall()
        }
        if candidate not in existing:
            return candidate
        p = Path(candidate)
        stem, suffix = p.stem, p.suffix
        idx = 2
        while True:
            alt = f"{stem} ({idx}){suffix}"
            if alt not in existing:
                return alt
            idx += 1

    def ingest_file(
        self,
        file_path: str | Path,
        name: str | None = None,
        *,
        file_rel_path: str = "",
        source_id: str | None = None,
        replace: bool = False,
        source_type: str = "general",
    ) -> dict[str, Any]:
        """Parse a supported file into searchable chunks."""
        path = Path(file_path)
        suffix = path.suffix.lower()
        if suffix == ".pdf":
            units = self._extract_pdf(path)
            kind = "pdf"
        elif suffix == ".docx":
            units = self._extract_docx(path)
            kind = "docx"
        else:
            units = [(None, _read_text_with_fallback(path))]
            kind = "text"
        normalized_source_type = str(source_type or "general").strip().lower() or "general"
        chunks = _chunk_units_structured(units, source_type=normalized_source_type)
        source_id = source_id or uuid.uuid4().hex
        source_name = name or path.name
        now = time.time()
        embeddings = _embed_texts([text for _ps, _pe, text, _sec, _cid in chunks])
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if replace:
                existing_ids = [
                    str(row[0])
                    for row in conn.execute("SELECT id FROM sources WHERE name = ?", (source_name,)).fetchall()
                ]
                for old_id in existing_ids:
                    conn.execute("DELETE FROM source_fts WHERE source_id = ?", (old_id,))
                    conn.execute("DELETE FROM source_chunks WHERE source_id = ?", (old_id,))
                    conn.execute("DELETE FROM sources WHERE id = ?", (old_id,))
            else:
                source_name = self._disambiguate_name(conn, source_name)
            conn.execute(
                "INSERT INTO sources(id, name, kind, created_at, chunk_count, file_path, source_type) "
                "VALUES(?,?,?,?,?,?,?)",
                (source_id, source_name, kind, now, len(chunks), file_rel_path, normalized_source_type),
            )
            for idx, (page_start, page_end, text, section_title, clause_id) in enumerate(chunks):
                emb_json = json.dumps(embeddings[idx]) if idx < len(embeddings) else ""
                conn.execute(
                    "INSERT INTO source_chunks("
                    "source_id, idx, page, page_end, text, hash, embedding_json, section_title, clause_id"
                    ") VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        source_id,
                        idx,
                        page_start,
                        page_end,
                        text,
                        _sha(text),
                        emb_json,
                        section_title,
                        clause_id,
                    ),
                )
                conn.execute(
                    "INSERT INTO source_fts(text, source_id, idx, page) VALUES(?,?,?,?)",
                    (text, source_id, idx, page_start),
                )
            self._embedding_cache.clear()
        return {
            "id": source_id,
            "name": source_name,
            "kind": kind,
            "source_type": normalized_source_type,
            "chunks": len(chunks),
            "file_path": file_rel_path,
        }

    @staticmethod
    def _extract_pdf(path: Path) -> list[tuple[int | None, str]]:
        try:
            import fitz
        except ImportError:
            fitz = None

        if fitz is not None:
            units: list[tuple[int | None, str]] = []
            with fitz.open(str(path)) as doc:
                for i, page in enumerate(doc):
                    text = (page.get_text("text", sort=True) or "").strip()
                    if text:
                        units.append((i + 1, text))
            return units

        from pypdf import PdfReader

        reader = PdfReader(str(path))
        units = []
        for i, page in enumerate(reader.pages):
            text = (page.extract_text() or "").strip()
            if text:
                units.append((i + 1, text))
        return units

    @staticmethod
    def _read_pdf_page(path: Path, page: int) -> tuple[int, str]:
        try:
            import fitz
        except ImportError:
            fitz = None

        if fitz is not None:
            with fitz.open(str(path)) as doc:
                total_pages = len(doc)
                if page < 1 or page > total_pages:
                    raise ValueError(f"Page {page} out of range (1..{total_pages})")
                text = (doc[page - 1].get_text("text", sort=True) or "").strip()
                return total_pages, text

        from pypdf import PdfReader

        reader = PdfReader(str(path))
        total_pages = len(reader.pages)
        if page < 1 or page > total_pages:
            raise ValueError(f"Page {page} out of range (1..{total_pages})")
        text = (reader.pages[page - 1].extract_text() or "").strip()
        return total_pages, text

    @staticmethod
    def _extract_docx(path: Path) -> list[tuple[int | None, str]]:
        import docx

        document = docx.Document(str(path))
        blocks = [p.text.strip() for p in document.paragraphs if p.text.strip()]
        for table in document.tables:
            for row in table.rows:
                cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                if cells:
                    blocks.append(" | ".join(cells))
        return [(None, "\n".join(blocks))] if blocks else []

    # ------------------------------------------------------------------ search

    def search(
        self,
        query: str,
        limit: int = 8,
        *,
        mode: str = "hybrid",
        lexical_weight: float = 0.65,
    ) -> list[dict[str, Any]]:
        """Search with FTS5 + BM25 and optional real-vector semantic/hybrid ranking.

        When ``RA_EMBEDDING_MODEL`` is not configured (or the embedding provider
        fails), retrieval cleanly falls back to SQLite FTS5 + BM25 (including
        Chinese bigram tokenization) without full-table JSON vector scans and
        reports ``mode="fts"`` in returned hits.
        """
        query = (query or "").strip()
        if not query:
            return []
        mode = str(mode or "hybrid").lower()
        if mode not in {"keyword", "semantic", "hybrid"}:
            raise ValueError("search mode must be keyword, semantic, or hybrid")
        limit = max(1, min(int(limit), 50))
        lexical_weight = max(0.0, min(1.0, float(lexical_weight)))
        query_vector = None if mode == "keyword" else _query_vector(query)
        effective_mode = (
            "keyword"
            if mode == "keyword"
            else (mode if query_vector is not None else "fts")
        )
        with self._lock, self._connect() as conn:
            terms = query_terms(query)
            safe_query = " OR ".join(
                '"' + term.replace('"', '""') + '"' for term in terms[:12]
            ) or '"' + query.replace('"', '""') + '"'
            try:
                lexical_rows = conn.execute(
                    """
                    SELECT f.source_id AS sid, f.idx AS cidx, f.page AS page,
                        c.page_end AS page_end,
                        c.section_title AS section_title,
                        c.clause_id AS clause_id,
                        snippet(source_fts, 0, '[', ']', '…', 24) AS snip,
                        s.name AS name, s.kind AS kind, s.source_type AS source_type, c.hash AS hash
                    FROM source_fts f
                    JOIN sources s ON s.id = f.source_id
                    JOIN source_chunks c ON c.source_id = f.source_id AND c.idx = f.idx
                    WHERE source_fts MATCH ?
                    ORDER BY bm25(source_fts) LIMIT ?""",
                    (safe_query, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                # FTS syntax varies for punctuation and quoted user input;
                # fall through to the bounded LIKE path instead of returning 500.
                lexical_rows = []
            if not lexical_rows:
                like = f"%{_escape_like(query)}%"
                lexical_rows = conn.execute(
                    r"""
                    SELECT c.source_id AS sid, c.idx AS cidx, c.page AS page,
                        c.page_end AS page_end,
                        c.section_title AS section_title,
                        c.clause_id AS clause_id,
                        substr(c.text, max(1, instr(lower(c.text), lower(?)) - 60), 400) AS snip,
                        s.name AS name, s.kind AS kind, s.source_type AS source_type, c.hash AS hash
                    FROM source_chunks c JOIN sources s ON s.id = c.source_id
                    WHERE c.text LIKE ? ESCAPE '\' LIMIT ?""",
                    (query, like, limit),
                ).fetchall()
            if not lexical_rows and terms:
                # 中文整句 LIKE 通常零命中：退化为「任一 bigram 命中」，
                # 保证中文检索仍有可用召回。
                clauses = " OR ".join(r"c.text LIKE ? ESCAPE '\'" for _ in terms[:12])
                params = [f"%{_escape_like(term)}%" for term in terms[:12]]
                lexical_rows = conn.execute(
                    "SELECT c.source_id AS sid, c.idx AS cidx, c.page AS page, "
                    "c.page_end AS page_end, "
                    "c.section_title AS section_title, "
                    "c.clause_id AS clause_id, "
                    "substr(c.text, 1, 400) AS snip, s.name AS name, "
                    "s.kind AS kind, s.source_type AS source_type, c.hash AS hash "
                    "FROM source_chunks c JOIN sources s ON s.id = c.source_id "
                    f"WHERE {clauses} LIMIT ?",
                    (*params, max(limit * 4, 24)),
                ).fetchall()
            if query_vector is None:
                vector_rows = []
            else:
                vector_rows = conn.execute(
                    """
                    SELECT c.id AS chunk_id, c.source_id AS sid, c.idx AS cidx, c.page AS page,
                        c.page_end AS page_end,
                        c.section_title AS section_title,
                        c.clause_id AS clause_id,
                        c.text AS text, c.hash AS hash, c.embedding_json AS embedding,
                        s.name AS name, s.kind AS kind, s.source_type AS source_type
                    FROM source_chunks c JOIN sources s ON s.id = c.source_id
                    WHERE c.embedding_json != '' LIMIT ?""",
                    (_MAX_REAL_VECTOR_CANDIDATES,),
                ).fetchall()

        candidates: dict[tuple[str, int], dict[str, Any]] = {}
        for rank, row in enumerate(lexical_rows):
            candidates[(row["sid"], int(row["cidx"]))] = {
                "anchor": {
                    "file": row["name"],
                    "source_id": row["sid"],
                    "kind": row["kind"],
                    "source_type": row["source_type"],
                    "page": row["page"],
                    "page_end": row["page_end"],
                    "chunk": row["cidx"],
                    "hash": row["hash"],
                    "section_title": row["section_title"],
                    "clause_id": row["clause_id"],
                },
                "snippet": row["snip"],
                "lexical_score": 1.0 / (rank + 1),
            }
        if query_vector is not None:
            with self._lock:
                for row in vector_rows:
                    key = (row["sid"], int(row["cidx"]))
                    try:
                        stored = self._get_cached_embedding(
                            int(row["chunk_id"]),
                            str(row["hash"]),
                            str(row["embedding"]),
                        )
                        if stored is None:
                            continue
                        semantic_score = _best_semantic_score(query_vector, stored)
                    except (TypeError, ValueError, json.JSONDecodeError):
                        continue
                    if semantic_score is None:
                        # 维度不一致（例如旧库遗留向量）时跳过该候选，避免余弦错配。
                        continue
                    item = candidates.setdefault(key, {
                        "anchor": {
                            "file": row["name"],
                            "source_id": row["sid"],
                            "kind": row["kind"],
                            "source_type": row["source_type"],
                            "page": row["page"],
                            "page_end": row["page_end"],
                            "chunk": row["cidx"],
                            "hash": row["hash"],
                            "section_title": row["section_title"],
                            "clause_id": row["clause_id"],
                        },
                        "snippet": str(row["text"])[:400],
                        "lexical_score": 0.0,
                    })
                    item["semantic_score"] = semantic_score

        if effective_mode in {"keyword", "fts"}:
            ranked = sorted(
                (item for item in candidates.values() if item.get("lexical_score", 0) > 0),
                key=lambda item: item.get("lexical_score", 0),
                reverse=True,
            )
        elif effective_mode == "semantic":
            ranked = sorted(
                (item for item in candidates.values() if item.get("semantic_score", 0) > 0),
                key=lambda item: item.get("semantic_score", 0),
                reverse=True,
            )
        else:
            ranked = sorted(
                (
                    item
                    for item in candidates.values()
                    if (
                        lexical_weight * item.get("lexical_score", 0)
                        + (1 - lexical_weight) * max(0.0, item.get("semantic_score", 0))
                    )
                    > 0
                ),
                key=lambda item: lexical_weight * item.get("lexical_score", 0)
                + (1 - lexical_weight) * max(0.0, item.get("semantic_score", 0)),
                reverse=True,
            )
        results: list[dict[str, Any]] = []
        for item in ranked[:limit]:
            if effective_mode in {"keyword", "fts"}:
                score = item.get("lexical_score", 0)
            elif effective_mode == "semantic":
                score = max(0.0, item.get("semantic_score", 0))
            else:
                score = lexical_weight * item.get("lexical_score", 0) + (
                    1 - lexical_weight
                ) * max(0.0, item.get("semantic_score", 0))
            item["score"] = round(score, 6)
            item["mode"] = effective_mode
            item.pop("lexical_score", None)
            item.pop("semantic_score", None)
            results.append(item)
        return results

    def lookup_standard_clause(
        self,
        query: str,
        *,
        source_id: str | None = None,
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        """Look up engineering standard clauses by clause number (e.g. ``4.2.3``) or keyword."""
        raw = (query or "").strip()
        if not raw:
            return []
        limit = max(1, min(int(limit), 50))
        clause_num = _extract_clause_query(raw)

        where_filter = "c.source_id = ?" if source_id else "s.source_type = 'standard'"
        base_params: list[Any] = [source_id] if source_id else []

        hits: dict[tuple[str, int], dict[str, Any]] = {}

        def _row_to_hit(row: sqlite3.Row, score: float) -> dict[str, Any]:
            return {
                "anchor": {
                    "file": row["name"],
                    "source_id": row["sid"],
                    "kind": row["kind"],
                    "source_type": row["source_type"],
                    "page": row["page"],
                    "page_end": row["page_end"],
                    "chunk": row["cidx"],
                    "hash": row["hash"],
                    "section_title": row["section_title"],
                    "clause_id": row["clause_id"],
                },
                "snippet": str(row["text"])[:800],
                "score": round(score, 6),
                "mode": "standard",
            }

        with self._lock, self._connect() as conn:
            if clause_num:
                escaped_clause = _escape_like(clause_num)
                rows = conn.execute(
                    rf"""
                    SELECT c.source_id AS sid, c.idx AS cidx, c.page AS page,
                        c.page_end AS page_end, c.text AS text, c.hash AS hash,
                        c.section_title AS section_title, c.clause_id AS clause_id,
                        s.name AS name, s.kind AS kind, s.source_type AS source_type
                    FROM source_chunks c
                    JOIN sources s ON s.id = c.source_id
                    WHERE {where_filter}
                      AND (c.clause_id = ? OR c.clause_id LIKE ? ESCAPE '\' OR c.text LIKE ? ESCAPE '\')
                    ORDER BY
                        CASE
                            WHEN c.clause_id = ? THEN 0
                            WHEN c.clause_id LIKE ? ESCAPE '\' THEN 1
                            ELSE 2
                        END,
                        c.idx ASC
                    LIMIT ?
                    """,
                    (
                        *base_params,
                        clause_num,
                        f"{escaped_clause}.%",
                        f"%{escaped_clause}%",
                        clause_num,
                        f"{escaped_clause}.%",
                        limit,
                    ),
                ).fetchall()
                for rank, row in enumerate(rows):
                    cid = str(row["clause_id"] or "")
                    if cid == clause_num:
                        score = 1.0 - rank * 0.01
                    elif cid.startswith(f"{clause_num}."):
                        score = 0.9 - rank * 0.01
                    else:
                        score = 0.75 - rank * 0.01
                    hits[(row["sid"], int(row["cidx"]))] = _row_to_hit(row, max(0.1, score))

            if len(hits) < limit:
                terms = query_terms(raw)
                escaped_raw = _escape_like(raw)
                like_clauses = [r"c.text LIKE ? ESCAPE '\'", r"c.section_title LIKE ? ESCAPE '\'"]
                like_params: list[Any] = [f"%{escaped_raw}%", f"%{escaped_raw}%"]
                for term in terms[:8]:
                    like_clauses.append(r"c.text LIKE ? ESCAPE '\'")
                    like_params.append(f"%{_escape_like(term)}%")
                rows = conn.execute(
                    f"""
                    SELECT c.source_id AS sid, c.idx AS cidx, c.page AS page,
                        c.page_end AS page_end, c.text AS text, c.hash AS hash,
                        c.section_title AS section_title, c.clause_id AS clause_id,
                        s.name AS name, s.kind AS kind, s.source_type AS source_type
                    FROM source_chunks c
                    JOIN sources s ON s.id = c.source_id
                    WHERE {where_filter} AND ({' OR '.join(like_clauses)})
                    ORDER BY c.idx ASC
                    LIMIT ?
                    """,
                    (*base_params, *like_params, limit),
                ).fetchall()
                for rank, row in enumerate(rows):
                    key = (row["sid"], int(row["cidx"]))
                    if key not in hits:
                        hits[key] = _row_to_hit(row, max(0.1, 0.6 - rank * 0.02))

        ranked = sorted(hits.values(), key=lambda h: h["score"], reverse=True)
        return ranked[:limit]

    def list_sources(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, name, kind, source_type, created_at, chunk_count, file_path FROM sources "
                "ORDER BY created_at DESC LIMIT ?",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_all_sources(self, *, batch_size: int = 500) -> list[dict[str, Any]]:
        """Return all sources by paginating internally without the 500-row cap."""
        step = max(1, min(int(batch_size), 500))
        out: list[dict[str, Any]] = []
        offset = 0
        with self._lock, self._connect() as conn:
            while True:
                rows = conn.execute(
                    "SELECT id, name, kind, source_type, created_at, chunk_count, file_path "
                    "FROM sources ORDER BY created_at DESC, id ASC LIMIT ? OFFSET ?",
                    (step, offset),
                ).fetchall()
                batch = [dict(row) for row in rows]
                out.extend(batch)
                if len(batch) < step:
                    break
                offset += len(batch)
        return out

    def get_source(self, source_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id, name, kind, source_type, created_at, chunk_count, file_path FROM sources WHERE id = ?",
                (source_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    def _allowed_source_roots(self, workspace_root: str | Path | None) -> list[Path]:
        """Return resolved sandbox root(s) permitted for persisted source file access."""
        roots: list[Path] = []
        if workspace_root is not None:
            roots.append(Path(workspace_root).resolve())
        else:
            store_dir = self.path.parent.resolve()
            if store_dir.name == ".ra":
                roots.append(store_dir.parent.resolve())
            roots.append(store_dir)
        return roots

    def get_source_page(
        self,
        source_id: str,
        page: int,
        *,
        workspace_root: str | Path | None = None,
    ) -> dict[str, Any] | None:
        """Return 1-based page text and total_pages for *source_id*."""
        source = self.get_source(source_id)
        if source is None:
            return None
        if page < 1:
            raise ValueError("page must be >= 1")

        rel_path = str(source.get("file_path") or "").strip()
        if rel_path and source.get("kind") == "pdf":
            if "\x00" in rel_path:
                raise ValueError("Invalid source file path")
            allowed_roots = self._allowed_source_roots(workspace_root)
            primary_root = allowed_roots[0]
            raw_cand = Path(rel_path)
            cand = raw_cand if raw_cand.is_absolute() else (primary_root / raw_cand)
            resolved_cand: Path | None = None
            for root in allowed_roots:
                try:
                    resolved_cand = safe_resolve(cand, root)
                    break
                except (ValueError, OSError):
                    continue
            if resolved_cand is None:
                logger.warning(
                    "Blocked out-of-bounds source file_path for %s: %r",
                    source_id,
                    rel_path,
                )
                raise ValueError(f"Source file path escapes workspace boundary: {rel_path}")
            if resolved_cand.is_file():
                total_pages, text = self._read_pdf_page(resolved_cand, page)
                return {
                    "source_id": source_id,
                    "page": page,
                    "total_pages": total_pages,
                    "text": text,
                }

        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT page, page_end, text FROM source_chunks WHERE source_id = ? ORDER BY idx ASC",
                (source_id,),
            ).fetchall()

        paged_nums: list[int] = []
        for r in rows:
            if r["page"] is not None:
                paged_nums.append(int(r["page"]))
            if r["page_end"] is not None:
                paged_nums.append(int(r["page_end"]))
        if paged_nums:
            total_pages = max(paged_nums)
            if page > total_pages:
                raise ValueError(f"Page {page} out of range (1..{total_pages})")
            text = "\n\n".join(
                str(r["text"])
                for r in rows
                if r["page"] is not None
                and int(r["page"]) <= page <= int(r["page_end"] if r["page_end"] is not None else r["page"])
            )
        else:
            total_pages = 1
            if page > 1:
                raise ValueError("Page 1 is the only page for this source")
            text = "\n\n".join(str(r["text"]) for r in rows)

        return {
            "source_id": source_id,
            "page": page,
            "total_pages": total_pages,
            "text": text,
        }

    def delete_source(self, source_id: str) -> bool:
        with self._lock, self._connect() as conn:
            # FTS5 virtual tables do not participate in FK cascades; remove
            # their rows explicitly or a long-lived project accumulates stale
            # searchable text after users delete a source.
            conn.execute("DELETE FROM source_fts WHERE source_id = ?", (source_id,))
            conn.execute("DELETE FROM source_chunks WHERE source_id = ?", (source_id,))
            cursor = conn.execute("DELETE FROM sources WHERE id = ?", (source_id,))
            self._embedding_cache.clear()
            return cursor.rowcount > 0

    def export_context_block(self, queries: list[str], per_query: int = 3) -> str:
        """Compact retrieval block for injection into agent prompts."""
        seen: set[str] = set()
        lines: list[str] = []
        cap = max(per_query, 1) * max(len(queries), 1)
        for q in queries:
            for hit in self.search(q, limit=per_query):
                key = hit["anchor"]["hash"]
                if key in seen:
                    continue
                seen.add(key)
                a = hit["anchor"]
                if a.get("page") and a.get("page_end") and a["page_end"] != a["page"]:
                    loc = f"p.{a['page']}-{a['page_end']}"
                elif a.get("page"):
                    loc = f"p.{a['page']}"
                else:
                    loc = f"chunk#{a['chunk']}"
                lines.append(f"- [{a['file']} {loc}] {hit['snippet']}")
                if len(lines) >= cap:
                    break
        if not lines:
            return ""
        return "\n# 项目资料库检索结果（引用时标注来源锚点）\n" + "\n".join(lines)
