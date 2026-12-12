"""Unit tests for w3-citation-graph features."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from research_assistant.gates.citation_gate import CitationGate
from research_assistant.gates.claim_grounding_gate import ClaimGroundingGate
from research_assistant.tools import academic_search as acad
from research_assistant.tools import citation_verify as cv


def _make_mock_client(handler) -> httpx.AsyncClient:
    transport = httpx.MockTransport(handler)
    return httpx.AsyncClient(transport=transport)


# ---------------------------------------------------------------------------
# 1. academic_search: PubMed, DBLP, offset, sources="all", snowball_citations
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_search_pubmed_and_offset(monkeypatch: pytest.MonkeyPatch) -> None:
    acad.clear_cache()
    seen_params: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen_params.append((url, dict(request.url.params)))
        if "esearch.fcgi" in url:
            return httpx.Response(
                200,
                json={"esearchresult": {"idlist": ["12345678"]}},
            )
        if "esummary.fcgi" in url:
            return httpx.Response(
                200,
                json={
                    "result": {
                        "uids": ["12345678"],
                        "12345678": {
                            "title": "Deep Learning for Protein Folding.",
                            "authors": [{"name": "Jumper J"}],
                            "pubdate": "2021 Jul",
                            "fulljournalname": "Nature",
                            "articleids": [{"idtype": "doi", "value": "10.1038/s41586-021-03819-2"}],
                        },
                    }
                },
            )
        return httpx.Response(404)

    client = _make_mock_client(handler)
    monkeypatch.setattr(acad, "_shared_client", lambda: client)

    out = await acad.academic_search("protein folding", sources="pubmed", offset=5)
    assert "Deep Learning for Protein Folding" in out
    assert "10.1038/s41586-021-03819-2" in out
    assert "pubmed" in out
    esearch_call = next(p for u, p in seen_params if "esearch.fcgi" in u)
    assert esearch_call["retstart"] == "5"


@pytest.mark.asyncio
async def test_search_dblp_and_offset(monkeypatch: pytest.MonkeyPatch) -> None:
    acad.clear_cache()
    seen_params: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_params.append(dict(request.url.params))
        return httpx.Response(
            200,
            json={
                "result": {
                    "hits": {
                        "hit": [
                            {
                                "info": {
                                    "title": "Attention Is All You Need.",
                                    "authors": {"author": [{"text": "Ashish Vaswani"}, {"text": "Noam Shazeer"}]},
                                    "year": "2017",
                                    "venue": "NIPS",
                                    "doi": "10.5555/3295222.3295349",
                                }
                            }
                        ]
                    }
                }
            },
        )

    client = _make_mock_client(handler)
    monkeypatch.setattr(acad, "_shared_client", lambda: client)

    out = await acad.academic_search("attention transformer", sources="dblp", offset=10)
    assert "Attention Is All You Need" in out
    assert "dblp" in out
    assert seen_params[0]["f"] == "10"


@pytest.mark.asyncio
async def test_academic_search_sources_all(monkeypatch: pytest.MonkeyPatch) -> None:
    acad.clear_cache()
    called_hosts: set[str] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        called_hosts.add(request.url.host)
        if "openalex" in request.url.host:
            return httpx.Response(200, json={"results": [{"title": "All Sources Paper", "publication_year": 2024, "doi": "https://doi.org/10.1000/all"}]})
        if "crossref" in request.url.host:
            return httpx.Response(200, json={"message": {"items": []}})
        if "semanticscholar" in request.url.host:
            return httpx.Response(200, json={"data": []})
        if "arxiv" in request.url.host:
            return httpx.Response(200, text="<feed xmlns='http://www.w3.org/2005/Atom'></feed>")
        if "ncbi" in request.url.host:
            return httpx.Response(200, json={"esearchresult": {"idlist": []}})
        if "dblp" in request.url.host:
            return httpx.Response(200, json={"result": {"hits": {"hit": []}}})
        return httpx.Response(404)

    client = _make_mock_client(handler)
    monkeypatch.setattr(acad, "_shared_client", lambda: client)

    out = await acad.academic_search("test query", sources="all")
    assert "All Sources Paper" in out
    assert {"api.openalex.org", "api.crossref.org", "eutils.ncbi.nlm.nih.gov", "dblp.org"}.issubset(called_hosts)


@pytest.mark.asyncio
async def test_snowball_citations_openalex(monkeypatch: pytest.MonkeyPatch) -> None:
    acad.clear_cache()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://api.openalex.org/works/https://doi.org/10.1000/seed"):
            return httpx.Response(
                200,
                json={
                    "id": "https://openalex.org/W100",
                    "title": "Seed Paper",
                    "doi": "https://doi.org/10.1000/seed",
                    "publication_year": 2022,
                    "cited_by_count": 50,
                    "referenced_works": ["https://openalex.org/W99"],
                },
            )
        if "filter=cites%3AW100" in url or "filter=cites:W100" in url:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "https://openalex.org/W200",
                            "title": "Forward Citing Paper",
                            "doi": "https://doi.org/10.1000/forward",
                            "publication_year": 2024,
                            "cited_by_count": 12,
                        }
                    ]
                },
            )
        if "filter=openalex_id" in url:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "id": "https://openalex.org/W99",
                            "title": "Backward Reference Paper",
                            "doi": "https://doi.org/10.1000/backward",
                            "publication_year": 2020,
                            "cited_by_count": 200,
                        }
                    ]
                },
            )
        return httpx.Response(404)

    client = _make_mock_client(handler)
    monkeypatch.setattr(acad, "_shared_client", lambda: client)

    res = await acad.snowball_citations("10.1000/seed", direction="both", limit=10)
    assert res["seed"]["title"] == "Seed Paper"
    assert res["counts"] == {"cited_by": 1, "references": 1}
    assert res["cited_by"][0]["title"] == "Forward Citing Paper"
    assert res["references"][0]["title"] == "Backward Reference Paper"


@pytest.mark.asyncio
async def test_snowball_citations_s2_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    acad.clear_cache()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "openalex.org" in url:
            return httpx.Response(404)
        if "/citations" in url:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "citingPaper": {
                                "title": "S2 Citing Paper",
                                "year": 2025,
                                "authors": [{"name": "Alice"}],
                                "externalIds": {"DOI": "10.1000/s2cb"},
                                "citationCount": 3,
                            }
                        }
                    ]
                },
            )
        if "/references" in url:
            return httpx.Response(200, json={"data": []})
        return httpx.Response(404)

    client = _make_mock_client(handler)
    monkeypatch.setattr(acad, "_shared_client", lambda: client)

    res = await acad.snowball_citations("arXiv:2301.07041", direction="forward", limit=5)
    assert res["direction"] == "cited_by"
    assert res["counts"]["cited_by"] == 1
    assert res["cited_by"][0]["doi"] == "10.1000/s2cb"


# ---------------------------------------------------------------------------
# 2. citation_verify: preprint upgrade detection & VerificationReport
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_preprint_upgrade_detection_openalex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cv.reset_provider_cooldowns()
    bib_file = tmp_path / "references.bib"
    bib_file.write_text(
        '@article{smith2023pre,\n'
        '  author = {Alice Smith},\n'
        '  title = {Neural Graph Reasoning for Science},\n'
        '  journal = {arXiv preprint arXiv:2301.07041},\n'
        '  year = {2023},\n'
        '  doi = {10.48550/arXiv.2301.07041}\n'
        '}\n',
        encoding="utf-8",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "api.crossref.org/works/10.48550" in url:
            return httpx.Response(
                200,
                json={
                    "message": {
                        "title": ["Neural Graph Reasoning for Science"],
                        "author": [{"family": "Smith", "given": "Alice"}],
                        "issued": {"date-parts": [[2023]]},
                    }
                },
            )
        if "api.openalex.org/works" in url:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "Neural Graph Reasoning for Science",
                            "doi": "https://doi.org/10.1038/s41586-024-00001-x",
                            "type": "article",
                            "publication_year": 2024,
                            "primary_location": {"source": {"display_name": "Nature", "type": "journal"}},
                        }
                    ]
                },
            )
        return httpx.Response(404)

    client = _make_mock_client(handler)
    monkeypatch.setattr(cv, "_shared_client", lambda: client)

    report = await cv.verify_bibtex_file(bib_file, cache_path=tmp_path / "cache.json")
    assert report.verified == 1
    r = report.results[0]
    assert r.published_version_doi == "10.1038/s41586-024-00001-x"
    assert "Nature" in r.preprint_upgrade_note

    d = report.to_dict()
    assert d["retracted_keys"] == []
    assert len(d["preprint_upgrades"]) == 1
    assert d["preprint_upgrades"][0]["published_version_doi"] == "10.1038/s41586-024-00001-x"

    md = cv._format_report(report)
    assert "Preprint upgrades available" in md
    assert "10.1038/s41586-024-00001-x" in md


def test_verification_report_retracted_keys_and_to_dict() -> None:
    r1 = cv.CitationResult(
        key="bad2020",
        title="Retracted Study",
        doi="10.1000/bad",
        year=2020,
        authors="Bob",
        status="verified",
        confidence=0.95,
        retracted=True,
    )
    report = cv.VerificationReport(bib_path="refs.bib", total=1, verified=1, retracted=1, results=[r1])
    assert report.retracted_keys == ["bad2020"]
    d = report.to_dict()
    assert d["retracted_keys"] == ["bad2020"]
    assert "bad2020" in cv._format_report(report)


# ---------------------------------------------------------------------------
# 3. ClaimGroundingGate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_claim_grounding_gate_md_classifications(tmp_path: Path) -> None:
    bib = tmp_path / "refs.bib"
    bib.write_text(
        "@article{vaswani2017,\n"
        "  author = {Vaswani, Ashish},\n"
        "  title = {Attention Is All You Need},\n"
        "  journal = {NeurIPS},\n"
        "  year = {2017},\n"
        "  abstract = {We propose the Transformer architecture based solely on self-attention mechanisms, achieving 28.4 BLEU on WMT 2014 English-to-German translation.}\n"
        "}\n"
        "@article{retracted2020,\n"
        "  author = {Doe, Jane},\n"
        "  title = {Fake Miracle Cure},\n"
        "  year = {2020}\n"
        "}\n",
        encoding="utf-8",
    )
    doc = tmp_path / "paper.md"
    doc.write_text(
        "The Transformer uses self-attention mechanisms and achieves 28.4 BLEU [vaswani2017].\n"
        "Quantum entanglement drives photosynthesis in rocks [vaswani2017].\n"
        "This result was later questioned [retracted2020].\n"
        "Missing citation key here [unknown2025].\n",
        encoding="utf-8",
    )

    gate = ClaimGroundingGate(doc, bib, retracted_keys={"retracted2020"})
    res = await gate.run({})
    assert not res.passed
    counts = res.details["counts"]
    assert counts["supported"] == 1
    assert counts["mismatched"] == 1
    assert counts["retracted"] == 1
    assert counts["undefined_key"] == 1


@pytest.mark.asyncio
async def test_claim_grounding_gate_tex_and_judge_fn(tmp_path: Path) -> None:
    bib = tmp_path / "refs.bib"
    bib.write_text(
        "@article{smith2022,\n"
        "  author = {Smith, John},\n"
        "  title = {Graph Neural Networks},\n"
        "  year = {2022}\n"
        "}\n",
        encoding="utf-8",
    )
    tex = tmp_path / "paper.tex"
    tex.write_text(
        "% Commented out \\cite{ghost2020}\n"
        "Message passing improves node classification \\cite{smith2022}.\n",
        encoding="utf-8",
    )

    async def fake_judge(sentence: str, key: str, evidence: str) -> dict[str, Any]:
        assert key == "smith2022"
        assert "Graph Neural Networks" in evidence
        return {"label": "supported", "reason": "LLM entailment confirmed", "score": 0.95}

    gate = ClaimGroundingGate(tex, bib, judge_fn=fake_judge)
    res = await gate.run({})
    assert res.passed
    assert res.details["total_links"] == 1
    assert res.details["counts"]["supported"] == 1


# ---------------------------------------------------------------------------
# 4. CitationGate structured entries
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_citation_gate_includes_structured_entries(tmp_path: Path) -> None:
    bib = tmp_path / "refs.bib"
    bib.write_text("@article{k1, title={Paper One}, author={A}, year={2023}}\n", encoding="utf-8")

    fake_report = cv.VerificationReport(
        bib_path=str(bib),
        total=1,
        verified=1,
        results=[
            cv.CitationResult(
                key="k1",
                title="Paper One",
                doi="10.48550/arXiv.2301.00001",
                year=2023,
                authors="A",
                status="verified",
                confidence=0.98,
                retracted=False,
                published_version_doi="10.1000/published",
                preprint_upgrade_note="Published version available: 10.1000/published",
                note="DOI resolved",
            )
        ],
    )

    gate = CitationGate(bib, verify_fn=lambda _p: fake_report)
    res = await gate.run({})
    assert res.passed
    assert res.details["preprint_upgrades"] == 1
    entries = res.details["entries"]
    assert len(entries) == 1
    assert entries[0]["key"] == "k1"
    assert entries[0]["status"] == "verified"
    assert entries[0]["confidence"] == 0.98
    assert entries[0]["retracted"] is False
    assert entries[0]["preprint_upgrade"]["published_version_doi"] == "10.1000/published"
