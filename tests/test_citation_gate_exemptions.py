"""W2 regression tests: CitationGate exemption transparency and caps (P0-2 / P2-12)."""

from __future__ import annotations

from pathlib import Path

import pytest

from research_assistant.gates.citation_gate import CitationGate
from research_assistant.tools import citation_verify as cv_mod


def _result(
    key: str,
    status: str = "verified",
    source: str = "crossref_doi",
    confidence: float = 0.95,
    *,
    title: str | None = None,
    year: int = 2023,
    authors: str = "Alice Smith",
) -> cv_mod.CitationResult:
    return cv_mod.CitationResult(
        key=key,
        title=title or f"Title for {key}",
        doi="10.1000/test" if status == "verified" else "",
        year=year,
        authors=authors,
        status=status,
        confidence=confidence,
        source=source,
    )


def _report(results: list[cv_mod.CitationResult]) -> cv_mod.VerificationReport:
    verified = sum(1 for r in results if r.status == "verified")
    uncertain = sum(1 for r in results if r.status == "uncertain")
    unverified = sum(1 for r in results if r.status == "unverified")
    return cv_mod.VerificationReport(
        bib_path="refs.bib",
        total=len(results),
        verified=verified,
        uncertain=uncertain,
        unverified=unverified,
        results=results,
    )


@pytest.mark.asyncio
async def test_one_verified_nine_cjk_does_not_pass_and_reports_raw_rate(tmp_path: Path):
    bib = tmp_path / "refs.bib"
    bib.write_text("@article{k1, title={t}}", encoding="utf-8")

    results = [_result("v1")] + [
        _result(
            f"zh{i}",
            status="uncertain",
            source="cjk_no_doi_unindexed",
            confidence=0.58,
            title=f"中文核心期刊论文 {i}",
            year=2020 + i,
            authors=f"作者{i}",
        )
        for i in range(9)
    ]
    report = _report(results)
    assert report.verification_rate == pytest.approx(0.1)

    res = await CitationGate(bib, min_pass_rate=0.90, verify_fn=lambda _p: report).run({})

    assert res.passed is False
    assert res.details["verification_rate"] == 0.1
    assert res.details["exemption_adjusted_rate"] == 0.1
    assert res.details["cjk_no_doi_exempted"] == 0
    assert res.details["exempted_entries"] == []
    assert res.details["exemption_cap_exceeded"] is True
    assert any("exemption cap" in f for f in res.failures)
    assert any("verification rate" in f and "below required" in f for f in res.failures)


@pytest.mark.asyncio
async def test_cjk_exemptions_within_cap_are_listed_with_metadata(tmp_path: Path):
    bib = tmp_path / "refs.bib"
    bib.write_text("@article{k1, title={t}}", encoding="utf-8")

    results = [_result(f"v{i}") for i in range(8)] + [
        _result(
            "zh1",
            status="uncertain",
            source="cjk_no_doi_unindexed",
            confidence=0.58,
            title="中文论文一",
            year=2023,
            authors="张三",
        ),
        _result(
            "std1",
            status="uncertain",
            source="standard_pattern_unverified",
            confidence=0.6,
            title="GB/T 50010-2010",
            year=2010,
            authors="住建部",
        ),
    ]
    report = _report(results)

    res = await CitationGate(bib, min_pass_rate=0.90, verify_fn=lambda _p: report).run({})

    assert res.passed is True, res.failures
    assert res.details["verification_rate"] == 0.8
    assert res.details["exemption_adjusted_rate"] == 1.0
    assert res.details["cjk_no_doi_exempted"] == 1
    assert res.details["standard_pattern_exempted"] == 1
    exempted = res.details["exempted_entries"]
    assert [e["key"] for e in exempted] == ["zh1", "std1"]
    zh = exempted[0]
    assert zh["title"] == "中文论文一"
    assert zh["year"] == 2023
    assert zh["authors"] == "张三"
    assert zh["source"] == "cjk_no_doi_unindexed"
    assert zh["status"] == "uncertain"
    assert res.details["entries"][8]["exempted"] is True
    assert res.details["entries"][0]["exempted"] is False


@pytest.mark.asyncio
async def test_exemption_cap_is_configurable(tmp_path: Path):
    bib = tmp_path / "refs.bib"
    bib.write_text("@article{k1, title={t}}", encoding="utf-8")

    results = [_result("v1")] + [
        _result(
            f"zh{i}",
            status="uncertain",
            source="cjk_no_doi_unindexed",
            confidence=0.58,
        )
        for i in range(9)
    ]
    report = _report(results)

    # 90% exemption ratio: rejected under the default 75% cap ...
    default_gate = CitationGate(bib, verify_fn=lambda _p: report)
    default_res = await default_gate.run({})
    assert default_res.passed is False

    # ... but allowed when explicitly configured with a 90% cap.
    relaxed = CitationGate(
        bib, verify_fn=lambda _p: report, max_exemption_ratio=0.90
    )
    relaxed_res = await relaxed.run({})
    assert relaxed_res.passed is True, relaxed_res.failures
    assert relaxed_res.details["verification_rate"] == 0.1
    assert relaxed_res.details["exemption_adjusted_rate"] == 1.0
    assert relaxed_res.details["cjk_no_doi_exempted"] == 9
    assert len(relaxed_res.details["exempted_entries"]) == 9

    alias = CitationGate(
        bib,
        verify_fn=lambda _p: report,
        max_cjk_standard_exemption_ratio=0.90,
    )
    assert (await alias.run({})).passed is True


@pytest.mark.asyncio
async def test_non_doi_carrier_cap_semantics_preserved(tmp_path: Path):
    bib = tmp_path / "refs.bib"
    bib.write_text("@article{k1, title={t}}", encoding="utf-8")

    within = _report([
        _result("v1"),
        _result("v2"),
        _result("v3"),
        _result("c1", status="uncertain", source="non_doi_carrier_unindexed", confidence=0.58),
    ])
    res_within = await CitationGate(bib, verify_fn=lambda _p: within).run({})
    assert res_within.passed is True
    assert res_within.details["non_doi_carrier_exempted"] == 1
    assert res_within.details["verification_rate"] == 0.75
    assert res_within.details["exemption_adjusted_rate"] == 1.0

    exceeding = _report([
        _result("v1"),
        _result("v2"),
        _result("c1", status="uncertain", source="non_doi_carrier_unindexed", confidence=0.58),
        _result("c2", status="uncertain", source="non_doi_carrier_unindexed", confidence=0.58),
    ])
    res_exceed = await CitationGate(bib, verify_fn=lambda _p: exceeding).run({})
    assert res_exceed.passed is False
    assert res_exceed.details["non_doi_carrier_exempted"] == 0
    assert res_exceed.details["verification_rate"] == 0.5
    assert any("exemption cap" in f for f in res_exceed.failures)


@pytest.mark.asyncio
async def test_report_output_contains_rates_and_exempted_entries(tmp_path: Path):
    bib = tmp_path / "refs.bib"
    bib.write_text("@article{k1, title={t}}", encoding="utf-8")
    out = tmp_path / "sources" / "CITATION_VERIFICATION.md"

    results = [_result(f"v{i}") for i in range(8)] + [
        _result(
            "zh1",
            status="uncertain",
            source="cjk_no_doi_unindexed",
            confidence=0.58,
            title="中文论文一",
            year=2023,
            authors="张三",
        ),
        _result(
            "zh2",
            status="uncertain",
            source="cjk_no_doi_unindexed",
            confidence=0.58,
            title="中文论文二",
            year=2024,
            authors="李四",
        ),
    ]
    report = _report(results)
    res = await CitationGate(
        bib, verify_fn=lambda _p: report, report_output=out
    ).run({})
    assert res.passed is True, res.failures

    md = out.read_text(encoding="utf-8")
    assert "Verification rate (verified / total)" in md
    assert "**80%**" in md
    assert "Exemption-adjusted pass rate" in md
    assert "**100%**" in md
    assert "not a verification rate" in md
    assert "## Exempted Entries" in md
    assert "zh1" in md and "2023" in md and "张三" in md
    assert "cjk_no_doi_unindexed" in md


def test_verification_report_json_renames_pass_rate():
    report = cv_mod.VerificationReport(
        bib_path="refs.bib", total=4, verified=1, uncertain=2, unverified=1
    )
    d = report.to_dict()
    assert d["verification_rate"] == 0.25
    assert d["pass_rate_including_uncertain"] == 0.75
    assert "pass_rate" not in d
    assert report.pass_rate_including_uncertain == 0.75
    # Legacy property remains as an alias for in-process callers.
    assert report.pass_rate == 0.75

    md = cv_mod._format_report(report)
    assert "Verification rate (verified / total)" in md
    assert "not a verification rate" in md
