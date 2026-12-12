"""Citation gate — fabricated references must block finalization."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .base import Gate, GateResult


class CitationGate(Gate):
    """Verify every BibTeX entry is a real publication.

    Blocking conditions:
      - any ``unverified`` citation, or
      - verification rate (verified/total) below *min_pass_rate*.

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
    ) -> None:
        self.bib_path = Path(bib_path)
        self.min_pass_rate = min_pass_rate
        self.report_output = report_output
        self._verify_fn = verify_fn

    async def run(self, context: dict[str, Any]) -> GateResult:
        if not self.bib_path.exists():
            return self._result(False, [f"references.bib not found: {self.bib_path}"])

        if self._verify_fn is not None:
            outcome = self._verify_fn(self.bib_path)
            report = await outcome if hasattr(outcome, "__await__") else outcome
        else:
            from ..tools.citation_verify import verify_bibtex_file
            try:
                report = await verify_bibtex_file(self.bib_path)
            except (FileNotFoundError, ValueError) as e:
                return self._result(False, [str(e)])

        failures: list[str] = []
        retracted_count = 0
        for r in report.results:
            if getattr(r, "retracted", False):
                retracted_count += 1
                failures.append(
                    f"RETRACTED [{r.key}] {r.title[:80]!r} — paper has been retracted"
                )
            elif r.status == "unverified":
                failures.append(
                    f"UNVERIFIED [{r.key}] {r.title[:80]!r} — replace with a real paper"
                )

        passed = (
            report.unverified == 0
            and retracted_count == 0
            and report.verification_rate >= self.min_pass_rate
        )
        if report.unverified == 0 and retracted_count == 0 and report.verification_rate < self.min_pass_rate:
            failures.append(
                f"verification rate {report.verification_rate:.0%} below required "
                f"{self.min_pass_rate:.0%}"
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
            "verified": report.verified,
            "uncertain": report.uncertain,
            "unverified": report.unverified,
            "retracted": retracted_count,
            "preprint_upgrades": preprint_upgrade_count,
            "verification_rate": round(report.verification_rate, 4),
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
