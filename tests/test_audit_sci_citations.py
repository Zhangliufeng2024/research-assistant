"""Regression tests for sci-cite audit fixes (P0 & P1)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import matplotlib
import pandas as pd
import pytest
from docx import Document

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from research_assistant.context.sources import SourceStore
from research_assistant.docgen import Reference
from research_assistant.gates.citation_gate import CitationGate
from research_assistant.gates.claim_grounding_gate import (
    ClaimGroundingGate,
    _heuristic_classify,
)
from research_assistant.gates.figure_gate import FigureGate
from research_assistant.pipeline import gates_runner as gr_mod
from research_assistant.tools import citation_verify as cv_mod
from research_assistant.web import chat_mentions as cm_mod

REPO_ROOT = Path(__file__).resolve().parent.parent
VERIFY_CITATIONS_SKILL = (
    REPO_ROOT / ".claude" / "skills" / "literature-review" / "scripts" / "verify_citations.py"
)
EXTRACT_META_SKILL = (
    REPO_ROOT / ".claude" / "skills" / "citation-management" / "scripts" / "extract_metadata.py"
)
PLOT_DATA_SKILL = (
    REPO_ROOT / ".claude" / "skills" / "figure-generation" / "scripts" / "plot_data.py"
)


def _load_skill_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# 1. P0: literature-review/scripts/verify_citations.py safe output path
# ---------------------------------------------------------------------------


def test_skill_verify_citations_never_overwrites_non_md_input(tmp_path: Path, monkeypatch) -> None:
    mod = _load_skill_module("skill_verify_citations", VERIFY_CITATIONS_SKILL)
    md_dir = tmp_path / "notes.md"
    md_dir.mkdir()
    txt_input = md_dir / "draft_refs.txt"
    original = "No DOIs in this text file.\n"
    txt_input.write_text(original, encoding="utf-8")

    monkeypatch.setattr(sys, "argv", ["verify_citations.py", str(txt_input)])
    mod.main()

    assert txt_input.read_text(encoding="utf-8") == original
    expected_out = md_dir / "draft_refs_citation_report.json"
    assert expected_out.is_file()
    payload = json.loads(expected_out.read_text(encoding="utf-8"))
    assert payload["total_dois"] == 0


# ---------------------------------------------------------------------------
# 2. P0 + P1: citation_verify.py & citation_gate.py
# ---------------------------------------------------------------------------


class TestCitationVerifyAndGateAudit:
    @pytest.mark.asyncio
    async def test_standard_without_whitelist_or_source_is_uncertain_not_cached(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@standard{gb50010,\n"
            "  title={混凝土结构设计规范 GB 50010-2010},\n"
            "  author={住房和城乡建设部},\n"
            "  year={2010}\n"
            "}\n",
            encoding="utf-8",
        )
        cache_path = tmp_path / ".ra" / "citation_cache.json"

        def fail_if_called(request: httpx.Request) -> httpx.Response:
            raise AssertionError(f"Unexpected network call: {request.url}")

        client = httpx.AsyncClient(transport=httpx.MockTransport(fail_if_called))
        monkeypatch.setattr(cv_mod, "_shared_client", lambda: client)
        try:
            report = await cv_mod.verify_bibtex_file(bib, cache_path=cache_path)
        finally:
            await client.aclose()

        res = report.results[0]
        assert res.status == "uncertain"
        assert 0.55 <= res.confidence <= 0.65
        assert res.source == "standard_pattern_unverified"
        assert "no local whitelist or online registry confirmed" in res.note
        assert report.verified == 0
        assert report.uncertain == 1
        if cache_path.exists():
            assert json.loads(cache_path.read_text(encoding="utf-8")) == {}

        gate_res = await CitationGate(bib, verify_fn=lambda _p: report).run({})
        assert not gate_res.passed
        assert gate_res.details["verified"] == 0
        assert gate_res.details["verified_standard"] == 0

    @pytest.mark.asyncio
    async def test_standard_with_doi_404_must_stay_unverified(self) -> None:
        ref = Reference(
            key="fake_std",
            authors="住房和城乡建设部",
            title="混凝土结构设计规范 GB 50010-2010",
            year=2010,
            doi="10.9999/fabricated-std-doi",
            ref_type="standard",
        )

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            res = await cv_mod._verify_one(ref, client, "", "")

        assert res.status == "unverified"
        assert "404" in res.note
        assert res.key == "fake_std"

    @pytest.mark.asyncio
    async def test_citation_gate_ignores_legacy_untrusted_verified_standard(
        self, tmp_path: Path
    ) -> None:
        bib = tmp_path / "refs.bib"
        bib.write_text("@standard{gb1, title={GB 50010-2010}}", encoding="utf-8")
        bogus_report = cv_mod.VerificationReport(
            bib_path=str(bib),
            total=1,
            verified=1,
            results=[
                cv_mod.CitationResult(
                    key="gb1",
                    title="GB 50010-2010",
                    doi="",
                    year=2010,
                    authors="",
                    status="verified_standard",
                    confidence=0.95,
                    source="standard_whitelist",
                )
            ],
        )
        gate_res = await CitationGate(bib, verify_fn=lambda _p: bogus_report).run({})
        assert not gate_res.passed
        assert gate_res.details["verified"] == 0
        assert gate_res.details["verified_standard"] == 0

    @pytest.mark.asyncio
    async def test_empty_authors_passes_none_so_exact_doi_title_verifies(self) -> None:
        ref = Reference(
            key="no_author_ref",
            authors="   ",
            title="Deep Learning for Concrete Crack Detection",
            year=2024,
            doi="10.1000/exact2024",
        )

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "message": {
                        "title": ["Deep Learning for Concrete Crack Detection"],
                        "author": [{"given": "Alice", "family": "Smith"}],
                        "issued": {"date-parts": [[2024]]},
                    }
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            res = await cv_mod._verify_one(ref, client, "", "")

        assert res.status == "verified"
        assert res.confidence >= 0.80

    @pytest.mark.asyncio
    async def test_fix_bibtex_preserves_verbatim_doi_url_and_handles_duplicate_keys(
        self, tmp_path: Path
    ) -> None:
        bib = tmp_path / "dup.bib"
        bib.write_text(
            "@article{dup2024,\n"
            "  author = {Smith, Alice},\n"
            "  title = {Paper Alpha},\n"
            "  year = {2024}\n"
            "}\n"
            "@article{dup2024,\n"
            "  author = {Jones, Bob},\n"
            "  title = {Paper Beta},\n"
            "  year = {2024}\n"
            "}\n",
            encoding="utf-8",
        )
        mock_report = cv_mod.VerificationReport(
            bib_path=str(bib),
            total=2,
            verified=2,
            results=[
                cv_mod.CitationResult(
                    key="dup2024",
                    title="Paper Alpha",
                    doi="",
                    year=2024,
                    authors="Smith, Alice",
                    status="verified",
                    confidence=0.96,
                    matched_doi="10.1000/alpha_1#2%3",
                    matched_journal="Journal Alpha & Co",
                ),
                cv_mod.CitationResult(
                    key="dup2024",
                    title="Paper Beta",
                    doi="",
                    year=2024,
                    authors="Jones, Bob",
                    status="verified",
                    confidence=0.95,
                    matched_doi="10.1000/beta_2",
                    matched_journal="Journal Beta",
                ),
            ],
        )
        with patch(
            "research_assistant.tools.citation_verify.verify_bibtex_file",
            new=AsyncMock(return_value=mock_report),
        ):
            out = await cv_mod.fix_bibtex(str(bib), dry_run=False, sandbox=str(tmp_path))

        assert "BibTeX Updated (2 entry/entries)" in out
        updated = bib.read_text(encoding="utf-8")
        assert "doi = {10.1000/alpha_1#2%3}" in updated
        assert "doi = {10.1000/beta_2}" in updated
        assert r"journal = {Journal Alpha \& Co}" in updated
        assert "journal = {Journal Beta}" in updated


# ---------------------------------------------------------------------------
# 3. P0 + P1: claim_grounding_gate.py
# ---------------------------------------------------------------------------


class TestClaimGroundingAudit:
    @pytest.mark.asyncio
    async def test_apa_ref_line_preserved_and_non_citation_paren_is_warning_only(
        self, tmp_path: Path
    ) -> None:
        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{smith2024,\n"
            "  author = {Smith, Alice},\n"
            "  title = {Bridge Modal Identification},\n"
            "  year = {2024},\n"
            "  abstract = {Ambient vibration captures modal damping reliably.}\n"
            "}\n",
            encoding="utf-8",
        )
        doc = tmp_path / "paper.md"
        doc.write_text(
            "# Introduction\n"
            "Ambient vibration captures modal damping reliably [smith2024].\n"
            "Policy reforms accelerated infrastructure upgrades (China, 2023).\n"
            "Adaptive Kalman filtering reduces estimation drift (Müller & Lee, 2022).\n"
            "# References\n"
            "Müller, K., & Lee, J. (2022). Adaptive Kalman filtering reduces estimation drift in bridges.\n",
            encoding="utf-8",
        )
        res = await ClaimGroundingGate(doc, bib).run({})
        assert res.passed, res.failures
        assert res.details["counts"]["undefined_key"] == 0
        assert res.details["counts"]["supported"] == 2
        assert "China (2023)" in res.details.get("unmatched_author_year", [])

    @pytest.mark.asyncio
    async def test_explicit_undefined_latex_and_pandoc_keys_still_block(
        self, tmp_path: Path
    ) -> None:
        bib = tmp_path / "refs.bib"
        bib.write_text("@article{ok2024, author={A}, title={T}, year={2024}}\n", encoding="utf-8")
        doc = tmp_path / "bad.md"
        doc.write_text(
            "Claim one \\cite{bad_latex_key} and claim two [@bad_pandoc_key].\n",
            encoding="utf-8",
        )
        res = await ClaimGroundingGate(doc, bib).run({})
        assert not res.passed
        assert res.details["counts"]["undefined_key"] == 2

    @pytest.mark.asyncio
    async def test_mixed_style_numbered_cite_without_numbered_refs_is_flagged(
        self, tmp_path: Path
    ) -> None:
        bib = tmp_path / "refs.bib"
        bib.write_text(
            "@article{smith2024,\n"
            "  author = {Smith, Alice},\n"
            "  title = {Concrete Crack Detection},\n"
            "  year = {2024}\n"
            "}\n",
            encoding="utf-8",
        )
        doc = tmp_path / "mixed.docx"
        d = Document()
        d.add_heading("Introduction", level=1)
        d.add_paragraph("Concrete crack detection improves inspection [smith2024].")
        d.add_paragraph("Legacy baseline was also compared [1].")
        d.save(str(doc))

        res = await ClaimGroundingGate(doc, bib).run({})
        assert "[1]" in res.details.get("unmatched_numbered", [])
        assert any("UNRESOLVED_NUMBERED" in w for w in res.details.get("warnings", []))

    def test_categorized_numeric_contradiction_not_masked_by_shared_integer(self) -> None:
        st, _, reason = _heuristic_classify(
            "With N=500 bridges, the model achieved 95% crack detection accuracy.",
            "With N=500 bridges, the model achieved 78% crack detection accuracy.",
        )
        assert st == "mismatched"
        assert "Numeric contradiction" in reason

        st_dec, _, reason_dec = _heuristic_classify(
            "Using 3 layers, the regressor achieved 0.92 R2 on bridge strain.",
            "Using 3 layers, the regressor achieved 0.45 R2 on bridge strain.",
        )
        assert st_dec == "mismatched"
        assert "Numeric contradiction" in reason_dec

        st_p, _, reason_p = _heuristic_classify(
            "Using 3 trials, the difference was significant (p < 0.01).",
            "Using 3 trials, the difference was not significant (p = 0.25).",
        )
        assert st_p == "mismatched"

        st_ok, _, _ = _heuristic_classify(
            "The 3-layer model achieved 95% accuracy on bridge cracks.",
            "Evaluated on 500 samples, the model achieved 95% accuracy on bridge cracks.",
        )
        assert st_ok == "supported"


# ---------------------------------------------------------------------------
# 4. P0: web/chat_mentions.py loose matching & DOI regex
# ---------------------------------------------------------------------------


def test_chat_mentions_rejects_generic_stems_and_strips_doi_punct(tmp_path: Path) -> None:
    store = SourceStore(tmp_path / "sources.db")
    generic_md = tmp_path / "2021.md"
    generic_md.write_text(
        "Unrelated internal laboratory log from 2021.\n"
        "DOI: **10.1000/real-paper.2024**.\n",
        encoding="utf-8",
    )
    store.ingest_file(generic_md)

    refs_dir = tmp_path / "references"
    refs_dir.mkdir(parents=True, exist_ok=True)
    (refs_dir / "project_library.bib").write_text(
        "@article{unrelated2021,\n"
        "  title={A Comprehensive Review of 2021 Quantum Materials},\n"
        "  author={Doe, Jane},\n"
        "  year={2021},\n"
        "  doi={10.9999/wrong-bib-doi}\n"
        "}\n",
        encoding="utf-8",
    )

    ctx = cm_mod._resolve_mention_context(
        "Inspect @[source:2021.md]",
        cwd=tmp_path,
        source_store=store,
        platform_store=None,
        project_id="",
    )
    assert "A Comprehensive Review of 2021 Quantum Materials" not in ctx
    assert "10.9999/wrong-bib-doi" not in ctx
    assert "unrelated2021" not in ctx
    assert "- DOI: 10.1000/real-paper.2024\n" in ctx


# ---------------------------------------------------------------------------
# 5. P1: pipeline/gates_runner.py BibTeX deduplication
# ---------------------------------------------------------------------------


def test_gates_runner_dedup_bib_merging() -> None:
    sec1 = (
        "@article{smith2024,\n  title={Paper A},\n  year={2024}\n}\n\n"
        "@article{jones2023,\n  title={Paper B},\n  year={2023}\n}\n"
    )
    proj = (
        "@article{Smith2024,\n  title={Duplicate Case},\n  year={2024}\n}\n\n"
        "@article{wang2025,\n  title={Paper C},\n  year={2025}\n}\n"
    )
    merged = gr_mod._merge_bib_texts_dedup([sec1, proj])
    assert merged.lower().count("smith2024") == 1
    assert "jones2023" in merged
    assert "wang2025" in merged

    appended = gr_mod._append_missing_bib_entries(sec1, proj)
    assert appended.lower().count("smith2024") == 1
    assert "Duplicate Case" not in appended
    assert "wang2025" in appended


# ---------------------------------------------------------------------------
# 6. P1: gates/figure_gate.py SVG validation & inspect_fn
# ---------------------------------------------------------------------------


class TestFigureGateSvgAudit:
    @pytest.mark.asyncio
    async def test_blank_and_undersized_and_missing_dim_svg_fail(self, tmp_path: Path) -> None:
        figs = tmp_path / "figures"
        figs.mkdir()
        (figs / "blank.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="150"></svg>',
            encoding="utf-8",
        )
        (figs / "tiny.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40"><rect width="40" height="40"/></svg>',
            encoding="utf-8",
        )
        (figs / "nodims.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg"><circle cx="10" cy="10" r="5"/></svg>',
            encoding="utf-8",
        )

        res = await FigureGate(figs, expected_figures=["blank.svg", "tiny.svg", "nodims.svg"]).run({})
        assert not res.passed
        joined = "\n".join(res.failures)
        assert "blank SVG" in joined
        assert "below minimum" in joined
        assert "unable to read SVG dimensions" in joined

    @pytest.mark.asyncio
    async def test_valid_svg_runs_inspect_fn_and_can_reject(self, tmp_path: Path) -> None:
        figs = tmp_path / "figures"
        figs.mkdir()
        (figs / "chart.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="240" height="140">'
            '<rect width="240" height="140" fill="white"/>'
            '<line x1="10" y1="10" x2="200" y2="120" stroke="black"/>'
            "</svg>",
            encoding="utf-8",
        )
        seen: list[str] = []

        def reject_fn(path: Path) -> dict[str, object]:
            seen.append(path.name)
            return {"ok": False, "issues": ["missing axis unit"]}

        res = await FigureGate(figs, expected_figures=["chart.svg"], inspect_fn=reject_fn).run({})
        assert not res.passed
        assert len(seen) == 1
        assert res.details["inspected"] == ["chart.svg"]
        assert any("missing axis unit" in f for f in res.failures)


# ---------------------------------------------------------------------------
# 7. P1: extract_metadata.py & plot_data.py
# ---------------------------------------------------------------------------


def test_extract_metadata_arxiv_journal_pmcid_and_url() -> None:
    mod = _load_skill_module("skill_extract_metadata", EXTRACT_META_SKILL)
    ext = mod.MetadataExtractor()

    arxiv_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
      <entry>
        <title>Graph Neural Networks for Bridges</title>
        <published>2024-01-10T00:00:00Z</published>
        <summary>Abstract text.</summary>
        <author><name>Alice Smith</name></author>
        <arxiv:doi>10.1016/j.engstruct.2024.01</arxiv:doi>
        <arxiv:journal_ref>Engineering Structures, 2024</arxiv:journal_ref>
      </entry>
    </feed>"""

    html_page = (
        "<html><head>"
        '<meta name="citation_title" content="Bridge Deck Monitoring"/>'
        '<meta name="citation_author" content="Wei Zhang"/>'
        '<meta name="citation_publication_date" content="2023/05/01"/>'
        '<meta name="citation_journal_title" content="Sensors"/>'
        "</head><body>Paper</body></html>"
    )

    def fake_get(url: str, params=None, timeout=15):
        if "export.arxiv.org" in url:
            return SimpleNamespace(status_code=200, content=arxiv_xml)
        if "crossref.org" in url:
            return SimpleNamespace(status_code=404, json=lambda: {})
        if "idconv" in url:
            return SimpleNamespace(
                status_code=200,
                json=lambda: {"records": [{"pmcid": "PMC1234567", "pmid": "99887766"}]},
            )
        if "efetch.fcgi" in url:
            pmid_xml = (
                b"<PubmedArticleSet><PubmedArticle><MedlineCitation><Article>"
                b"<Journal><JournalIssue><Volume>10</Volume><Issue>2</Issue>"
                b"<PubDate><Year>2023</Year></PubDate></JournalIssue>"
                b"<Title>Nature Methods</Title></Journal>"
                b"<ArticleTitle>PMC Linked Paper</ArticleTitle>"
                b"<AuthorList><Author><LastName>Doe</LastName><ForeName>Jane</ForeName></Author></AuthorList>"
                b"<Pagination><MedlinePgn>12-20</MedlinePgn></Pagination>"
                b"</Article></MedlineCitation>"
                b"<PubmedData><ArticleIdList><ArticleId IdType='doi'>10.1038/nmeth.1</ArticleId>"
                b"</ArticleIdList></PubmedData></PubmedArticle></PubmedArticleSet>"
            )
            return SimpleNamespace(status_code=200, content=pmid_xml)
        if "example.org/paper" in url:
            return SimpleNamespace(status_code=200, text=html_page)
        return SimpleNamespace(status_code=404, text="", content=b"")

    ext.session.get = fake_get  # type: ignore[method-assign]

    bib_arxiv = ext.extract("2401.00001")
    assert bib_arxiv is not None
    assert "@article{" in bib_arxiv
    assert "journal = {Engineering Structures, 2024}" in bib_arxiv

    bib_pmc = ext.extract("PMC1234567")
    assert bib_pmc is not None
    assert "PMC Linked Paper" in bib_pmc
    assert "Nature Methods" in bib_pmc

    bib_url = ext.extract("https://example.org/paper")
    assert bib_url is not None
    assert "Bridge Deck Monitoring" in bib_url
    assert "journal = {Sensors}" in bib_url


def test_plot_data_boxplot_and_constant_histogram_kde() -> None:
    mod = _load_skill_module("skill_plot_data", PLOT_DATA_SKILL)

    df_box = pd.DataFrame({"grp": ["A", "A", "B", "B"], "val": [1.0, 2.0, 3.0, 4.0]})
    fig1, ax1 = plt.subplots()
    try:
        mod.plot_box(ax1, df_box, argparse.Namespace(x="grp", y="val"))
    finally:
        plt.close(fig1)

    df_const = pd.DataFrame({"val": [5.0, 5.0, 5.0, 5.0], "grp": ["g1", "g1", "g2", "g2"]})
    fig2, ax2 = plt.subplots()
    try:
        mod.plot_histogram(ax2, df_const, argparse.Namespace(x="val", group=None))
        mod.plot_histogram(ax2, df_const, argparse.Namespace(x="val", group="grp"))
    finally:
        plt.close(fig2)
