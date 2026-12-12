"""Tests for Phase 4: Zotero read-only sync, OA PDF one-click ingest, and engineering standards."""

from __future__ import annotations

import socket
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import fitz
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from research_assistant.context import SourceStore
from research_assistant.context.zotero import import_zotero_collection, list_zotero_collections
from research_assistant.runtime import BackgroundTaskHub, PlatformStore
from research_assistant.tools import citation_import as ci
from research_assistant.tools.source_tools import (
    STANDARD_LOOKUP_TOOL_NAME,
    build_standard_lookup_extension,
    lookup_standard_clause,
)
from research_assistant.web import routes, workspace


def _make_app(tmp_path: Path) -> tuple[FastAPI, SourceStore]:
    store = PlatformStore(tmp_path / ".ra" / "platform.sqlite3")
    project = store.ensure_project(tmp_path)
    source_store = SourceStore(tmp_path / ".ra" / "sources.sqlite3")
    hub = BackgroundTaskHub(store)
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")
    app.include_router(workspace.router, prefix="/api")
    app.state.cwd = tmp_path
    app.state.output_folder = tmp_path / "writing_outputs"
    app.state.output_folder.mkdir(parents=True, exist_ok=True)
    app.state.platform_store = store
    app.state.project = project
    app.state.source_store = source_store
    app.state.task_hub = hub
    app.state.model = "test-model"
    return app, source_store


def _make_sample_pdf(path: Path, pages: list[str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    for text in pages:
        page = doc.new_page()
        fontname = "china-s" if any(ord(ch) > 127 for ch in text) else "helv"
        page.insert_text((72, 72), text, fontname=fontname)
    doc.save(str(path))
    doc.close()
    return path


def _mock_public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_getaddrinfo(host: str, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", int(port or 443)))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)


def _create_mock_zotero_dir(zotero_dir: Path) -> sqlite3.Connection:
    """Create a realistic Zotero SQLite database + storage PDFs; return an open WAL connection."""
    zotero_dir.mkdir(parents=True, exist_ok=True)
    db_path = zotero_dir / "zotero.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(
        """
        CREATE TABLE itemTypes (itemTypeID INTEGER PRIMARY KEY, typeName TEXT);
        CREATE TABLE items (
            itemID INTEGER PRIMARY KEY,
            itemTypeID INTEGER,
            key TEXT,
            dateAdded TEXT,
            dateModified TEXT
        );
        CREATE TABLE deletedItems (itemID INTEGER PRIMARY KEY);
        CREATE TABLE collections (
            collectionID INTEGER PRIMARY KEY,
            collectionName TEXT,
            parentCollectionID INTEGER
        );
        CREATE TABLE deletedCollections (collectionID INTEGER PRIMARY KEY);
        CREATE TABLE collectionItems (collectionID INTEGER, itemID INTEGER);
        CREATE TABLE fields (fieldID INTEGER PRIMARY KEY, fieldName TEXT);
        CREATE TABLE itemDataValues (valueID INTEGER PRIMARY KEY, value TEXT);
        CREATE TABLE itemData (itemID INTEGER, fieldID INTEGER, valueID INTEGER);
        CREATE TABLE creators (
            creatorID INTEGER PRIMARY KEY,
            firstName TEXT,
            lastName TEXT,
            fieldMode INTEGER
        );
        CREATE TABLE itemCreators (
            itemID INTEGER,
            creatorID INTEGER,
            creatorTypeID INTEGER,
            orderIndex INTEGER
        );
        CREATE TABLE tags (tagID INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE itemTags (itemID INTEGER, tagID INTEGER);
        CREATE TABLE itemNotes (itemID INTEGER PRIMARY KEY, parentItemID INTEGER, title TEXT, note TEXT);
        CREATE TABLE itemAttachments (
            itemID INTEGER PRIMARY KEY,
            parentItemID INTEGER,
            contentType TEXT,
            path TEXT,
            linkMode INTEGER
        );
        """
    )
    conn.executemany(
        "INSERT INTO itemTypes VALUES (?, ?)",
        [(1, "journalArticle"), (2, "attachment"), (3, "note")],
    )
    conn.executemany(
        "INSERT INTO fields VALUES (?, ?)",
        [
            (1, "title"),
            (2, "date"),
            (3, "DOI"),
            (4, "publicationTitle"),
            (5, "abstractNote"),
            (6, "url"),
        ],
    )
    conn.executemany(
        "INSERT INTO collections VALUES (?, ?, ?)",
        [(10, "Bridge Engineering", None), (11, "Deleted Col", None)],
    )
    conn.execute("INSERT INTO deletedCollections VALUES (11)")

    # Item 1: has PDF attachment, in "Bridge Engineering"
    # Item 2: metadata + note only (no PDF), in "Bridge Engineering"
    # Item 3: deleted item, should be ignored
    # Item 4: attachment for item 1
    # Item 5: note for item 2
    conn.executemany(
        "INSERT INTO items VALUES (?, ?, ?, ?, ?)",
        [
            (1, 1, "ITEM0001", "2024-01-01", "2024-06-01"),
            (2, 1, "ITEM0002", "2024-02-01", "2024-05-01"),
            (3, 1, "ITEM0003", "2024-03-01", "2024-04-01"),
            (4, 2, "ATT00001", "2024-01-01", "2024-06-01"),
            (5, 3, "NOTE0001", "2024-02-01", "2024-05-01"),
        ],
    )
    conn.execute("INSERT INTO deletedItems VALUES (3)")
    conn.executemany(
        "INSERT INTO collectionItems VALUES (?, ?)",
        [(10, 1), (10, 2), (10, 3)],
    )
    values = [
        (1, "Seismic Design of Cable-Stayed Bridges"),
        (2, "2024-03-15"),
        (3, "10.1000/bridge.2024"),
        (4, "Journal of Bridge Engineering"),
        (5, "Dynamic response of long-span bridges."),
        (6, "Durability of High-Performance Concrete"),
        (7, "2023"),
        (8, "10.1000/concrete.2023"),
        (9, "Cement and Concrete Research"),
        (10, "Chloride ingress modeling in marine environments."),
    ]
    conn.executemany("INSERT INTO itemDataValues VALUES (?, ?)", values)
    conn.executemany(
        "INSERT INTO itemData VALUES (?, ?, ?)",
        [
            (1, 1, 1), (1, 2, 2), (1, 3, 3), (1, 4, 4), (1, 5, 5),
            (2, 1, 6), (2, 2, 7), (2, 3, 8), (2, 4, 9), (2, 5, 10),
        ],
    )
    conn.executemany(
        "INSERT INTO creators VALUES (?, ?, ?, ?)",
        [(1, "Alice", "Smith", 0), (2, "Wei", "Zhang", 0)],
    )
    conn.executemany(
        "INSERT INTO itemCreators VALUES (?, ?, ?, ?)",
        [(1, 1, 1, 0), (2, 2, 1, 0)],
    )
    conn.executemany("INSERT INTO tags VALUES (?, ?)", [(1, "seismic"), (2, "concrete")])
    conn.executemany("INSERT INTO itemTags VALUES (?, ?)", [(1, 1), (2, 2)])
    conn.execute(
        "INSERT INTO itemNotes VALUES (?, ?, ?, ?)",
        (5, 2, "Review Note", "<p>Key finding: w/c ratio below 0.35 improves durability.</p>"),
    )
    conn.execute(
        "INSERT INTO itemAttachments VALUES (?, ?, ?, ?, ?)",
        (4, 1, "application/pdf", "storage:bridge_seismic.pdf", 0),
    )
    conn.commit()

    pdf_file = zotero_dir / "storage" / "ATT00001" / "bridge_seismic.pdf"
    _make_sample_pdf(pdf_file, ["Seismic Design of Cable-Stayed Bridges\nDamping ratio 2.5%."])
    return conn


# ---------------------------------------------------------------------------
# 1. Zotero read-only sync tests
# ---------------------------------------------------------------------------


def test_zotero_list_and_import_while_db_open(tmp_path: Path) -> None:
    zotero_dir = tmp_path / "Zotero"
    open_conn = _create_mock_zotero_dir(zotero_dir)
    try:
        cols = list_zotero_collections(zotero_dir)
        assert len(cols) == 1
        assert cols[0]["name"] == "Bridge Engineering"
        assert cols[0]["item_count"] == 2  # deleted item 3 excluded

        store = SourceStore(tmp_path / "sources.sqlite3")
        uploads_dir = tmp_path / "sources" / "uploads"
        res = import_zotero_collection(
            zotero_dir,
            store,
            collection_name="Bridge Engineering",
            limit=10,
            uploads_dir=uploads_dir,
            workspace_root=tmp_path,
        )
        assert res["ok"] is True
        assert res["imported_count"] == 2
        assert res["pdf_count"] == 1
        assert res["note_count"] == 1

        # PDF item is searchable
        pdf_hits = store.search("Damping ratio")
        assert pdf_hits and pdf_hits[0]["anchor"]["file"] == "bridge_seismic.pdf"

        # Note-only item includes Zotero note content
        note_hits = store.search("w/c ratio")
        assert note_hits and "Durability" in note_hits[0]["anchor"]["file"]
    finally:
        open_conn.close()


def test_zotero_api_route_list_and_import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    zotero_dir = tmp_path / "home" / "Zotero"
    open_conn = _create_mock_zotero_dir(zotero_dir)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    try:
        app, store = _make_app(tmp_path)
        client = TestClient(app)

        # Default ~/Zotero detection for list
        resp_list = client.post("/api/sources/import-zotero", json={"action": "list"})
        assert resp_list.status_code == 200
        data_list = resp_list.json()
        assert data_list["collections"][0]["name"] == "Bridge Engineering"

        # Import explicit collection
        resp_imp = client.post(
            "/api/sources/import-zotero",
            json={"action": "import", "collection_name": "Bridge Engineering", "limit": 5},
        )
        assert resp_imp.status_code == 200
        data_imp = resp_imp.json()
        assert data_imp["imported_count"] == 2
        assert len(store.list_sources()) == 2

        # Missing collection -> 404
        resp_missing_col = client.post(
            "/api/sources/import-zotero",
            json={"action": "import", "collection_name": "NonExistent"},
        )
        assert resp_missing_col.status_code == 404

        # Invalid action -> 422
        resp_bad = client.post("/api/sources/import-zotero", json={"action": "delete"})
        assert resp_bad.status_code == 422
    finally:
        open_conn.close()


# ---------------------------------------------------------------------------
# 2. OA full-text one-click ingest tests
# ---------------------------------------------------------------------------


def test_fetch_and_ingest_oa_pdf_and_route(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_public_dns(monkeypatch)
    sample_pdf = _make_sample_pdf(
        tmp_path / "remote.pdf",
        ["Open Access Full Text\nGraphene reinforcement improves concrete tensile strength."],
    )
    pdf_bytes = sample_pdf.read_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        url = unquote(str(request.url))
        if "api.crossref.org" in url and "10.1000/oa-paper" in url:
            return httpx.Response(
                200,
                json={
                    "message": {
                        "title": ["Graphene Concrete"],
                        "author": [{"given": "Bob", "family": "Lee"}],
                        "published-print": {"date-parts": [[2025]]},
                        "container-title": ["Materials Today"],
                        "DOI": "10.1000/oa-paper",
                    }
                },
            )
        if "api.openalex.org" in url and "10.1000/oa-paper" in url:
            return httpx.Response(
                200,
                json={
                    "title": "Graphene Concrete",
                    "best_oa_location": {"pdf_url": "https://example.org/graphene.pdf"},
                },
            )
        if request.url.path == "/graphene.pdf":
            return httpx.Response(200, content=pdf_bytes, headers={"Content-Type": "application/pdf"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        ci,
        "_http_client",
        lambda client=None: (httpx.Client(transport=transport), True) if client is None else (client, False),
    )

    # Direct function call
    store = SourceStore(tmp_path / "direct_sources.sqlite3")
    res = ci.fetch_and_ingest_oa_pdf("10.1000/oa-paper", store, dest_dir=tmp_path / "dl")
    assert res["ok"] is True
    assert res["oa_pdf_url"] == "https://example.org/graphene.pdf"
    assert store.search("Graphene reinforcement")

    # Direct URL ingest
    res_url = ci.fetch_and_ingest_oa_pdf("https://example.org/graphene.pdf", store, name="direct_oa.pdf")
    assert res_url["ok"] is True
    assert res_url["source"]["name"] == "direct_oa.pdf"

    # FastAPI endpoint POST /api/sources/import-oa
    app, app_store = _make_app(tmp_path / "web_ws")
    client = TestClient(app)
    resp = client.post("/api/sources/import-oa", json={"identifier": "10.1000/oa-paper"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["added_to_bib"] is True
    assert body["source"]["file_path"].startswith("sources/uploads/")
    assert app_store.search("tensile strength")


# ---------------------------------------------------------------------------
# 3. Engineering standards / clause library tests
# ---------------------------------------------------------------------------


def test_standard_clause_ingestion_and_lookup(tmp_path: Path) -> None:
    std_pdf = _make_sample_pdf(
        tmp_path / "GB50010.pdf",
        [
            "4.2.3 混凝土保护层最小厚度应符合表4.2.3的规定。\n当处于二a类环境时，最小厚度为25mm。",
            "第5.1.2条 结构抗震等级应根据设防烈度确定。\nSection 3.4 Load Combinations for Ultimate Limit State.",
        ],
    )
    store = SourceStore(tmp_path / "std_sources.sqlite3")
    ingested = store.ingest_file(std_pdf, source_type="standard")
    assert ingested["source_type"] == "standard"
    assert ingested["chunks"] >= 3

    hits_423 = store.lookup_standard_clause("4.2.3")
    assert hits_423
    assert hits_423[0]["anchor"]["clause_id"] == "4.2.3"
    assert hits_423[0]["anchor"]["source_type"] == "standard"
    assert hits_423[0]["anchor"]["page"] == 1
    assert "25mm" in hits_423[0]["snippet"]

    hits_512 = store.lookup_standard_clause("第5.1.2条")
    assert hits_512
    assert hits_512[0]["anchor"]["clause_id"] == "5.1.2"
    assert hits_512[0]["anchor"]["page"] == 2

    hits_34 = store.lookup_standard_clause("Section 3.4")
    assert hits_34
    assert hits_34[0]["anchor"]["clause_id"] == "3.4"

    # source_tools helper + ToolExtension
    tool_text = lookup_standard_clause(store, "4.2.3")
    assert "条文 4.2.3" in tool_text
    assert "p.1" in tool_text

    ext = build_standard_lookup_extension(store)
    assert ext.name == STANDARD_LOOKUP_TOOL_NAME
    ext_out = ext.handler(query="第5.1.2条")
    assert "条文 5.1.2" in ext_out
    assert "p.2" in ext_out


def test_upload_route_supports_source_type_standard(tmp_path: Path) -> None:
    app, store = _make_app(tmp_path)
    client = TestClient(app)

    std_pdf = _make_sample_pdf(
        tmp_path / "JTG_D60.pdf",
        ["4.3.1 公路桥涵设计基准期应为100年。"],
    )
    with std_pdf.open("rb") as fh:
        resp = client.post(
            "/api/sources/upload",
            data={"source_type": "standard"},
            files={"files": ("JTG_D60.pdf", fh, "application/pdf")},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["sources"][0]["source_type"] == "standard"
    hits = store.lookup_standard_clause("4.3.1")
    assert hits and hits[0]["anchor"]["clause_id"] == "4.3.1"
