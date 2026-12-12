"""SQLite FTS5-backed project source library with stable retrieval anchors.

Files (PDF/DOCX/MD/TXT/BibTeX) are parsed into page/paragraph chunks and made
searchable.  Every chunk carries a stable anchor (file, page, index, hash) so
agents and the UI can cite exactly where evidence came from.

向量检索：配置 ``RA_EMBEDDING_MODEL`` 时使用 OpenAI-compatible 真实向量，
未配置或服务不可用时回退到本地确定性哈希向量（128 维），旧库数据仍可检索。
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
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..kernel.embeddings import EmbeddingProvider, embedding_provider_from_env

logger = logging.getLogger(__name__)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


EMBEDDING_DIMENSIONS = 128
MAX_VECTOR_CANDIDATES = 8_000


_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_MIXED_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]+|[A-Za-z0-9._-]+")


def _embedding(text: str) -> list[float]:
    """Build a deterministic local lexical embedding without extra packages."""
    vector = [0.0] * EMBEDDING_DIMENSIONS
    tokens = [part.lower() for part in text.split() if part.strip()]
    for run in _CJK_RE.findall(text):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    for term in tokens:
        digest = hashlib.sha256(term.encode("utf-8")).digest()
        index = int.from_bytes(digest[:4], "big") % EMBEDDING_DIMENSIONS
        vector[index] += 1.0 if digest[4] & 1 else -1.0
    norm = math.sqrt(sum(value * value for value in vector))
    return [round(value / norm, 6) for value in vector] if norm else vector


def _cosine(left: list[float], right: list[float]) -> float:
    return sum(a * b for a, b in zip(left, right, strict=False))


#: 模块级惰性 provider 单例；缓存 ``None`` 表示「未配置」同样只探测一次。
_EMBEDDER_LOCK = threading.Lock()
_EMBEDDER_CACHE: list[EmbeddingProvider | None] = []


def _get_embedder() -> EmbeddingProvider | None:
    """Return the configured real-vector provider, or ``None`` for offline mode.

    ``embedding_provider_from_env()`` 只在首次调用时执行；初始化异常（缺依赖、
    配置写错等）按「无 provider」缓存，检索继续走本地哈希向量。
    """
    if _EMBEDDER_CACHE:
        return _EMBEDDER_CACHE[0]
    with _EMBEDDER_LOCK:
        if not _EMBEDDER_CACHE:
            try:
                _EMBEDDER_CACHE.append(embedding_provider_from_env())
            except Exception as exc:  # pragma: no cover - 防御性兜底
                logger.warning("向量 provider 初始化失败，回退本地哈希向量: %s", exc)
                _EMBEDDER_CACHE.append(None)
    return _EMBEDDER_CACHE[0]


def _reset_embedder_cache() -> None:
    """Clear the cached provider (tests / 运行期切换 embedding 配置时使用)."""
    with _EMBEDDER_LOCK:
        _EMBEDDER_CACHE.clear()


def _embed_texts(texts: list[str]) -> list[list[float]]:
    """批量生成 chunk 向量；provider 不可用或调用失败时整体回退哈希向量。"""
    items = list(texts)
    if not items:
        return []
    embedder = _get_embedder()
    if embedder is not None:
        try:
            vectors = embedder.embed_many(items)
            if len(vectors) == len(items) and all(vector for vector in vectors):
                return [[float(value) for value in vector] for vector in vectors]
            logger.warning("向量服务返回结果数量不匹配，回退本地哈希向量")
        except Exception as exc:
            logger.warning("批量向量生成失败，回退本地哈希向量: %s", exc)
    return [_embedding(text) for text in items]


def _query_vectors(query: str) -> list[list[float]]:
    """查询向量候选：优先真实向量，同时保留哈希向量兜底补召回。

    旧库里 128 维哈希向量与真实向量维度通常不同，余弦计算前必须校验
    维度一致，否则会被静默错配。这里返回多个候选，由检索侧按维度匹配。
    """
    vectors: list[list[float]] = []
    embedder = _get_embedder()
    if embedder is not None:
        try:
            vector = embedder.embed(query)
        except Exception as exc:
            logger.warning("查询向量生成失败，回退本地哈希向量: %s", exc)
        else:
            if vector:
                vectors.append([float(value) for value in vector])
    hashed = _embedding(query)
    if not any(len(vector) == len(hashed) for vector in vectors):
        vectors.append(hashed)
    return vectors


def _best_semantic_score(vectors: list[list[float]], stored: list[float]) -> float | None:
    """Pick the best normalized cosine among dimension-compatible query vectors.

    真实 provider 不保证返回单位向量，这里统一归一化，避免向量模长把混合
    排序的分值抬到失真。
    """
    stored_norm = math.sqrt(sum(float(value) ** 2 for value in stored))
    if not stored_norm:
        return None
    scores: list[float] = []
    for vector in vectors:
        if len(vector) != len(stored):
            continue  # 维度不一致 → 跳过该候选，避免余弦错配
        norm = math.sqrt(sum(value * value for value in vector))
        if not norm:
            continue
        scores.append(_cosine(vector, stored) / (norm * stored_norm))
    return max(scores) if scores else None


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


def _chunk_units(units: list[tuple[int | None, str]]) -> list[tuple[int | None, str]]:
    """Merge paragraph/page units into ~1500-char chunks (no mid-sentence cuts)."""
    chunks: list[tuple[int | None, str]] = []
    buf: list[str] = []
    buf_page: int | None = None
    size = 0

    def flush() -> None:
        nonlocal size
        if buf:
            chunks.append((buf_page, "\n".join(buf)))
            buf.clear()
            size = 0

    for page, text in units:
        for para in text.split("\n"):
            para = para.strip()
            if not para:
                continue
            if size + len(para) > 1500 and size > 0:
                flush()
                buf_page = page
            if buf_page is None:
                buf_page = page
            buf.append(para)
            size += len(para)
    flush()
    return chunks


class SourceStore:
    """Per-project source library stored next to the platform database."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize()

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
                    file_path TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS source_chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
                    idx INTEGER NOT NULL,
                    page INTEGER,
                    text TEXT NOT NULL,
                    hash TEXT NOT NULL,
                    embedding_json TEXT NOT NULL DEFAULT ''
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
            source_columns = {
                str(row[1]) for row in conn.execute("PRAGMA table_info(sources)")
            }
            if "file_path" not in source_columns:
                conn.execute(
                    "ALTER TABLE sources ADD COLUMN file_path TEXT NOT NULL DEFAULT ''"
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
            units = [(None, path.read_text(encoding="utf-8", errors="replace"))]
            kind = "text"
        chunks = _chunk_units(units)
        source_id = source_id or uuid.uuid4().hex
        source_name = name or path.name
        now = time.time()
        embeddings = _embed_texts([text for _page, text in chunks])
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN")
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
                "INSERT INTO sources(id, name, kind, created_at, chunk_count, file_path) "
                "VALUES(?,?,?,?,?,?)",
                (source_id, source_name, kind, now, len(chunks), file_rel_path),
            )
            for idx, (page, text) in enumerate(chunks):
                conn.execute(
                    "INSERT INTO source_chunks(source_id, idx, page, text, hash, embedding_json) "
                    "VALUES(?,?,?,?,?,?)",
                    (
                        source_id,
                        idx,
                        page,
                        text,
                        _sha(text),
                        json.dumps(embeddings[idx] if idx < len(embeddings) else _embedding(text)),
                    ),
                )
                conn.execute(
                    "INSERT INTO source_fts(text, source_id, idx, page) VALUES(?,?,?,?)",
                    (text, source_id, idx, page),
                )
        return {
            "id": source_id,
            "name": source_name,
            "kind": kind,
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
        """Search with keyword, local semantic, or hybrid ranking.

        The local hashed vector keeps semantic retrieval available offline; when
        ``RA_EMBEDDING_MODEL`` is configured the same provider used at ingest time
        produces the query vector.  Chunks written with a different vector
        dimensionality are skipped rather than mis-scored, and the hashed query
        vector stays as a recall fallback for pre-existing 128-d chunks.
        """
        query = (query or "").strip()
        if not query:
            return []
        mode = str(mode or "hybrid").lower()
        if mode not in {"keyword", "semantic", "hybrid"}:
            raise ValueError("search mode must be keyword, semantic, or hybrid")
        limit = max(1, min(int(limit), 50))
        lexical_weight = max(0.0, min(1.0, float(lexical_weight)))
        query_vectors = [] if mode == "keyword" else _query_vectors(query)
        with self._lock, self._connect() as conn:
            terms = query_terms(query)
            safe_query = " OR ".join(
                '"' + term.replace('"', '""') + '"' for term in terms[:12]
            ) or '"' + query.replace('"', '""') + '"'
            try:
                lexical_rows = conn.execute(
                    """
                    SELECT f.source_id AS sid, f.idx AS cidx, f.page AS page,
                        snippet(source_fts, 0, '[', ']', '…', 24) AS snip,
                        s.name AS name, s.kind AS kind, c.hash AS hash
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
                like = f"%{query}%"
                lexical_rows = conn.execute(
                    """
                    SELECT c.source_id AS sid, c.idx AS cidx, c.page AS page,
                        substr(c.text, max(1, instr(lower(c.text), lower(?)) - 60), 400) AS snip,
                        s.name AS name, s.kind AS kind, c.hash AS hash
                    FROM source_chunks c JOIN sources s ON s.id = c.source_id
                    WHERE c.text LIKE ? LIMIT ?""",
                    (query, like, limit),
                ).fetchall()
            if not lexical_rows and terms:
                # 中文整句 LIKE 通常零命中：退化为「任一 bigram 命中」，
                # 保证中文检索仍有可用召回。
                clauses = " OR ".join("c.text LIKE ?" for _ in terms[:12])
                params = [f"%{term}%" for term in terms[:12]]
                lexical_rows = conn.execute(
                    "SELECT c.source_id AS sid, c.idx AS cidx, c.page AS page, "
                    "substr(c.text, 1, 400) AS snip, s.name AS name, "
                    "s.kind AS kind, c.hash AS hash "
                    "FROM source_chunks c JOIN sources s ON s.id = c.source_id "
                    f"WHERE {clauses} LIMIT ?",
                    (*params, max(limit * 4, 24)),
                ).fetchall()
            if mode == "keyword":
                vector_rows = []
            else:
                vector_rows = conn.execute(
                    """
                    SELECT c.source_id AS sid, c.idx AS cidx, c.page AS page,
                        c.text AS text, c.hash AS hash, c.embedding_json AS embedding,
                        s.name AS name, s.kind AS kind
                    FROM source_chunks c JOIN sources s ON s.id = c.source_id
                    WHERE c.embedding_json != '' LIMIT ?""",
                    (MAX_VECTOR_CANDIDATES,),
                ).fetchall()

        candidates: dict[tuple[str, int], dict[str, Any]] = {}
        for rank, row in enumerate(lexical_rows):
            candidates[(row["sid"], int(row["cidx"]))] = {
                "anchor": {
                    "file": row["name"], "source_id": row["sid"], "kind": row["kind"],
                    "page": row["page"], "chunk": row["cidx"], "hash": row["hash"],
                },
                "snippet": row["snip"],
                "lexical_score": 1.0 / (rank + 1),
            }
        for row in vector_rows:
            key = (row["sid"], int(row["cidx"]))
            try:
                stored = json.loads(row["embedding"])
                if not isinstance(stored, list):
                    continue
                semantic_score = _best_semantic_score(query_vectors, stored)
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if semantic_score is None:
                # 维度不一致（例如库里是 128 维哈希向量、当前 provider 返回别的
                # 维度）时跳过该候选，避免余弦错配；哈希词法召回仍然保留。
                continue
            item = candidates.setdefault(key, {
                "anchor": {
                    "file": row["name"], "source_id": row["sid"], "kind": row["kind"],
                    "page": row["page"], "chunk": row["cidx"], "hash": row["hash"],
                },
                "snippet": str(row["text"])[:400],
                "lexical_score": 0.0,
            })
            item["semantic_score"] = semantic_score

        if mode == "keyword":
            ranked = sorted(
                (item for item in candidates.values() if item.get("lexical_score", 0) > 0),
                key=lambda item: item.get("lexical_score", 0), reverse=True,
            )
        elif mode == "semantic":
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
            if mode == "keyword":
                score = item.get("lexical_score", 0)
            elif mode == "semantic":
                score = max(0.0, item.get("semantic_score", 0))
            else:
                score = lexical_weight * item.get("lexical_score", 0) + (
                    1 - lexical_weight
                ) * max(0.0, item.get("semantic_score", 0))
            item["score"] = round(score, 6)
            item["mode"] = mode
            item.pop("lexical_score", None)
            item.pop("semantic_score", None)
            results.append(item)
        return results

    def list_sources(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, name, kind, created_at, chunk_count, file_path FROM sources "
                "ORDER BY created_at DESC LIMIT ?",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_source(self, source_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id, name, kind, created_at, chunk_count, file_path FROM sources WHERE id = ?",
                (source_id,),
            ).fetchone()
        return dict(row) if row is not None else None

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
            cand = Path(rel_path)
            if workspace_root is not None and not cand.is_absolute():
                cand = Path(workspace_root) / cand
            if cand.is_file():
                total_pages, text = self._read_pdf_page(cand, page)
                return {
                    "source_id": source_id,
                    "page": page,
                    "total_pages": total_pages,
                    "text": text,
                }

        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT page, text FROM source_chunks WHERE source_id = ? ORDER BY idx ASC",
                (source_id,),
            ).fetchall()

        paged_nums = [int(r["page"]) for r in rows if r["page"] is not None]
        if paged_nums:
            total_pages = max(paged_nums)
            if page > total_pages:
                raise ValueError(f"Page {page} out of range (1..{total_pages})")
            text = "\n\n".join(str(r["text"]) for r in rows if r["page"] == page)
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
                loc = f"p.{a['page']}" if a.get("page") else f"chunk#{a['chunk']}"
                lines.append(f"- [{a['file']} {loc}] {hit['snippet']}")
                if len(lines) >= cap:
                    break
        if not lines:
            return ""
        return "\n# 项目资料库检索结果（引用时标注来源锚点）\n" + "\n".join(lines)
