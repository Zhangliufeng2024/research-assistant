"""Regression tests for RA-CORE-9 and BUG-CORE-11 citation verification hardening.

Covers:
1. Fake title + real DOI floor-score removal (sim=0 and stopword/low-overlap sim=0.2)
   -> must be ``unverified`` with ``DOI_MISMATCH`` note.
2. Partial match and author/year conflict downgrades on ``_crossref_doi``.
3. URL encoding for DOIs containing ``#`` / ``?`` characters.
4. CJK normalization, bigram Jaccard matching, stopword filtering, and CJK title
   deduplication in ``academic_search``.
5. Network-failure ``unverified`` results are never persisted to the 30-day cache.
"""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest

from research_assistant.docgen import Reference
from research_assistant.tools import academic_search as search_mod
from research_assistant.tools import citation_verify as cv_mod

# ---------------------------------------------------------------------------
# 1. Fake title + real DOI (no 0.75 floor score)
# ---------------------------------------------------------------------------


class TestCrossrefDoiHardening:
    @pytest.mark.asyncio
    async def test_fake_title_zero_similarity_is_unverified_with_doi_mismatch(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "message": {
                    "title": ["Attention Is All You Need"],
                    "author": [{"given": "Ashish", "family": "Vaswani"}],
                    "issued": {"date-parts": [[2017]]},
                },
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            res = await cv_mod._crossref_doi(
                "10.1000/real-doi",
                "Fabricated Quantum Concrete Strengthening Study",
                client,
            )

        assert res is not None
        assert res.status == "unverified"
        assert res.confidence == 0.0
        assert "DOI_MISMATCH" in res.note
        assert "Attention Is All You Need" in res.note

    @pytest.mark.asyncio
    async def test_fake_title_with_stopwords_and_low_overlap_is_unverified(self):
        # Shares stopwords ("a", "of", "the") and 1 generic word ("study"),
        # leaving content sets {"study", "quantum", "gravity"} vs {"study", "concrete", "cracks"}
        # -> Jaccard = 1/5 = 0.20 < 0.45.
        expected = "A Study of the Quantum Gravity"
        actual = "A Study of the Concrete Cracks"
        sim = cv_mod._jaccard(expected, actual)
        assert sim == pytest.approx(0.2, abs=1e-6)

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "message": {
                    "title": [actual],
                    "author": [{"given": "Alice", "family": "Smith"}],
                    "issued": {"date-parts": [[2023]]},
                },
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            res = await cv_mod._crossref_doi("10.1000/real-doi-2", expected, client)

        assert res is not None
        assert res.status == "unverified"
        assert res.confidence == round(sim, 3)
        assert "DOI_MISMATCH" in res.note

    @pytest.mark.asyncio
    async def test_matching_title_verified_and_author_year_conflict_downgrades(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "message": {
                    "title": ["Deep Learning for Crack Detection in Concrete Bridges"],
                    "author": [{"given": "Alice", "family": "Smith"}],
                    "issued": {"date-parts": [[2023]]},
                },
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            ok = await cv_mod._crossref_doi(
                "10.1000/good",
                "Deep Learning for Crack Detection in Concrete Bridges",
                client,
                expected_authors="Smith, Alice",
                expected_year=2023,
            )
            conflict = await cv_mod._crossref_doi(
                "10.1000/good",
                "Deep Learning for Crack Detection in Concrete Bridges",
                client,
                expected_authors="Zhang, Wei",
                expected_year=2015,
            )

        assert ok is not None
        assert ok.status == "verified"
        assert ok.confidence >= 0.80

        assert conflict is not None
        assert conflict.status == "unverified"
        assert "year mismatch" in conflict.note
        assert "author mismatch" in conflict.note

    @pytest.mark.asyncio
    async def test_doi_with_hash_and_question_mark_is_url_encoded(self):
        captured_raw_targets: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured_raw_targets.append(request.url.raw_path.decode("ascii"))
            assert request.url.query == b""
            assert request.url.fragment == ""
            return httpx.Response(200, json={
                "message": {
                    "title": ["Special DOI Paper"],
                    "issued": {"date-parts": [[2022]]},
                },
            })

        special_doi = "10.1000/abc#sec1?rev=2"
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            res = await cv_mod._crossref_doi(special_doi, "Special DOI Paper", client)

        assert res is not None
        assert res.status == "verified"
        assert captured_raw_targets == ["/works/10.1000/abc%23sec1%3Frev%3D2"]


# ---------------------------------------------------------------------------
# 2. CJK normalization, bigram Jaccard, stopwords, and search deduplication
# ---------------------------------------------------------------------------


class TestCjkAndStopwords:
    def test_normalize_preserves_cjk_and_strips_punctuation(self):
        assert cv_mod._normalize("基于深度学习的结构健康监测：方法与进展") == "基于深度学习的结构健康监测 方法与进展"
        assert cv_mod._normalize("Deep {Learning} Approaches") == "deep learning approaches"
        assert "_" not in cv_mod._normalize("{SiO_{2}} Coatings")

    def test_jaccard_cjk_matching_and_discrimination(self):
        t1 = "基于深度学习的混凝土桥梁裂缝检测方法研究"
        t2 = "基于深度学习的混凝土桥梁裂缝检测方法"
        t3 = "量子计算在金融风控中的综述分析"

        assert cv_mod._jaccard(t1, t1) == 1.0
        assert cv_mod._jaccard(t1, t2) >= 0.80
        assert cv_mod._jaccard(t1, t3) == 0.0
        # Single CJK char fallback
        assert cv_mod._jaccard("桥", "桥") == 1.0

    def test_jaccard_filters_english_stopwords_with_nonempty_fallback(self):
        # Differ only in stopwords -> 1.0
        assert cv_mod._jaccard(
            "Detection of Cracks in Concrete",
            "Detection Cracks Concrete",
        ) == 1.0
        # Only stopwords overlap -> 0.0
        assert cv_mod._jaccard(
            "A Study of the Effects on Concrete",
            "An Analysis in the Domain for Biology",
        ) == 0.0
        # All-stopword fallback remains non-zero when identical
        assert cv_mod._jaccard("of the and", "of the and") == 1.0

    def test_academic_search_normalize_title_deduplicates_cjk_papers(self):
        title_cn = "基于物理信息神经网络的桥梁损伤识别"
        assert search_mod._normalize_title(title_cn) == title_cn
        assert search_mod._normalize_title("基于深度学习的裂缝检测") != search_mod._normalize_title(
            "量子计算综述"
        )

        merged = search_mod._merge_and_rank(
            [
                [{
                    "title": title_cn,
                    "authors": ["张三"],
                    "year": 2024,
                    "venue": "土木工程学报",
                    "doi": "",
                    "citations": 10,
                    "abstract": "",
                    "sources": ["crossref"],
                    "score": 1.0,
                }],
                [{
                    "title": f"{title_cn}！",
                    "authors": ["张三"],
                    "year": 2024,
                    "venue": "土木工程学报",
                    "doi": "",
                    "citations": 15,
                    "abstract": "摘要内容",
                    "sources": ["openalex"],
                    "score": 1.0,
                }],
            ],
            max_results=10,
            year_from=None,
            year_to=None,
        )
        assert len(merged) == 1
        assert merged[0]["citations"] == 15
        assert set(merged[0]["sources"]) == {"crossref", "openalex"}


# ---------------------------------------------------------------------------
# 3. BUG-CORE-11: Network failures must not poison the 30-day cache
# ---------------------------------------------------------------------------


class TestNoNegativeCachePoisoning:
    @pytest.mark.asyncio
    async def test_unverified_due_to_network_error_not_cached_and_recovers(
        self, tmp_path, monkeypatch
    ):
        bib = tmp_path / "references.bib"
        bib.write_text(
            "@article{smith2024crack,\n"
            "  title = {Deep Learning for Concrete Crack Detection},\n"
            "  author = {Smith, Alice},\n"
            "  year = {2024},\n"
            "  doi = {10.1000/crack2024}\n"
            "}\n",
            encoding="utf-8",
        )
        cache_path = tmp_path / ".ra" / "citation_cache.json"

        # First run: all network requests time out -> unverified
        def failing_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout("simulated network timeout")

        failing_client = httpx.AsyncClient(transport=httpx.MockTransport(failing_handler))
        monkeypatch.setattr(cv_mod, "_shared_client", lambda: failing_client)
        try:
            report1 = await cv_mod.verify_bibtex_file(bib, cache_path=cache_path)
        finally:
            await failing_client.aclose()

        assert report1.network_errors == 1
        assert report1.unverified == 0
        assert report1.verified == 0
        assert report1.results[0].status == "network_error"
        assert report1.results[0].network_error is True
        # Network-error result must NOT be written to persistent cache
        if cache_path.exists():
            cached_data = json.loads(cache_path.read_text(encoding="utf-8"))
            assert cached_data == {}

        # Second run: network recovers -> must re-query and succeed
        calls = 0

        def healthy_handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(200, json={
                "message": {
                    "title": ["Deep Learning for Concrete Crack Detection"],
                    "author": [{"given": "Alice", "family": "Smith"}],
                    "issued": {"date-parts": [[2024]]},
                },
            })

        healthy_client = httpx.AsyncClient(transport=httpx.MockTransport(healthy_handler))
        monkeypatch.setattr(cv_mod, "_shared_client", lambda: healthy_client)
        try:
            report2 = await cv_mod.verify_bibtex_file(bib, cache_path=cache_path)
        finally:
            await healthy_client.aclose()

        assert calls == 1
        assert report2.verified == 1
        assert report2.unverified == 0
        assert cache_path.exists()
        cached_after = json.loads(cache_path.read_text(encoding="utf-8"))
        assert len(cached_after) == 1
        entry = next(iter(cached_after.values()))
        assert entry["result"]["status"] == "verified"

    @pytest.mark.asyncio
    async def test_legacy_cached_unverified_entry_is_ignored_on_read(
        self, tmp_path, monkeypatch
    ):
        bib = tmp_path / "references.bib"
        bib.write_text(
            "@article{smith2024crack,\n"
            "  title = {Deep Learning for Concrete Crack Detection},\n"
            "  author = {Smith, Alice},\n"
            "  year = {2024},\n"
            "  doi = {10.1000/crack2024}\n"
            "}\n",
            encoding="utf-8",
        )
        cache_path = tmp_path / ".ra" / "citation_cache.json"
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        poisoned_key = "doi:10.1000/crack2024|title:deep learning for concrete crack detection"
        cache_path.write_text(
            json.dumps({
                poisoned_key: {
                    "cached_at": time.time(),
                    "result": {
                        "key": "smith2024crack",
                        "title": "Deep Learning for Concrete Crack Detection",
                        "doi": "10.1000/crack2024",
                        "year": 2024,
                        "authors": "Smith, Alice",
                        "status": "unverified",
                        "confidence": 0.0,
                        "matched_title": None,
                        "matched_doi": None,
                        "source": "",
                        "note": "Not found",
                    },
                },
            }),
            encoding="utf-8",
        )

        def healthy_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "message": {
                    "title": ["Deep Learning for Concrete Crack Detection"],
                    "author": [{"given": "Alice", "family": "Smith"}],
                    "issued": {"date-parts": [[2024]]},
                },
            })

        healthy_client = httpx.AsyncClient(transport=httpx.MockTransport(healthy_handler))
        monkeypatch.setattr(cv_mod, "_shared_client", lambda: healthy_client)
        try:
            report = await cv_mod.verify_bibtex_file(bib, cache_path=cache_path)
        finally:
            await healthy_client.aclose()

        assert report.verified == 1
        assert report.unverified == 0


# ---------------------------------------------------------------------------
# 4. Rate-limit hardening, smart tier ordering, Polite Pool, Elsevier fallback
# ---------------------------------------------------------------------------


class TestRateLimitHardeningAndTierOrdering:
    @pytest.mark.asyncio
    async def test_anonymous_ss_prefers_openalex_without_touching_semanticscholar(
        self, monkeypatch
    ):
        monkeypatch.delenv("SEMANTIC_SCHOLAR_API_KEY", raising=False)
        monkeypatch.delenv("ELSEVIER_API_KEY", raising=False)
        cv_mod.reset_provider_cooldowns()
        seen_hosts: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_hosts.append(request.url.host)
            if "crossref.org" in request.url.host:
                return httpx.Response(200, json={"message": {"items": []}})
            if "semanticscholar.org" in request.url.host:
                raise AssertionError("api.semanticscholar.org must not be called")
            if "openalex.org" in request.url.host:
                return httpx.Response(200, json={
                    "results": [{
                        "title": "Bridge Crack Detection via Vision Transformers",
                        "doi": "https://doi.org/10.1000/oa-bridge",
                        "authorships": [{"author": {"display_name": "Alice Smith"}}],
                        "publication_year": 2024,
                    }],
                })
            return httpx.Response(404)

        ref = Reference(
            key="smith2024bridge",
            authors="Smith, Alice",
            title="Bridge Crack Detection via Vision Transformers",
            year=2024,
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            res = await cv_mod._verify_one(ref, client, "", "user@example.edu")

        assert res.status == "verified"
        assert res.source == "openalex"
        assert res.matched_doi == "10.1000/oa-bridge"
        assert "api.semanticscholar.org" not in seen_hosts
        assert seen_hosts == ["api.crossref.org", "api.openalex.org"]

    @pytest.mark.asyncio
    async def test_elsevier_scopus_fallback_resolves_when_earlier_tiers_miss(
        self, monkeypatch
    ):
        monkeypatch.setenv("ELSEVIER_API_KEY", "els-test-key")
        monkeypatch.setenv("ELSEVIER_INSTTOKEN", "els-inst-token")
        cv_mod.reset_provider_cooldowns()
        seen_hosts: list[str] = []
        captured_elsevier: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen_hosts.append(request.url.host)
            if "crossref.org" in request.url.host:
                return httpx.Response(200, json={"message": {"items": []}})
            if "openalex.org" in request.url.host:
                return httpx.Response(200, json={"results": []})
            if "semanticscholar.org" in request.url.host:
                return httpx.Response(200, json={"data": []})
            if "api.elsevier.com" in request.url.host:
                captured_elsevier["api_key"] = request.headers.get("X-ELS-APIKey")
                captured_elsevier["insttoken"] = request.headers.get("X-ELS-Insttoken")
                captured_elsevier["query"] = request.url.params.get("query")
                captured_elsevier["count"] = request.url.params.get("count")
                captured_elsevier["view"] = request.url.params.get("view")
                return httpx.Response(200, json={
                    "search-results": {
                        "entry": [{
                            "dc:title": "Seismic Fragility Analysis of Concrete Bridges",
                            "dc:creator": "Smith A.",
                            "prism:coverDate": "2023-06-15",
                            "prism:doi": "10.1016/j.engstruct.2023.115000",
                        }],
                    },
                })
            return httpx.Response(404)

        ref = Reference(
            key="smith2023seismic",
            authors="Smith, Alice",
            title="Seismic Fragility Analysis of Concrete Bridges",
            year=2023,
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            res = await cv_mod._verify_one(ref, client, "", "")

        assert res.status == "verified"
        assert res.source == "elsevier"
        assert res.matched_doi == "10.1016/j.engstruct.2023.115000"
        assert captured_elsevier == {
            "api_key": "els-test-key",
            "insttoken": "els-inst-token",
            "query": 'TITLE("Seismic Fragility Analysis of Concrete Bridges")',
            "count": "5",
            "view": "STANDARD",
        }
        assert seen_hosts == [
            "api.crossref.org",
            "api.openalex.org",
            "api.semanticscholar.org",
            "api.elsevier.com",
        ]

    @pytest.mark.asyncio
    async def test_crossref_polite_pool_headers_and_mailto_without_doi_query_params(
        self, monkeypatch
    ):
        monkeypatch.setenv("OPENALEX_EMAIL", "researcher@university.edu")
        cv_mod.reset_provider_cooldowns()
        doi_headers: dict[str, str] = {}
        title_mailto: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.startswith("/works/"):
                assert request.url.query == b""
                doi_headers["ua"] = request.headers.get("User-Agent", "")
                return httpx.Response(200, json={
                    "message": {
                        "title": ["Polite Pool Paper"],
                        "issued": {"date-parts": [[2024]]},
                    },
                })
            title_mailto.append(request.url.params.get("mailto", ""))
            return httpx.Response(200, json={"message": {"items": []}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            res_doi = await cv_mod._crossref_doi("10.1000/polite", "Polite Pool Paper", client)
            await cv_mod._crossref_title("Polite Pool Paper", "Smith, Alice", client)

        assert res_doi is not None and res_doi.status == "verified"
        assert "mailto:researcher@university.edu" in doi_headers["ua"]
        assert title_mailto == ["researcher@university.edu"]

    @pytest.mark.asyncio
    async def test_429_cooldown_skips_subsequent_requests_and_resets(self, monkeypatch):
        cv_mod.reset_provider_cooldowns()
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            return httpx.Response(429, headers={"Retry-After": "2"})

        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                r1 = await cv_mod._get_with_429_retry(
                    client,
                    "https://api.semanticscholar.org/graph/v1/paper/search",
                    provider="semantic_scholar",
                )
                r2 = await cv_mod._get_with_429_retry(
                    client,
                    "https://api.semanticscholar.org/graph/v1/paper/search",
                    provider="semantic_scholar",
                )
            assert r1 is None
            assert r2 is None
            assert calls == 1
            assert "semantic_scholar" in cv_mod._COOLDOWN_UNTIL
        finally:
            cv_mod.reset_provider_cooldowns()

    @pytest.mark.asyncio
    async def test_semantic_scholar_403_sets_cooldown_and_warns_once(self, caplog):
        import logging

        cv_mod.reset_provider_cooldowns()
        calls = 0
        seen_headers: list[dict[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            seen_headers.append({k.lower(): v for k, v in request.headers.items()})
            return httpx.Response(403, text="Forbidden")

        caplog.set_level(logging.WARNING, logger=cv_mod._LOGGER.name)
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                r1 = await cv_mod._semantic_scholar_title("Paper One", "bad-key", client)
                r2 = await cv_mod._semantic_scholar_title("Paper Two", "bad-key", client)
            assert r1 is None
            assert r2 is None
            assert calls == 1
            assert seen_headers[0].get("accept") == "application/json"
            assert "ResearchAssistant/" in seen_headers[0].get("user-agent", "")
            assert seen_headers[0].get("x-api-key") == "bad-key"
            assert "semantic_scholar" in cv_mod._COOLDOWN_UNTIL
            s2_warnings = [r for r in caplog.records if "403 Forbidden" in r.message]
            assert len(s2_warnings) == 1
        finally:
            cv_mod.reset_provider_cooldowns()

    @pytest.mark.asyncio
    async def test_keyed_ss_prefers_semanticscholar_before_openalex(
        self, monkeypatch
    ):
        monkeypatch.delenv("ELSEVIER_API_KEY", raising=False)
        cv_mod.reset_provider_cooldowns()
        seen_hosts: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen_hosts.append(request.url.host)
            if "crossref.org" in request.url.host:
                return httpx.Response(200, json={"message": {"items": []}})
            if "semanticscholar.org" in request.url.host:
                return httpx.Response(200, json={
                    "data": [{
                        "title": "Bridge Crack Detection via Vision Transformers",
                        "externalIds": {"DOI": "10.1000/s2-bridge"},
                        "authors": [{"name": "Alice Smith"}],
                        "year": 2024,
                    }],
                })
            raise AssertionError("openalex.org should not be called when keyed S2 hits")

        ref = Reference(
            key="smith2024bridge",
            authors="Smith, Alice",
            title="Bridge Crack Detection via Vision Transformers",
            year=2024,
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            res = await cv_mod._verify_one(ref, client, "ss-user-key", "user@example.edu")

        assert res.status == "verified"
        assert res.source == "semantic_scholar"
        assert seen_hosts == ["api.crossref.org", "api.semanticscholar.org"]

    @pytest.mark.asyncio
    async def test_429_retries_once_with_capped_sleep_on_async_http_transport(
        self, monkeypatch
    ):
        cv_mod.reset_provider_cooldowns()
        slept: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            slept.append(seconds)

        monkeypatch.setattr(asyncio, "sleep", fake_sleep)

        class _FakeAsyncTransport(httpx.AsyncHTTPTransport):
            def __init__(self) -> None:
                super().__init__()
                self.calls = 0

            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                self.calls += 1
                if self.calls == 1:
                    return httpx.Response(429, headers={"Retry-After": "10"})
                return httpx.Response(200, json={"ok": True})

        transport = _FakeAsyncTransport()
        try:
            async with httpx.AsyncClient(transport=transport) as client:
                resp = await cv_mod._get_with_429_retry(
                    client,
                    "https://api.openalex.org/works",
                    provider="openalex",
                )
            assert resp is not None and resp.status_code == 200
            assert transport.calls == 2
            assert slept == [3.0]
            assert "openalex" not in cv_mod._COOLDOWN_UNTIL
        finally:
            cv_mod.reset_provider_cooldowns()


class TestSharedBatchSemaphore:
    @pytest.mark.asyncio
    async def test_concurrent_verify_batches_share_loop_semaphore(self, monkeypatch):
        from types import SimpleNamespace

        sem1 = cv_mod._shared_semaphore()
        sem2 = cv_mod._shared_semaphore()
        assert sem1 is sem2

        in_flight = 0
        peak = 0

        async def fake_verify_one(ref, client, ss_key, oa_email, *, elsevier_api_key=""):
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.02)
            in_flight -= 1
            return cv_mod.CitationResult(
                key=ref.key,
                title=ref.title,
                doi=ref.doi,
                year=ref.year,
                authors=ref.authors,
                status="verified",
                confidence=0.95,
            )

        monkeypatch.setattr(cv_mod, "_verify_one", fake_verify_one)
        monkeypatch.setattr(cv_mod, "_REQUEST_DELAY", 0.0)

        refs_a = [SimpleNamespace(key=f"a{i}", title=f"T{i}", doi="", year=2025, authors="A") for i in range(6)]
        refs_b = [SimpleNamespace(key=f"b{i}", title=f"U{i}", doi="", year=2025, authors="B") for i in range(6)]

        try:
            res_a, res_b = await asyncio.gather(
                cv_mod._verify_batch(refs_a, "", ""),
                cv_mod._verify_batch(refs_b, "", ""),
            )
            assert len(res_a) == 6 and len(res_b) == 6
            assert peak <= cv_mod._MAX_CONCURRENT
        finally:
            await cv_mod.close_shared_clients()
