"""Tests for research_assistant.tools.academic_search."""

from __future__ import annotations

import json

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
                        {"DOI": "10.1/old", "title": ["Old Paper"], "issued": {"date-parts": [[2015]]}},
                        {"DOI": "10.1/new", "title": ["Recent Paper"], "issued": {"date-parts": [[2023]]}},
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
