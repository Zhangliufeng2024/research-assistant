"""Phase 6 tests: OA PDF extraction, BibTeX formatting, import-paper & dataset profile APIs, rebuttal workflow."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from research_assistant.context import SourceStore
from research_assistant.docgen import parse_bibtex
from research_assistant.tools import academic_search as acad_mod
from research_assistant.workflows import get_workflow_registry

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from research_assistant.web.routes import router as api_router  # noqa: E402


@pytest.fixture(autouse=True)
def _clear_acad_cache():
    acad_mod.clear_cache()
    yield
    acad_mod.clear_cache()


def _make_app(tmp_path: Path, *, with_sources: bool = True) -> FastAPI:
    app = FastAPI()
    app.include_router(api_router, prefix="/api")
    app.state.cwd = tmp_path
    app.state.project = {"id": "proj-1", "root": str(tmp_path)}
    app.state.source_store = SourceStore(tmp_path / ".ra" / "sources.sqlite3") if with_sources else None
    return app


class TestAcademicSearchOAAndBibtex:
    @pytest.mark.asyncio
    async def test_extracts_oa_pdf_url_from_openalex_and_crossref(self, tmp_path: Path, monkeypatch):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.crossref.org":
                return httpx.Response(200, json={
                    "message": {
                        "items": [
                            {
                                "DOI": "10.1000/cr-pdf",
                                "title": ["Bridge Vibration Monitoring"],
                                "author": [{"given": "Wei", "family": "Zhang"}],
                                "container-title": ["Structural Control"],
                                "issued": {"date-parts": [[2024]]},
                                "link": [
                                    {"URL": "https://example.org/landing", "content-type": "text/html"},
                                    {"URL": "https://example.org/cr-paper.pdf", "content-type": "application/pdf"},
                                ],
                            },
                            {
                                "DOI": "10.1000/shared-oa",
                                "title": ["Shared Paper Without Crossref PDF"],
                                "author": [{"given": "Ada", "family": "Lovelace"}],
                                "issued": {"date-parts": [[2023]]},
                            },
                        ],
                    },
                })
            if request.url.host == "api.openalex.org":
                return httpx.Response(200, json={
                    "results": [
                        {
                            "doi": "https://doi.org/10.1000/shared-oa",
                            "title": "Shared Paper Without Crossref PDF",
                            "authorships": [{"author": {"display_name": "Ada Lovelace"}}],
                            "publication_year": 2023,
                            "best_oa_location": {"pdf_url": "https://oa.example.org/best.pdf"},
                            "open_access": {"oa_url": "https://oa.example.org/fallback.pdf"},
                        },
                        {
                            "doi": "https://doi.org/10.1000/oa-fallback",
                            "title": "Fallback Open Access Paper",
                            "authorships": [{"author": {"display_name": "Alan Turing"}}],
                            "publication_year": 2022,
                            "best_oa_location": {"pdf_url": None},
                            "open_access": {"oa_url": "https://oa.example.org/fallback-only.pdf"},
                        },
                    ],
                })
            raise AssertionError(f"Unexpected host: {request.url}")

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(acad_mod, "_shared_client", lambda: client)
        try:
            cr_items, cr_err = await acad_mod._search_crossref("bridge", 5, None, None, client)
            oa_items, oa_err = await acad_mod._search_openalex("bridge", 5, None, None, client)
            assert cr_err is None and oa_err is None
            assert cr_items[0]["oa_pdf_url"] == "https://example.org/cr-paper.pdf"
            assert cr_items[1]["oa_pdf_url"] == ""
            assert oa_items[0]["oa_pdf_url"] == "https://oa.example.org/best.pdf"
            assert oa_items[1]["oa_pdf_url"] == "https://oa.example.org/fallback-only.pdf"

            merged = acad_mod._merge_and_rank([cr_items, oa_items], max_results=10, year_from=None, year_to=None)
            by_doi = {item["doi"]: item for item in merged}
            assert by_doi["10.1000/shared-oa"]["oa_pdf_url"] == "https://oa.example.org/best.pdf"

            formatted = await acad_mod.academic_search("bridge", max_results=10, sandbox=str(tmp_path))
            assert "OA PDF: https://example.org/cr-paper.pdf" in formatted
            assert "OA PDF: https://oa.example.org/best.pdf" in formatted
        finally:
            await client.aclose()

    def test_format_result_as_bibtex_and_roundtrips_with_parse_bibtex(self, tmp_path: Path):
        entry = acad_mod.format_result_as_bibtex({
            "title": "Deep {CNN} for Crack Detection",
            "authors": ["Smith, Alice", "Bob Jones"],
            "year": 2024,
            "venue": "Automation in Construction",
            "doi": "https://doi.org/10.1016/j.autcon.2024.001",
        })
        assert entry.startswith("@article{smith2024deep,")
        assert "author = {Smith, Alice and Bob Jones}" in entry
        assert "year = {2024}" in entry
        assert "journal = {Automation in Construction}" in entry
        assert "doi = {10.1016/j.autcon.2024.001}" in entry

        bib_file = tmp_path / "test.bib"
        bib_file.write_text(entry + "\n", encoding="utf-8")
        refs = parse_bibtex(str(bib_file))
        assert len(refs) == 1
        assert refs[0].key == "smith2024deep"
        assert refs[0].year == 2024
        assert refs[0].journal == "Automation in Construction"
        assert refs[0].doi == "10.1016/j.autcon.2024.001"


class TestImportPaperEndpoint:
    def test_import_paper_ingests_source_and_deduplicates_bib(self, tmp_path: Path):
        app = _make_app(tmp_path)
        client = TestClient(app)

        assert client.post("/api/sources/import-paper", json={"title": "   "}).status_code == 422

        payload = {
            "title": "Physics Informed Neural Networks for Bridges",
            "authors": ["Alice Smith", "Wei Zhang"],
            "year": 2024,
            "venue": "Engineering Structures",
            "doi": "https://doi.org/10.1016/j.engstruct.2024.111",
            "abstract": "We propose a PINN framework for bridge damage identification.",
            "oa_pdf_url": "https://oa.example.org/pinn.pdf",
        }
        r1 = client.post("/api/sources/import-paper", json=payload)
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["ok"] is True
        assert d1["bib_key"] == "smith2024physics"
        assert d1["added_to_bib"] is True
        bib_path = Path(d1["bib_path"])
        assert bib_path == tmp_path / "references" / "project_library.bib"
        assert bib_path.is_file()

        sources = app.state.source_store.list_sources()
        assert len(sources) == 1
        assert sources[0]["name"] == "smith2024physics.md"
        hits = app.state.source_store.search("PINN bridge damage", mode="keyword")
        assert hits

        # Duplicate by normalized DOI (bare DOI vs URL form) -> no duplicate BibTeX entry
        r2 = client.post("/api/sources/import-paper", json={
            "title": "Different Title Same DOI",
            "authors": ["Other Author"],
            "year": 2025,
            "doi": "10.1016/j.engstruct.2024.111",
        })
        assert r2.status_code == 200
        assert r2.json()["added_to_bib"] is False
        assert r2.json()["bib_key"] == "smith2024physics"
        assert len(parse_bibtex(str(bib_path))) == 1

        # Duplicate by normalized (title, year) with empty DOI -> no duplicate entry
        r3 = client.post("/api/sources/import-paper", json={
            "title": "Physics Informed Neural Networks for Bridges",
            "authors": ["Alice Smith"],
            "year": 2024,
        })
        assert r3.status_code == 200
        assert r3.json()["added_to_bib"] is False
        assert r3.json()["bib_key"] == "smith2024physics"
        assert len(parse_bibtex(str(bib_path))) == 1

        # Different title with colliding cite key -> disambiguated with _2 suffix
        r3b = client.post("/api/sources/import-paper", json={
            "title": "Physics Based Bridge Models",
            "authors": ["Alice Smith"],
            "year": 2024,
        })
        assert r3b.status_code == 200
        assert r3b.json()["added_to_bib"] is True
        assert r3b.json()["bib_key"] == "smith2024physics_2"
        assert len(parse_bibtex(str(bib_path))) == 2

        # Distinct second paper -> appended cleanly
        r4 = client.post("/api/sources/import-paper", json={
            "title": "Graph Transformers for Traffic",
            "authors": ["Carol Lee"],
            "year": 2023,
            "doi": "10.1000/traffic-2023",
        })
        assert r4.status_code == 200
        assert r4.json()["added_to_bib"] is True
        assert len(parse_bibtex(str(bib_path))) == 3

    def test_import_paper_requires_source_store(self, tmp_path: Path):
        client = TestClient(_make_app(tmp_path, with_sources=False))
        resp = client.post("/api/sources/import-paper", json={"title": "Test"})
        assert resp.status_code == 503


class TestAnalysisProfileEndpoint:
    def test_profile_dataset_csv_and_security_fencing(self, tmp_path: Path):
        ws = tmp_path / "ws"
        ws.mkdir()
        outside = tmp_path / "secret.csv"
        outside.write_text("a,b\n1,2\n", encoding="utf-8")

        data_dir = ws / "data"
        data_dir.mkdir()
        csv_file = data_dir / "measurements.csv"
        csv_file.write_text(
            "sensor,temp,status\n"
            "S1,21.5,ok\n"
            "S2,23.5,ok\n"
            "S3,,warn\n",
            encoding="utf-8",
        )
        bad_file = data_dir / "notes.txt"
        bad_file.write_text("plain text", encoding="utf-8")

        client = TestClient(_make_app(ws))

        assert client.post("/api/analysis/profile", json={"path": ""}).status_code == 422
        assert client.post("/api/analysis/profile", json={"path": "../secret.csv"}).status_code == 403
        assert client.post("/api/analysis/profile", json={"path": "data/missing.csv"}).status_code == 404
        assert client.post("/api/analysis/profile", json={"path": "data/notes.txt"}).status_code == 422

        resp = client.post("/api/analysis/profile", json={"path": "data/measurements.csv"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        profile = body["profile"]
        assert profile["row_count"] == 3
        assert profile["column_count"] == 3
        cols = {col["name"]: col for col in profile["columns"]}
        assert cols["temp"]["missing_count"] == 1
        assert cols["temp"]["mean"] == 22.5
        assert "min" not in cols["status"]
        assert "## Dataset Profile:" in body["markdown"]
        assert "| temp |" in body["markdown"]


class TestRebuttalWorkflow:
    def test_rebuttal_workflow_registered_and_exposed(self, tmp_path: Path):
        registry = get_workflow_registry()
        wf = registry.get_workflow("rebuttal")
        assert wf.title == "审稿意见返修"
        assert [(s.id, s.role, s.depends_on) for s in wf.steps] == [
            ("triage_comments", "planner", ()),
            ("revise_manuscript", "scientific_writer", ("triage_comments",)),
            ("draft_response", "rebuttal_writer", ("triage_comments", "revise_manuscript")),
        ]
        wf.validate(registry.roles)

        client = TestClient(_make_app(tmp_path))
        listed = client.get("/api/workflows")
        assert listed.status_code == 200
        by_id = {item["id"]: item for item in listed.json()}
        assert "rebuttal" in by_id
        assert [step["id"] for step in by_id["rebuttal"]["steps"]] == [
            "triage_comments", "revise_manuscript", "draft_response",
        ]
