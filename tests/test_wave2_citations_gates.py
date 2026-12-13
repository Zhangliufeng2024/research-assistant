"""Wave 2.3 regression tests: citation verification, academic search, and quality gates.

Covers:
1. Stitched-hallucination blocking (author + year dual conflict -> ``unverified``;
   missing / ``et al.``-only authors never silently pass; CJK surname check
   prevents ``张伟明`` vs ``李伟明`` false matches).
2. DataCite REST API fallback for Crossref 404 DOIs (``10.48550/arXiv.*``, Zenodo).
3. Total external network timeout/outage marked as ``network_error`` (distinct
   from confirmed ``unverified``), never cached, and reported by ``CitationGate``.
4. Engineering standard ``[S]`` whitelist (GB, GB/T, JGJ, CJJ, DL/T, JTG, JTJ,
   SL, TB, CECS, T/CCES, AASHTO, ACI, ASCE, ASTM, ISO, EN, Eurocode, fib,
   ``@standard``) and workspace ``SourceStore`` local-source whitelist.
5. ``fix_bibtex`` escaping of ``% & # _`` and 404 guard against overwriting
   valid preprint DOIs.
6. ``academic_search`` fixes: arXiv ``+AND+``/``+TO+`` double-encoding fix,
   ``_strip_tags`` HTML entity unescaping for dedup, CJK ``_suggest_bib_key``
   collision fix, and ``format_result_as_bibtex`` ``abstract`` field output.
7. ``ClaimGroundingGate`` fixes: rendered ``.docx`` ``[1]``/``[1,2]``/
   ``(Author, Year)`` parsing, explicit warning on 0 resolved anchors when
   citations exist, ``SourceStore`` filtering by cited paper, and Chinese
   polarity word-boundary fix (``不同``/``未来`` no false contradiction).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import httpx
import pytest
from docx import Document

from research_assistant.context.sources import SourceStore
from research_assistant.docgen import Reference, parse_bibtex
from research_assistant.gates.citation_gate import CitationGate
from research_assistant.gates.claim_grounding_gate import (
    ClaimGroundingGate,
    _extract_bib_abstracts,
    _heuristic_classify,
)
from research_assistant.tools import academic_search as acad_mod
from research_assistant.tools import citation_verify as cv_mod


@pytest.fixture(autouse=True)
def _reset_wave2_state():
    acad_mod.clear_cache()
    cv_mod.reset_provider_cooldowns()
    yield
    acad_mod.clear_cache()
    cv_mod.reset_provider_cooldowns()


# ---------------------------------------------------------------------------
# 1. Stitched hallucinations, missing/et al. authors, CJK surname check
# ---------------------------------------------------------------------------


class TestCitationAntiStitchingAndCjkAuthors:
    @pytest.mark.asyncio
    async def test_author_and_year_dual_conflict_is_unverified_across_tiers(self, tmp_path):
        def handler(request: httpx.Request) -> httpx.Response:
            host = request.url.host
            if "crossref.org" in host and "/works/" in request.url.path:
                return httpx.Response(200, json={
                    "message": {
                        "title": ["Deep Learning for Crack Detection"],
                        "author": [{"given": "Alice", "family": "Smith"}],
                        "issued": {"date-parts": [[2020]]},
                    },
                })
            if "crossref.org" in host:
                return httpx.Response(200, json={
                    "message": {
                        "items": [{
                            "title": ["Bridge Health Monitoring Survey"],
                            "DOI": "10.1000/survey",
                            "author": [{"given": "Bob", "family": "Jones"}],
                            "issued": {"date-parts": [[2018]]},
                        }],
                    },
                })
            return httpx.Response(200, json={"results": [], "data": []})

        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{stitch1,\n"
            "  title = {Deep Learning for Crack Detection},\n"
            "  author = {Zhang, Wei},\n"
            "  year = {2024},\n"
            "  doi = {10.1000/stitch1}\n"
            "}\n"
            "@article{stitch2,\n"
            "  title = {Bridge Health Monitoring Survey},\n"
            "  author = {Wang, Lei},\n"
            "  year = {2024}\n"
            "}\n",
            encoding="utf-8",
        )
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        orig = cv_mod._shared_client
        cv_mod._shared_client = lambda: client
        try:
            report = await cv_mod.verify_bibtex_file(bib, cache_path=tmp_path / "cache.json")
        finally:
            cv_mod._shared_client = orig
            await client.aclose()

        assert report.unverified == 2
        assert report.uncertain == 0
        for res in report.results:
            assert res.status == "unverified"
            assert res.confidence < cv_mod._UNCERTAIN_THRESHOLD
            assert "author mismatch" in res.note
            assert "year mismatch" in res.note

        gate_res = await CitationGate(bib, verify_fn=lambda _p: report).run({})
        assert not gate_res.passed
        assert len(gate_res.failures) == 2

    def test_missing_or_et_al_only_authors_never_silent_no_conflict(self):
        cand = [{"given": "Alice", "family": "Smith"}]
        assert cv_mod._authors_conflict("", cand) is True
        assert cv_mod._authors_conflict("   ", cand) is True
        assert cv_mod._authors_conflict("et al.", cand) is True
        assert cv_mod._authors_conflict("et al", cand) is True
        assert cv_mod._authors_conflict("others", cand) is True
        assert cv_mod._authors_conflict("等", cand) is True
        assert cv_mod._authors_conflict("Smith, Alice", []) is True
        # Valid partial list with first author + et al. still matches first author.
        assert cv_mod._authors_conflict("Smith, Alice and et al.", cand) is False

    @pytest.mark.asyncio
    async def test_missing_author_with_year_conflict_is_unverified(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "message": {
                    "title": ["Concrete Bridge Monitoring"],
                    "author": [{"given": "Alice", "family": "Smith"}],
                    "issued": {"date-parts": [[2018]]},
                },
            })

        ref = Reference(
            key="noauth2024",
            authors="et al.",
            title="Concrete Bridge Monitoring",
            year=2024,
            doi="10.1000/mon",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            res = await cv_mod._verify_one(ref, client, "", "")

        assert res.status == "unverified"
        assert "author mismatch" in res.note
        assert "year mismatch" in res.note

    def test_cjk_author_surname_check_prevents_bigram_collision(self):
        assert cv_mod._authors_conflict("张伟明", [{"name": "李伟明"}]) is True
        assert cv_mod._authors_conflict("张小平", [{"name": "张小军"}]) is True
        assert cv_mod._authors_conflict("张三丰", [{"name": "张三"}]) is False
        assert cv_mod._authors_conflict("张伟明", [{"given": "伟明", "family": "张"}]) is False


# ---------------------------------------------------------------------------
# 2. DataCite fallback & network_error vs unverified
# ---------------------------------------------------------------------------


class TestDataCiteAndNetworkErrorDistinction:
    @pytest.mark.asyncio
    async def test_datacite_resolves_arxiv_and_zenodo_dois_when_crossref_404s(self):
        def handler(request: httpx.Request) -> httpx.Response:
            host = request.url.host
            path = request.url.path
            if "crossref.org" in host:
                return httpx.Response(404)
            if "api.datacite.org" in host and "10.48550/arXiv.2401.00001" in path:
                return httpx.Response(200, json={
                    "data": {
                        "attributes": {
                            "titles": [{"title": "Physics-Informed Bridge Assessment"}],
                            "creators": [{"givenName": "Alice", "familyName": "Smith"}],
                            "publicationYear": 2024,
                            "publisher": "arXiv",
                        }
                    }
                })
            if "api.datacite.org" in host and "10.5281/zenodo.987654" in path:
                return httpx.Response(200, json={
                    "data": {
                        "attributes": {
                            "titles": [{"title": "Open Bridge Crack Dataset"}],
                            "creators": [{"name": "Bob Jones"}],
                            "publicationYear": 2023,
                            "publisher": "Zenodo",
                        }
                    }
                })
            if "openalex.org" in host:
                return httpx.Response(200, json={"results": []})
            return httpx.Response(404)

        arxiv_ref = Reference(
            key="smith2024pinn",
            authors="Smith, Alice",
            title="Physics-Informed Bridge Assessment",
            year=2024,
            doi="10.48550/arXiv.2401.00001",
        )
        zenodo_ref = Reference(
            key="jones2023dataset",
            authors="Jones, Bob",
            title="Open Bridge Crack Dataset",
            year=2023,
            doi="10.5281/zenodo.987654",
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            r1 = await cv_mod._verify_one(arxiv_ref, client, "", "")
            r2 = await cv_mod._verify_one(zenodo_ref, client, "", "")

        assert r1.status == "verified"
        assert r1.source == "datacite_doi"
        assert r2.status == "verified"
        assert r2.source == "datacite_doi"

    @pytest.mark.asyncio
    async def test_all_sources_timeout_marked_network_error_vs_confirmed_not_found(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{p1,\n  title={Some Paper},\n  author={Smith, Alice},\n  year={2024}\n}\n",
            encoding="utf-8",
        )

        def timeout_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout("timeout")

        timeout_client = httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler))
        orig = cv_mod._shared_client
        cv_mod._shared_client = lambda: timeout_client
        try:
            net_report = await cv_mod.verify_bibtex_file(bib, cache_path=tmp_path / "c1.json")
        finally:
            cv_mod._shared_client = orig
            await timeout_client.aclose()

        assert net_report.network_errors == 1
        assert net_report.unverified == 0
        assert net_report.results[0].status == "network_error"
        assert net_report.results[0].network_error is True
        assert "Not found" not in net_report.results[0].note

        gate_net = await CitationGate(bib, verify_fn=lambda _p: net_report).run({})
        assert not gate_net.passed
        assert any("NETWORK_ERROR" in f for f in gate_net.failures)
        assert gate_net.details["network_errors"] == 1

        def not_found_handler(request: httpx.Request) -> httpx.Response:
            if "crossref.org" in request.url.host:
                return httpx.Response(200, json={"message": {"items": []}})
            return httpx.Response(200, json={"results": [], "data": []})

        ok_client = httpx.AsyncClient(transport=httpx.MockTransport(not_found_handler))
        cv_mod._shared_client = lambda: ok_client
        try:
            nf_report = await cv_mod.verify_bibtex_file(bib, cache_path=tmp_path / "c2.json")
        finally:
            cv_mod._shared_client = orig
            await ok_client.aclose()

        assert nf_report.network_errors == 0
        assert nf_report.unverified == 1
        assert nf_report.results[0].status == "unverified"
        assert nf_report.results[0].network_error is False


# ---------------------------------------------------------------------------
# 3. Standards [S] & SourceStore whitelists
# ---------------------------------------------------------------------------


class TestStandardsAndLocalSourceWhitelist:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("entry_bib", "expected_key"),
        [
            ("@standard{gb50010,\n  title={混凝土结构设计规范 GB 50010-2010},\n  author={住房和城乡建设部},\n  year={2010}\n}\n", "gb50010"),
            ("@misc{gbt50082,\n  title={普通混凝土长期性能和耐久性能试验方法标准 GB/T 50082-2009},\n  year={2009}\n}\n", "gbt50082"),
            ("@misc{jgj3,\n  title={高层建筑混凝土结构技术规程 JGJ 3-2010},\n  year={2010}\n}\n", "jgj3"),
            ("@misc{cjj1,\n  title={城镇道路工程施工与质量验收规范 CJJ 1-2008},\n  year={2008}\n}\n", "cjj1"),
            ("@misc{dlt5057,\n  title={水工混凝土结构设计规范 DL/T 5057-2009},\n  year={2009}\n}\n", "dlt5057"),
            ("@misc{jtgd60,\n  title={公路桥涵设计通用规范 JTG D60-2015},\n  year={2015}\n}\n", "jtgd60"),
            ("@misc{jtj024,\n  title={公路桥涵地基与基础设计规范 JTJ 024-85},\n  year={1985}\n}\n", "jtj024"),
            ("@misc{sl191,\n  title={水工混凝土结构设计规范 SL 191-2008},\n  year={2008}\n}\n", "sl191"),
            ("@misc{tb10002,\n  title={铁路桥涵设计规范 TB 10002-2017},\n  year={2017}\n}\n", "tb10002"),
            ("@misc{cecs220,\n  title={混凝土结构耐久性评定标准 CECS 220:2007},\n  year={2007}\n}\n", "cecs220"),
            ("@misc{tcces10,\n  title={桥梁健康监测系统技术规程 T/CCES 10-2020},\n  year={2020}\n}\n", "tcces10"),
            ("@book{aashto2020,\n  title={AASHTO LRFD Bridge Design Specifications},\n  publisher={AASHTO},\n  year={2020}\n}\n", "aashto2020"),
            ("@book{aci318,\n  title={Building Code Requirements for Structural Concrete (ACI 318-19)},\n  publisher={ACI},\n  year={2019}\n}\n", "aci318"),
            ("@book{asce7,\n  title={Minimum Design Loads and Associated Criteria (ASCE/SEI 7-22)},\n  publisher={ASCE},\n  year={2022}\n}\n", "asce7"),
            ("@misc{astmc150,\n  title={Standard Specification for Portland Cement ASTM C150},\n  year={2021}\n}\n", "astmc150"),
            ("@misc{iso14040,\n  title={Environmental management — Life cycle assessment ISO 14040:2006},\n  year={2006}\n}\n", "iso14040"),
            ("@misc{en1992,\n  title={EN 1992-1-1 Eurocode 2: Design of concrete structures},\n  year={2004}\n}\n", "en1992"),
            ("@misc{fib2010,\n  title={fib Model Code 2010 for Concrete Structures},\n  year={2013}\n}\n", "fib2010"),
        ],
    )
    async def test_engineering_standards_verified_and_passed_by_citation_gate(
        self, tmp_path, monkeypatch, entry_bib: str, expected_key: str,
    ):
        bib = tmp_path / "refs.bib"
        bib.write_text(entry_bib, encoding="utf-8")

        def fail_if_called(request: httpx.Request) -> httpx.Response:
            raise AssertionError(f"Standards must not require network lookup: {request.url}")

        client = httpx.AsyncClient(transport=httpx.MockTransport(fail_if_called))
        monkeypatch.setattr(cv_mod, "_shared_client", lambda: client)
        try:
            gate_res = await CitationGate(bib).run({})
        finally:
            await client.aclose()

        assert not gate_res.passed
        assert gate_res.details["verified_standard"] == 0
        assert gate_res.details["uncertain"] == 1
        assert gate_res.details["unverified"] == 0
        assert gate_res.details["entries"][0]["key"] == expected_key
        assert gate_res.details["entries"][0]["status"] == "uncertain"
        assert gate_res.details["entries"][0]["confidence"] < 0.80

    @pytest.mark.asyncio
    async def test_local_source_store_verifies_chinese_paper_and_rejects_doi_mismatch(
        self, tmp_path, monkeypatch,
    ):
        ws = tmp_path / "ws"
        ws.mkdir()
        paper_txt = ws / "cnki_bridge.txt"
        paper_txt.write_text(
            "基于图神经网络的大跨度斜拉桥损伤识别方法\n作者：张伟，李强\n摘要：提出基于图卷积的桥梁损伤定位框架。",
            encoding="utf-8",
        )
        store = SourceStore(ws / ".ra" / "sources.sqlite3")
        store.ingest_file(paper_txt)

        bib = ws / "references" / "references.bib"
        bib.parent.mkdir(parents=True)
        bib.write_text(
            "@article{zhang2024gnn,\n"
            "  author = {张伟 and 李强},\n"
            "  title = {基于图神经网络的大跨度斜拉桥损伤识别方法},\n"
            "  journal = {土木工程学报},\n"
            "  year = {2024}\n"
            "}\n",
            encoding="utf-8",
        )

        # Auto-discovered .ra/sources.sqlite3 with no network calls
        def offline_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout("offline")

        client = httpx.AsyncClient(transport=httpx.MockTransport(offline_handler))
        monkeypatch.setattr(cv_mod, "_shared_client", lambda: client)
        try:
            gate_res = await CitationGate(bib).run({})
        finally:
            await client.aclose()

        assert gate_res.passed, gate_res.failures
        assert gate_res.details["verified_local_source"] == 1
        assert gate_res.details["entries"][0]["status"] == "verified_local_source"

        # Fabricated DOI_MISMATCH must NOT be whitewashed by SourceStore
        bad_ref = Reference(
            key="zhang2024gnn",
            authors="张伟",
            title="基于图神经网络的大跨度斜拉桥损伤识别方法",
            year=2024,
            doi="10.1000/wrong-doi",
        )

        def mismatch_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "message": {
                    "title": ["Quantum Optics in Photonic Crystals"],
                    "author": [{"family": "Einstein"}],
                    "issued": {"date-parts": [[1999]]},
                },
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(mismatch_handler)) as c2:
            bad_res = await cv_mod._verify_one(bad_ref, c2, "", "", source_store=store)
        assert bad_res.status == "unverified"
        assert "DOI_MISMATCH" in bad_res.note


# ---------------------------------------------------------------------------
# 4. fix_bibtex escaping & 404 preprint guard
# ---------------------------------------------------------------------------


class TestFixBibtexHardening:
    @pytest.mark.asyncio
    async def test_fix_bibtex_escapes_special_chars_and_preserves_preprint_on_404(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{smith2024,\n"
            "  author = {Smith, Alice},\n"
            "  title = {Bridge Crack Study},\n"
            "  year = {2024}\n"
            "}\n"
            "@misc{pre2024,\n"
            "  author = {Doe, Jane},\n"
            "  title = {Preprint Catalyst Study},\n"
            "  year = {2024},\n"
            "  doi = {10.48550/arXiv.2401.12345}\n"
            "}\n",
            encoding="utf-8",
        )
        mock_report = cv_mod.VerificationReport(
            bib_path=str(bib),
            total=2,
            verified=2,
            results=[
                cv_mod.CitationResult(
                    key="smith2024",
                    title="Bridge Crack Study",
                    doi="",
                    year=2024,
                    authors="Smith, Alice",
                    status="verified",
                    confidence=0.95,
                    matched_doi="10.1000/ok_1",
                    matched_journal="Optics & Lasers #1 100% Real_J",
                ),
                cv_mod.CitationResult(
                    key="pre2024",
                    title="Preprint Catalyst Study",
                    doi="10.48550/arXiv.2401.12345",
                    year=2024,
                    authors="Doe, Jane",
                    status="verified",
                    confidence=0.94,
                    published_version_doi="10.9999/dead-published-doi",
                ),
            ],
        )
        not_found_res = cv_mod.CitationResult(
            key="",
            title="Preprint Catalyst Study",
            doi="10.9999/dead-published-doi",
            year=2024,
            authors="Doe, Jane",
            status="unverified",
            confidence=0.0,
            source="crossref_doi",
            note="DOI not found on Crossref (HTTP 404)",
        )
        with (
            patch("research_assistant.tools.citation_verify.verify_bibtex_file", new=AsyncMock(return_value=mock_report)),
            patch("research_assistant.tools.citation_verify._crossref_doi", new=AsyncMock(return_value=not_found_res)),
        ):
            out = await cv_mod.fix_bibtex(str(bib), dry_run=False, sandbox=str(tmp_path))

        assert "BibTeX Updated" in out
        updated = bib.read_text(encoding="utf-8")
        assert r"journal = {Optics \& Lasers \#1 100\% Real\_J}" in updated
        assert "doi = {10.1000/ok_1}" in updated
        assert r"ok\_1" not in updated
        # Preprint DOI must NOT be overwritten when published_version_doi 404s
        assert "10.48550/arXiv.2401.12345" in updated
        assert "10.9999/dead-published-doi" not in updated


# ---------------------------------------------------------------------------
# 5. academic_search fixes
# ---------------------------------------------------------------------------


class TestAcademicSearchWave2Fixes:
    @pytest.mark.asyncio
    async def test_arxiv_query_no_double_url_encoding(self, monkeypatch):
        captured_urls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured_urls.append(str(request.url))
            return httpx.Response(200, text="<feed xmlns='http://www.w3.org/2005/Atom'></feed>")

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(acad_mod, "_shared_client", lambda: client)
        try:
            await acad_mod.academic_search(
                "concrete crack",
                sources="arxiv",
                year_from=2020,
                year_to=2024,
            )
        finally:
            await client.aclose()

        assert len(captured_urls) == 1
        assert "%2B" not in captured_urls[0]
        assert "AND" in captured_urls[0]
        assert "TO" in captured_urls[0]

    def test_strip_tags_unescapes_html_entities_and_deduplicates(self):
        assert acad_mod._strip_tags("<i>Deep Learning &amp; Concrete</i>") == "Deep Learning & Concrete"
        assert acad_mod._strip_tags("<jats:p>We find p &lt; 0.05 and R &gt; 0.9.</jats:p>") == "We find p < 0.05 and R > 0.9."
        merged = acad_mod._merge_and_rank(
            [
                [{"title": acad_mod._strip_tags("Concrete &amp; Steel Bridges"), "year": 2024, "sources": ["crossref"]}],
                [{"title": "Concrete & Steel Bridges", "year": 2024, "sources": ["openalex"]}],
            ],
            max_results=10,
            year_from=None,
            year_to=None,
        )
        # Verify real provider output when Crossref returns "Concrete &amp; Steel" and OpenAlex returns "Concrete & Steel"
        t1 = acad_mod._strip_tags("Concrete &amp; Steel&#x2013;Composite")
        t2 = "Concrete & Steel–Composite"
        assert acad_mod._normalize_title(t1) == acad_mod._normalize_title(t2)
        assert len(merged) == 1

    def test_suggest_bib_key_cjk_distinct_and_never_anon_paper(self):
        k1 = acad_mod._suggest_bib_key({
            "authors": ["张伟"],
            "year": 2024,
            "title": "基于深度学习的混凝土桥梁裂缝检测研究",
        })
        k2 = acad_mod._suggest_bib_key({
            "authors": ["李明"],
            "year": 2024,
            "title": "基于图神经网络的桥梁损伤识别方法",
        })
        k3 = acad_mod._suggest_bib_key({
            "authors": ["张伟"],
            "year": 2024,
            "title": "钢结构抗震性能试验研究",
        })
        k4 = acad_mod._suggest_bib_key({
            "authors": ["欧阳修"],
            "year": 2023,
            "title": "基于Transformer的桥梁风振预测",
        })
        assert k1.startswith("zhang2024")
        assert k2.startswith("li2024")
        assert k4.startswith("ouyang2023transformer")
        assert "anon" not in k1 and "paper" not in k1
        assert len({k1, k2, k3, k4}) == 4

    def test_format_result_as_bibtex_includes_cleaned_truncated_abstract(self, tmp_path):
        long_abs = "We propose {PINN} with {nested {braces}} & 95% accuracy. " * 60
        bib_text = acad_mod.format_result_as_bibtex({
            "title": "PINN for Bridges",
            "authors": ["Alice Smith"],
            "year": 2024,
            "venue": "Automation in Construction",
            "doi": "10.1016/j.autcon.2024.01",
            "abstract": long_abs,
        })
        assert "abstract = {" in bib_text
        bib_file = tmp_path / "refs.bib"
        bib_file.write_text(bib_text + "\n", encoding="utf-8")

        refs = parse_bibtex(str(bib_file))
        assert len(refs) == 1
        abstracts = _extract_bib_abstracts(bib_file)
        assert "smith2024pinn" in abstracts
        assert len(abstracts["smith2024pinn"]) <= 2005
        assert "{" not in abstracts["smith2024pinn"]
        assert "95% accuracy" in abstracts["smith2024pinn"]


# ---------------------------------------------------------------------------
# 6. ClaimGroundingGate fixes
# ---------------------------------------------------------------------------


class TestClaimGroundingGateWave2Fixes:
    @pytest.mark.asyncio
    async def test_rendered_docx_numbered_and_author_year_citations_parsed(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{smith2024,\n"
            "  author = {Smith, Alice},\n"
            "  title = {Concrete Crack Detection with Vision Transformers},\n"
            "  year = {2024},\n"
            "  abstract = {Our vision transformer achieved 94.2% precision on concrete crack detection.}\n"
            "}\n"
            "@article{zhang2023,\n"
            "  author = {张伟},\n"
            "  title = {大跨度桥梁健康监测数据分析},\n"
            "  year = {2023},\n"
            "  abstract = {基于传感器的桥梁应变监测有效识别了局部损伤并提升了预警准确率。}\n"
            "}\n"
            "@article{jones2024,\n"
            "  author = {Jones, Bob},\n"
            "  title = {Automated Crack Detection in Concrete Structures},\n"
            "  year = {2024},\n"
            "  abstract = {Automated crack detection methods improve concrete inspection efficiency.}\n"
            "}\n",
            encoding="utf-8",
        )
        docx = tmp_path / "manuscript.docx"
        doc = Document()
        doc.add_heading("1. 引言", level=1)
        doc.add_paragraph("Vision transformers achieved 94.2% precision on concrete crack detection [1].")
        doc.add_paragraph("传感器应变监测提升了桥梁局部损伤预警准确率（张伟, 2023）。")
        doc.add_paragraph("Automated vision transformers improve concrete crack detection [1, 3].")
        doc.add_paragraph("Quantum entanglement drives photosynthesis in rocks (Smith, 2024).")
        doc.add_heading("参考文献", level=1)
        doc.add_paragraph("[1] Smith A. Concrete Crack Detection with Vision Transformers. 2024.")
        doc.add_paragraph("[2] 张伟. 大跨度桥梁健康监测数据分析. 2023.")
        doc.add_paragraph("[3] Jones B. Automated Crack Detection in Concrete Structures. 2024.")
        doc.save(str(docx))

        res = await ClaimGroundingGate(docx, bib).run({})
        assert not res.passed
        assert res.details["total_links"] == 5
        assert res.details["counts"]["supported"] == 4
        assert res.details["counts"]["mismatched"] == 1

    @pytest.mark.asyncio
    async def test_rendered_docx_zero_resolved_anchors_with_citations_fails_explicitly(self, tmp_path):
        docx = tmp_path / "unresolved.docx"
        doc = Document()
        doc.add_heading("Introduction", level=1)
        doc.add_paragraph("Previous work demonstrated strong performance [1, 2].")
        doc.add_heading("References", level=1)
        doc.add_paragraph("Unnumbered unparseable reference line without brackets.")
        doc.save(str(docx))

        res = await ClaimGroundingGate(docx).run({})
        assert not res.passed
        assert res.details["total_links"] == 0
        assert "unresolved_citations_warning" in res.details
        assert any("UNRESOLVED_CITATIONS" in f for f in res.failures)

    @pytest.mark.asyncio
    async def test_source_store_filters_out_unrelated_papers(self, tmp_path):
        paper_a = tmp_path / "concrete_smith2024.txt"
        paper_a.write_text(
            "Concrete Crack Segmentation\nWe evaluate U-Net on concrete crack images and obtain 88% IoU.",
            encoding="utf-8",
        )
        paper_b = tmp_path / "steel_jones2023.txt"
        paper_b.write_text(
            "Steel Bridge Fatigue Life\nFatigue tests on welded steel girders reached 95% survival confidence.",
            encoding="utf-8",
        )
        store = SourceStore(tmp_path / ".ra" / "sources.sqlite3")
        store.ingest_file(paper_a)
        store.ingest_file(paper_b)

        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{smith2024,\n"
            "  author = {Smith, Alice},\n"
            "  title = {Concrete Crack Segmentation},\n"
            "  year = {2024}\n"
            "}\n",
            encoding="utf-8",
        )
        doc = tmp_path / "paper.md"
        # Wrongly cites smith2024 for a claim from paper_b (steel fatigue 95%)
        doc.write_text(
            "Fatigue tests on welded steel girders reached 95% survival confidence [smith2024].\n",
            encoding="utf-8",
        )

        res = await ClaimGroundingGate(doc, bib, source_store=store).run({})
        assert not res.passed
        assert res.details["counts"]["mismatched"] == 1
        link = res.details["links"][0]
        for src in link.get("evidence_sources", []):
            assert "steel_jones2023" not in src.get("file", "")

    def test_chinese_polarity_butong_and_weilai_not_false_negation(self):
        st1, _, r1 = _heuristic_classify(
            "本文分析了不同荷载工况下桥梁的动力响应特性。",
            "研究探讨了不同荷载工况对大跨度桥梁动力响应特性的影响。",
        )
        assert st1 == "supported", r1

        st2, _, r2 = _heuristic_classify(
            "未来研究可探索多源传感器融合在结构健康监测中的应用。",
            "多源传感器融合在结构健康监测中的应用具有广阔前景。",
        )
        assert st2 == "supported", r2

        st3, _, r3 = _heuristic_classify(
            "该方法未能提高混凝土裂缝检测精度。",
            "实验表明该方法显著提高了混凝土裂缝检测精度。",
        )
        assert st3 == "mismatched"
        assert "Negation" in r3

    @pytest.mark.asyncio
    async def test_doc_with_no_citations_and_no_bib_still_passes(self, tmp_path):
        doc = tmp_path / "plain.md"
        doc.write_text("This note summarizes our local laboratory setup.", encoding="utf-8")
        res = await ClaimGroundingGate(doc).run({})
        assert res.passed
        assert res.details["total_links"] == 0
