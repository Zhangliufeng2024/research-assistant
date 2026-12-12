"""Metrics for golden-task evaluation.

Computes objective indicators from a finished run's artifacts — no LLM
judgment involved, so numbers are reproducible:

    status, word_count, figures_count, citations_count,
    citation_pass_rate, claim_grounding_pass_rate,
    gates_passed, cost_usd, duration_seconds
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

_MD_HEADING_RE = re.compile(r"^\s*#{1,6}\s+(.+?)\s*#*\s*$", re.MULTILINE)
_ASCII_WORD_RE = re.compile(r"^[a-z0-9][a-z0-9\s\-/&]*[a-z0-9]$|^[a-z0-9]$")


def normalize_section_heading(text: str) -> str:
    """Normalize a section heading for case- and numbering-insensitive matching."""
    cleaned = re.sub(r"^#+\s*", "", (text or "").strip())
    cleaned = re.sub(r"^(?:\d+(?:\.\d+)*\.?|[IVXLCDM]+\.)\s+", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def extract_markdown_headings(text: str) -> list[str]:
    """Extract normalized Markdown ATX headings (``^#{1,6}\\s+...``) from *text*."""
    if not text:
        return []
    out: list[str] = []
    for match in _MD_HEADING_RE.finditer(text):
        norm = normalize_section_heading(match.group(1))
        if norm:
            out.append(norm)
    return out


def _heading_matches(expected_norm: str, heading_norm: str) -> bool:
    if not expected_norm:
        return True
    if expected_norm == heading_norm:
        return True
    if _ASCII_WORD_RE.match(expected_norm):
        return bool(
            re.search(
                rf"(?<![a-z0-9]){re.escape(expected_norm)}(?![a-z0-9])",
                heading_norm,
            )
        )
    return expected_norm in heading_norm


def _as_nonneg_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num < 0:
        return None
    return num


def load_gates_report(run_dir: Path) -> dict | None:
    p = Path(run_dir) / "gates_report.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def citation_metrics(run_dir: Path) -> dict[str, Any]:
    """Pull citation numbers from the gate report when present."""
    report = load_gates_report(Path(run_dir))
    out: dict[str, Any] = {
        "citations_count": 0,
        "citation_pass_rate": 0.0,
        "verification_rate": 0.0,
        "unverified": None,
    }
    if not report:
        return out
    for r in report.get("results", []):
        if r.get("name") == "citations":
            d = r.get("details", {})
            total = int(d.get("total") or 0)
            verified = int(d.get("verified") or 0)
            v_rate = d.get("verification_rate")
            out["citations_count"] = total
            out["citation_pass_rate"] = float(d.get("pass_rate") or 0.0)
            out["verification_rate"] = (
                float(v_rate) if v_rate is not None else (verified / total if total else 0.0)
            )
            out["unverified"] = int(d.get("unverified") or 0)
    return out


def claim_grounding_metrics(run_dir: Path) -> dict[str, Any]:
    """Pull optional claim-grounding pass rate from ``gates_report.json``."""
    report = load_gates_report(Path(run_dir))
    out: dict[str, Any] = {"claim_grounding_pass_rate": None}
    if not report:
        return out
    for r in report.get("results", []):
        if r.get("name") == "claim_grounding":
            d = r.get("details") or {}
            explicit_rate = _as_nonneg_float(d.get("pass_rate"))
            if explicit_rate is not None:
                out["claim_grounding_pass_rate"] = round(explicit_rate, 4)
                return out
            total = int(d.get("total_links") or 0)
            counts = d.get("counts") or {}
            if total > 0:
                failing = (
                    int(counts.get("mismatched") or 0)
                    + int(counts.get("retracted") or 0)
                    + int(counts.get("undefined_key") or 0)
                )
                grounded = max(0, total - failing)
                out["claim_grounding_pass_rate"] = round(grounded / total, 4)
            else:
                out["claim_grounding_pass_rate"] = 1.0 if r.get("passed") is True else 0.0
            return out
    return out


def _find_docx_artifact(run_dir: Path) -> Path | None:
    final_docx = run_dir / "final" / "manuscript.docx"
    if final_docx.exists():
        return final_docx
    final_dir = run_dir / "final"
    if final_dir.exists():
        final_candidates = sorted(final_dir.glob("*.docx"))
        if final_candidates:
            return final_candidates[-1]
    drafts_dir = run_dir / "drafts"
    if drafts_dir.exists():
        drafts = sorted(drafts_dir.glob("v*_draft.docx")) or sorted(drafts_dir.glob("*.docx"))
        if drafts:
            return drafts[-1]
    top_docx = sorted(run_dir.glob("*.docx"))
    if top_docx:
        return top_docx[-1]
    return None


def _collect_markdown_text(run_dir: Path) -> str | None:
    md_files: list[Path] = []
    final_dir = run_dir / "final"
    if final_dir.exists():
        md_files.extend(sorted(final_dir.glob("*.md")))
    if not md_files and run_dir.exists():
        md_files.extend(sorted(run_dir.glob("*.md")))
    if md_files:
        parts: list[str] = []
        for path in md_files:
            try:
                parts.append(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
        if parts:
            return "\n\n".join(parts)

    wf_dir = run_dir / ".ra" / "workflow"
    if wf_dir.is_dir():
        step_texts: list[str] = []
        for path in sorted(wf_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            text = data.get("text")
            if isinstance(text, str) and text.strip():
                step_texts.append(text)
        if step_texts:
            return "\n\n".join(step_texts)
    return None


def document_metrics(run_dir: Path) -> dict[str, Any]:
    """Word count, section headings, and figure count from run artifacts."""
    from ..gates.doc_gate import _read_docx_details, count_words

    run_dir = Path(run_dir)
    out: dict[str, Any] = {"word_count": 0, "figures_count": 0, "has_final_docx": False}

    docx = _find_docx_artifact(run_dir)
    if docx is not None and docx.exists():
        out["has_final_docx"] = (run_dir / "final" / "manuscript.docx").exists()
        try:
            text, _body, _refs, heading_texts, _standalone, _tables = _read_docx_details(docx)
            out["word_count"] = count_words(text)
            out["_docx_text"] = text
            out["_docx_headings"] = heading_texts
        except Exception:  # noqa: BLE001 — 尽力而为：评估指标统计失败不计入，不影响评估主流程
            pass
    else:
        md_text = _collect_markdown_text(run_dir)
        if md_text is not None:
            out["word_count"] = count_words(md_text)
            out["_docx_text"] = md_text
            out["_docx_headings"] = extract_markdown_headings(md_text)

    figs = run_dir / "figures"
    if figs.exists():
        out["figures_count"] = len([
            f for f in figs.iterdir()
            if f.suffix.lower() in {".png", ".jpg", ".jpeg", ".svg"}
        ])
    return out


def _extract_duration_seconds(run_dir: Path, state: dict[str, Any] | None) -> float | None:
    """Compute run duration from run.json or workflow checkpoints with safe fallbacks."""
    if isinstance(state, dict):
        direct = _as_nonneg_float(state.get("duration_seconds"))
        if direct is not None:
            return round(direct, 1)

        budget = state.get("budget")
        if isinstance(budget, dict):
            for key in ("elapsed_seconds", "duration_seconds", "wall_seconds"):
                val = _as_nonneg_float(budget.get(key))
                if val is not None:
                    return round(val, 1)

        created = _as_nonneg_float(state.get("created_at"))
        updated = _as_nonneg_float(state.get("updated_at"))
        if created is not None and updated is not None and updated >= created:
            return round(updated - created, 1)

        stages = state.get("stages")
        if isinstance(stages, dict):
            starts: list[float] = []
            ends: list[float] = []
            for rec in stages.values():
                if not isinstance(rec, dict):
                    continue
                s_val = _as_nonneg_float(rec.get("started_at"))
                f_val = _as_nonneg_float(rec.get("finished_at"))
                if s_val and s_val > 0:
                    starts.append(s_val)
                if f_val and f_val > 0:
                    ends.append(f_val)
            if starts and ends and max(ends) >= min(starts):
                return round(max(ends) - min(starts), 1)

    wf_dir = run_dir / ".ra" / "workflow"
    if wf_dir.is_dir():
        total_sec = 0.0
        found_any = False
        for path in sorted(wf_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            sec = _as_nonneg_float(data.get("seconds")) if isinstance(data, dict) else None
            if sec is not None:
                total_sec += sec
                found_any = True
        if found_any:
            return round(total_sec, 1)

    return None


def cost_metrics(run_dir: Path) -> dict[str, Any]:
    run_dir = Path(run_dir)
    p = run_dir / "run.json"
    state: dict[str, Any] | None = None
    if p.exists():
        try:
            parsed = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                state = parsed
        except (json.JSONDecodeError, OSError):
            state = None

    if state is None:
        return {
            "cost_usd": None,
            "duration_seconds": _extract_duration_seconds(run_dir, None),
        }

    raw_budget = state.get("budget")
    budget: dict[str, Any] = raw_budget if isinstance(raw_budget, dict) else {}
    out: dict[str, Any] = {
        "cost_usd": budget.get("cost_usd"),
        "total_tokens": budget.get("total_tokens"),
        "turns": budget.get("turns"),
        "duration_seconds": _extract_duration_seconds(run_dir, state),
    }
    if state.get("status"):
        out["status"] = str(state["status"])
    return out


def compute_metrics(run_dir: Path) -> dict[str, Any]:
    """Aggregate all metrics for one finished run directory."""
    run_dir = Path(run_dir)
    gates = load_gates_report(run_dir)
    metrics: dict[str, Any] = {
        "status": "unknown",
        "gates_passed": bool(gates["passed"]) if gates else None,
        "duration_seconds": None,
        "_gates_raw": gates,
    }
    metrics.update(document_metrics(run_dir))
    metrics.update(citation_metrics(run_dir))
    metrics.update(claim_grounding_metrics(run_dir))
    metrics.update(cost_metrics(run_dir))
    return metrics


def check_thresholds(metrics: dict[str, Any], task: dict[str, Any]) -> list[str]:
    """Return a list of threshold violations (empty == pass)."""
    failures: list[str] = []

    def _num(v: Any) -> float:
        return float(v) if v is not None else -1.0

    if task.get("min_words") and _num(metrics.get("word_count")) < task["min_words"]:
        failures.append(
            f"word_count {_num(metrics.get('word_count')):.0f} < min_words {task['min_words']}"
        )
    if task.get("min_citations") and metrics.get("citations_count", 0) < task["min_citations"]:
        failures.append(
            f"citations_count {metrics.get('citations_count')} < min_citations "
            f"{task['min_citations']}"
        )
    min_rate = task.get("citation_pass_rate")
    rate = metrics.get("citation_pass_rate")
    if min_rate is not None and rate is not None and _num(rate) < min_rate:
        failures.append(f"citation_pass_rate {rate} < required {min_rate}")
    min_cg_rate = task.get("claim_grounding_pass_rate")
    if min_cg_rate is not None:
        cg_rate = metrics.get("claim_grounding_pass_rate")
        if cg_rate is None or _num(cg_rate) < float(min_cg_rate):
            failures.append(
                f"claim_grounding_pass_rate {cg_rate} < required {min_cg_rate}"
            )
    if task.get("min_figures") and metrics.get("figures_count", 0) < task["min_figures"]:
        failures.append(
            f"figures_count {metrics.get('figures_count')} < min_figures "
            f"{task['min_figures']}"
        )
    if task.get("expect_sections"):
        # Surface any missing-section failures recorded by DocGate during the
        # run, AND verify task["expect_sections"] against structured headings
        # (.docx Heading styles or Markdown ^#{1,6} lines) — never raw prose
        # substring matching, which causes false negatives when words like
        # "methods" appear in body sentences.
        section_failures: list[str] = []
        reported_sections: set[str] = set()
        report = metrics.get("_gates_raw")
        if report is not None:
            doc: dict[str, Any] = next(
                (r for r in report.get("results", []) if r.get("name") == "document"),
                {},
            )
            for f in doc.get("failures", []):
                if "missing sections" in f:
                    section_failures.append(f)
                    _, _, tail = f.partition("missing sections:")
                    for part in tail.split(","):
                        norm = normalize_section_heading(part)
                        if norm:
                            reported_sections.add(norm)
        docx_headings_raw = metrics.get("_docx_headings")
        docx_text = metrics.get("_docx_text")
        if docx_headings_raw is not None or docx_text is not None or report is None:
            headings: list[str] = []
            if isinstance(docx_headings_raw, (list, tuple)):
                for raw_h in docx_headings_raw:
                    norm_h = normalize_section_heading(str(raw_h))
                    if norm_h:
                        headings.append(norm_h)
            if docx_text is not None:
                for md_h in extract_markdown_headings(str(docx_text)):
                    if md_h not in headings:
                        headings.append(md_h)

            missing = [
                str(s)
                for s in task["expect_sections"]
                if normalize_section_heading(str(s)) not in reported_sections
                and not any(
                    _heading_matches(normalize_section_heading(str(s)), h)
                    for h in headings
                )
            ]
            if missing:
                msg = f"missing sections: {', '.join(missing)}"
                if msg not in section_failures:
                    section_failures.append(msg)
        failures.extend(section_failures)
    gates_passed = metrics.get("gates_passed")
    if (
        gates_passed is not True
        and not task.get("allow_gate_failures")
        and task.get("require_gates_passed") is not False
    ):
        failures.append(f"gates_passed is {gates_passed!r}")

    unverified = int(metrics.get("unverified") or 0)
    if not task.get("allow_unverified"):
        max_unverified = task.get("max_unverified")
        if max_unverified is not None:
            if unverified > int(max_unverified):
                failures.append(
                    f"unverified citations {unverified} > max_unverified {max_unverified}"
                )
        elif unverified > 0:
            failures.append(f"unverified citations {unverified} > 0")

    max_wall = task.get("max_wall_seconds")
    duration = metrics.get("duration_seconds")
    if max_wall and duration is not None and _num(duration) > float(max_wall):
        failures.append(
            f"duration_seconds {_num(duration):.1f} > max_wall_seconds {max_wall}"
        )
    max_cost = task.get("budget_usd")
    cost = metrics.get("cost_usd")
    if max_cost and cost is not None and _num(cost) > max_cost:
        failures.append(f"cost_usd {cost:.2f} > budget_usd {max_cost}")
    return failures
