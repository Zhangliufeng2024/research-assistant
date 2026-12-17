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
_EXEMPTION_SOURCES: frozenset[str] = frozenset({
    "standard_pattern_unverified",
    "cjk_no_doi_unindexed",
    "non_doi_carrier_unindexed",
})


def _is_truly_verified(result: Any) -> bool:
    """Return True only when *result* represents an actually verified citation."""
    status = str(getattr(result, "status", "") or "")
    if status == "verified_standard":
        source = str(getattr(result, "source", "") or "")
        return source not in _UNTRUSTED_STANDARD_SOURCES
    return status in _VERIFIED_STATUSES


def _report_pass_rate(report: Any) -> float:
    """Return the (verified + uncertain) / total ratio, tolerating stub reports."""
    value = getattr(report, "pass_rate", None)
    if isinstance(value, (int, float)):
        return float(value)
    total = int(getattr(report, "total", 0) or 0)
    if not total:
        return 0.0
    verified = int(getattr(report, "verified", 0) or 0)
    uncertain = int(getattr(report, "uncertain", 0) or 0)
    return (verified + uncertain) / total


class CitationGate(Gate):
    """Verify every BibTeX entry is a real publication.

    Blocking conditions:
      - any ``unverified`` citation,
      - any ``network_error`` citation (verification sources unavailable),
      - any retracted citation,
      - Chinese/standard-pattern exemptions above ``max_exemption_ratio``, or
      - exemption-adjusted verification rate below *min_pass_rate*.

    ``verified_standard`` (engineering standards ``[S]``) and
    ``verified_local_source`` (entries matched in workspace ``SourceStore``)
    count as verified citations.

    ``uncertain`` entries sourced from ``standard_pattern_unverified``,
    ``cjk_no_doi_unindexed`` and (within ``max_non_doi_carrier_ratio``)
    ``non_doi_carrier_unindexed`` may be exempted from the denominator, but the
    Chinese/standard exemptions are additionally capped by
    ``max_exemption_ratio`` so that a small verified core cannot silently
    whitewash a mostly unverified bibliography.

    Reported rates:
      - ``verification_rate`` is the raw ``verified / total`` ratio.
      - ``exemption_adjusted_rate`` is ``verified / (total - exempted)`` and is
        the value compared against *min_pass_rate*.
      - ``pass_rate_including_uncertain`` is ``(verified + uncertain) / total``
        for display only (legacy alias ``pass_rate`` kept for eval metrics).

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
        max_exemption_ratio: float = 0.75,
        max_cjk_standard_exemption_ratio: float | None = None,
    ) -> None:
        self.bib_path = Path(bib_path)
        self.min_pass_rate = min_pass_rate
        self.report_output = report_output
        self._verify_fn = verify_fn
        self.source_store = source_store
        self.max_non_doi_carrier_ratio = max_non_doi_carrier_ratio
        self.max_exemption_ratio = (
            max_cjk_standard_exemption_ratio
            if max_cjk_standard_exemption_ratio is not None
            else max_exemption_ratio
        )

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
        total = int(report.total or 0)
        raw_rate = (effective_verified / total) if total else float(report.verification_rate)

        # Chinese/standard-pattern exemptions are capped as a share of total.
        cjk_standard_count = pattern_std_count + cjk_no_doi_count
        cjk_standard_ratio = (cjk_standard_count / total) if total else 0.0
        cjk_standard_within_cap = (
            cjk_standard_count > 0
            and total > 0
            and cjk_standard_ratio <= self.max_exemption_ratio
        )
        exemption_cap_exceeded = (
            bool(report.results)
            and cjk_standard_count > 0
            and not cjk_standard_within_cap
        )

        # Non-DOI carrier exemptions keep their own 25% (configurable) cap.
        non_doi_carrier_within_cap = (
            non_doi_carrier_count > 0
            and total > 0
            and (non_doi_carrier_count / total) <= self.max_non_doi_carrier_ratio
        )
        exemptable_count = (
            (cjk_standard_count if cjk_standard_within_cap else 0)
            + (non_doi_carrier_count if non_doi_carrier_within_cap else 0)
        )
        standard_pattern_exempted = 0
        cjk_no_doi_exempted = 0
        non_doi_carrier_exempted = 0
        effective_total = total
        if (
            report.results
            and exemptable_count > 0
            and verified_from_results > 0
            and (total - exemptable_count) > 0
        ):
            effective_total = total - exemptable_count
            if cjk_standard_within_cap:
                standard_pattern_exempted = pattern_std_count
                cjk_no_doi_exempted = cjk_no_doi_count
            if non_doi_carrier_within_cap:
                non_doi_carrier_exempted = non_doi_carrier_count
        exemption_adjusted_rate = (
            (effective_verified / effective_total) if effective_total else float(report.verification_rate)
        )

        passed = (
            report.unverified == 0
            and network_error_count == 0
            and retracted_count == 0
            and not exemption_cap_exceeded
            and exemption_adjusted_rate >= self.min_pass_rate
        )
        if (
            report.unverified == 0
            and network_error_count == 0
            and retracted_count == 0
        ):
            if exemption_cap_exceeded:
                failures.append(
                    f"Chinese/standard exemption ratio {cjk_standard_ratio:.0%} "
                    f"({cjk_standard_count}/{total}) exceeds the "
                    f"{self.max_exemption_ratio:.0%} exemption cap; verify these "
                    "references via SourceStore (import PDFs/standard texts) or add "
                    "verifiable DOI references"
                )
            if exemption_adjusted_rate < self.min_pass_rate:
                failures.append(
                    f"verification rate {raw_rate:.0%} (exemption-adjusted "
                    f"{exemption_adjusted_rate:.0%}) below required "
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
                        f"Non-DOI carrier entries ({non_doi_carrier_count}/{total}) exceed "
                        f"the {self.max_non_doi_carrier_ratio:.0%} exemption cap; verify via "
                        "Open Library ISBN / arXiv eprint / SourceStore or add verifiable DOI references."
                    )

        entries: list[dict[str, Any]] = []
        exempted_entries: list[dict[str, Any]] = []
        preprint_upgrade_count = 0
        for r in report.results:
            pub_doi = getattr(r, "published_version_doi", None)
            upgrade_note = getattr(r, "preprint_upgrade_note", "") or ""
            if pub_doi:
                preprint_upgrade_count += 1
            status = getattr(r, "status", "")
            source = str(getattr(r, "source", "") or "")
            is_exempted = bool(
                status == "uncertain"
                and (
                    (source == "standard_pattern_unverified" and standard_pattern_exempted > 0)
                    or (source == "cjk_no_doi_unindexed" and cjk_no_doi_exempted > 0)
                    or (source == "non_doi_carrier_unindexed" and non_doi_carrier_exempted > 0)
                )
            )
            entries.append({
                "key": r.key,
                "title": r.title,
                "year": r.year,
                "authors": getattr(r, "authors", "") or "",
                "source": source,
                "doi": r.doi or getattr(r, "matched_doi", None) or "",
                "status": r.status,
                "confidence": r.confidence,
                "retracted": bool(getattr(r, "retracted", False)),
                "network_error": bool(getattr(r, "network_error", False) or r.status == "network_error"),
                "exempted": is_exempted,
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
            if is_exempted:
                exempted_entries.append({
                    "key": r.key,
                    "title": getattr(r, "title", "") or "",
                    "year": getattr(r, "year", ""),
                    "authors": getattr(r, "authors", "") or "",
                    "source": source,
                    "status": status,
                })

        exempted_total = (
            standard_pattern_exempted + cjk_no_doi_exempted + non_doi_carrier_exempted
        )
        legacy_pass_rate = round(_report_pass_rate(report), 4)
        details = {
            "total": report.total,
            "verified": effective_verified,
            "verified_standard": std_count,
            "verified_local_source": local_count,
            "standard_pattern_exempted": standard_pattern_exempted,
            "cjk_no_doi_exempted": cjk_no_doi_exempted,
            "non_doi_carrier_exempted": non_doi_carrier_exempted,
            "exempted_total": exempted_total,
            "exempted_entries": exempted_entries,
            "exemption_ratio": round(exempted_total / total, 4) if total else 0.0,
            "cjk_standard_exemption_ratio": round(cjk_standard_ratio, 4),
            "max_exemption_ratio": self.max_exemption_ratio,
            "max_non_doi_carrier_ratio": self.max_non_doi_carrier_ratio,
            "exemption_cap_exceeded": exemption_cap_exceeded,
            "uncertain": report.uncertain,
            "unverified": report.unverified,
            "network_errors": network_error_count,
            "retracted": retracted_count,
            "preprint_upgrades": preprint_upgrade_count,
            "verification_rate": round(raw_rate, 4),
            "exemption_adjusted_rate": round(exemption_adjusted_rate, 4),
            "pass_rate": legacy_pass_rate,
            "pass_rate_including_uncertain": legacy_pass_rate,
            "min_pass_rate": self.min_pass_rate,
            "entries": entries,
        }

        if self.report_output:
            try:
                from ..tools.citation_verify import _format_report
                out = Path(self.report_output)
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(
                    _format_report(report, gate_summary=details), encoding="utf-8"
                )
                details["report_saved_to"] = str(out)
            except OSError:
                pass  # 尽力而为：报告落盘失败不影响门禁判定结果本身

        return self._result(passed, failures or None, details)
