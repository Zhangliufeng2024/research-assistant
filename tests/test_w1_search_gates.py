"""Adversarial unit tests for w1: academic_search, citation_verify, gates, and eval."""

from __future__ import annotations

import json
import struct
import zlib

import httpx
import pytest

from research_assistant.eval.metrics import check_thresholds, compute_metrics
from research_assistant.eval.runner import run_task
from research_assistant.gates import CitationGate, DocGate, FigureGate
from research_assistant.gates.figure_gate import build_vision_inspect_fn
from research_assistant.tools import academic_search as as_mod
from research_assistant.tools import citation_verify as cv_mod


def _make_png(width: int, height: int, *, uniform: bool = False) -> bytes:
    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    if uniform:
        row = b"\x00" + b"\xff\xff\xff" * width
    else:
        row = (b"\x00\xff\x00\x00" + b"\x00\xff\x00" * (width - 1)) if width > 0 else b"\x00"
    raw = row * height
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


@pytest.fixture(autouse=True)
def _clean_search_state():
    as_mod.clear_cache()
    cv_mod.reset_provider_cooldowns()
    yield
    as_mod.clear_cache()
    cv_mod.reset_provider_cooldowns()


# ---------------------------------------------------------------------------
# 1. academic_search.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_springer_and_arxiv_year_filters_and_arxiv_multiword_syntax(tmp_path, monkeypatch):
    monkeypatch.setenv("SPRINGER_API_KEY", "test-spr-key")
    seen_springer_q: list[str] = []
    seen_arxiv_q: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.springernature.com":
            seen_springer_q.append(request.url.params.get("q", ""))
            return httpx.Response(200, json={
                "records": [
                    {"title": "Old Springer", "publicationDate": "2018-01-01", "doi": "10.1/s1"},
                    {"title": "Valid Springer", "publicationDate": "2022-05-10", "doi": "10.1/s2"},
                ],
            })
        if request.url.host == "export.arxiv.org":
            seen_arxiv_q.append(request.url.params.get("search_query", ""))
            xml = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry><title>Old arXiv</title><published>2017-01-01T00:00:00Z</published><summary>old</summary></entry>
  <entry><title>Valid arXiv</title><published>2023-06-01T00:00:00Z</published><summary>ok</summary></entry>
</feed>"""
            return httpx.Response(200, text=xml)
        return httpx.Response(200, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(as_mod, "_shared_client", lambda: client)
    try:
        spr_out = await as_mod.academic_search(
            "graph neural", sources="springer", year_from=2020, year_to=2024, sandbox=str(tmp_path)
        )
        arx_out = await as_mod.academic_search(
            "graph neural", sources="arxiv", year_from=2020, year_to=2024, sandbox=str(tmp_path)
        )
    finally:
        await client.aclose()

    assert "datefrom:2020-01-01" in seen_springer_q[0]
    assert "dateto:2024-12-31" in seen_springer_q[0]
    assert "Valid Springer" in spr_out
    assert "Old Springer" not in spr_out

    assert seen_arxiv_q[0].startswith("all:graph AND all:neural AND submittedDate:[202001010000 TO 202412312359]")
    assert "Valid arXiv" in arx_out
    assert "Old arXiv" not in arx_out


@pytest.mark.asyncio
async def test_enrichment_runs_even_when_openalex_in_active_sources(tmp_path, monkeypatch):
    monkeypatch.delenv("ELSEVIER_API_KEY", raising=False)
    monkeypatch.delenv("SPRINGER_API_KEY", raising=False)
    monkeypatch.delenv("SEMANTIC_SCHOLAR_API_KEY", raising=False)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.crossref.org":
            return httpx.Response(200, json={
                "message": {"items": [{
                    "DOI": "10.1000/need-abs",
                    "title": ["Crossref Without Abstract"],
                    "issued": {"date-parts": [[2024]]},
                }]},
            })
        if request.url.host == "api.openalex.org":
            flt = request.url.params.get("filter", "")
            if flt.startswith("doi:"):
                return httpx.Response(200, json={
                    "results": [{
                        "doi": "https://doi.org/10.1000/need-abs",
                        "abstract_inverted_index": {"Backfilled": [0], "via": [1], "DOI.": [2]},
                    }],
                })
            return httpx.Response(200, json={"results": []})
        return httpx.Response(200, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(as_mod, "_shared_client", lambda: client)
    try:
        out = await as_mod.academic_search("enrichment test", sources="both", sandbox=str(tmp_path))
    finally:
        await client.aclose()

    assert "Backfilled via DOI." in out


def test_damped_rrf_and_2000_char_abstract_and_bibtex_escaping():
    batch1 = [{"title": "Paper A", "doi": "10.1/a", "year": 2024, "sources": ["crossref"]}]
    batch2 = [
        {"title": "Paper B", "doi": "10.1/b", "year": 2024, "sources": ["openalex"]},
        {"title": "Paper A", "doi": "10.1/a", "year": 2024, "sources": ["openalex"]},
    ]
    ranked = as_mod._merge_and_rank([batch1, batch2], max_results=5, year_from=None, year_to=None)
    by_title = {r["title"]: r for r in ranked}
    assert by_title["Paper A"]["score"] == pytest.approx(1.0 / 60 + 1.0 / 61)
    assert by_title["Paper B"]["score"] == pytest.approx(1.0 / 60)

    bib = as_mod.format_result_as_bibtex({
        "title": "100% {BERT} & {Transformer}_v2 #1",
        "authors": ["Alice Smith"],
        "year": 2024,
        "venue": "J. Test",
        "volume": "12",
        "number": "3",
        "pages": "10--20",
        "publisher": "ACME & Co",
        "url": "https://example.org/p_1",
        "doi": "10.1/x",
    })
    assert r"100\% {BERT} \& {Transformer}\_v2 \#1" in bib
    assert "volume = {12}" in bib
    assert "number = {3}" in bib
    assert "pages = {10--20}" in bib
    assert r"publisher = {ACME \& Co}" in bib
    assert r"url = {https://example.org/p\_1}" in bib


def test_atomic_disk_cache_update_preserves_existing_entries(tmp_path):
    cache_path = tmp_path / ".ra" / "academic_search_cache.json"
    as_mod._update_disk_cache(cache_path, "k1", {"cached_at": 1.0, "results": [{"title": "One"}]})
    as_mod._update_disk_cache(cache_path, "k2", {"cached_at": 2.0, "results": [{"title": "Two"}]})
    loaded = as_mod._load_disk_cache(cache_path)
    assert "k1" in loaded and "k2" in loaded


# ---------------------------------------------------------------------------
# 2. citation_verify.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_empty_title_doi_never_verified_and_retraction_flagged(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if "10.1000/empty" in str(request.url):
            return httpx.Response(200, json={
                "message": {
                    "title": ["Some Real Paper Title"],
                    "author": [{"family": "Smith"}],
                    "issued": {"date-parts": [[2024]]},
                },
            })
        if "10.1000/retracted" in str(request.url):
            return httpx.Response(200, json={
                "message": {
                    "title": ["Retracted Study on Widget"],
                    "author": [{"family": "Doe"}],
                    "issued": {"date-parts": [[2023]]},
                    "update-to": [{"type": "retraction", "DOI": "10.1000/retract-notice"}],
                },
            })
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res_empty = await cv_mod._crossref_doi(
            "10.1000/empty", "", client, expected_authors="Smith", expected_year=2024
        )
        assert res_empty is not None
        assert res_empty.status == "uncertain"
        assert res_empty.status != "verified"

        res_retracted = await cv_mod._crossref_doi(
            "10.1000/retracted",
            "Retracted Study on Widget",
            client,
            expected_authors="Doe",
            expected_year=2023,
        )
        assert res_retracted is not None
        assert res_retracted.retracted is True
        assert "RETRACTED" in res_retracted.note


def test_cjk_authors_conflict_rejects_single_char_overlap():
    assert cv_mod._authors_conflict("张三", [{"name": "张四"}]) is True
    assert cv_mod._authors_conflict("张三", [{"name": "张"}]) is True
    assert cv_mod._authors_conflict("张三", [{"name": "张三"}]) is False
    assert cv_mod._authors_conflict("张三丰", [{"name": "张三"}]) is False


def test_uncertain_cache_ttl_24h_vs_verified_30d():
    now = 10_000_000.0
    age_25h = now - 25 * 3600
    uncertain_entry = {
        "schema_version": cv_mod._CACHE_SCHEMA_VERSION,
        "cached_at": age_25h,
        "result": {"status": "uncertain"},
    }
    verified_entry = {
        "schema_version": cv_mod._CACHE_SCHEMA_VERSION,
        "cached_at": age_25h,
        "result": {"status": "verified"},
    }
    assert cv_mod._cache_entry_fresh(uncertain_entry, now) is False
    assert cv_mod._cache_entry_fresh(verified_entry, now) is True


@pytest.mark.asyncio
async def test_citation_gate_blocks_retracted_citation(tmp_path):
    bib = tmp_path / "refs.bib"
    bib.write_text("@article{bad2023, title={Retracted}}", encoding="utf-8")
    rep = cv_mod.VerificationReport(
        bib_path=str(bib),
        total=1,
        verified=1,
        retracted=1,
        results=[
            cv_mod.CitationResult(
                key="bad2023",
                title="Retracted",
                doi="10.1/r",
                year=2023,
                authors="Doe",
                status="verified",
                confidence=0.95,
                retracted=True,
            )
        ],
    )
    gate = CitationGate(bib, verify_fn=lambda _p: rep)
    res = await gate.run({})
    assert not res.passed
    assert any("RETRACTED [bad2023]" in f for f in res.failures)


# ---------------------------------------------------------------------------
# 3. doc_gate.py & figure_gate.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_doc_gate_headings_refs_word_count_placeholders_bib_and_fig_order(tmp_path):
    from docx import Document

    bib = tmp_path / "refs.bib"
    bib.write_text(
        "@article{smith2024good, title={Good Paper}, author={Smith, Alice}, year={2024}}\n"
        "@article{unused2022, title={Unused Paper}, author={Jones, Bob}, year={2022}}\n",
        encoding="utf-8",
    )

    docx = tmp_path / "manuscript.docx"
    doc = Document()
    doc.add_heading("Introduction", level=1)
    # Body mentions "discussion" in prose, NOT as a heading!
    doc.add_paragraph(
        "This introduction covers the discussion of [undefined2025] and Figure 1 then Figure 3. "
        "TBD FIXME [Missing figure: arch] [待补充]."
    )
    doc.add_heading("References", level=1)
    doc.add_paragraph(" ".join(["Smith 2024"] * 120))
    doc.save(str(docx))

    gate = DocGate(
        docx,
        expected_sections=["Introduction", "Discussion"],
        target_words=100,
        min_words_ratio=0.8,
        bib_path=bib,
    )
    res = await gate.run({})
    assert not res.passed
    joined = "\n".join(res.failures)
    assert "missing sections: Discussion" in joined
    assert "placeholder text found" in joined
    assert "undefined BibTeX citation keys" in joined
    assert "undefined2025" in joined
    assert "uncited BibTeX keys" in joined
    assert "unused2022" in joined
    assert "non-monotonic figure numbering" in joined
    assert "below floor" in joined  # References words excluded from body word_count


@pytest.mark.asyncio
async def test_figure_gate_blank_png_svg_and_vision_error(tmp_path):
    figs = tmp_path / "figures"
    figs.mkdir()
    (figs / "blank.png").write_bytes(_make_png(120, 120, uniform=True))
    (figs / "good.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100"><rect width="200" height="100"/></svg>',
        encoding="utf-8",
    )

    res_blank = await FigureGate(figs, expected_figures=["blank.png"]).run({})
    assert not res_blank.passed
    assert any("blank or uniform" in f for f in res_blank.failures)

    res_svg = await FigureGate(figs, expected_figures=["good.svg"]).run({})
    assert res_svg.passed, res_svg.failures
    assert res_svg.details["dimensions"]["good.svg"] == [200, 100]

    class _BadClient:
        async def chat(self, *_a, **_kw):
            return type("Resp", (), {"content": "not json"})()

        async def close(self):
            return None

    res_vis = await build_vision_inspect_fn(lambda: _BadClient())(figs / "blank.png")
    assert res_vis["status"] == "inspection_error"
    assert res_vis["ok"] is None
    assert "non-JSON" in res_vis["warning"]


# ---------------------------------------------------------------------------
# 4. eval/metrics.py & eval/runner.py
# ---------------------------------------------------------------------------


def test_eval_metrics_verification_rate_and_none_gates_passed(tmp_path):
    from docx import Document

    run_dir = tmp_path / "run"
    (run_dir / "final").mkdir(parents=True)
    doc = Document()
    doc.add_heading("Introduction", level=1)
    doc.add_paragraph("word " * 50)
    doc.save(str(run_dir / "final" / "manuscript.docx"))
    (run_dir / "gates_report.json").write_text(json.dumps({
        "passed": True,
        "results": [{
            "name": "citations",
            "details": {"total": 10, "verified": 8, "uncertain": 2, "unverified": 0, "pass_rate": 1.0},
        }],
    }), encoding="utf-8")

    m = compute_metrics(run_dir)
    assert m["verification_rate"] == pytest.approx(0.8)

    m_none = dict(m, gates_passed=None)
    failures = check_thresholds(m_none, {"id": "t"})
    assert any("gates_passed is None" in f for f in failures)


@pytest.mark.asyncio
async def test_eval_runner_pops_docx_text(tmp_path, monkeypatch):
    from docx import Document

    run_dir = tmp_path / "run_out"
    (run_dir / "final").mkdir(parents=True)
    doc = Document()
    doc.add_heading("Introduction", level=1)
    doc.add_paragraph("secret manuscript text")
    doc.save(str(run_dir / "final" / "manuscript.docx"))
    (run_dir / "gates_report.json").write_text(
        json.dumps({"passed": True, "results": []}), encoding="utf-8"
    )

    async def fake_generate_paper(**_kwargs):
        yield {"type": "result", "paper_directory": str(run_dir)}

    monkeypatch.setattr("research_assistant.api.generate_paper", fake_generate_paper)
    report = await run_task({"id": "t1", "query": "test"}, "fake-model", tmp_path)
    assert "_docx_text" not in report
    assert "_gates_raw" not in report


def test_academic_search_schema_exposes_pubmed_dblp_all_and_offset():
    from research_assistant.tools.registry import TOOL_DEFINITIONS

    schema = next(td for td in TOOL_DEFINITIONS if td["name"] == "academic_search")
    props = schema["parameters"]["properties"]

    sources_enum = set(props["sources"]["enum"])
    assert {"all", "pubmed", "dblp"}.issubset(sources_enum)
    assert sources_enum == set(as_mod._VALID_SOURCES)

    assert "offset" in props
    assert props["offset"]["type"] == "integer"
    assert props["offset"]["default"] == 0


@pytest.mark.asyncio
async def test_registry_academic_search_forwards_pubmed_dblp_and_offset(tmp_path, monkeypatch):
    from research_assistant.tools.registry import ToolRegistry

    seen_calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "eutils.ncbi.nlm.nih.gov":
            if "esearch.fcgi" in request.url.path:
                seen_calls.append(("pubmed", request.url.params.get("retstart", "")))
                return httpx.Response(200, json={"esearchresult": {"idlist": ["12345"]}})
            return httpx.Response(200, json={
                "result": {
                    "12345": {
                        "title": "PubMed Paged Paper.",
                        "authors": [{"name": "Jane Doe"}],
                        "pubdate": "2024 Jan",
                        "fulljournalname": "BMC Med",
                        "articleids": [{"idtype": "doi", "value": "10.1000/pm1"}],
                    },
                },
            })
        if request.url.host == "dblp.org":
            seen_calls.append(("dblp", request.url.params.get("f", "")))
            return httpx.Response(200, json={
                "result": {
                    "hits": {
                        "hit": [{
                            "info": {
                                "title": "DBLP Paged Paper.",
                                "authors": {"author": [{"text": "Alan Turing"}]},
                                "year": "2024",
                                "venue": "ICML",
                                "doi": "10.1000/dblp1",
                            },
                        }],
                    },
                },
            })
        return httpx.Response(200, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(as_mod, "_shared_client", lambda: client)
    try:
        reg = ToolRegistry(work_dir=str(tmp_path))
        pm_out = await reg.execute(
            "academic_search",
            {"query": "genomics", "sources": "pubmed", "offset": 10},
        )
        dblp_out = await reg.execute(
            "academic_search",
            {"query": "transformers", "sources": "dblp", "offset": 20},
        )
    finally:
        await client.aclose()

    assert "PubMed Paged Paper" in pm_out
    assert "DBLP Paged Paper" in dblp_out
    assert ("pubmed", "10") in seen_calls
    assert ("dblp", "20") in seen_calls
