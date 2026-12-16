"""Citation gate — fabricated references must block finalization."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .base import Gate, GateResult

_VERIFIED_STATUSES: frozenset[str] = frozenset({
    "verified",
    "verified_standard",
    "verified_local_source",
})
_UNTRUSTED_STANDARD_SOURCES: frozenset[str] = frozenset({
    "",
    "standard_whitelist",
    "standard_pattern_unverified",
})


def _is_truly_verified(result: Any) -> bool:
    """Return True only when *result* represents an actually verified citation."""
    status = str(getattr(result, "status", "") or "")
    if status == "verified_standard":
        source = str(getattr(result, "source", "") or "")
        return source not in _UNTRUSTED_STANDARD_SOURCES
    return status in _VERIFIED_STATUSES


class CitationGate(Gate):
    """Verify every BibTeX entry is a real publication.

    Blocking conditions:
      - any ``unverified`` citation,
      - any ``network_error`` citation (verification sources unavailable), or
      - verification rate (verified/total) below *min_pass_rate*.

    ``verified_standard`` (engineering standards ``[S]``) and
    ``verified_local_source`` (entries matched in workspace ``SourceStore``)
    count as verified citations.

    ``pass_rate`` counts ``uncertain`` as passing and is reported for display
    only; the threshold is applied to ``verification_rate`` so that
    ``min_pass_rate`` can actually bind (with ``unverified == 0`` the
    pass rate is always 1.0, which made the old check a no-op).

    The underlying network verification can be stubbed in tests by passing
    ``verify_fn``; production uses
    :func:`research_assistant.tools.citation_verify.verify_bibtex_file`.
    """

    name = "citations"

    def __init__(
        self,
        bib_path: str | Path,
        min_pass_rate: float = 0.90,
        report_output: str | Path | None = None,
        verify_fn=None,
        *,
        source_store: Any | None = None,
        max_non_doi_carrier_ratio: float = 0.25,
    ) -> None:
        self.bib_path = Path(bib_path)
        self.min_pass_rate = min_pass_rate
        self.report_output = report_output
        self._verify_fn = verify_fn
        self.source_store = source_store
        self.max_non_doi_carrier_ratio = max_non_doi_carrier_ratio

    async def run(self, context: dict[str, Any]) -> GateResult:
        if not self.bib_path.exists():
            return self._result(False, [f"references.bib not found: {self.bib_path}"])

        source_store = context.get("source_store", self.source_store)
        if self._verify_fn is not None:
            outcome = self._verify_fn(self.bib_path)
            report = await outcome if hasattr(outcome, "__await__") else outcome
        else:
            from ..tools.citation_verify import verify_bibtex_file
            try:
                if source_store is not None:
                    report = await verify_bibtex_file(self.bib_path, source_store=source_store)
                else:
                    report = await verify_bibtex_file(self.bib_path)
            except (FileNotFoundError, ValueError) as e:
                return self._result(False, [str(e)])

        failures: list[str] = []
        retracted_count = 0
        network_error_count = 0
        std_count = 0
        local_count = 0
        pattern_std_count = 0
        cjk_no_doi_count = 0
        non_doi_carrier_count = 0
        verified_from_results = 0
        for r in report.results:
            if _is_truly_verified(r):
                verified_from_results += 1
                if r.status == "verified_standard":
                    std_count += 1
                elif r.status == "verified_local_source":
                    local_count += 1
            elif getattr(r, "status", "") == "uncertain":
                src = getattr(r, "source", "")
                if src == "standard_pattern_unverified":
                    pattern_std_count += 1
                elif src == "cjk_no_doi_unindexed":
                    cjk_no_doi_count += 1
                elif src == "non_doi_carrier_unindexed":
                    non_doi_carrier_count += 1

            if getattr(r, "retracted", False):
                retracted_count += 1
                failures.append(
                    f"RETRACTED [{r.key}] {r.title[:80]!r} — paper has been retracted"
                )
            elif r.status == "network_error" or getattr(r, "network_error", False):
                network_error_count += 1
                failures.append(
                    f"NETWORK_ERROR [{r.key}] {r.title[:80]!r} — external verification sources unavailable or timed out"
                )
            elif r.status == "unverified":
                failures.append(
                    f"UNVERIFIED [{r.key}] {r.title[:80]!r} — replace with a real paper"
                )

        if not report.results:
            network_error_count = int(getattr(report, "network_errors", 0) or 0)
        effective_verified = verified_from_results if report.results else report.verified
        effective_total = report.total
        non_doi_carrier_within_cap = (
            non_doi_carrier_count > 0
            and report.total > 0
            and (non_doi_carrier_count / report.total) <= self.max_non_doi_carrier_ratio
        )
        exemptable_count = (
            pattern_std_count
            + cjk_no_doi_count
            + (non_doi_carrier_count if non_doi_carrier_within_cap else 0)
        )
        standard_pattern_exempted = 0
        cjk_no_doi_exempted = 0
        non_doi_carrier_exempted = 0
        if (
            report.results
            and exemptable_count > 0
            and verified_from_results > 0
            and (report.total - exemptable_count) > 0
        ):
            effective_total = report.total - exemptable_count
            standard_pattern_exempted = pattern_std_count
            cjk_no_doi_exempted = cjk_no_doi_count
            if non_doi_carrier_within_cap:
                non_doi_carrier_exempted = non_doi_carrier_count
        effective_rate = (effective_verified / effective_total) if effective_total else report.verification_rate

        passed = (
            report.unverified == 0
            and network_error_count == 0
            and retracted_count == 0
            and effective_rate >= self.min_pass_rate
        )
        if (
            report.unverified == 0
            and network_error_count == 0
            and retracted_count == 0
            and effective_rate < self.min_pass_rate
        ):
            failures.append(
                f"verification rate {effective_rate:.0%} below required "
                f"{self.min_pass_rate:.0%}"
            )
            if verified_from_results == 0 and (exemptable_count > 0 or non_doi_carrier_count > 0):
                failures.append(
                    "All references are unverified Chinese/standard/non-DOI carrier entries; "
                    "import PDFs or standard texts into Project Sources (SourceStore) "
                    "for verified_local_source verification, or add verifiable academic references."
                )
            elif non_doi_carrier_count > 0 and not non_doi_carrier_within_cap:
                failures.append(
                    f"Non-DOI carrier entries ({non_doi_carrier_count}/{report.total}) exceed "
                    f"the {self.max_non_doi_carrier_ratio:.0%} exemption cap; verify via "
                    "Open Library ISBN / arXiv eprint / SourceStore or add verifiable DOI references."
                )

        entries: list[dict[str, Any]] = []
        preprint_upgrade_count = 0
        for r in report.results:
            pub_doi = getattr(r, "published_version_doi", None)
            upgrade_note = getattr(r, "preprint_upgrade_note", "") or ""
            if pub_doi:
                preprint_upgrade_count += 1
            entries.append({
                "key": r.key,
                "title": r.title,
                "year": r.year,
                "doi": r.doi or getattr(r, "matched_doi", None) or "",
                "status": r.status,
                "confidence": r.confidence,
                "retracted": bool(getattr(r, "retracted", False)),
                "network_error": bool(getattr(r, "network_error", False) or r.status == "network_error"),
                "preprint_upgrade": (
                    {
                        "published_version_doi": pub_doi,
                        "note": upgrade_note,
                    }
                    if pub_doi
                    else None
                ),
                "note": r.note,
            })

        details = {
            "total": report.total,
            "verified": effective_verified,
            "verified_standard": std_count,
            "verified_local_source": local_count,
            "standard_pattern_exempted": standard_pattern_exempted,
            "cjk_no_doi_exempted": cjk_no_doi_exempted,
            "non_doi_carrier_exempted": non_doi_carrier_exempted,
            "uncertain": report.uncertain,
            "unverified": report.unverified,
            "network_errors": network_error_count,
            "retracted": retracted_count,
            "preprint_upgrades": preprint_upgrade_count,
            "verification_rate": round(effective_rate, 4),
            "pass_rate": round(report.pass_rate, 4),
            "min_pass_rate": self.min_pass_rate,
            "entries": entries,
        }

        if self.report_output:
            try:
                from ..tools.citation_verify import _format_report
                out = Path(self.report_output)
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(_format_report(report), encoding="utf-8")
                details["report_saved_to"] = str(out)
            except OSError:
                pass  # 尽力而为：报告落盘失败不影响门禁判定结果本身

        return self._result(passed, failures or None, details)
