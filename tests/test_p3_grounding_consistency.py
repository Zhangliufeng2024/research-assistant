"""Phase 3 tests: citation anti-hallucination, ClaimGroundingGate, DocGate & metrics consistency."""

from __future__ import annotations

import json
import time

import httpx
import pytest
from docx import Document

from research_assistant.docgen import Reference
from research_assistant.gates.claim_grounding_gate import ClaimGroundingGate, _heuristic_classify
from research_assistant.gates.doc_gate import DocGate
from research_assistant.tools import academic_search as acad
from research_assistant.tools import citation_verify as cv_mod

# ---------------------------------------------------------------------------
# 1. citation_verify.py: anti-hallucination hardening
# ---------------------------------------------------------------------------


class TestCitationVerifyAntiHallucination:
    @pytest.mark.asyncio
    async def test_2d_vs_3d_and_method_entity_mismatch_cannot_be_verified(self):
        def handler(request: httpx.Request) -> httpx.Response:
            doi = str(request.url)
            if "2d3d" in doi:
                return httpx.Response(200, json={
                    "message": {
                        "title": ["3D Convolutional Neural Network for Crack Detection"],
                        "author": [{"family": "Smith"}],
                        "issued": {"date-parts": [[2024]]},
                    },
                })
            return httpx.Response(200, json={
                "message": {
                    "title": ["GPT for Medical Question Answering"],
                    "author": [{"family": "Smith"}],
                    "issued": {"date-parts": [[2024]]},
                },
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            r_dim = await cv_mod._crossref_doi(
                "10.1000/2d3d",
                "2D Convolutional Neural Network for Crack Detection",
                client,
                expected_authors="Smith, Alice",
                expected_year=2024,
            )
            r_method = await cv_mod._crossref_doi(
                "10.1000/bertgpt",
                "BERT for Medical Question Answering",
                client,
                expected_authors="Smith, Alice",
                expected_year=2024,
            )

        assert r_dim is not None and r_dim.status == "uncertain"
        assert "numeric/version mismatch" in r_dim.note
        assert r_method is not None and r_method.status == "uncertain"
        assert "method/model mismatch" in r_method.note

    def test_word_reordering_downgrades_sequence_similarity(self):
        sim, raw_j, conflict = cv_mod._title_similarity(
            "Deep Learning for Concrete Crack Detection",
            "Detection Crack Concrete for Learning Deep",
        )
        assert raw_j == 1.0
        assert sim < 0.80
        assert conflict == "title sequence mismatch"

    def test_authors_conflict_requires_first_author_and_multi_author_overlap(self):
        # First author mismatch even though 2nd author overlaps -> conflict
        assert cv_mod._authors_conflict(
            "Smith, Alice and Jones, Bob",
            [{"family": "Wang"}, {"family": "Jones"}],
        ) is True

        # 4 authors: first matches, rest all differ (1/4 = 0.25 < 0.5) -> conflict
        assert cv_mod._authors_conflict(
            "Smith, Alice and Jones, Bob and Brown, Carol and Davis, Dan",
            [
                {"family": "Smith"},
                {"family": "Lee"},
                {"family": "Kim"},
                {"family": "Wang"},
            ],
        ) is True

        # Matching first author and sufficient overlap -> no conflict
        assert cv_mod._authors_conflict(
            "Smith, Alice and Jones, Bob and Brown, Carol",
            [{"family": "Smith"}, {"family": "Jones"}, {"family": "Brown"}],
        ) is False

    @pytest.mark.asyncio
    async def test_venue_and_biblio_conflict_downgrades(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "message": {
                    "title": ["Concrete Bridge Monitoring"],
                    "author": [{"family": "Smith"}],
                    "issued": {"date-parts": [[2024]]},
                    "container-title": ["Science"],
                    "volume": "99",
                    "page": "100-120",
                },
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            bad = await cv_mod._crossref_doi(
                "10.1000/v",
                "Concrete Bridge Monitoring",
                client,
                expected_authors="Smith, Alice",
                expected_year=2024,
                expected_venue="Nature",
                expected_volume="12",
                expected_pages="1-10",
            )
            assert bad is not None and bad.status == "uncertain"
            assert "venue mismatch" in bad.note
            assert "volume mismatch" in bad.note
            assert "pages mismatch" in bad.note

        # Abbreviated vs full venue must not false-positive
        assert cv_mod._venue_conflict("J. Struct. Eng.", "Journal of Structural Engineering") is False

    @pytest.mark.asyncio
    async def test_retraction_detected_in_s2_and_elsevier(self, monkeypatch):
        cv_mod.reset_provider_cooldowns()

        def handler(request: httpx.Request) -> httpx.Response:
            if "semanticscholar" in request.url.host:
                return httpx.Response(200, json={
                    "data": [{
                        "title": "Retracted: Faulty Bridge Model",
                        "externalIds": {"DOI": "10.1000/s2ret"},
                        "authors": [{"name": "Alice Smith"}],
                        "year": 2023,
                        "publicationTypes": ["RetractedPublication"],
                    }],
                })
            if "elsevier" in request.url.host:
                return httpx.Response(200, json={
                    "search-results": {
                        "entry": [{
                            "dc:title": "Faulty Material Study",
                            "dc:creator": "Smith A.",
                            "prism:coverDate": "2023-01-01",
                            "prism:doi": "10.1016/j.ret.2023",
                            "subtypeDescription": "Retracted",
                        }],
                    },
                })
            return httpx.Response(404)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            s2_res = await cv_mod._semantic_scholar_title(
                "Faulty Bridge Model", "key", client, expected_authors="Smith, Alice", expected_year=2023
            )
            els_res = await cv_mod._elsevier_title(
                "Faulty Material Study", "key", client, expected_authors="Smith, Alice", expected_year=2023
            )

        assert s2_res is not None and s2_res.retracted is True
        assert "RETRACTED" in s2_res.note
        assert els_res is not None and els_res.retracted is True
        assert "RETRACTED" in els_res.note

    @pytest.mark.asyncio
    async def test_old_schema_cache_entry_auto_invalidated(self, tmp_path, monkeypatch):
        bib = tmp_path / "references.bib"
        bib.write_text(
            "@article{k1,\n  title={Bridge Study},\n  author={Smith, Alice},\n  year={2024},\n  doi={10.1000/b1}\n}\n",
            encoding="utf-8",
        )
        cache_path = tmp_path / ".ra" / "citation_cache.json"
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        ref = Reference(key="k1", authors="Smith, Alice", title="Bridge Study", year=2024, doi="10.1000/b1")
        # Write legacy cache entry without schema_version
        cache_path.write_text(
            json.dumps({
                cv_mod._cache_key(ref): {
                    "cached_at": time.time(),
                    "result": {
                        "key": "k1", "title": "Bridge Study", "doi": "10.1000/b1",
                        "year": 2024, "authors": "Smith, Alice", "status": "verified", "confidence": 1.0,
                    },
                }
            }),
            encoding="utf-8",
        )

        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(200, json={
                "message": {"title": ["Bridge Study"], "author": [{"family": "Smith"}], "issued": {"date-parts": [[2024]]}}
            })

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(cv_mod, "_shared_client", lambda: client)
        try:
            rep = await cv_mod.verify_bibtex_file(bib, cache_path=cache_path)
        finally:
            await client.aclose()

        assert calls == 1
        assert rep.verified == 1
        saved = json.loads(cache_path.read_text(encoding="utf-8"))
        assert next(iter(saved.values()))["schema_version"] == cv_mod._CACHE_SCHEMA_VERSION


# ---------------------------------------------------------------------------
# 2. academic_search.py: year==0 filter, partial-failure cache skip, 25+ authors
# ---------------------------------------------------------------------------


class TestAcademicSearchFixes:
    def test_merge_and_rank_excludes_missing_year_when_filter_set(self):
        batches = [[
            {"title": "No Year Paper", "year": 0, "doi": "10.1/0", "sources": ["crossref"], "citations": 5},
            {"title": "Valid Year Paper", "year": 2023, "doi": "10.1/2023", "sources": ["crossref"], "citations": 5},
        ]]
        filtered = acad._merge_and_rank(batches, max_results=10, year_from=2020, year_to=2025)
        assert [r["title"] for r in filtered] == ["Valid Year Paper"]

        unfiltered = acad._merge_and_rank(batches, max_results=10, year_from=None, year_to=None)
        assert len(unfiltered) == 2

    @pytest.mark.asyncio
    async def test_partial_source_failure_skips_disk_cache(self, tmp_path, monkeypatch):
        acad.clear_cache()

        def handler(request: httpx.Request) -> httpx.Response:
            if "openalex" in request.url.host:
                raise httpx.ReadTimeout("simulated timeout")
            return httpx.Response(200, json={
                "message": {
                    "items": [{
                        "title": ["Partial Success Paper"],
                        "author": [{"given": "A", "family": "Smith"}],
                        "published-print": {"date-parts": [[2024]]},
                        "DOI": "10.1000/partial",
                    }]
                }
            })

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(acad, "_shared_client", lambda: client)
        out = await acad.academic_search(
            "partial cache test",
            sources="both",
            sandbox=str(tmp_path),
        )
        assert "Partial Success Paper" in out
        disk_cache = tmp_path / ".ra" / "academic_search_cache.json"
        assert not disk_cache.exists()

    def test_author_list_cap_preserves_25_with_last_author(self):
        raw_authors = [{"given": f"G{i}", "family": f"Author{i}"} for i in range(30)]
        formatted = acad._format_crossref_authors(raw_authors)
        assert len(formatted) == 25
        assert formatted[0] == "G0 Author0"
        assert formatted[-1] == "G29 Author29"


# ---------------------------------------------------------------------------
# 3. ClaimGroundingGate: polarity, numeric contradiction, SourceStore priority
# ---------------------------------------------------------------------------


class TestClaimGroundingHardening:
    def test_polarity_reversal_and_numeric_contradiction_mismatched(self):
        st1, _, r1 = _heuristic_classify(
            "The transformer model did not improve crack detection accuracy.",
            "Our transformer model significantly improved crack detection accuracy.",
        )
        assert st1 == "mismatched"
        assert "Negation" in r1 or "Polarity" in r1

        st2, _, r2 = _heuristic_classify(
            "The new method decreases bridge deflection under load.",
            "The new method increases bridge deflection under load.",
        )
        assert st2 == "mismatched"
        assert "Polarity" in r2

        st3, _, r3 = _heuristic_classify(
            "The CNN achieved 95% accuracy on concrete crack segmentation.",
            "The CNN achieved 78% accuracy on concrete crack segmentation.",
        )
        assert st3 == "mismatched"
        assert "Numeric contradiction" in r3

    @pytest.mark.asyncio
    async def test_source_store_page_anchored_snippets_prioritized(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{smith2024,\n  title={Concrete Study},\n  author={Smith, Alice},\n  year={2024}\n}\n",
            encoding="utf-8",
        )
        docx = tmp_path / "paper.docx"
        doc = Document()
        doc.add_heading("Introduction", level=1)
        doc.add_paragraph("Prior experiments achieved 92% recall on steel corrosion [smith2024].")
        doc.save(str(docx))

        class _FakeStore:
            def search(self, query: str, limit: int = 5):
                return [{
                    "anchor": {"file": "smith2024.pdf", "page": 7},
                    "snippet": "Experiments achieved 92% recall on steel corrosion detection.",
                }]

        res = await ClaimGroundingGate(docx, bib, source_store=_FakeStore()).run({})
        assert res.passed
        assert res.details["counts"]["supported"] == 1
        link = res.details["links"][0]
        assert link["evidence_sources"][0]["page"] == 7
        assert link["evidence_sources"][0]["file"] == "smith2024.pdf"


# ---------------------------------------------------------------------------
# 4. DocGate: body vs refs separation, forward figure refs, metrics.json
# ---------------------------------------------------------------------------


class TestDocGateHardeningAndMetrics:
    @pytest.mark.asyncio
    async def test_uncited_bib_in_references_only_fails_and_forward_fig_ref_passes(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{smith2024, title={Cited}, author={Smith, Alice}, year={2024}}\n"
            "@article{jones2023, title={Uncited}, author={Jones, Bob}, year={2023}}\n",
            encoding="utf-8",
        )
        docx = tmp_path / "paper.docx"
        doc = Document()
        doc.add_heading("Introduction", level=1)
        doc.add_paragraph(
            "As previewed in Fig. 3, our workflow works well. Smith (2024) showed good results."
        )
        doc.add_paragraph("Fig. 1: Overview of architecture.")
        doc.add_paragraph("Fig. 2: Mesh details.")
        doc.add_paragraph("Fig. 3: Final comparison.")
        doc.add_heading("References", level=1)
        doc.add_paragraph("Smith, A. (2024). Cited.")
        doc.add_paragraph("Jones, B. (2023). Uncited.")
        doc.save(str(docx))

        res = await DocGate(docx, expected_sections=["Introduction"], bib_path=bib).run({})
        assert not res.passed
        assert res.details["uncited_bib_keys"] == ["jones2023"]
        assert not any("figure" in f.lower() for f in res.failures)

    @pytest.mark.asyncio
    async def test_numbered_body_citation_and_metrics_consistency(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{smith2024, title={Bridge Study}, author={Smith, Alice}, year={2024}}\n",
            encoding="utf-8",
        )
        metrics_file = tmp_path / "metrics.json"
        metrics_file.write_text(
            json.dumps({"r2": 0.923, "accuracy": 0.954, "p_value": 0.003}),
            encoding="utf-8",
        )

        # Consistent metrics & numbered citation [1] in body
        good_docx = tmp_path / "good.docx"
        doc = Document()
        doc.add_heading("Results", level=1)
        doc.add_paragraph(
            "Following [1], our model achieved R² = 0.92, accuracy = 95.4%, and p < 0.05."
        )
        doc.add_heading("References", level=1)
        doc.add_paragraph("[1] Smith, A. Bridge Study. 2024.")
        doc.save(str(good_docx))

        ok = await DocGate(good_docx, expected_sections=["Results"], bib_path=bib).run({})
        assert ok.passed, ok.failures

        # Contradictory metrics
        bad_docx = tmp_path / "bad.docx"
        doc2 = Document()
        doc2.add_heading("Results", level=1)
        doc2.add_paragraph(
            "Following [1], our model achieved R² = 0.45, accuracy = 99.9%, and p > 0.05."
        )
        doc2.add_heading("References", level=1)
        doc2.add_paragraph("[1] Smith, A. Bridge Study. 2024.")
        doc2.save(str(bad_docx))

        bad = await DocGate(bad_docx, expected_sections=["Results"], bib_path=bib).run({})
        assert not bad.passed
        assert len(bad.details["metric_mismatches"]) == 3


class TestChinesePaperGateFalsePositiveFixes:
    def test_cross_lingual_cjk_latin_and_standard_codes_not_mismatched(self):
        # 1. 中文句子引用英文文献：无数值冲突时不应被纯词法判成 mismatched
        st, _, reason = _heuristic_classify(
            "多肋混凝土叠合板在施工阶段具有较好的自承能力与抗弯刚度。",
            "Experimental investigation on flexural behavior of precast ribbed concrete composite slabs.",
        )
        assert st == "weak"
        assert "Cross-lingual" in reason

        # 2. 国标/行标号（GB/T 51129-2017, JGJ 1-2014）及 4 位年份不应被误判为 Numeric contradiction
        st_std, _, reason_std = _heuristic_classify(
            "依据 GB/T 51129-2017 与 JGJ 1-2014，自 1969 年至 2011 年的研究均表明叠合板具有整体性。",
            "Evaluation standard for prefabricated buildings in China (1980-2020) and ribbed slab design.",
        )
        assert st_std != "mismatched"
        assert "Numeric contradiction" not in reason_std

        # 3. 真实数值矛盾仍必须判为 mismatched
        st_bad, _, reason_bad = _heuristic_classify(
            "The ribbed slab increased flexural capacity by 95%.",
            "The ribbed slab increased flexural capacity by 32%.",
        )
        assert st_bad == "mismatched"
        assert "Numeric contradiction" in reason_bad

    @pytest.mark.asyncio
    async def test_doc_gate_matches_chinese_chapter_and_colon_prefix_headings(self, tmp_path):
        from research_assistant.gates.doc_gate import DocGate

        docx = tmp_path / "cn_paper.docx"
        doc = Document()
        doc.add_heading("第四章 多肋叠合板全生命周期数字化建造与质量追溯", level=1)
        doc.add_paragraph("正文内容正常。")
        doc.save(str(docx))

        res = await DocGate(
            docx,
            expected_sections=["差异化主题章：多肋叠合板全生命周期数字化建造与质量追溯"],
        ).run({})
        assert res.passed, res.failures

    @pytest.mark.asyncio
    async def test_citation_gate_exempts_standard_pattern_when_academic_refs_verified(self, tmp_path):
        from types import SimpleNamespace

        from research_assistant.gates.citation_gate import CitationGate

        bib = tmp_path / "refs.bib"
        bib.write_text("@article{a1, title={Demo}}", encoding="utf-8")

        results = [
            SimpleNamespace(
                key=f"a{i}", title=f"Paper {i}", year=2024, doi=f"10.1000/{i}",
                authors="Author", status="verified", confidence=1.0,
                retracted=False, network_error=False, source="crossref", note="",
            )
            for i in range(9)
        ] + [
            SimpleNamespace(
                key="gb51129", title="装配式建筑评价标准 GB/T 51129-2017", year=2017, doi="",
                authors="住建部", status="uncertain", confidence=0.6,
                retracted=False, network_error=False, source="standard_pattern_unverified", note="",
            ),
            SimpleNamespace(
                key="jgj1", title="装配式混凝土结构技术规程 JGJ 1-2014", year=2014, doi="",
                authors="住建部", status="uncertain", confidence=0.6,
                retracted=False, network_error=False, source="standard_pattern_unverified", note="",
            ),
        ]
        report = SimpleNamespace(
            results=results, total=11, verified=9, uncertain=2, unverified=0,
            network_errors=0, verification_rate=9 / 11, pass_rate=1.0,
        )
        res = await CitationGate(bib, min_pass_rate=0.90, verify_fn=lambda _p: report).run({})
        assert res.passed, res.failures
        assert res.details["standard_pattern_exempted"] == 2
        # P0-2: raw verification_rate stays verified/total (9/11); the
        # exemption-adjusted rate is reported separately.
        assert res.details["verification_rate"] == round(9 / 11, 4)
        assert res.details["exemption_adjusted_rate"] == 1.0
        assert len(res.details["exempted_entries"]) == 2
        assert {e["key"] for e in res.details["exempted_entries"]} == {"gb51129", "jgj1"}
