"""Tests for research_assistant.tools.academic_search."""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest

from research_assistant.tools import academic_search as mod
from research_assistant.tools.permissions import PermissionPolicy
from research_assistant.tools.registry import TOOL_DEFINITIONS, ToolRegistry


@pytest.fixture(autouse=True)
def _reset_search_state():
    mod.clear_cache()
    yield
    mod.clear_cache()


def test_academic_search_registered_and_non_exec(tmp_path):
    names = {td["name"] for td in TOOL_DEFINITIONS}
    assert "academic_search" in names

    registry = ToolRegistry(work_dir=str(tmp_path))
    schema = next(td for td in registry.get_schemas() if td["name"] == "academic_search")
    assert "query" in schema["parameters"]["required"]

    verdict = PermissionPolicy().check("academic_search", {"query": "format C: concrete"})
    assert verdict.allowed


@pytest.mark.asyncio
async def test_academic_search_concurrent_dedup_and_formatting(tmp_path, monkeypatch):
    seen_hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host)
        if request.url.host == "api.crossref.org":
            return httpx.Response(200, json={
                "message": {
                    "items": [
                        {
                            "DOI": "10.1000/dup1",
                            "title": ["Deep Learning for Crack Detection"],
                            "author": [{"given": "Alice", "family": "Smith"}],
                            "container-title": ["Automation in Construction"],
                            "issued": {"date-parts": [[2023]]},
                            "is-referenced-by-count": 42,
                            "abstract": "<jats:p>We detect cracks automatically.</jats:p>",
                        },
                        {
                            "DOI": "10.1000/cr-only",
                            "title": ["Ultrasonic Testing of Concrete"],
                            "author": [{"given": "Bob", "family": "Jones"}],
                            "container-title": ["NDT & E International"],
                            "issued": {"date-parts": [[2021]]},
                            "is-referenced-by-count": 15,
                        },
                    ],
                },
            })
        if request.url.host == "api.openalex.org":
            return httpx.Response(200, json={
                "results": [
                    {
                        "doi": "https://doi.org/10.1000/DUP1",
                        "title": "Deep Learning for Crack Detection",
                        "authorships": [{"author": {"display_name": "Alice Smith"}}],
                        "publication_year": 2023,
                        "primary_location": {"source": {"display_name": "Automation in Construction"}},
                        "cited_by_count": 50,
                        "abstract_inverted_index": {"Reconstructed": [0], "abstract": [1], "text": [2]},
                    },
                    {
                        "doi": "https://doi.org/10.1000/oa-only",
                        "title": "Transformer Models in Structural Health Monitoring",
                        "authorships": [{"author": {"display_name": "Carol Lee"}}],
                        "publication_year": 2024,
                        "primary_location": {"source": {"display_name": "Mechanical Systems"}},
                        "cited_by_count": 12,
                        "abstract_inverted_index": {"Structural": [0], "health": [1], "monitoring": [2]},
                    },
                ],
            })
        raise AssertionError(f"Unexpected host: {request.url}")

    fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(mod, "_shared_client", lambda: fake_client)

    try:
        out = await mod.academic_search("crack detection", max_results=10, sandbox=str(tmp_path))
    finally:
        await fake_client.aclose()

    assert set(seen_hosts) == {"api.crossref.org", "api.openalex.org"}
    assert "(3 paper(s))" in out
    assert "Deep Learning for Crack Detection" in out
    assert "crossref+openalex" in out
    assert "Citations: 50" in out
    assert "Ultrasonic Testing of Concrete" in out
    assert "Transformer Models in Structural Health Monitoring" in out
    assert "Structural health monitoring" in out
    assert "<jats:p>" not in out


@pytest.mark.asyncio
async def test_academic_search_memory_and_disk_cache(tmp_path, monkeypatch):
    network_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal network_calls
        network_calls += 1
        if request.url.host == "api.crossref.org":
            return httpx.Response(200, json={
                "message": {
                    "items": [{
                        "DOI": "10.1000/cached1",
                        "title": ["Cached Paper Title"],
                        "author": [{"given": "Dan", "family": "Wu"}],
                        "issued": {"date-parts": [[2024]]},
                        "is-referenced-by-count": 7,
                        "abstract": "Cached abstract.",
                    }],
                },
            })
        return httpx.Response(200, json={"results": []})

    fake_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(mod, "_shared_client", lambda: fake_client)

    try:
        first = await mod.academic_search("cached query", sandbox=str(tmp_path))
        assert network_calls == 2
        assert "Cached Paper Title" in first
        assert ", cached)" not in first

        # Second call hits memory cache (0 extra HTTP calls)
        second = await mod.academic_search("cached query", sandbox=str(tmp_path))
        assert network_calls == 2
        assert ", cached)" in second

        # Clear memory cache -> third call hits disk cache (still 0 extra HTTP calls)
        mod.clear_cache()
        cache_file = tmp_path / ".ra" / "academic_search_cache.json"
        assert cache_file.exists()
        assert json.loads(cache_file.read_text(encoding="utf-8"))

        third = await mod.academic_search("cached query", sandbox=str(tmp_path))
        assert network_calls == 2
        assert "Cached Paper Title" in third
        assert ", cached)" in third
    finally:
        await fake_client.aclose()


@pytest.mark.asyncio
async def test_academic_search_partial_failure_and_total_failure(tmp_path, monkeypatch):
    def partial_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.crossref.org":
            return httpx.Response(503, text="unavailable")
        return httpx.Response(200, json={
            "results": [{
                "doi": "https://doi.org/10.1000/oa-resilient",
                "title": "Resilient OpenAlex Result",
                "authorships": [],
                "publication_year": 2022,
                "cited_by_count": 3,
            }],
        })

    c1 = httpx.AsyncClient(transport=httpx.MockTransport(partial_handler))
    monkeypatch.setattr(mod, "_shared_client", lambda: c1)
    try:
        out = await mod.academic_search("resilience", sandbox=str(tmp_path))
        assert "Resilient OpenAlex Result" in out
    finally:
        await c1.aclose()

    mod.clear_cache()

    def total_fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    c2 = httpx.AsyncClient(transport=httpx.MockTransport(total_fail_handler))
    monkeypatch.setattr(mod, "_shared_client", lambda: c2)
    try:
        err = await mod.academic_search("broken query", sandbox=str(tmp_path))
        assert err.startswith("Error: academic_search failed")
    finally:
        await c2.aclose()


@pytest.mark.asyncio
async def test_academic_search_validation_and_year_filtering(tmp_path, monkeypatch):
    assert (await mod.academic_search("   ")).startswith("Error:")
    assert (await mod.academic_search("q", sources="unknown")).startswith("Error:")

    captured_params: dict[str, dict[str, str]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_params[request.url.host] = dict(request.url.params)
        if request.url.host == "api.crossref.org":
            return httpx.Response(200, json={
                "message": {
                    "items": [
                        {"DOI": "10.1/old", "title": ["Old Paper"], "issued": {"date-parts": [[2015]]}, "abstract": "Old abstract."},
                        {"DOI": "10.1/new", "title": ["Recent Paper"], "issued": {"date-parts": [[2023]]}, "abstract": "Recent abstract."},
                    ],
                },
            })
        return httpx.Response(200, json={"results": []})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(mod, "_shared_client", lambda: client)
    try:
        out = await mod.academic_search("test", year_from=2020, year_to=2024, sandbox=str(tmp_path))
    finally:
        await client.aclose()

    assert "from-pub-date:2020,until-pub-date:2024" in captured_params["api.crossref.org"]["filter"]
    assert captured_params["api.openalex.org"]["filter"] == "publication_year:2020-2024"
    assert "Recent Paper" in out
    assert "Old Paper" not in out


def test_academic_search_schema_lists_all_sources():
    schema = next(td for td in TOOL_DEFINITIONS if td["name"] == "academic_search")
    assert set(schema["parameters"]["properties"]["sources"]["enum"]) == {
        "both",
        "auto",
        "all",
        "crossref",
        "openalex",
        "elsevier",
        "springer",
        "semantic_scholar",
        "arxiv",
        "pubmed",
        "dblp",
    }
    assert "offset" in schema["parameters"]["properties"]


@pytest.mark.asyncio
async def test_academic_search_federated_elsevier_springer_s2_and_doi_merge(tmp_path, monkeypatch):
    monkeypatch.setenv("ELSEVIER_API_KEY", "test-els-key")
    monkeypatch.setenv("ELSEVIER_INSTTOKEN", "test-inst-token")
    monkeypatch.setenv("SPRINGER_API_KEY", "test-spr-key")
    monkeypatch.setenv("SEMANTIC_SCHOLAR_API_KEY", "test-s2-key")
    monkeypatch.setenv("OPENALEX_EMAIL", "researcher@example.edu")

    seen_hosts: list[str] = []
    elsevier_views: list[str] = []
    seen_uas: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_hosts.append(request.url.host)
        seen_uas.append(request.headers.get("User-Agent", ""))
        if request.url.host == "api.crossref.org":
            return httpx.Response(200, json={"message": {"items": []}})
        if request.url.host == "api.openalex.org":
            return httpx.Response(200, json={
                "results": [{
                    "doi": "https://doi.org/10.1016/j.autcon.2025.001",
                    "title": "Federated Structural Monitoring",
                    "authorships": [{"author": {"display_name": "Alice Smith"}}],
                    "publication_year": 2025,
                    "primary_location": {"source": {"display_name": "Automation in Construction"}},
                    "cited_by_count": 25,
                    "abstract_inverted_index": {"Full": [0], "OpenAlex": [1], "abstract": [2], "text.": [3]},
                    "best_oa_location": {"pdf_url": "https://oa.example.org/fed.pdf"},
                }],
            })
        if request.url.host == "api.elsevier.com":
            assert request.headers.get("X-ELS-APIKey") == "test-els-key"
            assert request.headers.get("X-ELS-Insttoken") == "test-inst-token"
            view = request.url.params.get("view", "")
            elsevier_views.append(view)
            if view == "COMPLETE":
                return httpx.Response(403, text="insttoken view denied")
            return httpx.Response(200, json={
                "search-results": {
                    "entry": [{
                        "dc:title": "Federated Structural Monitoring",
                        "dc:creator": "Smith A.",
                        "prism:publicationName": "Automation in Construction",
                        "prism:coverDate": "2025-02-01",
                        "prism:doi": "10.1016/j.autcon.2025.001",
                        "citedby-count": "20",
                    }],
                },
            })
        if request.url.host == "api.springernature.com":
            assert request.url.params.get("api_key") == "test-spr-key"
            return httpx.Response(200, json={
                "records": [{
                    "title": "Springer Digital Twin Review",
                    "creators": [{"creator": "Bob Jones"}],
                    "publicationName": "Archives of Computational Methods",
                    "publicationDate": "2024-06-15",
                    "doi": "10.1007/s11831-024-0001",
                    "abstract": "<p>Comprehensive <b>digital twin</b> review.</p>",
                    "openaccess": "true",
                    "url": [{"format": "pdf", "value": "https://link.springer.com/content/pdf/twin.pdf"}],
                }],
            })
        if request.url.host == "api.semanticscholar.org":
            assert request.headers.get("x-api-key") == "test-s2-key"
            return httpx.Response(200, json={
                "data": [{
                    "title": "S2 Graph Paper",
                    "authors": [{"name": "Carol Lee"}],
                    "year": 2024,
                    "venue": "NeurIPS",
                    "citationCount": 18,
                    "externalIds": {"DOI": "10.5555/s2-paper"},
                    "abstract": None,
                    "tldr": {"text": "Graph neural networks speed up simulation."},
                    "openAccessPdf": {"url": "https://s2.example.org/graph.pdf"},
                }],
            })
        raise AssertionError(f"Unexpected host: {request.url}")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(mod, "_shared_client", lambda: client)
    try:
        out = await mod.academic_search(
            "structural monitoring",
            year_from=2023,
            year_to=2025,
            sources="auto",
            sandbox=str(tmp_path),
        )
    finally:
        await client.aclose()

    assert set(seen_hosts) == {
        "api.crossref.org",
        "api.openalex.org",
        "api.elsevier.com",
        "api.springernature.com",
        "api.semanticscholar.org",
    }
    assert elsevier_views == ["COMPLETE", "STANDARD"]
    assert all("ResearchAssistant/3.8 (mailto:researcher@example.edu)" == ua for ua in seen_uas)
    assert "(3 paper(s))" in out
    assert "openalex+elsevier" in out or "elsevier+openalex" in out
    assert "Full OpenAlex abstract text." in out
    assert "Comprehensive digital twin review." in out
    assert "https://link.springer.com/content/pdf/twin.pdf" in out
    assert "- TLDR: Graph neural networks speed up simulation." in out
    assert "- Abstract: [TLDR] Graph neural networks speed up simulation." in out


@pytest.mark.asyncio
async def test_academic_search_elsevier_single_source_enriches_abstracts_via_openalex(tmp_path, monkeypatch):
    monkeypatch.setenv("ELSEVIER_API_KEY", "test-els-key")
    monkeypatch.delenv("ELSEVIER_INSTTOKEN", raising=False)

    openalex_calls: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.elsevier.com":
            return httpx.Response(200, json={
                "search-results": {
                    "entry": [
                        {"error": "ignored entry"},
                        {
                            "dc:title": "Elsevier Paper Missing Abstract",
                            "dc:creator": "Dana White",
                            "prism:publicationName": "Engineering Structures",
                            "prism:coverDate": "2024-01-10",
                            "prism:doi": "10.1016/j.engstruct.2024.100",
                            "citedby-count": "11",
                        },
                        {
                            "dc:title": "Elsevier Paper With Abstract",
                            "dc:creator": "Evan Park",
                            "prism:publicationName": "Construction Materials",
                            "prism:coverDate": "2023-05-01",
                            "prism:doi": "10.1016/j.conmat.2023.200",
                            "citedby-count": "4",
                            "dc:description": "Already has abstract from Scopus.",
                        },
                    ],
                },
            })
        if request.url.host == "api.openalex.org":
            openalex_calls.append(dict(request.url.params))
            return httpx.Response(200, json={
                "results": [{
                    "doi": "https://doi.org/10.1016/j.engstruct.2024.100",
                    "abstract_inverted_index": {"Backfilled": [0], "abstract": [1], "via": [2], "OpenAlex.": [3]},
                    "best_oa_location": {"pdf_url": "https://oa.example.org/100.pdf"},
                }],
            })
        raise AssertionError(f"Unexpected host: {request.url}")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(mod, "_shared_client", lambda: client)
    try:
        out = await mod.academic_search("engineering", sources="elsevier", sandbox=str(tmp_path))
    finally:
        await client.aclose()

    assert len(openalex_calls) == 1
    assert openalex_calls[0]["filter"] == "doi:10.1016/j.engstruct.2024.100"
    assert openalex_calls[0]["per_page"] == "25"
    assert "Backfilled abstract via OpenAlex." in out
    assert "https://oa.example.org/100.pdf" in out
    assert "Already has abstract from Scopus." in out


@pytest.mark.asyncio
async def test_academic_search_arxiv_atom_xml(tmp_path, monkeypatch):
    atom_xml = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <title>Physics-Informed Neural Networks
      for Damage Detection</title>
    <published>2024-03-12T10:00:00Z</published>
    <summary>We combine PDE residuals with
      sensor measurements.</summary>
    <author><name>Grace Hopper</name></author>
    <author><name>Ada Lovelace</name></author>
    <arxiv:doi>10.48550/arXiv.2403.00001</arxiv:doi>
    <link title="pdf" href="https://arxiv.org/pdf/2403.00001.pdf" rel="related" type="application/pdf"/>
  </entry>
</feed>"""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "export.arxiv.org"
        assert request.url.params.get("search_query") == "all:pinn AND all:damage"
        assert "%2B" not in str(request.url)
        return httpx.Response(200, text=atom_xml)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(mod, "_shared_client", lambda: client)
    try:
        out = await mod.academic_search("pinn damage", sources="arxiv", sandbox=str(tmp_path))
    finally:
        await client.aclose()

    assert "Physics-Informed Neural Networks for Damage Detection" in out
    assert "Grace Hopper, Ada Lovelace" in out
    assert "Year: 2024 | Venue: arXiv" in out
    assert "10.48550/arXiv.2403.00001" in out
    assert "https://arxiv.org/pdf/2403.00001.pdf" in out
    assert "We combine PDE residuals with sensor measurements." in out


@pytest.mark.asyncio
async def test_academic_search_429_retry_and_cooldown_circuit_breaker(tmp_path, monkeypatch):
    monkeypatch.delenv("ELSEVIER_API_KEY", raising=False)
    monkeypatch.delenv("SPRINGER_API_KEY", raising=False)
    monkeypatch.delenv("SEMANTIC_SCHOLAR_API_KEY", raising=False)

    crossref_calls = 0
    openalex_calls = 0

    def retry_then_ok_handler(request: httpx.Request) -> httpx.Response:
        nonlocal crossref_calls, openalex_calls
        if request.url.host == "api.crossref.org":
            crossref_calls += 1
            if crossref_calls == 1:
                return httpx.Response(429, headers={"Retry-After": "1"}, text="slow down")
            return httpx.Response(200, json={
                "message": {"items": [{"DOI": "10.1/retry-ok", "title": ["Recovered After 429"], "abstract": "Recovered abstract."}]},
            })
        openalex_calls += 1
        return httpx.Response(200, json={"results": []})

    c1 = httpx.AsyncClient(transport=httpx.MockTransport(retry_then_ok_handler))
    monkeypatch.setattr(mod, "_shared_client", lambda: c1)
    try:
        out1 = await mod.academic_search("retry query", sandbox=str(tmp_path))
    finally:
        await c1.aclose()

    assert crossref_calls == 2
    assert openalex_calls == 1
    assert "Recovered After 429" in out1

    mod.clear_cache()
    crossref_calls = 0
    openalex_calls = 0

    def cooldown_handler(request: httpx.Request) -> httpx.Response:
        nonlocal crossref_calls, openalex_calls
        if request.url.host == "api.crossref.org":
            crossref_calls += 1
            return httpx.Response(429, headers={"Retry-After": "30"}, text="rate limited")
        openalex_calls += 1
        return httpx.Response(200, json={
            "results": [{
                "doi": "https://doi.org/10.1/healthy-oa",
                "title": f"Healthy OpenAlex #{openalex_calls}",
                "publication_year": 2024,
                "abstract_inverted_index": {"Healthy": [0], "abstract.": [1]},
            }],
        })

    c2 = httpx.AsyncClient(transport=httpx.MockTransport(cooldown_handler))
    monkeypatch.setattr(mod, "_shared_client", lambda: c2)
    try:
        out2 = await mod.academic_search("cooldown query 1", sandbox=str(tmp_path))
        assert crossref_calls == 1
        assert mod._PROVIDER_COOLDOWN_UNTIL.get("crossref", 0) > time.time()
        assert "Healthy OpenAlex #1" in out2

        # Subsequent call skips cooled-down Crossref (0 HTTP calls to Crossref) and succeeds from OpenAlex.
        out3 = await mod.academic_search("cooldown query 2", sandbox=str(tmp_path))
        assert crossref_calls == 1
        assert openalex_calls == 2
        assert "Healthy OpenAlex #2" in out3
    finally:
        await c2.aclose()


@pytest.mark.asyncio
async def test_academic_search_singleflight_concurrent_dedup(tmp_path, monkeypatch):
    monkeypatch.delenv("ELSEVIER_API_KEY", raising=False)
    monkeypatch.delenv("SPRINGER_API_KEY", raising=False)
    monkeypatch.delenv("SEMANTIC_SCHOLAR_API_KEY", raising=False)

    network_calls = 0

    async def async_handler(request: httpx.Request) -> httpx.Response:
        nonlocal network_calls
        network_calls += 1
        await asyncio.sleep(0.01)
        if request.url.host == "api.crossref.org":
            return httpx.Response(200, json={
                "message": {"items": [{"DOI": "10.1/sf", "title": ["Singleflight Paper"], "abstract": "Singleflight abstract."}]},
            })
        return httpx.Response(200, json={"results": []})

    client = httpx.AsyncClient(transport=httpx.MockTransport(async_handler))
    monkeypatch.setattr(mod, "_shared_client", lambda: client)
    try:
        r1, r2 = await asyncio.gather(
            mod.academic_search("singleflight query", sandbox=str(tmp_path)),
            mod.academic_search("singleflight query", sandbox=str(tmp_path)),
        )
    finally:
        await client.aclose()

    assert network_calls == 2
    assert r1 == r2
    assert "Singleflight Paper" in r1


@pytest.mark.asyncio
async def test_semantic_scholar_headers_and_403_cooldown(tmp_path, monkeypatch, caplog):
    import logging

    monkeypatch.delenv("OPENALEX_EMAIL", raising=False)
    monkeypatch.setenv("SEMANTIC_SCHOLAR_API_KEY", "s2-test-key")

    calls = 0
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        seen_headers.append({k.lower(): v for k, v in request.headers.items()})
        return httpx.Response(403, text="Forbidden")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(mod, "_shared_client", lambda: client)
    caplog.set_level(logging.WARNING, logger=mod._LOGGER.name)
    try:
        out1 = await mod.academic_search(
            "forbidden query 1", sources="semantic_scholar", sandbox=str(tmp_path)
        )
        out2 = await mod.academic_search(
            "forbidden query 2", sources="semantic_scholar", sandbox=str(tmp_path)
        )
    finally:
        await client.aclose()

    assert calls == 1
    assert seen_headers[0].get("accept") == "application/json"
    assert "ResearchAssistant/" in seen_headers[0].get("user-agent", "")
    assert seen_headers[0].get("x-api-key") == "s2-test-key"
    assert mod._PROVIDER_COOLDOWN_UNTIL.get("semantic_scholar_keyed", 0) > time.time()
    assert "403" in out1
    assert "cooldown" in out2.lower()
    s2_warnings = [r for r in caplog.records if "403 Forbidden" in r.message]
    assert len(s2_warnings) == 1
