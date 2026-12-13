"""Evidence traceability matrix generator for Research OS projects."""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..core import atomic_write_text

TRACE_FILENAME = "EVIDENCE_TRACE.md"


def _cell(value: Any, *, default: str = "-") -> str:
    text = " ".join(str(value or "").split()).replace("|", "\\|")
    return text if text else default


def _append_unique(mapping: dict[str, list[str]], key: str, value: str) -> None:
    if not key or not value:
        return
    bucket = mapping.setdefault(key, [])
    if value not in bucket:
        bucket.append(value)


def _meta_dict(record: dict[str, Any]) -> dict[str, Any]:
    meta = record.get("metadata")
    return meta if isinstance(meta, dict) else {}


def _matches_task(
    record: dict[str, Any],
    task_id: str | None,
    *,
    include_untagged: bool = False,
) -> bool:
    """Return True if *record* belongs to *task_id* (or is untagged when *include_untagged* is True)."""
    if task_id is None:
        return True
    rec_task_id = record.get("task_id")
    if rec_task_id is None:
        rec_task_id = _meta_dict(record).get("task_id")
    if not rec_task_id:
        return include_untagged
    return str(rec_task_id) == task_id


def _fetch_all_records(
    store: Any,
    all_method: str,
    paged_method: str,
    project_id: str,
) -> tuple[list[dict[str, Any]], bool]:
    """Fetch all records using pagination when available; return ``(rows, truncated)``."""
    all_fn = getattr(store, all_method, None)
    if callable(all_fn):
        return [r for r in (all_fn(project_id) or []) if isinstance(r, dict)], False
    paged_fn = getattr(store, paged_method, None)
    if not callable(paged_fn):
        return [], False
    try:
        params: Mapping[str, inspect.Parameter] = inspect.signature(paged_fn).parameters
    except (TypeError, ValueError):
        params = {}
    if "offset" in params:
        batch_size = 500
        offset = 0
        out: list[dict[str, Any]] = []
        while True:
            batch = list(paged_fn(project_id, limit=batch_size, offset=offset) or [])
            out.extend(r for r in batch if isinstance(r, dict))
            if len(batch) < batch_size:
                break
            offset += len(batch)
        return out, False
    rows = list(paged_fn(project_id, limit=1000) or [])
    return [r for r in rows if isinstance(r, dict)], len(rows) >= 1000


def _extract_evidence_fields(evidence: dict[str, Any]) -> tuple[str, str, str, str]:
    meta_dict = _meta_dict(evidence)
    source_id = str(evidence.get("source_id") or "")
    source_title = str(meta_dict.get("source_title") or evidence.get("source_anchor") or "")
    source_url = str(meta_dict.get("source_url") or "")
    note = str(meta_dict.get("note") or evidence.get("excerpt") or "")
    return source_id, source_title, source_url, note


def _resolve_scripts(
    run_ids: list[str],
    runs_by_id: dict[str, dict[str, Any]],
    *,
    extra_paths: list[str] | None = None,
) -> list[str]:
    scripts: list[str] = []
    for run_id in run_ids:
        run = runs_by_id.get(run_id)
        if run is not None:
            script_path = str(run.get("script_path") or "").strip()
            label = script_path or f"analysis_run:{run_id}"
        else:
            label = f"analysis_run:{run_id}"
        if label not in scripts:
            scripts.append(label)
    for extra in extra_paths or []:
        cleaned = str(extra or "").strip()
        if cleaned and cleaned not in scripts:
            scripts.append(cleaned)
    return scripts


def generate_evidence_trace(
    store: Any,
    project_id: str,
    output_dir: Path | str,
    *,
    task_id: str | None = None,
    include_untagged: bool = False,
) -> Path | None:
    """Render an auditable Markdown provenance matrix (``EVIDENCE_TRACE.md``).

    Returns ``None`` without creating a file when the project has neither
    claims nor evidence.
    """
    raw_claims, claims_truncated = _fetch_all_records(
        store, "list_all_claims", "list_claims", project_id,
    )
    raw_evidences, evidence_truncated = _fetch_all_records(
        store, "list_all_evidence", "list_evidence", project_id,
    )
    claims = [
        c for c in raw_claims
        if _matches_task(c, task_id, include_untagged=include_untagged)
    ]
    linked_to_matched_claims: set[str] = {
        str(link.get("evidence_id") or "")
        for claim in claims
        for link in (claim.get("evidence_links") or [])
        if isinstance(link, dict) and link.get("evidence_id")
    }
    evidences = [
        ev for ev in raw_evidences
        if (
            _matches_task(ev, task_id, include_untagged=include_untagged)
            or str(ev.get("id") or "") in linked_to_matched_claims
        )
    ]
    if not claims and not evidences:
        return None

    list_runs_fn = getattr(store, "list_analysis_runs", None)
    all_runs = (
        list(list_runs_fn(project_id, limit=500) or [])
        if callable(list_runs_fn)
        else []
    )
    runs_truncated = len(all_runs) >= 500
    list_prov_fn = getattr(store, "list_provenance", None)
    provenance_edges = (
        list(list_prov_fn(project_id, limit=2000) or [])
        if callable(list_prov_fn)
        else []
    )
    prov_truncated = len(provenance_edges) >= 2000

    runs_by_id: dict[str, dict[str, Any]] = {
        str(run["id"]): run
        for run in all_runs
        if isinstance(run, dict) and run.get("id")
    }
    scoped_runs = [
        run
        for run in all_runs
        if isinstance(run, dict) and _matches_task(run, task_id, include_untagged=include_untagged)
    ]

    claim_run_ids: dict[str, list[str]] = {}
    evidence_run_ids: dict[str, list[str]] = {}

    for edge in provenance_edges:
        if not isinstance(edge, dict):
            continue
        from_type = str(edge.get("from_type") or "")
        from_id = str(edge.get("from_id") or "")
        to_type = str(edge.get("to_type") or "")
        to_id = str(edge.get("to_id") or "")
        if from_type == "analysis_run" and to_type == "evidence":
            _append_unique(evidence_run_ids, to_id, from_id)
        elif from_type == "evidence" and to_type == "analysis_run":
            _append_unique(evidence_run_ids, from_id, to_id)
        elif from_type == "analysis_run" and to_type == "claim":
            _append_unique(claim_run_ids, to_id, from_id)
        elif from_type == "claim" and to_type == "analysis_run":
            _append_unique(claim_run_ids, from_id, to_id)

    evidence_by_id: dict[str, dict[str, Any]] = {}
    for ev in evidences:
        if not isinstance(ev, dict) or not ev.get("id"):
            continue
        eid = str(ev["id"])
        evidence_by_id[eid] = ev
        meta = _meta_dict(ev)
        if meta.get("analysis_run_id"):
            _append_unique(evidence_run_ids, eid, str(meta["analysis_run_id"]))
        anchor = str(ev.get("source_anchor") or "")
        if str(ev.get("kind") or "") == "analysis_run" and anchor.startswith("analysis_run:"):
            _append_unique(evidence_run_ids, eid, anchor.split(":", 1)[1])

    lines: list[str] = [
        "# Evidence Traceability Matrix",
        "",
        f"- **Project ID**: `{project_id}`",
    ]
    if task_id is not None:
        lines.append(f"- **Task ID**: `{task_id}`")
    truncated_sections = [
        label
        for label, is_trunc in (
            ("claims", claims_truncated),
            ("evidence", evidence_truncated),
            ("analysis_runs", runs_truncated),
            ("provenance_edges", prov_truncated),
        )
        if is_trunc
    ]
    if truncated_sections:
        lines.append(
            f"- **Truncation Notice**: Results capped for: {', '.join(truncated_sections)}."
        )
    lines.extend([
        f"- **Claims**: {len(claims)} | **Evidence**: {len(evidences)} | **Analysis Runs**: {len(scoped_runs)}",
        "",
        "## Claim-Evidence Provenance Matrix",
        "",
    ])

    linked_evidence_ids: set[str] = set()
    if claims:
        lines.extend([
            "| Claim ID | Claim | Status | Relation | Evidence ID | Source ID | Source Title | Source URL | Note | Analysis Scripts |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ])
        for claim in claims:
            if not isinstance(claim, dict):
                continue
            cid = str(claim.get("id") or "")
            claim_text = _cell(claim.get("text"))
            claim_status = _cell(claim.get("status"), default="proposed")
            claim_scripts = _resolve_scripts(claim_run_ids.get(cid, []), runs_by_id)
            links = claim.get("evidence_links") or []
            if not links:
                scripts_cell = _cell(", ".join(claim_scripts))
                lines.append(
                    f"| {_cell(cid)} | {claim_text} | {claim_status} | uncovered "
                    f"| - | - | (no evidence linked) | - | - | {scripts_cell} |"
                )
                continue
            for link in links:
                if not isinstance(link, dict):
                    continue
                eid = str(link.get("evidence_id") or "")
                linked_evidence_ids.add(eid)
                relation = _cell(link.get("relation"), default="supports")
                ev = evidence_by_id.get(eid) or {}
                source_id, source_title, source_url, note = _extract_evidence_fields(ev)
                ev_meta = _meta_dict(ev)
                extra_scripts: list[str] = []
                if ev_meta.get("script_path"):
                    extra_scripts.append(str(ev_meta["script_path"]))
                scripts = _resolve_scripts(
                    list(dict.fromkeys([*evidence_run_ids.get(eid, []), *claim_run_ids.get(cid, [])])),
                    runs_by_id,
                    extra_paths=extra_scripts,
                )
                lines.append(
                    "| "
                    + " | ".join([
                        _cell(cid),
                        claim_text,
                        claim_status,
                        relation,
                        _cell(eid),
                        _cell(source_id),
                        _cell(source_title),
                        _cell(source_url),
                        _cell(note),
                        _cell(", ".join(scripts)),
                    ])
                    + " |"
                )
    else:
        lines.append("_No claims recorded._")

    unlinked = [
        ev
        for ev in evidences
        if isinstance(ev, dict) and str(ev.get("id") or "") not in linked_evidence_ids
    ]
    if unlinked:
        lines.extend([
            "",
            "## Unlinked Evidence",
            "",
            "| Evidence ID | Kind | Source ID | Source Title | Source URL | Note | Analysis Scripts |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ])
        for ev in unlinked:
            eid = str(ev.get("id") or "")
            source_id, source_title, source_url, note = _extract_evidence_fields(ev)
            ev_meta = _meta_dict(ev)
            extra_scripts = [str(ev_meta["script_path"])] if ev_meta.get("script_path") else []
            scripts = _resolve_scripts(
                evidence_run_ids.get(eid, []),
                runs_by_id,
                extra_paths=extra_scripts,
            )
            lines.append(
                "| "
                + " | ".join([
                    _cell(eid),
                    _cell(ev.get("kind"), default="source"),
                    _cell(source_id),
                    _cell(source_title),
                    _cell(source_url),
                    _cell(note),
                    _cell(", ".join(scripts)),
                ])
                + " |"
            )

    if scoped_runs:
        lines.extend([
            "",
            "## Analysis Runs",
            "",
            "| Run ID | Task ID | Status | Script Path | Script SHA256 |",
            "| --- | --- | --- | --- | --- |",
        ])
        for run in scoped_runs:
            lines.append(
                "| "
                + " | ".join([
                    _cell(run.get("id")),
                    _cell(run.get("task_id")),
                    _cell(run.get("status")),
                    _cell(run.get("script_path")),
                    _cell(run.get("script_sha256")),
                ])
                + " |"
            )

    out_path = Path(output_dir) / TRACE_FILENAME
    atomic_write_text(out_path, "\n".join(lines) + "\n")
    return out_path
