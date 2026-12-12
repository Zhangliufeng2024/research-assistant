"""Phase 2 academic quality regression tests.

Covers:
1. ``citation_verify`` Tier 1 (``_crossref_doi``) author conflict downgrades in
   both expected-title and no-expected-title branches.
2. ``citation_verify`` Tiers 2-4 (``_crossref_title``, ``_semantic_scholar_title``,
   ``_openalex_title``) year/author conflict detection and downgrading.
3. ``citation_verify`` ``_cache_key`` sensitivity to ``year`` and ``authors``
   preventing stale ``verified`` cache hits after `.bib` edits.
4. ``docgen._split_author_names`` for 3+ CJK / given-first comma lists and
   ``"Smith, John Paul"`` two-part ``Last, First Middle`` names.
5. ``docgen`` APA in-text citation resolution (1, 2, 3+ EN/ZH authors, multi-key,
   adjacent brackets, BibTeX dedup aliases) while keeping IEEE / GB/T 7714
   numeric citations unchanged.
"""

from __future__ import annotations

import json

import httpx
import pytest
from docx import Document

from research_assistant.docgen import (
    PaperBuilder,
    Reference,
    _apa_author_list,
    _split_author_names,
)
from research_assistant.tools import citation_verify as cv_mod

# ---------------------------------------------------------------------------
# 1. citation_verify: Tier 1 author conflict downgrades
# ---------------------------------------------------------------------------


class TestTier1AuthorConflictDowngrade:
    @pytest.mark.asyncio
    async def test_expected_title_with_author_conflict_never_verified(self):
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
                "10.1000/attn",
                "Attention Is All You Need",
                client,
                expected_authors="Smith, Alice",
                expected_year=2017,
            )

        assert res is not None
        assert res.status == "uncertain"
        assert res.confidence <= 0.72
        assert "author mismatch" in res.note

    @pytest.mark.asyncio
    async def test_no_expected_title_with_author_conflict_downgrades(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "message": {
                    "title": ["Some Real Paper"],
                    "author": [{"given": "Ashish", "family": "Vaswani"}],
                    "issued": {"date-parts": [[2020]]},
                },
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            ok = await cv_mod._crossref_doi(
                "10.1000/paper",
                "",
                client,
                expected_authors="Vaswani, Ashish",
                expected_year=2020,
            )
            author_only = await cv_mod._crossref_doi(
                "10.1000/paper",
                "",
                client,
                expected_authors="Zhang, Wei",
                expected_year=2020,
            )
            both = await cv_mod._crossref_doi(
                "10.1000/paper",
                "",
                client,
                expected_authors="Zhang, Wei",
                expected_year=2015,
            )

        assert ok is not None and ok.status == "uncertain" and ok.confidence <= 0.72

        assert author_only is not None
        assert author_only.status == "uncertain"
        assert author_only.confidence <= 0.72
        assert "author mismatch" in author_only.note

        assert both is not None
        assert both.status == "unverified"
        assert both.confidence <= 0.60
        assert "author mismatch" in both.note
        assert "year mismatch" in both.note


# ---------------------------------------------------------------------------
# 2. citation_verify: Tiers 2-4 author & year conflict downgrades
# ---------------------------------------------------------------------------


class TestTitleTiersConflictChecks:
    @pytest.mark.asyncio
    async def test_crossref_title_downgrades_on_year_or_author_conflict(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "message": {
                    "items": [{
                        "title": ["Deep Learning for Crack Detection"],
                        "DOI": "10.1000/cr2",
                        "author": [{"given": "Alice", "family": "Smith"}],
                        "issued": {"date-parts": [[2023]]},
                    }],
                },
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            ok = await cv_mod._crossref_title(
                "Deep Learning for Crack Detection", "Smith, Alice", client, expected_year=2023,
            )
            bad_year = await cv_mod._crossref_title(
                "Deep Learning for Crack Detection", "Smith, Alice", client, expected_year=2018,
            )
            bad_author = await cv_mod._crossref_title(
                "Deep Learning for Crack Detection", "Zhang, Wei", client, expected_year=2023,
            )

        assert ok is not None and ok.status == "verified"

        assert bad_year is not None
        assert bad_year.status == "uncertain"
        assert bad_year.confidence <= 0.75
        assert "year mismatch: expected 2018, found 2023" in bad_year.note

        assert bad_author is not None
        assert bad_author.status == "uncertain"
        assert bad_author.confidence <= 0.72
        assert "author mismatch" in bad_author.note

    @pytest.mark.asyncio
    async def test_semantic_scholar_title_checks_authors_and_year(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "data": [{
                    "title": "Structural Health Monitoring with Transformers",
                    "externalIds": {"DOI": "10.1000/shm"},
                    "authors": [{"name": "Wei Li"}, {"name": "Alice Smith"}],
                    "year": 2022,
                }],
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            ok = await cv_mod._semantic_scholar_title(
                "Structural Health Monitoring with Transformers",
                "",
                client,
                expected_authors="Li, Wei and Smith, Alice",
                expected_year=2022,
            )
            bad_author = await cv_mod._semantic_scholar_title(
                "Structural Health Monitoring with Transformers",
                "",
                client,
                expected_authors="Zhang, Wei",
                expected_year=2022,
            )
            bad_year = await cv_mod._semantic_scholar_title(
                "Structural Health Monitoring with Transformers",
                "",
                client,
                expected_authors="Li, Wei",
                expected_year=2019,
            )

        assert ok is not None and ok.status == "verified"

        # "Wei Li" has surname "Li", so "Zhang, Wei" must be flagged as author mismatch.
        assert bad_author is not None
        assert bad_author.status == "uncertain"
        assert bad_author.confidence <= 0.72
        assert "author mismatch" in bad_author.note

        assert bad_year is not None
        assert bad_year.status == "uncertain"
        assert bad_year.confidence <= 0.75
        assert "year mismatch: expected 2019, found 2022" in bad_year.note

    @pytest.mark.asyncio
    async def test_openalex_title_checks_authors_and_year(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "results": [{
                    "title": "Physics Informed Neural Networks for Bridges",
                    "doi": "https://doi.org/10.1000/pinn",
                    "authorships": [{"author": {"display_name": "张三"}}],
                    "publication_year": 2024,
                }],
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            ok = await cv_mod._openalex_title(
                "Physics Informed Neural Networks for Bridges",
                "",
                client,
                expected_authors="张三",
                expected_year=2024,
            )
            bad_author = await cv_mod._openalex_title(
                "Physics Informed Neural Networks for Bridges",
                "",
                client,
                expected_authors="李四",
                expected_year=2024,
            )
            bad_year = await cv_mod._openalex_title(
                "Physics Informed Neural Networks for Bridges",
                "",
                client,
                expected_authors="张三",
                expected_year=2020,
            )

        assert ok is not None and ok.status == "verified"

        assert bad_author is not None
        assert bad_author.status == "uncertain"
        assert bad_author.confidence <= 0.72
        assert "author mismatch" in bad_author.note

        assert bad_year is not None
        assert bad_year.status == "uncertain"
        assert bad_year.confidence <= 0.75
        assert "year mismatch: expected 2020, found 2024" in bad_year.note

    @pytest.mark.asyncio
    async def test_verify_one_passes_metadata_to_fallback_tiers(self):
        def handler(request: httpx.Request) -> httpx.Response:
            host = request.url.host
            if "crossref.org" in host:
                return httpx.Response(200, json={"message": {"items": []}})
            if "semanticscholar.org" in host:
                return httpx.Response(200, json={
                    "data": [{
                        "title": "Bridge Damage Identification",
                        "externalIds": {},
                        "authors": [{"name": "Bob Jones"}],
                        "year": 2021,
                    }],
                })
            return httpx.Response(200, json={"results": []})

        ref = Reference(
            key="fake2024",
            authors="Alice Smith",
            title="Bridge Damage Identification",
            year=2024,
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            res = await cv_mod._verify_one(ref, client, "", "")

        assert res.source == "semantic_scholar"
        assert res.status == "unverified"
        assert res.confidence <= 0.60
        assert "year mismatch" in res.note
        assert "author mismatch" in res.note


# ---------------------------------------------------------------------------
# 3. citation_verify: cache key includes normalized year and authors
# ---------------------------------------------------------------------------


class TestCitationCacheKeyInvalidation:
    def test_cache_key_changes_when_author_or_year_changes(self):
        base = Reference(key="k", authors="Smith, Alice", title="Crack Detection", year=2024, doi="10.1/a")
        diff_year = Reference(key="k", authors="Smith, Alice", title="Crack Detection", year=2020, doi="10.1/a")
        diff_author = Reference(key="k", authors="Zhang, Wei", title="Crack Detection", year=2024, doi="10.1/a")
        case_diff = Reference(key="k", authors="  smith,  ALICE ", title="Crack Detection", year=2024, doi="10.1/A")

        assert cv_mod._cache_key(base) != cv_mod._cache_key(diff_year)
        assert cv_mod._cache_key(base) != cv_mod._cache_key(diff_author)
        assert cv_mod._cache_key(base) == cv_mod._cache_key(case_diff)

    @pytest.mark.asyncio
    async def test_modifying_bib_author_or_year_invalidates_verified_cache(
        self, tmp_path, monkeypatch,
    ):
        bib = tmp_path / "references.bib"
        cache_path = tmp_path / ".ra" / "citation_cache.json"

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={
                "message": {
                    "title": ["Concrete Crack Detection"],
                    "author": [{"given": "Alice", "family": "Smith"}],
                    "issued": {"date-parts": [[2024]]},
                },
            })

        bib.write_text(
            "@article{k1,\n"
            "  title = {Concrete Crack Detection},\n"
            "  author = {Smith, Alice},\n"
            "  year = {2024},\n"
            "  doi = {10.1000/c1}\n"
            "}\n",
            encoding="utf-8",
        )
        client1 = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(cv_mod, "_shared_client", lambda: client1)
        try:
            r1 = await cv_mod.verify_bibtex_file(bib, cache_path=cache_path)
        finally:
            await client1.aclose()
        assert r1.verified == 1

        # Modify author in .bib -> must NOT reuse stale "verified" cache entry.
        bib.write_text(
            "@article{k1,\n"
            "  title = {Concrete Crack Detection},\n"
            "  author = {Zhang, Wei},\n"
            "  year = {2024},\n"
            "  doi = {10.1000/c1}\n"
            "}\n",
            encoding="utf-8",
        )
        client2 = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(cv_mod, "_shared_client", lambda: client2)
        try:
            r2 = await cv_mod.verify_bibtex_file(bib, cache_path=cache_path)
        finally:
            await client2.aclose()
        assert r2.verified == 0
        assert r2.uncertain == 1
        assert "author mismatch" in r2.results[0].note
        assert len(json.loads(cache_path.read_text(encoding="utf-8"))) == 2


# ---------------------------------------------------------------------------
# 4. docgen: _split_author_names fixes
# ---------------------------------------------------------------------------


class TestSplitAuthorNames:
    def test_cjk_comma_separated_authors_not_paired(self):
        assert _split_author_names("张三, 李四, 王五") == (["张三", "李四", "王五"], False)
        assert _split_author_names("张三, 李四") == (["张三", "李四"], False)

    def test_english_given_first_comma_lists(self):
        assert _split_author_names("Alice Smith, Bob Jones, Carol White") == (
            ["Alice Smith", "Bob Jones", "Carol White"],
            False,
        )
        assert _split_author_names("Alice Smith, Bob Jones, Carol White, Dave Brown") == (
            ["Alice Smith", "Bob Jones", "Carol White", "Dave Brown"],
            False,
        )
        assert _split_author_names("First Last, Second Other") == (
            ["First Last", "Second Other"],
            False,
        )

    def test_last_first_single_and_paired_lists_preserved(self):
        assert _split_author_names("Smith, John Paul") == (["Smith, John Paul"], False)
        assert _apa_author_list("Smith, John Paul") == "Smith, J. P."
        assert _split_author_names("Smith, J. A., Doe, B. B.") == (
            ["Smith, J. A.", "Doe, B. B."],
            False,
        )


# ---------------------------------------------------------------------------
# 5. docgen: APA in-text citation resolution
# ---------------------------------------------------------------------------


class TestApaInTextCitations:
    @staticmethod
    def _sample_refs() -> list[Reference]:
        return [
            Reference(
                key="smith2024",
                authors="Smith, Alice",
                title="Single Author EN",
                year=2024,
                journal="J1",
            ),
            Reference(
                key="sj2023",
                authors="Smith, Alice and Jones, Bob",
                title="Two Authors EN",
                year=2023,
                journal="J2",
            ),
            Reference(
                key="three_en",
                authors="Alice Smith, Bob Jones, Carol White",
                title="Three Authors EN",
                year=2022,
                journal="J3",
            ),
            Reference(
                key="zh1",
                authors="张三",
                title="单作者中文论文",
                year=2024,
                journal="土木工程学报",
            ),
            Reference(
                key="zh2",
                authors="张三, 李四",
                title="双作者中文论文",
                year=2023,
                journal="建筑结构学报",
            ),
            Reference(
                key="zh3",
                authors="张三, 李四, 王五",
                title="多作者中文论文",
                year=2021,
                journal="桥梁建设",
            ),
        ]

    def test_apa_in_text_resolution_en_and_zh(self, tmp_path):
        paper = PaperBuilder("APA In-Text Test", template="apa7")
        paper.add_section(
            "Introduction",
            "Single [smith2024], two [sj2023], three <<three_en>>, "
            "multi [smith2024, sj2023], adjacent [zh1][zh2][zh3], unknown [note].",
        )
        paper.add_references(self._sample_refs())

        assert paper._cite_key_to_apa["smith2024"] == "Smith, 2024"
        assert paper._cite_key_to_apa["sj2023"] == "Smith & Jones, 2023"
        assert paper._cite_key_to_apa["three_en"] == "Smith et al., 2022"
        assert paper._cite_key_to_apa["zh1"] == "张三, 2024"
        assert paper._cite_key_to_apa["zh2"] == "张三 & 李四, 2023"
        assert paper._cite_key_to_apa["zh3"] == "张三等, 2021"

        out = paper.save(str(tmp_path / "apa_intext.docx"))
        body = "\n".join(p.text for p in Document(out).paragraphs)
        assert "Single (Smith, 2024)" in body
        assert "two (Smith & Jones, 2023)" in body
        assert "three (Smith et al., 2022)" in body
        assert "multi (Smith, 2024; Smith & Jones, 2023)" in body
        assert "adjacent (张三, 2024; 张三 & 李四, 2023; 张三等, 2021)" in body
        assert "unknown [note]" in body
        assert "[smith2024]" not in body

    def test_apa_split_runs_and_bibtex_dedup_aliases(self, tmp_path):
        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{a2024,\n"
            "  author = {Smith, John Paul},\n"
            "  title = {First Paper},\n"
            "  journal = {J1},\n"
            "  year = {2024},\n"
            "  doi = {10.1000/dup},\n"
            "}\n"
            "@article{a2024_dup,\n"
            "  author = {Smith, John Paul},\n"
            "  title = {First Paper Duplicate},\n"
            "  journal = {J1},\n"
            "  year = {2024},\n"
            "  doi = {10.1000/DUP},\n"
            "}\n",
            encoding="utf-8",
        )
        paper = PaperBuilder("APA Dedup Test", template="apa7")
        p = paper.doc.add_paragraph()
        r1 = p.add_run("See [a2024")
        r1.bold = True
        r2 = p.add_run("_dup] here")
        r2.italic = True
        paper.add_references_from_bibtex(str(bib))
        out = paper.save(str(tmp_path / "apa_dedup.docx"))

        doc = Document(out)
        assert any("See (Smith, 2024) here" in para.text for para in doc.paragraphs)

    def test_ieee_and_gbt_keep_numeric_citations_unchanged(self, tmp_path):
        for tpl in ("ieee_journal", "gbt7714"):
            paper = PaperBuilder("Numeric Test", template=tpl)
            paper.add_section("Intro", "See [smith2024, sj2023] and [zh1][zh2].")
            paper.add_references(self._sample_refs())
            out = paper.save(str(tmp_path / f"{tpl}.docx"))
            body = "\n".join(p.text for p in Document(out).paragraphs)
            assert "See [1, 2] and [3, 4]." in body
            assert "(Smith, 2024)" not in body
