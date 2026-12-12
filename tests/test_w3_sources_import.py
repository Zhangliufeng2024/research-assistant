"""Unit and FastAPI integration tests for w3 citation import, PyMuPDF paging, and library export."""

from __future__ import annotations

import builtins
import socket
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import fitz
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from research_assistant.context import SourceStore
from research_assistant.runtime import BackgroundTaskHub, PlatformStore
from research_assistant.tools import citation_import as ci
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
    doc = fitz.open()
    for text in pages:
        page = doc.new_page()
        page.insert_text((72, 72), text)
    doc.save(str(path))
    doc.close()
    return path


def _mock_public_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_getaddrinfo(host: str, port: Any, *args: Any, **kwargs: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", int(port or 443)))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)


# ---------------------------------------------------------------------------
# 1. Identifier detection & metadata resolvers (mocked HTTP)
# ---------------------------------------------------------------------------

def test_detect_identifier_kind() -> None:
    assert ci.detect_identifier_kind("10.1038/s41586-023-00001-1") == ("doi", "10.1038/s41586-023-00001-1")
    assert ci.detect_identifier_kind("https://doi.org/10.1038/s41586-023-00001-1") == (
        "doi",
        "10.1038/s41586-023-00001-1",
    )
    assert ci.detect_identifier_kind("arXiv:2301.07041v2") == ("arxiv", "2301.07041v2")
    assert ci.detect_identifier_kind("https://arxiv.org/abs/2301.07041") == ("arxiv", "2301.07041")
    assert ci.detect_identifier_kind("hep-th/9901001") == ("arxiv", "hep-th/9901001")
    assert ci.detect_identifier_kind("PMID:38012345") == ("pmid", "38012345")
    assert ci.detect_identifier_kind("https://pubmed.ncbi.nlm.nih.gov/38012345/") == ("pmid", "38012345")
    assert ci.detect_identifier_kind("38012345") == ("pmid", "38012345")
    assert ci.detect_identifier_kind("not-an-id")[0] == "unknown"


def test_resolve_doi_crossref_and_openalex_fallback() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = unquote(str(request.url))
        if "api.crossref.org" in url and "10.1000/cr" in url:
            return httpx.Response(
                200,
                json={
                    "message": {
                        "title": ["Perovskite Solar Cells"],
                        "author": [{"given": "Ada", "family": "Lovelace"}],
                        "published-print": {"date-parts": [[2024, 5]]},
                        "container-title": ["Nature Energy"],
                        "DOI": "10.1000/cr",
                        "volume": "9",
                        "issue": "2",
                        "page": "10-20",
                        "abstract": "<jats:p>High efficiency solar cells.</jats:p>",
                    }
                },
            )
        if "api.openalex.org" in url and "10.1000/cr" in url:
            return httpx.Response(
                200,
                json={
                    "title": "Perovskite Solar Cells",
                    "best_oa_location": {"pdf_url": "https://example.org/perovskite.pdf"},
                },
            )
        if "api.crossref.org" in url and "10.1000/oa" in url:
            return httpx.Response(404)
        if "api.openalex.org" in url and "10.1000/oa" in url:
            return httpx.Response(
                200,
                json={
                    "title": "OpenAlex Fallback Paper",
                    "authorships": [{"author": {"display_name": "Grace Hopper"}}],
                    "publication_year": 2023,
                    "primary_location": {"source": {"display_name": "Science"}},
                    "doi": "https://doi.org/10.1000/oa",
                    "abstract_inverted_index": {"Hello": [0], "world": [1]},
                    "best_oa_location": {"pdf_url": "https://example.org/oa.pdf"},
                },
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        cr = ci.resolve_doi("10.1000/cr", client=client)
        assert cr["title"] == "Perovskite Solar Cells"
        assert cr["authors"] == ["Ada Lovelace"]
        assert cr["year"] == 2024
        assert cr["abstract"] == "High efficiency solar cells."
        assert cr["oa_pdf_url"] == "https://example.org/perovskite.pdf"

        oa = ci.resolve_doi("10.1000/oa", client=client)
        assert oa["title"] == "OpenAlex Fallback Paper"
        assert oa["authors"] == ["Grace Hopper"]
        assert oa["abstract"] == "Hello world"
        assert oa["oa_pdf_url"] == "https://example.org/oa.pdf"


def test_resolve_arxiv_and_pmid() -> None:
    arxiv_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
      <entry>
        <id>http://arxiv.org/abs/2301.07041v1</id>
        <published>2023-01-17T18:00:00Z</published>
        <title>Attention Is Still All You Need</title>
        <summary>A concise abstract.</summary>
        <author><name>Alice Smith</name></author>
        <link title="pdf" href="http://arxiv.org/pdf/2301.07041v1" rel="related" type="application/pdf"/>
      </entry>
    </feed>"""

    pubmed_json = {
        "result": {
            "uids": ["38012345"],
            "38012345": {
                "title": "CRISPR Delivery Advances.",
                "authors": [{"name": "Bob Jones"}],
                "pubdate": "2024 Jan",
                "fulljournalname": "Cell",
                "volume": "187",
                "issue": "1",
                "pages": "100-112",
                "articleids": [
                    {"idtype": "doi", "value": "10.1016/j.cell.2024.01.001"},
                    {"idtype": "pmc", "value": "PMC10987654"},
                ],
            },
        }
    }

    def handler(request: httpx.Request) -> httpx.Response:
        url = unquote(str(request.url))
        if "export.arxiv.org" in url:
            return httpx.Response(200, text=arxiv_xml)
        if "eutils.ncbi.nlm.nih.gov" in url:
            return httpx.Response(200, json=pubmed_json)
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        arx = ci.resolve_arxiv("2301.07041v1", client=client)
        assert arx["title"] == "Attention Is Still All You Need"
        assert arx["year"] == 2023
        assert arx["authors"] == ["Alice Smith"]
        assert arx["oa_pdf_url"].startswith("https://arxiv.org/pdf/2301.07041v1")

        pm = ci.resolve_pmid("38012345", client=client)
        assert pm["title"] == "CRISPR Delivery Advances"
        assert pm["doi"] == "10.1016/j.cell.2024.01.001"
        assert pm["pmcid"] == "PMC10987654"
        assert "PMC10987654" in pm["oa_pdf_url"]


# ---------------------------------------------------------------------------
# 2. RIS / BibTeX parsing, deduplication & RIS export
# ---------------------------------------------------------------------------

def test_ris_bibtex_parsing_dedup_and_export(tmp_path: Path) -> None:
    ris_sample = (
        "TY  - JOUR\n"
        "TI  - Graphene Thermal Transport\n"
        "AU  - Zhang, Wei\n"
        "AU  - Li, Na\n"
        "PY  - 2022\n"
        "JO  - Nano Letters\n"
        "VL  - 22\n"
        "IS  - 4\n"
        "SP  - 1500\n"
        "EP  - 1508\n"
        "DO  - 10.1021/acs.nanolett.2c00001\n"
        "ER  - \n"
    )
    ris_entries = ci.parse_ris_text(ris_sample)
    assert len(ris_entries) == 1
    assert ris_entries[0]["pages"] == "1500-1508"
    assert ris_entries[0]["authors"] == ["Zhang, Wei", "Li, Na"]

    bib_sample = (
        "@article{zhang2022graphene,\n"
        "  author = {Zhang, Wei and Li, Na},\n"
        "  title = {Graphene Thermal Transport},\n"
        "  journal = {Nano Letters},\n"
        "  year = {2022},\n"
        "  doi = {10.1021/acs.nanolett.2c00001}\n"
        "}\n"
    )
    bib_entries = ci.parse_bibtex_text(bib_sample)
    assert len(bib_entries) == 1
    assert bib_entries[0]["bib_key"] == "zhang2022graphene"

    bib_path = tmp_path / "references" / "project_library.bib"
    res1 = ci.sync_entries_to_bib(bib_path, ris_entries)
    assert res1[0][1] is True
    # Duplicate by DOI should not re-add
    res2 = ci.sync_entries_to_bib(bib_path, bib_entries)
    assert res2[0][1] is False
    assert res2[0][0] == res1[0][0]

    exported_ris = ci.format_entries_as_ris(ris_entries)
    assert "TY  - JOUR" in exported_ris
    assert "DO  - 10.1021/acs.nanolett.2c00001" in exported_ris
    assert "SP  - 1500" in exported_ris
    assert "EP  - 1508" in exported_ris


# ---------------------------------------------------------------------------
# 3. SSRF validation & safe PDF download
# ---------------------------------------------------------------------------

def test_ssrf_blocks_private_and_non_http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for bad in (
        "file:///etc/passwd",
        "ftp://example.com/a.pdf",
        "http://localhost/paper.pdf",
        "http://127.0.0.1/paper.pdf",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.5/internal.pdf",
    ):
        with pytest.raises(ValueError):
            ci.validate_download_url(bad)

    # DNS resolving to loopback must also be rejected
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))],
    )
    with pytest.raises(ValueError, match="Blocked non-public IP"):
        ci.validate_download_url("https://rebind.example.com/paper.pdf")


def test_download_oa_pdf_checks_magic_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _mock_public_dns(monkeypatch)
    pdf_file = _make_sample_pdf(tmp_path / "src.pdf", ["Hello PDF"])
    pdf_bytes = pdf_file.read_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("good.pdf"):
            return httpx.Response(200, content=pdf_bytes)
        if str(request.url).endswith("redirect.pdf"):
            return httpx.Response(302, headers={"Location": "http://127.0.0.1/evil.pdf"})
        return httpx.Response(200, content=b"<html>Not a PDF</html>")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        saved = ci.download_oa_pdf(
            "https://example.org/good.pdf",
            tmp_path / "uploads",
            filename="paper.pdf",
            client=client,
        )
        assert saved.is_file()
        assert saved.read_bytes().startswith(b"%PDF-")

        with pytest.raises(ValueError, match="Blocked"):
            ci.download_oa_pdf("https://example.org/redirect.pdf", tmp_path / "uploads", client=client)

        with pytest.raises(ValueError, match="not a valid PDF"):
            ci.download_oa_pdf("https://example.org/html.pdf", tmp_path / "uploads", client=client)


def test_download_oa_pdf_pins_resolved_ip_against_dns_rebinding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_public_dns(monkeypatch)
    pdf_file = _make_sample_pdf(tmp_path / "src.pdf", ["Pinned IP PDF"])
    pdf_bytes = pdf_file.read_bytes()
    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        return httpx.Response(200, content=pdf_bytes)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        saved = ci.download_oa_pdf(
            "https://example.org/paper.pdf",
            tmp_path / "uploads",
            filename="pinned.pdf",
            client=client,
        )
    assert saved.is_file()
    assert len(seen_requests) == 1
    req = seen_requests[0]
    assert req.url.host == "93.184.216.34"
    assert req.headers.get("host") == "example.org"
    assert req.extensions.get("sni_hostname") == "example.org"


# ---------------------------------------------------------------------------
# 4. PyMuPDF extraction, pypdf fallback & get_source_page
# ---------------------------------------------------------------------------

def test_pdf_extraction_pymupdf_and_pypdf_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf_path = _make_sample_pdf(tmp_path / "multi.pdf", ["Page one alpha", "Page two beta"])
    store = SourceStore(tmp_path / "sources.sqlite3")
    ingested = store.ingest_file(pdf_path, file_rel_path="multi.pdf")
    sid = ingested["id"]

    p1 = store.get_source_page(sid, 1, workspace_root=tmp_path)
    p2 = store.get_source_page(sid, 2, workspace_root=tmp_path)
    assert p1 is not None and p1["total_pages"] == 2 and "alpha" in p1["text"]
    assert p2 is not None and p2["page"] == 2 and "beta" in p2["text"]

    with pytest.raises(ValueError):
        store.get_source_page(sid, 3, workspace_root=tmp_path)

    # Simulate fitz unavailable -> pypdf fallback
    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "fitz":
            raise ImportError("fitz disabled")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    units = SourceStore._extract_pdf(pdf_path)
    assert len(units) == 2
    assert units[0][0] == 1 and "alpha" in units[0][1]
    assert units[1][0] == 2 and "beta" in units[1][1]


# ---------------------------------------------------------------------------
# 5. FastAPI endpoint tests (Contract 1)
# ---------------------------------------------------------------------------

def test_routes_import_identifier_pages_and_exports(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mock_public_dns(monkeypatch)
    sample_pdf = _make_sample_pdf(tmp_path / "oa_fixture.pdf", ["First page content", "Second page content"])
    pdf_bytes = sample_pdf.read_bytes()

    def fake_resolve(identifier: str, **kwargs: Any) -> dict[str, Any]:
        return {
            "entry_type": "article",
            "title": "Solid-State Electrolyte Review",
            "authors": ["Marie Curie", "Pierre Curie"],
            "year": 2024,
            "venue": "Nature Materials",
            "doi": "10.1038/s41563-024-0001-x",
            "oa_pdf_url": "https://example.org/electrolyte.pdf",
            "abstract": "Review of solid-state electrolytes.",
        }

    def fake_download(url: str, dest_dir: Path, *, filename: str | None = None, **kwargs: Any) -> Path:
        dest_dir.mkdir(parents=True, exist_ok=True)
        out = dest_dir / (filename or "paper.pdf")
        out.write_bytes(pdf_bytes)
        return out

    monkeypatch.setattr("research_assistant.web.routes_sources.resolve_identifier", fake_resolve)
    monkeypatch.setattr("research_assistant.web.routes_sources.download_oa_pdf", fake_download)

    app, source_store = _make_app(tmp_path)
    client = TestClient(app)

    # Empty payload -> 422
    assert client.post("/api/sources/import-identifier", json={}).status_code == 422

    # Import by DOI with OA PDF download
    resp = client.post(
        "/api/sources/import-identifier",
        json={"identifier": "10.1038/s41563-024-0001-x", "fetch_pdf": True},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["pdf_downloaded"] is True
    assert len(data["bib_keys"]) == 1
    assert len(data["imported"]) == 1
    assert data["imported_count"] == 1
    source_id = data["imported"][0]["id"]

    # Page reader endpoint
    page_resp = client.get(f"/api/sources/{source_id}/pages/2")
    assert page_resp.status_code == 200
    page_json = page_resp.json()
    assert page_json["source_id"] == source_id
    assert page_json["page"] == 2
    assert page_json["total_pages"] == 2
    assert "Second page content" in page_json["text"]
    assert page_json["file_url"] == f"/api/sources/{source_id}/file"

    assert client.get(f"/api/sources/{source_id}/pages/99").status_code == 404
    assert client.get("/api/sources/nonexistent/pages/1").status_code == 404

    # Import RIS text without fetching PDF
    ris_payload = (
        "TY  - JOUR\n"
        "TI  - Battery Recycling Pathways\n"
        "AU  - Chen, Lin\n"
        "PY  - 2025\n"
        "DO  - 10.1016/j.joule.2025.01.002\n"
        "ER  - \n"
    )
    ris_resp = client.post(
        "/api/sources/import-identifier",
        json={"identifier": "", "fetch_pdf": False, "ris_text": ris_payload},
    )
    assert ris_resp.status_code == 200
    ris_data = ris_resp.json()
    assert ris_data["ok"] is True
    assert ris_data["pdf_downloaded"] is False
    assert ris_data["imported_count"] == len(ris_data["imported"]) == 1
    assert len(ris_data["bib_keys"]) == 1

    # Library exports
    bib_export = client.get("/api/sources/library.bib")
    assert bib_export.status_code == 200
    assert "Solid-State Electrolyte Review" in bib_export.text
    assert "Battery Recycling Pathways" in bib_export.text

    ris_export = client.get("/api/sources/library.ris")
    assert ris_export.status_code == 200
    assert "TY  - JOUR" in ris_export.text
    assert "10.1038/s41563-024-0001-x" in ris_export.text
    assert "10.1016/j.joule.2025.01.002" in ris_export.text
    assert source_store.get_source(source_id) is not None


def test_batch_tabular_upload_paths_and_chunked_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import research_assistant.web.routes_sources as rs

    app, _ = _make_app(tmp_path)
    client = TestClient(app)

    resp = client.post(
        "/api/sources/upload",
        files=[
            ("files", ("first.csv", b"a,b\n1,2\n", "text/csv")),
            ("files", ("second.csv", b"x,y\n3,4\n", "text/csv")),
        ],
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["path"] == "data/second.csv"
    assert data["tabular_paths"]["first.csv"] == "data/first.csv"
    assert data["tabular_paths"]["second.csv"] == "data/second.csv"
    paths_by_name = {item["name"]: item["path"] for item in data["sources"]}
    assert paths_by_name["first.csv"] == "data/first.csv"
    assert paths_by_name["second.csv"] == "data/second.csv"

    # Chunked streaming enforces max upload size without leaving stray temp files
    monkeypatch.setattr(rs, "_UPLOAD_MAX_BYTES", 32)
    oversized = client.post(
        "/api/sources/upload",
        files=[("files", ("big.txt", b"x" * 100, "text/plain"))],
    )
    assert oversized.status_code == 413
    uploads_dir = tmp_path / "sources" / "uploads"
    assert not list(uploads_dir.glob("*.tmp"))


def test_source_file_blocks_svg_html_inline_and_delete_cleans_unreferenced_upload(
    tmp_path: Path,
) -> None:
    app, source_store = _make_app(tmp_path)
    uploads = tmp_path / "sources" / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)

    # SVG and HTML must always be served as attachment (never inline)
    svg_path = uploads / "xss.svg"
    svg_path.write_text("<svg><script>alert(1)</script></svg>", encoding="utf-8")
    svg_row = source_store.ingest_file(svg_path, name="xss.svg", file_rel_path="sources/uploads/xss.svg")

    html_path = uploads / "page.html"
    html_path.write_text("<html><script>alert(1)</script></html>", encoding="utf-8")
    html_row = source_store.ingest_file(html_path, name="page.html", file_rel_path="sources/uploads/page.html")

    client = TestClient(app)
    r_svg = client.get(f"/api/sources/{svg_row['id']}/file")
    assert r_svg.status_code == 200
    assert r_svg.headers["content-disposition"].lower().startswith("attachment")
    assert r_svg.headers.get("x-content-type-options") == "nosniff"

    r_html = client.get(f"/api/sources/{html_row['id']}/file")
    assert r_html.status_code == 200
    assert r_html.headers["content-disposition"].lower().startswith("attachment")

    # Shared upload file: deleting 1 of 2 references keeps file; deleting 2nd removes file
    shared = uploads / "shared_note.md"
    shared.write_text("# Shared\n", encoding="utf-8")
    ref1 = source_store.ingest_file(shared, name="shared1.md", file_rel_path="sources/uploads/shared_note.md")
    ref2 = source_store.ingest_file(shared, name="shared2.md", file_rel_path="sources/uploads/shared_note.md")

    assert client.delete(f"/api/sources/{ref1['id']}").status_code == 200
    assert shared.exists(), "still referenced by ref2"

    assert client.delete(f"/api/sources/{ref2['id']}").status_code == 200
    assert not shared.exists(), "unreferenced upload must be cleaned up"

    # Non-uploads workspace file must NOT be deleted when source record is deleted
    ws_note = tmp_path / "keep_me.md"
    ws_note.write_text("# Keep\n", encoding="utf-8")
    ws_row = source_store.ingest_file(ws_note, name="keep_me.md", file_rel_path="keep_me.md")
    assert client.delete(f"/api/sources/{ws_row['id']}").status_code == 200
    assert ws_note.exists()
