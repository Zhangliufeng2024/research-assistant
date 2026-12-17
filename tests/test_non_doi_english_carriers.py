"""Tests for English/International non-DOI literature carriers support."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from research_assistant.docgen import Reference, parse_bibtex
from research_assistant.gates.citation_gate import CitationGate
from research_assistant.tools import citation_verify as cv_mod

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _FakeSourceStore:
    def __init__(
        self,
        sources: list[dict[str, Any]] | None = None,
        hits: list[dict[str, Any]] | None = None,
    ) -> None:
        self._sources = sources or []
        self._hits = hits or []

    def list_sources(self, limit: int = 500) -> list[dict[str, Any]]:
        return self._sources[:limit]

    def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        q = query.lower()
        return [
            h for h in self._hits
            if q in str(h.get("snippet") or "").lower()
            or q in str((h.get("anchor") or {}).get("file") or "").lower()
        ][:limit]


def _make_result(
    key: str,
    status: str = "verified",
    source: str = "crossref_doi",
    confidence: float = 0.95,
) -> cv_mod.CitationResult:
    return cv_mod.CitationResult(
        key=key,
        title=f"Title for {key}",
        doi="10.1000/test" if status == "verified" else "",
        year=2023,
        authors="Alice Smith",
        status=status,
        confidence=confidence,
        source=source,
    )


# ---------------------------------------------------------------------------
# 1. parse_bibtex: isbn, eprint, howpublished
# ---------------------------------------------------------------------------


def test_parse_bibtex_extracts_isbn_eprint_howpublished(tmp_path: Path):
    bib = tmp_path / "refs.bib"
    bib.write_text(
        """
@book{knuth1997,
  author = {Donald E. Knuth},
  title = {The Art of Computer Programming, Volume 1},
  publisher = {Addison-Wesley},
  year = {1997},
  isbn = {978-0-201-89683-1}
}

@misc{vaswani2017,
  author = {Ashish Vaswani and Noam Shazeer},
  title = {Attention Is All You Need},
  year = {2017},
  eprint = {1706.03762v7},
  howpublished = {\\url{https://arxiv.org/abs/1706.03762}}
}
""",
        encoding="utf-8",
    )
    refs = parse_bibtex(str(bib))
    assert len(refs) == 2
    assert refs[0].isbn == "978-0-201-89683-1"
    assert refs[0].eprint == ""
    assert refs[0].howpublished == ""
    assert refs[1].eprint == "1706.03762v7"
    assert "arxiv.org/abs/1706.03762" in refs[1].howpublished


# ---------------------------------------------------------------------------
# 2. normalize_isbn
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("978-0-201-89683-1", "9780201896831"),
        ("ISBN: 978 0 306 40615 7", "9780306406157"),
        ("ISBN-13: 979-10-90636-07-1", "9791090636071"),
        ("0-306-40615-2", "0306406152"),
        ("ISBN-10: 0-8044-2957-x", "080442957X"),
        ("080442957X", "080442957X"),
        ("978-0-201-89683-2", ""),  # bad ISBN-13 checksum
        ("0-306-40615-9", ""),      # bad ISBN-10 checksum
        ("977-0-201-89683-1", ""),  # invalid ISBN-13 prefix (not 978/979)
        ("12345", ""),              # wrong length
        ("978020189683²", ""),      # non-ASCII superscript digit
        ("٩٧٨٠٢٠١٨٩٦٨٣١", ""),      # Arabic-Indic digits
        ("", ""),
    ],
)
def test_normalize_isbn(raw: str, expected: str):
    assert cv_mod.normalize_isbn(raw) == expected


# ---------------------------------------------------------------------------
# 3. _extract_arxiv_id & DataCite resolution in _verify_one
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"eprint": "2301.01234v2"}, "2301.01234"),
        ({"url": "https://arxiv.org/pdf/2301.01234v1.pdf"}, "2301.01234"),
        ({"howpublished": r"\url{http://arxiv.org/abs/1706.03762}"}, "1706.03762"),
        ({"journal": "arXiv:2103.00020v3"}, "2103.00020"),
        ({"url": "https://example.com/paper.pdf"}, ""),
    ],
)
def test_extract_arxiv_id(kwargs: dict[str, str], expected: str):
    ref = Reference(key="k", authors="A. Author", title="Test Paper", year=2023, **kwargs)
    assert cv_mod._extract_arxiv_id(ref) == expected


@pytest.mark.asyncio
async def test_verify_one_arxiv_resolves_via_datacite_keeps_empty_doi():
    ref = Reference(
        key="vaswani2017",
        authors="Ashish Vaswani",
        title="Attention Is All You Need",
        year=2017,
        ref_type="misc",
        eprint="1706.03762v7",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if "api.datacite.org/dois/10.48550/arXiv.1706.03762" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "attributes": {
                            "titles": [{"title": "Attention Is All You Need"}],
                            "creators": [{"name": "Vaswani, Ashish"}],
                            "publicationYear": 2017,
                            "publisher": "arXiv",
                        }
                    }
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await cv_mod._verify_one(ref, client, "", "")

    assert res.status == "verified"
    assert res.source == "datacite_doi"
    assert res.matched_doi == "10.48550/arXiv.1706.03762"
    assert res.doi == ""


@pytest.mark.asyncio
async def test_verify_one_arxiv_derived_404_does_not_trigger_doi_404():
    ref = Reference(
        key="arxiv404",
        authors="Jane Doe",
        title="Unregistered Preprint Study on Lattice Systems",
        year=2024,
        ref_type="misc",
        url="https://arxiv.org/abs/2401.99999",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await cv_mod._verify_one(ref, client, "", "")

    # Derived arXiv DataCite 404 must not set doi_404; falls through to non_doi_carrier_unindexed
    assert res.status == "uncertain"
    assert res.source == "non_doi_carrier_unindexed"
    assert "HTTP 404" not in res.note


# ---------------------------------------------------------------------------
# 4. Open Library ISBN verification & ISBN_MISMATCH
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_openlibrary_isbn_verified_match():
    ref = Reference(
        key="knuth1997",
        authors="Donald E. Knuth",
        title="The Art of Computer Programming",
        year=1997,
        publisher="Addison-Wesley",
        ref_type="book",
        isbn="978-0-201-89683-1",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert "openlibrary.org/api/books" in str(request.url)
        assert "ISBN:9780201896831" in str(request.url)
        return httpx.Response(
            200,
            json={
                "ISBN:9780201896831": {
                    "title": "The Art of Computer Programming",
                    "authors": [{"name": "Donald Ervin Knuth"}],
                    "publishers": [{"name": "Addison-Wesley"}],
                    "publish_date": "1997",
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await cv_mod._verify_one(ref, client, "", "")

    assert res.status == "verified"
    assert res.source == "openlibrary_isbn"
    assert res.confidence >= 0.80


@pytest.mark.asyncio
async def test_openlibrary_isbn_mismatch_is_unverified_not_downgraded():
    ref = Reference(
        key="badbook",
        authors="John Smith",
        title="Quantum Thermodynamics of Reinforced Concrete",
        year=2020,
        publisher="Academic Press",
        ref_type="book",
        isbn="978-0-201-89683-1",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "ISBN:9780201896831": {
                    "title": "The Art of Computer Programming",
                    "authors": [{"name": "Donald Ervin Knuth"}],
                    "publishers": [{"name": "Addison-Wesley"}],
                    "publish_date": "1997",
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await cv_mod._verify_one(ref, client, "", "")

    assert res.status == "unverified"
    assert res.source == "openlibrary_isbn"
    assert "ISBN_MISMATCH" in res.note


@pytest.mark.asyncio
async def test_openlibrary_isbn_author_year_conflict_downgrades():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "ISBN:9780201896831": {
                    "title": "The Art of Computer Programming",
                    "authors": [{"name": "Donald Ervin Knuth"}],
                    "publishers": [{"name": "Addison-Wesley"}],
                    "publish_date": "1997",
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await cv_mod._openlibrary_isbn(
            "978-0-201-89683-1",
            "The Art of Computer Programming",
            client,
            expected_authors="Totally Different Author",
            expected_year=2024,
        )

    assert res is not None
    assert res.status == "unverified"
    assert "author mismatch" in res.note
    assert "year mismatch" in res.note


@pytest.mark.asyncio
async def test_verify_one_openlibrary_dual_conflict_stays_unverified():
    ref = Reference(
        key="knuth_bad_meta",
        authors="Totally Different Author",
        title="The Art of Computer Programming",
        year=2024,
        ref_type="book",
        publisher="Addison-Wesley",
        isbn="978-0-201-89683-1",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if "openlibrary.org" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "ISBN:9780201896831": {
                        "title": "The Art of Computer Programming",
                        "authors": [{"name": "Donald Ervin Knuth"}],
                        "publishers": [{"name": "Addison-Wesley"}],
                        "publish_date": "1997",
                    }
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await cv_mod._verify_one(ref, client, "", "")

    assert res.status == "unverified"
    assert res.source == "openlibrary_isbn"
    assert "author mismatch" in res.note
    assert "year mismatch" in res.note


@pytest.mark.asyncio
async def test_verify_one_openlibrary_empty_title_dual_conflict_is_unverified():
    ref = Reference(
        key="knuth_empty_title_fake",
        authors="Fake Author",
        title="",
        year=2025,
        ref_type="book",
        isbn="978-0-201-89683-1",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if "openlibrary.org" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "ISBN:9780201896831": {
                        "title": "The Art of Computer Programming",
                        "authors": [{"name": "Donald Ervin Knuth"}],
                        "publishers": [{"name": "Addison-Wesley"}],
                        "publish_date": "1997",
                    }
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await cv_mod._verify_one(ref, client, "", "")

    assert res.status == "unverified"
    assert res.confidence <= 0.40
    assert res.source == "openlibrary_isbn"
    assert "author mismatch" in res.note
    assert "year mismatch" in res.note


@pytest.mark.asyncio
async def test_verify_one_openlibrary_empty_title_matching_meta_is_uncertain():
    ref = Reference(
        key="knuth_empty_title_match",
        authors="Donald E. Knuth",
        title="",
        year=1997,
        ref_type="book",
        publisher="Addison-Wesley",
        isbn="978-0-201-89683-1",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if "openlibrary.org" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "ISBN:9780201896831": {
                        "title": "The Art of Computer Programming",
                        "authors": [{"name": "Donald Ervin Knuth"}],
                        "publishers": [{"name": "Addison-Wesley"}],
                        "publish_date": "1997",
                    }
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await cv_mod._verify_one(ref, client, "", "")

    assert res.status == "uncertain"
    assert res.confidence <= 0.65
    assert res.source == "openlibrary_isbn"


# ---------------------------------------------------------------------------
# 5. Local SourceStore ISBN & arXiv matching
# ---------------------------------------------------------------------------


def test_local_source_store_matches_isbn_and_arxiv():
    store_files = _FakeSourceStore(
        sources=[
            {"name": "textbook_9780201896831.pdf"},
            {"name": "paper_2301.01234_preprint.pdf"},
        ]
    )
    book_ref = Reference(
        key="book1",
        authors="Knuth",
        title="Unrelated Short",
        year=1997,
        ref_type="book",
        isbn="978-0-201-89683-1",
    )
    arxiv_ref = Reference(
        key="ax1",
        authors="Doe",
        title="Unrelated Short",
        year=2023,
        ref_type="misc",
        eprint="2301.01234v2",
    )
    res_book = cv_mod._match_local_source_store(book_ref, store_files)
    res_arxiv = cv_mod._match_local_source_store(arxiv_ref, store_files)
    assert res_book is not None and res_book.status == "verified_local_source"
    assert res_arxiv is not None and res_arxiv.status == "verified_local_source"

    store_snippets = _FakeSourceStore(
        hits=[
            {"snippet": "Published with ISBN 9780306406157 in 2020", "anchor": {"file": "book.pdf"}},
            {"snippet": "Available at arXiv:2103.00020", "anchor": {"file": "preprint.pdf"}},
        ]
    )
    book_ref2 = Reference(
        key="book2", authors="A", title="Another Title", year=2020, isbn="978-0-306-40615-7",
    )
    arxiv_ref2 = Reference(
        key="ax2", authors="B", title="Another Title", year=2021, url="https://arxiv.org/abs/2103.00020",
    )
    assert cv_mod._match_local_source_store(book_ref2, store_snippets) is not None
    assert cv_mod._match_local_source_store(arxiv_ref2, store_snippets) is not None


# ---------------------------------------------------------------------------
# 6. All 5 non-DOI carrier classes & negative rejections
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ref", "expected_kind"),
    [
        (
            Reference(
                key="b1", authors="E. Gamma", title="Design Patterns: Elements of Reusable Software",
                year=1994, publisher="Addison-Wesley", ref_type="book", isbn="978-0-201-63361-0",
            ),
            "book",
        ),
        (
            Reference(
                key="t1", authors="Ian Goodfellow", title="Deep Learning of Representations",
                year=2014, school="Universite de Montreal", ref_type="phdthesis",
            ),
            "thesis",
        ),
        (
            Reference(
                key="r1", authors="A. Turing", title="Intelligent Machinery Technical Report",
                year=1948, school="National Physical Laboratory", issue="NPL-1948-01",
                ref_type="techreport",
            ),
            "techreport",
        ),
        (
            Reference(
                key="p1", authors="L. Page", title="Method for Node Ranking in a Linked Database",
                year=2001, issue="US6285999B1", ref_type="patent",
            ),
            "patent",
        ),
        (
            Reference(
                key="s1", authors="PyTorch Core Team", title="PyTorch Deep Learning Framework",
                year=2024, url="https://github.com/pytorch/pytorch", ref_type="software",
            ),
            "software_or_online",
        ),
    ],
)
def test_non_doi_carrier_positive_cases(ref: Reference, expected_kind: str):
    ok, kind = cv_mod._is_non_doi_carrier_reference(ref)
    assert ok is True
    assert kind == expected_kind


@pytest.mark.parametrize(
    "ref",
    [
        # Journal article / conference paper must NEVER qualify
        Reference(
            key="art", authors="A. Smith", title="A Journal Paper Without DOI",
            year=2023, journal="Nature", ref_type="article",
        ),
        Reference(
            key="conf", authors="A. Smith", title="A Conference Paper Without DOI",
            year=2023, booktitle="NeurIPS", ref_type="inproceedings",
        ),
        # Placeholder or too-short title
        Reference(
            key="ph", authors="A. Smith", title="Untitled",
            year=2023, school="MIT", ref_type="phdthesis",
        ),
        Reference(
            key="short", authors="A. Smith", title="Abc",
            year=2023, school="MIT", ref_type="phdthesis",
        ),
        # Invalid year
        Reference(
            key="yr", authors="A. Smith", title="Valid Length Thesis Title",
            year=1850, school="MIT", ref_type="phdthesis",
        ),
        # Book with bad ISBN or missing publisher
        Reference(
            key="badisbn", authors="A. Smith", title="Valid Book Title Here",
            year=2020, publisher="MIT Press", ref_type="book", isbn="978-0-201-63361-9",
        ),
        Reference(
            key="nopub", authors="A. Smith", title="Valid Book Title Here",
            year=2020, publisher="", ref_type="book", isbn="978-0-201-63361-0",
        ),
        # Thesis missing school or author
        Reference(
            key="noschool", authors="A. Smith", title="Valid Thesis Title Here",
            year=2020, school="", ref_type="phdthesis",
        ),
        Reference(
            key="noauth", authors="", title="Valid Thesis Title Here",
            year=2020, school="MIT", ref_type="phdthesis",
        ),
        # Techreport missing number and valid URL
        Reference(
            key="norepnum", authors="A. Smith", title="Technical Report Without Number",
            year=2020, school="RAND", ref_type="techreport",
        ),
        # Patent without strict patent code
        Reference(
            key="badpat", authors="A. Smith", title="Some Invention Without Code",
            year=2020, issue="123", ref_type="patent",
        ),
        # Online/misc with placeholder host or missing attribution
        Reference(
            key="localhost", authors="A. Smith", title="Localhost Software Repo",
            year=2024, url="http://localhost:8000/repo", ref_type="software",
        ),
        Reference(
            key="example", authors="A. Smith", title="Example Domain Webpage",
            year=2024, url="https://example.com/page", ref_type="online",
        ),
        Reference(
            key="noattr", authors="", title="Commercial Site Without Attribution",
            year=2024, url="https://somevendor.com/tool", ref_type="misc",
        ),
    ],
)
def test_non_doi_carrier_negative_rejections(ref: Reference):
    ok, _ = cv_mod._is_non_doi_carrier_reference(ref)
    assert ok is False


# ---------------------------------------------------------------------------
# 7. doi_404 override & cache exclusion
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_doi_404_overrides_non_doi_carrier():
    ref = Reference(
        key="fake_doi_thesis",
        authors="Jane Doe",
        title="Thesis With Fabricated DOI Field",
        year=2022,
        school="Stanford University",
        ref_type="phdthesis",
        doi="10.9999/fabricated.doi",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await cv_mod._verify_one(ref, client, "", "")

    assert res.status == "unverified"
    assert "404" in res.note


@pytest.mark.asyncio
async def test_verify_bibtex_file_excludes_non_doi_carrier_from_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    bib = tmp_path / "refs.bib"
    bib.write_text(
        """
@phdthesis{doe2022,
  author = {Jane Doe},
  title = {A Thorough Study of Non-DOI Carrier Caching},
  school = {Stanford University},
  year = {2022}
}
""",
        encoding="utf-8",
    )
    cache_path = tmp_path / "cache.json"

    # Seed cache with stale non_doi_carrier_unindexed entry to verify read-skip too
    refs = parse_bibtex(str(bib))
    stale_key = cv_mod._cache_key(refs[0])
    cache_path.write_text(
        json.dumps({
            stale_key: {
                "schema_version": cv_mod._CACHE_SCHEMA_VERSION,
                "cached_at": 9999999999.0,
                "result": {
                    "key": "doe2022",
                    "title": refs[0].title,
                    "doi": "",
                    "year": 2022,
                    "authors": "Jane Doe",
                    "status": "uncertain",
                    "confidence": 0.58,
                    "source": "non_doi_carrier_unindexed",
                    "note": "stale",
                },
            }
        }),
        encoding="utf-8",
    )

    calls = 0

    async def fake_verify_batch(missing_refs, *args, **kwargs):
        nonlocal calls
        calls += len(missing_refs)
        return [
            cv_mod.CitationResult(
                key=r.key,
                title=r.title,
                doi="",
                year=r.year,
                authors=r.authors,
                status="uncertain",
                confidence=0.58,
                source="non_doi_carrier_unindexed",
                note="fresh",
            )
            for r in missing_refs
        ]

    monkeypatch.setattr(cv_mod, "_verify_batch", fake_verify_batch)

    report = await cv_mod.verify_bibtex_file(bib, cache_path=cache_path)
    assert calls == 1  # Stale cache entry was NOT used
    assert report.results[0].note == "fresh"

    saved = json.loads(cache_path.read_text(encoding="utf-8"))
    # Fresh non_doi_carrier_unindexed result was NOT written back
    assert saved[stale_key]["result"]["note"] == "stale"


# ---------------------------------------------------------------------------
# 8. CitationGate: 25% cap & zero-verified block
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_citation_gate_non_doi_carrier_within_25_pct_cap_passes(tmp_path: Path):
    bib = tmp_path / "refs.bib"
    bib.write_text("@article{k1, title={t}}", encoding="utf-8")

    results = [
        _make_result("v1"),
        _make_result("v2"),
        _make_result("v3"),
        _make_result("c1", status="uncertain", source="non_doi_carrier_unindexed", confidence=0.58),
    ]
    report = cv_mod.VerificationReport(
        bib_path=str(bib), total=4, verified=3, uncertain=1, unverified=0, results=results,
    )
    gate = CitationGate(bib, min_pass_rate=0.90, verify_fn=lambda _: report)
    res = await gate.run({})
    assert res.passed is True
    assert res.details["non_doi_carrier_exempted"] == 1
    # P0-2: verification_rate is the raw verified/total ratio (3/4);
    # the exemption-adjusted rate is reported separately.
    assert res.details["verification_rate"] == 0.75
    assert res.details["exemption_adjusted_rate"] == 1.0
    assert len(res.details["exempted_entries"]) == 1
    assert res.details["exempted_entries"][0]["key"] == "c1"


@pytest.mark.asyncio
async def test_citation_gate_non_doi_carrier_exceeding_cap_fails(tmp_path: Path):
    bib = tmp_path / "refs.bib"
    bib.write_text("@article{k1, title={t}}", encoding="utf-8")

    # 2 out of 4 = 50% > 25% cap -> not exempted -> effective_rate = 2/4 = 50% < 90%
    results = [
        _make_result("v1"),
        _make_result("v2"),
        _make_result("c1", status="uncertain", source="non_doi_carrier_unindexed", confidence=0.58),
        _make_result("c2", status="uncertain", source="non_doi_carrier_unindexed", confidence=0.58),
    ]
    report = cv_mod.VerificationReport(
        bib_path=str(bib), total=4, verified=2, uncertain=2, unverified=0, results=results,
    )
    gate = CitationGate(bib, min_pass_rate=0.90, verify_fn=lambda _: report)
    res = await gate.run({})
    assert res.passed is False
    assert res.details["non_doi_carrier_exempted"] == 0
    assert any("exemption cap" in f for f in res.failures)


@pytest.mark.asyncio
async def test_citation_gate_zero_verified_blocks_non_doi_carriers(tmp_path: Path):
    bib = tmp_path / "refs.bib"
    bib.write_text("@book{k1, title={t}}", encoding="utf-8")

    results = [
        _make_result("c1", status="uncertain", source="non_doi_carrier_unindexed", confidence=0.58),
    ]
    report = cv_mod.VerificationReport(
        bib_path=str(bib), total=1, verified=0, uncertain=1, unverified=0, results=results,
    )
    gate = CitationGate(bib, min_pass_rate=0.90, verify_fn=lambda _: report)
    res = await gate.run({})
    assert res.passed is False
    assert res.details["non_doi_carrier_exempted"] == 0
    assert any("SourceStore" in f for f in res.failures)


def test_extract_valid_carrier_host_malformed_ipv6_no_crash():
    assert cv_mod._extract_valid_carrier_host("https://[placeholder]", "") == ""
    ref = Reference(
        key="badurl",
        authors="Author",
        title="Some Valid Length Title Here",
        year=2024,
        ref_type="misc",
        url="https://[placeholder]",
    )
    assert cv_mod._is_non_doi_carrier_reference(ref) == (False, "")
