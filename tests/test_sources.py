"""Tests for the FTS5 project source library."""

import json
import sqlite3
from contextlib import closing

import research_assistant.context.sources as sources_module
from research_assistant.context import SourceStore


def _store(tmp_path):
    return SourceStore(tmp_path / "sources.sqlite3")


class _FakeEmbedder:
    """4 维假 provider：命中关键词的文本落在同一维度，便于断言语义召回。"""

    model = "fake-4d"

    def embed(self, text: str) -> list[float]:
        return [1.0, 0.0, 0.0, 0.0] if "solar" in text.lower() else [0.0, 1.0, 0.0, 0.0]

    def embed_many(self, texts: list[str]) -> list[list[float]]:
        return [self.embed(text) for text in texts]


class _BrokenEmbedder:
    """模拟网络故障：任何调用都抛异常。"""

    def embed(self, text: str) -> list[float]:
        raise RuntimeError("embedding service down")

    def embed_many(self, texts: list[str]) -> list[list[float]]:
        raise RuntimeError("embedding service down")


def _stored_embeddings(store: SourceStore) -> list[list[float]]:
    with closing(sqlite3.connect(store.path)) as conn, conn:
        rows = conn.execute("SELECT embedding_json FROM source_chunks").fetchall()
    return [json.loads(row[0]) if row[0] else [] for row in rows]


def test_ingest_and_search_use_configured_provider(tmp_path, monkeypatch):
    monkeypatch.setattr(sources_module, "_get_embedder", lambda: _FakeEmbedder())
    doc = tmp_path / "real_vectors.txt"
    doc.write_text("solar photovoltaic efficiency data", encoding="utf-8")
    store = _store(tmp_path)
    store.ingest_file(doc)

    vectors = _stored_embeddings(store)
    assert vectors and all(len(vector) == 4 for vector in vectors)

    hits = store.search("solar", mode="hybrid")
    assert hits and hits[0]["anchor"]["file"] == "real_vectors.txt"
    assert store.search("solar", mode="semantic")


def test_ingest_without_provider_skips_pseudo_vectors_and_uses_fts(tmp_path, monkeypatch):
    monkeypatch.setattr(sources_module, "_get_embedder", lambda: None)
    doc = tmp_path / "offline.txt"
    doc.write_text("graphene thermal conductivity", encoding="utf-8")
    store = _store(tmp_path)
    store.ingest_file(doc)

    vectors = _stored_embeddings(store)
    assert vectors == [[]]
    hits = store.search("graphene")
    assert hits and hits[0]["mode"] == "fts"


def test_provider_failure_falls_back_to_fts_without_raising(tmp_path, monkeypatch):
    monkeypatch.setattr(sources_module, "_get_embedder", lambda: _BrokenEmbedder())
    doc = tmp_path / "broken.txt"
    doc.write_text("perovskite solar cell stability", encoding="utf-8")
    store = _store(tmp_path)
    store.ingest_file(doc)

    # 写入侧失败 → 不写伪向量；查询侧失败 → 降级 FTS5 + BM25，检索照常返回。
    vectors = _stored_embeddings(store)
    assert vectors == [[]]
    for mode, expected_mode in (("keyword", "keyword"), ("semantic", "fts"), ("hybrid", "fts")):
        hits = store.search("perovskite solar", mode=mode)
        assert hits, f"mode={mode} 应在 provider 故障时仍有 FTS5 召回"
        assert hits[0]["mode"] == expected_mode


def test_dimension_mismatch_is_skipped_not_mis_scored(tmp_path, monkeypatch):
    # 模拟旧库遗留的 128 维向量，再切换到 4 维 provider 查询。
    monkeypatch.setattr(sources_module, "_get_embedder", lambda: None)
    doc = tmp_path / "legacy.txt"
    doc.write_text("solar cell degradation mechanisms", encoding="utf-8")
    store = _store(tmp_path)
    store.ingest_file(doc)
    with closing(sqlite3.connect(store.path)) as conn, conn:
        conn.execute("UPDATE source_chunks SET embedding_json = ?", (json.dumps([0.1] * 128),))

    monkeypatch.setattr(sources_module, "_get_embedder", lambda: _FakeEmbedder())
    hits = store.search("solar", mode="hybrid")
    # 维度不匹配的候选被跳过，但词法召回仍然命中且不抛错。
    assert hits and hits[0]["anchor"]["file"] == "legacy.txt"


def test_ingest_and_search_with_anchors(tmp_path):
    doc = tmp_path / "notes.md"
    doc.write_text("# 钙钛矿\n钙钛矿太阳能电池效率已达 26.1%。\n\n# 方法\n我们采用溶液法制备薄膜。", encoding="utf-8")
    store = _store(tmp_path)
    result = store.ingest_file(doc)
    assert result["chunks"] >= 1
    hits = store.search("钙钛矿 效率")
    assert hits
    anchor = hits[0]["anchor"]
    assert anchor["file"] == "notes.md"
    assert anchor["hash"]
    assert "钙钛矿" in hits[0]["snippet"]


def test_like_fallback_for_long_phrase(tmp_path):
    doc = tmp_path / "a.txt"
    phrase = "perovskite solar cells reached 26.1 percent efficiency in 2024"
    doc.write_text(phrase, encoding="utf-8")
    store = _store(tmp_path)
    store.ingest_file(doc)
    hits = store.search(phrase)
    assert hits and "26.1" in hits[0]["snippet"]


def test_delete_source_removes_chunks(tmp_path):
    doc = tmp_path / "b.txt"
    doc.write_text("unique-zebra-token alpha beta", encoding="utf-8")
    store = _store(tmp_path)
    created = store.ingest_file(doc)
    assert store.search("zebra")
    assert store.delete_source(created["id"])
    assert not store.search("zebra")


def test_export_context_block_format(tmp_path):
    doc = tmp_path / "c.txt"
    doc.write_text("graphene superlattice thermal conductivity", encoding="utf-8")
    store = _store(tmp_path)
    store.ingest_file(doc)
    block = store.export_context_block(["thermal"])
    assert block.startswith("\n# 项目资料库检索结果")
    assert "[c.txt" in block
    # empty library -> empty block
    empty = SourceStore(tmp_path / "empty.sqlite3")
    assert empty.export_context_block(["x"]) == ""


def test_json_roundtrip_of_anchor(tmp_path):
    doc = tmp_path / "d.txt"
    doc.write_text("stable anchor serialization check", encoding="utf-8")
    store = _store(tmp_path)
    store.ingest_file(doc)
    hit = store.search("serialization")[0]
    parsed = json.loads(json.dumps(hit))
    assert parsed["anchor"]["hash"] == hit["anchor"]["hash"]


def test_search_modes_return_ranked_anchors(tmp_path, monkeypatch):
    monkeypatch.setattr(sources_module, "_get_embedder", lambda: None)
    doc = tmp_path / "semantic.txt"
    doc.write_text("solar photovoltaic cell efficiency and degradation", encoding="utf-8")
    store = _store(tmp_path)
    store.ingest_file(doc)
    for mode, expected_mode in (("keyword", "keyword"), ("semantic", "fts"), ("hybrid", "fts")):
        hits = store.search("photovoltaic efficiency", mode=mode)
        assert hits and hits[0]["anchor"]["file"] == "semantic.txt"
        assert hits[0]["mode"] == expected_mode
        assert isinstance(hits[0]["score"], float)


def test_search_punctuation_falls_back_without_raising(tmp_path):
    doc = tmp_path / "punctuation.txt"
    doc.write_text("alpha beta gamma", encoding="utf-8")
    store = _store(tmp_path)
    store.ingest_file(doc)
    assert store.search('alpha:"beta"', mode="hybrid")


def test_source_store_migrates_embedding_column(tmp_path):
    import sqlite3

    db = tmp_path / "legacy.sqlite3"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executescript(
            "CREATE TABLE sources (id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, "
            "created_at REAL NOT NULL, chunk_count INTEGER NOT NULL DEFAULT 0);"
            "CREATE TABLE source_chunks (id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT, "
            "idx INTEGER, page INTEGER, text TEXT NOT NULL, hash TEXT NOT NULL);"
        )
    store = SourceStore(db)
    doc = tmp_path / "new.txt"
    doc.write_text("migration vector", encoding="utf-8")
    assert store.ingest_file(doc)["chunks"] == 1
    assert store.search("vector", mode="semantic")


def test_cjk_semantic_zero_score_filter_and_same_name_replace(tmp_path):
    doc1 = tmp_path / "study.txt"
    doc1.write_text("钙钛矿太阳能电池制备工艺与效率提升", encoding="utf-8")
    store = _store(tmp_path)
    store.ingest_file(doc1, name="study.txt")

    cjk_hits = store.search("太阳能电池工艺", mode="semantic")
    assert cjk_hits and cjk_hits[0]["score"] > 0
    assert store.search("quantum-unrelated-zz", mode="semantic") == []
    assert store.search("quantum-unrelated-zz", mode="hybrid") == []

    doc2 = tmp_path / "study_v2.txt"
    doc2.write_text("有机发光二极管最新进展", encoding="utf-8")
    store.ingest_file(doc2, name="study.txt", replace=True)
    assert len(store.list_sources()) == 1
    assert store.search("钙钛矿") == []
    assert store.search("二极管")


def test_extract_docx_includes_tables(tmp_path):
    import docx

    doc_path = tmp_path / "metrics.docx"
    document = docx.Document()
    document.add_paragraph("Experimental setup description.")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Metric"
    table.cell(0, 1).text = "Value"
    table.cell(1, 0).text = "Efficiency"
    table.cell(1, 1).text = "26.5%"
    document.save(str(doc_path))

    store = _store(tmp_path)
    store.ingest_file(doc_path)
    hits = store.search("26.5%", mode="hybrid")
    assert hits and "Efficiency" in hits[0]["snippet"] and "26.5" in hits[0]["snippet"]
