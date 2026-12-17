"""Pipeline coherence checks, citation blame routing, quality gates loop, and finalization.

从 ``research_assistant/pipeline/runner.py`` 拆分（Phase 5 模块化）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import sys
import time
from collections.abc import AsyncGenerator, Callable
from pathlib import Path
from typing import Any

from ..agent import AgentResult as LoopResult
from ..llm.base import LLMClient
from ..llm.factory import create_llm_client as _default_create_llm_client
from ..models import ProgressUpdate
from ..tools.citation_verify import _find_bib_entry_spans
from .artifacts import ArtifactStore
from .plan import OrchestrationPlan, _sanitize_filename
from .stages import (
    _ASSEMBLE_PROMPT,
    _REVIEW_PROMPT,
    _REVISION_PROMPT,
    _append_context_blocks,
    _inputs_digest,
    _p,
    _stage_timeout_seconds,
    _t,
)

LOG = logging.getLogger(__name__)

_BIB_KEY_RE = re.compile(r"@\w+\s*\{\s*([^,\s]+)\s*,")
_FIG_REF_NUM_RE = re.compile(r"(?:图|Figure|Fig\.)\s*(\d+)", re.IGNORECASE)
_TAB_REF_NUM_RE = re.compile(r"(?:表|Table|Tab\.)\s*(\d+)", re.IGNORECASE)
_UNVERIFIED_KEY_RE = re.compile(r"UNVERIFIED\s+\[([^\]]+)\]")
_DRAFT_VERSION_RE = re.compile(r"^v(\d+)_draft\.docx$", re.IGNORECASE)


def _merge_bib_texts_dedup(chunks: list[str]) -> str:
    """Merge BibTeX text chunks while deduplicating entries by lowercase citation key."""
    seen_keys: set[str] = set()
    kept_blocks: list[str] = []
    for chunk in chunks:
        if not chunk or not chunk.strip():
            continue
        spans = _find_bib_entry_spans(chunk)
        if not spans:
            continue
        for start, end, _entry_type, key in spans:
            k_low = key.lower()
            if k_low not in seen_keys:
                seen_keys.add(k_low)
                kept_blocks.append(chunk[start:end].strip())
    return ("\n\n".join(kept_blocks) + "\n") if kept_blocks else ""


def _read_bib_text(path: Path) -> str:
    """Decode a .bib file with UTF-8 BOM/UTF-8, GB18030 (CNKI/NoteExpress), or Latin-1 fallback."""
    raw = path.read_bytes()
    encodings: tuple[str, ...] = (
        ("utf-16", "utf-8-sig", "utf-8", "gb18030", "latin-1")
        if raw.startswith((b"\xff\xfe", b"\xfe\xff"))
        else ("utf-8-sig", "utf-8", "gb18030", "latin-1")
    )
    for enc in encodings:
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _append_missing_bib_entries(existing_bib: str, extra_bib: str) -> str:
    """Append only entries from *extra_bib* whose lowercase keys are absent in *existing_bib*."""
    existing_keys = {
        key.lower() for _, _, _, key in _find_bib_entry_spans(existing_bib)
    } | {k.lower() for k in _BIB_KEY_RE.findall(existing_bib)}
    missing_blocks: list[str] = []
    for start, end, _entry_type, key in _find_bib_entry_spans(extra_bib):
        k_low = key.lower()
        if k_low not in existing_keys:
            existing_keys.add(k_low)
            missing_blocks.append(extra_bib[start:end].strip())
    if not missing_blocks:
        return existing_bib
    base = existing_bib.rstrip()
    addition = "\n\n".join(missing_blocks)
    return f"{base}\n\n{addition}\n" if base else f"{addition}\n"


def _draft_revision_round(docx_path: Path) -> int:
    """Infer completed revision round count from versioned draft filenames like ``v2_draft.docx``."""
    m = _DRAFT_VERSION_RE.match(docx_path.name)
    if not m:
        return 0
    return max(0, int(m.group(1)) - 1)


def _create_llm_client_compat(**kwargs: Any) -> LLMClient:
    """Resolve ``create_llm_client`` through ``pipeline.runner`` so monkeypatches take effect."""
    runner_mod = sys.modules.get("research_assistant.pipeline.runner")
    fn = getattr(runner_mod, "create_llm_client", None) if runner_mod is not None else None
    if callable(fn):
        return fn(**kwargs)
    return _default_create_llm_client(**kwargs)


def _check_section_coherence(plan: OrchestrationPlan, sources_dir: Path) -> str:
    """Summarize section counts, BibTeX entries, and figure/table references before assembly."""
    summary_present = 0
    missing_summaries: list[str] = []
    total_bib_entries = 0
    fig_nums: set[int] = set()
    tab_nums: set[int] = set()

    for section in plan.sections:
        safe = _sanitize_filename(section.name, default="section")
        sum_path = sources_dir / f"summary_{safe}.md"
        bib_path = sources_dir / f"bib_{safe}.bib"
        if sum_path.exists():
            summary_present += 1
            text = sum_path.read_text(encoding="utf-8", errors="replace")
            fig_nums.update(int(n) for n in _FIG_REF_NUM_RE.findall(text))
            tab_nums.update(int(n) for n in _TAB_REF_NUM_RE.findall(text))
        else:
            missing_summaries.append(section.title or section.name)
        if bib_path.exists():
            bib_text = bib_path.read_text(encoding="utf-8", errors="replace")
            total_bib_entries += len(_BIB_KEY_RE.findall(bib_text))

    lines = [
        f"- Sections ready: {summary_present}/{len(plan.sections)}"
        + (f" (missing: {', '.join(missing_summaries)})" if missing_summaries else ""),
        f"- Planned figures: {len(plan.figures)}; figure numbers referenced in summaries: "
        + (str(sorted(fig_nums)) if fig_nums else "none"),
        "- Table numbers referenced in summaries: "
        + (str(sorted(tab_nums)) if tab_nums else "none"),
        f"- Section BibTeX entries found: {total_bib_entries} (target: {plan.citation_target})",
    ]
    if fig_nums and len(plan.figures) > 0 and max(fig_nums) > len(plan.figures):
        lines.append(
            f"- Warning: summary references figure number {max(fig_nums)} "
            f"but only {len(plan.figures)} planned figure(s) exist."
        )
    return "\n".join(lines)


def _apply_citation_blame_routing(citation_result: Any, sources_dir: Path) -> list[str]:
    """Attach owner section bib diagnostics to UNVERIFIED citation failures."""
    if getattr(citation_result, "passed", True) or not getattr(citation_result, "failures", None):
        return []
    if not sources_dir.exists():
        return []

    key_to_bibs: dict[str, list[str]] = {}
    for bib_path in sorted(sources_dir.glob("bib_*.bib")):
        try:
            text = bib_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = f"sources/{bib_path.name}"
        for key in _BIB_KEY_RE.findall(text):
            bucket = key_to_bibs.setdefault(key.lower(), [])
            if rel not in bucket:
                bucket.append(rel)

    diagnostics: list[str] = []
    blame_map: dict[str, list[str]] = {}
    updated_failures: list[str] = []
    for failure in citation_result.failures:
        m = _UNVERIFIED_KEY_RE.search(failure)
        if not m:
            updated_failures.append(failure)
            continue
        key = m.group(1).strip()
        owners = key_to_bibs.get(key.lower(), [])
        if owners:
            blame_map[key] = owners
            owner_str = ", ".join(owners)
            diag = f"Owner section bib: {owner_str} (for [{key}])"
            diagnostics.append(diag)
            updated_failures.append(f"Owner section bib: {owner_str} — {failure}")
        else:
            updated_failures.append(failure)

    citation_result.failures = updated_failures
    if blame_map:
        citation_result.details["blame_routing"] = blame_map
    return diagnostics


def _build_vision_inspect_hook(
    api_key: str | None,
    base_url: str | None,
) -> Callable[[Path], Any] | None:
    """Build the FigureGate vision hook only when vision is explicitly configured."""
    if os.getenv("RA_VISION_DISABLED", "0") == "1":
        return None
    vision_model = (
        (os.getenv("RA_VISION_MODEL") or "").strip()
        or (os.getenv("IMAGE_REVIEW_MODEL") or "").strip()
    )
    if not vision_model:
        return None
    from ..gates.figure_gate import build_vision_inspect_fn

    def _make_client() -> LLMClient:
        return _create_llm_client_compat(
            api_key=os.getenv("IMAGE_API_KEY") or api_key,
            base_url=os.getenv("IMAGE_BASE_URL") or base_url,
            model=vision_model,
        )

    return build_vision_inspect_fn(_make_client)


async def run_gates_and_revision_loop(
    *,
    plan: OrchestrationPlan,
    output_dir: Path,
    sources_dir: Path,
    figures_dir: Path,
    docx_file: Path,
    bib_file: Path,
    store: ArtifactStore,
    session: Any,
    budget: Any,
    api_key: str | None,
    base_url: str | None,
    source_store: Any | None,
    assemble_resumed: bool,
    assemble_inputs_hash: str,
    assemble_deps: list[str],
    max_revision_rounds: int,
    instructions_for: Callable[[str], str],
    agent_runner: Callable[..., AsyncGenerator[dict[str, Any], None]],
    cancelled_fn: Callable[[], bool],
    out_state: dict[str, Any],
    work_dir: Path | None = None,
) -> AsyncGenerator[dict[str, Any], None]:
    """Run quality gates and bounded revision loop; updates *out_state*."""
    from ..gates import (
        CitationGate,
        ClaimGroundingGate,
        DocGate,
        FigureGate,
        GateReport,
        GateResult,
        render_gate_report_md,
    )
    from ..gates.claim_grounding_gate import _extract_bib_abstracts
    from ..profiles import load_workspace_profile

    profile = load_workspace_profile(work_dir)

    expected_sections = [s.title for s in plan.sections]
    expected_fig_names = [
        _sanitize_filename(fg.filename or f"{fg.name}.png", default="figure.png")
        for fg in plan.figures
    ]
    gates_dep_keys = ["draft_docx", "references_bib", *(f"figure_{fn}" for fn in expected_fig_names)]
    gates_inputs_hash, _ = _inputs_digest(store, gates_dep_keys)
    figure_inspect_fn = _build_vision_inspect_hook(api_key, base_url)
    current_docx = docx_file

    async def _run_gates(round_no: int) -> GateReport:
        report = GateReport(revision_round=round_no)
        citation_gate = (
            CitationGate(
                bib_file,
                report_output=output_dir / "sources" / "CITATION_VERIFICATION.md",
                source_store=source_store,
                max_exemption_ratio=profile.citation_max_exemption_ratio,
                max_non_doi_carrier_ratio=profile.citation_max_non_doi_carrier_ratio,
            )
            if profile is not None
            else CitationGate(
                bib_file,
                report_output=output_dir / "sources" / "CITATION_VERIFICATION.md",
                source_store=source_store,
            )
        )
        gate_specs: list[tuple[str, Any]] = [
            (
                "citations",
                citation_gate.run({}),
            ),
            (
                "document",
                DocGate(
                    current_docx,
                    expected_sections=expected_sections,
                    figures_dir=figures_dir,
                    target_words=plan.total_estimated_words or None,
                    bib_path=bib_file,
                ).run({}),
            ),
        ]
        has_grounding_evidence = source_store is not None or (
            bib_file.exists() and bool(_extract_bib_abstracts(bib_file))
        )
        claim_severity = "blocking" if has_grounding_evidence else "warn"
        gate_specs.append((
            "claim_grounding",
            ClaimGroundingGate(
                current_docx,
                bib_file,
                source_store=source_store,
                severity=claim_severity,
            ).run({}),
        ))
        if expected_fig_names:
            gate_specs.append((
                "figures",
                FigureGate(
                    figures_dir,
                    expected_figures=expected_fig_names,
                    inspect_fn=figure_inspect_fn,
                ).run({}),
            ))
        gates_timeout = _stage_timeout_seconds("gates")
        try:
            raw_results = await asyncio.wait_for(
                asyncio.gather(
                    *(coro for _, coro in gate_specs),
                    return_exceptions=True,
                ),
                timeout=gates_timeout,
            )
        except asyncio.TimeoutError:
            for _, coro in gate_specs:
                if hasattr(coro, "close"):
                    coro.close()
            raw_results = [
                TimeoutError(f"Gate '{gate_name}' timed out after {gates_timeout}s")
                for gate_name, _ in gate_specs
            ]
        for item in raw_results:
            if isinstance(item, asyncio.CancelledError):
                raise item
        gate_results: list[GateResult] = []
        for (gate_name, _), item in zip(gate_specs, raw_results, strict=True):
            if isinstance(item, BaseException):
                LOG.exception("门禁 %s 执行异常", gate_name, exc_info=item)
                gate_results.append(
                    GateResult(
                        name=gate_name,
                        passed=False,
                        failures=[f"门禁执行异常: {type(item).__name__}: {item}"],
                    )
                )
            else:
                gate_results.append(item)
        if (
            gate_results
            and isinstance(gate_results[0], GateResult)
            and gate_results[0].name in ("citations", "citation")
        ):
            _apply_citation_blame_routing(gate_results[0], sources_dir)
        report.results.extend(gate_results)
        gates_path = output_dir / "gates_report.json"
        report.save(gates_path)
        cur_hash, cur_deps = _inputs_digest(store, gates_dep_keys)
        store.register(
            "gates_report.json",
            gates_path,
            stage="gates",
            inputs_hash=cur_hash,
            depends_on=cur_deps,
        )
        session.log_event("gates", {"round": round_no, "passed": report.passed})
        return report

    gates_entry = store.get("gates_report.json")
    gates_resumed = False
    resumed_gate_report: GateReport | None = None
    prior_failed_gate_report: GateReport | None = None
    if (
        assemble_resumed
        and store.is_valid("gates_report.json")
        and gates_entry is not None
        and gates_entry.inputs_hash == gates_inputs_hash
    ):
        try:
            loaded_gate = GateReport.load(gates_entry.path)
            if loaded_gate.passed:
                resumed_gate_report = loaded_gate
                gates_resumed = True
            else:
                prior_failed_gate_report = loaded_gate
        except (json.JSONDecodeError, OSError, TypeError, KeyError, ValueError):
            resumed_gate_report = None

    if gates_resumed and resumed_gate_report is not None:
        gate_report = resumed_gate_report
        session.mark_stage("gates", "skipped")
        yield ProgressUpdate(
            message="[resume] Quality gates passed in prior artifacts.",
            stage="gates",
            details={"step_id": "gates", "status": "resumed"},
        ).to_dict()
    else:
        session.mark_stage("gates", "running")
        yield _p("[Phase 3b] Running citation and document quality gates...", "gates")
        resumed_round = _draft_revision_round(current_docx) if assemble_resumed else 0
        if prior_failed_gate_report is not None:
            resumed_round = max(
                resumed_round,
                max(0, int(prior_failed_gate_report.revision_round)),
            )
            gate_report = prior_failed_gate_report
        else:
            gate_report = await _run_gates(round_no=resumed_round)
        revision_round = resumed_round

        while not gate_report.passed and revision_round < max_revision_rounds:
            if cancelled_fn():
                session.finish("cancelled", budget.snapshot())
                yield _t("Cancelled.")
                out_state["terminated"] = True
                return
            revision_round += 1
            yield _p(f"[Phase 3b] Quality gates failed — revision round "
                     f"{revision_round}/{max_revision_rounds}", "revision")
            box: list[Any] = []
            rendered_report = render_gate_report_md(gate_report)
            blame_lines: list[str] = []
            for res in gate_report.results:
                blame_map = res.details.get("blame_routing") if isinstance(res.details, dict) else None
                if isinstance(blame_map, dict):
                    for bad_key, owners in blame_map.items():
                        blame_lines.append(
                            f"Owner section bib: {', '.join(owners)} (unverified key [{bad_key}])"
                        )
            if blame_lines:
                rendered_report = "\n".join(blame_lines) + "\n\n" + rendered_report
            revision_prompt = _REVISION_PROMPT.format(
                output_dir=output_dir, docx_file=current_docx, bib_file=bib_file,
                gate_report=rendered_report,
                n=revision_round, n_next=revision_round + 1,
            ) + instructions_for(f"revision_{revision_round}")
            try:
                async for frame in agent_runner(
                    f"revision_{revision_round}",
                    revision_prompt,
                    "Fix every quality-gate failure. Regenerate the document.",
                    box, auto_continue=False, max_continuations=10,
                ):
                    yield frame
            except Exception as exc:
                err_msg = f"Revision {revision_round} failed: {exc}"
                session.mark_stage("gates", "failed", error=err_msg)
                session.finish("failed", budget.snapshot())
                yield _t(f"[Revision {revision_round}] FAILED: {exc}")
                yield {"type": "result", "status": "failed", "errors": [err_msg], "error": err_msg}
                out_state["terminated"] = True
                return
            latest = output_dir / "drafts" / f"v{revision_round + 1}_draft.docx"
            if latest.exists():
                current_docx = latest
                store.register(
                    "draft_docx",
                    current_docx,
                    stage="assemble",
                    inputs_hash=assemble_inputs_hash,
                    depends_on=assemble_deps,
                )
            if bib_file.exists():
                store.register(
                    "references_bib",
                    bib_file,
                    stage="assemble",
                    inputs_hash=assemble_inputs_hash,
                    depends_on=assemble_deps,
                )
            for fig_name in expected_fig_names:
                fig_path = figures_dir / fig_name
                if fig_path.is_file():
                    store.register(
                        f"figure_{fig_name}",
                        fig_path,
                        stage="figures",
                    )
            gate_report = await _run_gates(revision_round)

        if not gate_report.passed:
            # Blocking gates are a hard finalization boundary.
            session.mark_stage("gates", "failed", error="; ".join(gate_report.blocking_failures))
            stale_final = output_dir / "final" / "manuscript.docx"
            if stale_final.exists():
                try:
                    stale_final.unlink()
                except OSError:
                    LOG.warning("陈旧 final/manuscript.docx 删除失败: %s", stale_final)
            session.finish("failed", budget.snapshot())
            yield _t("[Quality gates] FAILED after maximum revision rounds; "
                     "final manuscript was not published.")

            from ..api import _build_paper_result  # lazy to avoid circular import
            from ..utils import scan_paper_directory
            failed_result = _build_paper_result(
                output_dir, scan_paper_directory(output_dir),
            )
            failed_result.status = "failed"
            failed_result.compilation_success = False
            failed_result.errors = gate_report.blocking_failures or [
                "Blocking quality gates did not pass",
            ]
            yield failed_result.to_dict()
            out_state["terminated"] = True
            return

        session.mark_stage("gates", "done")

    out_state["terminated"] = False
    out_state["gate_report"] = gate_report
    out_state["docx_file"] = current_docx


async def run_finalize_stage(
    *,
    work_dir: Path,
    output_dir: Path,
    docx_file: Path,
    gate_report: Any,
    store: ArtifactStore,
    session: Any,
    budget: Any,
    task_id: str | None,
    run_review: bool,
    total_start: float,
    agent_runner: Callable[..., AsyncGenerator[dict[str, Any], None]],
    cancelled_fn: Callable[[], bool],
) -> AsyncGenerator[dict[str, Any], None]:
    """Copy approved manuscript to ``final/``, generate evidence trace, run optional review, and emit final result."""
    session.mark_stage("finalize", "running")
    yield _p("[Phase 4] Finalizing...", "finalization")

    final_dir = output_dir / "final"
    final_dir.mkdir(exist_ok=True)
    final_docx = final_dir / "manuscript.docx"
    shutil.copy2(docx_file, final_docx)
    final_hash, final_deps = _inputs_digest(store, ["draft_docx", "gates_report.json"])
    store.register(
        "manuscript.docx",
        final_docx,
        stage="finalize",
        inputs_hash=final_hash,
        depends_on=final_deps,
    )

    if run_review and not cancelled_fn():
        try:
            box: list[Any] = []
            async for frame in agent_runner(
                "review",
                _REVIEW_PROMPT.format(output_dir=output_dir, docx_file=final_docx),
                "Review the paper document and write PEER_REVIEW.md and SUMMARY.md.",
                box, auto_continue=False, max_continuations=8,
            ):
                yield frame
        except Exception as e:  # review is best-effort
            yield _t(f"  [Review] skipped: {e}")

    total_duration = time.time() - total_start
    session.mark_stage("finalize", "done", artifacts=["manuscript.docx"])
    session.finish("complete", budget.snapshot())
    yield _p(f"Pipeline complete in {total_duration:.0f}s "
             f"(gates: {'PASS' if gate_report.passed else 'PARTIAL'}, "
             f"cost ${budget.state.cost_usd:.2f})", "complete")

    from ..api import _build_paper_result  # lazy to avoid circular import
    from ..utils import scan_paper_directory
    file_info = scan_paper_directory(output_dir)
    yield _build_paper_result(output_dir, file_info).to_dict()


async def run_assemble_stage(
    *,
    plan: OrchestrationPlan,
    work_dir: Path,
    output_dir: Path,
    sources_dir: Path,
    figures_dir: Path,
    store: ArtifactStore,
    session: Any,
    budget: Any,
    idea_block: str,
    analysis_block: str,
    analysis_dep_keys: list[str],
    instructions_for: Callable[[str], str],
    agent_runner: Callable[..., AsyncGenerator[dict[str, Any], None]],
    cancelled_fn: Callable[[], bool],
    out_state: dict[str, Any],
) -> AsyncGenerator[dict[str, Any], None]:
    """Execute Phase 3 paper assembly, BibTeX fallback merge, and artifact registration."""
    docx_file = output_dir / "drafts" / "v1_draft.docx"
    bib_file = output_dir / "references" / "references.bib"

    def _summaries_text() -> str:
        parts = []
        for s in plan.sections:
            safe = _sanitize_filename(s.name, default="section")
            key = f"summary_{safe}"
            entry = store.get(key)
            if entry and Path(entry.path).exists():
                body = Path(entry.path).read_text(encoding="utf-8")[:6_000]
                parts.append(f"### {s.title}\nFile: {entry.path}\n{body}")
        return "\n\n".join(parts) or "(no summaries found)"

    assemble_dep_keys = [
        *(f"summary_{_sanitize_filename(s.name, default='section')}" for s in plan.sections),
        *(f"bib_{_sanitize_filename(s.name, default='section')}" for s in plan.sections),
        *(
            f"figure_{_sanitize_filename(fg.filename or f'{fg.name}.png', default='figure.png')}"
            for fg in plan.figures
        ),
        *analysis_dep_keys,
    ]
    assemble_inputs_hash, assemble_deps = _inputs_digest(store, assemble_dep_keys)

    draft_entry = store.get("draft_docx")
    candidate_docx = Path(draft_entry.path) if draft_entry is not None else docx_file
    assemble_resumed = bool(
        store.is_valid("draft_docx")
        and candidate_docx.exists()
        and draft_entry is not None
        and draft_entry.inputs_hash == assemble_inputs_hash
    )
    if not assemble_resumed and draft_entry is not None:
        store.invalidate("draft_docx", "references_bib", "gates_report.json")
        for stale_path in {docx_file, candidate_docx, bib_file}:
            try:
                stale_path.unlink(missing_ok=True)
            except OSError as exc:
                LOG.warning("清理陈旧组装产物失败 (%s): %s", stale_path, exc)

    if assemble_resumed:
        docx_file = candidate_docx
        session.mark_stage("assemble", "skipped")
        yield ProgressUpdate(
            message="[resume] Assembly draft loaded from artifacts.",
            stage="writing",
            details={"step_id": "assemble", "status": "resumed"},
        ).to_dict()
        yield _t("  [Assembly] Resumed existing draft.")
        assemble_result = LoopResult(text_output="Resumed existing draft.")
    else:
        session.mark_stage("assemble", "running")
        yield _p("[Phase 3] Assembling paper...", "writing")
        produced_summaries = sum(
            1
            for s in plan.sections
            if (entry := store.get(f"summary_{_sanitize_filename(s.name, default='section')}"))
            and Path(entry.path).exists()
        )
        budget_exhausted = bool(
            budget.limits.max_total_tokens
            and budget.state.total_tokens >= budget.limits.max_total_tokens
        )
        if (len(plan.sections) > 0 and produced_summaries == 0) or budget_exhausted:
            if budget_exhausted:
                err_msg = (
                    f"Budget exhausted before assembly ({budget.state.total_tokens:,}/"
                    f"{budget.limits.max_total_tokens:,} tokens; "
                    f"{produced_summaries}/{len(plan.sections)} section summaries produced)"
                )
            else:
                err_msg = (
                    f"Assembly aborted: Phase 2 produced 0/{len(plan.sections)} section summaries"
                )
            session.mark_stage("assemble", "failed", error=err_msg)
            session.finish("failed", budget.snapshot())
            yield _t(f"[Assembly] FAILED: {err_msg}")
            yield {"type": "result", "status": "failed", "errors": [err_msg], "error": err_msg}
            out_state["terminated"] = True
            return

        box: list[LoopResult] = []
        assemble_prompt = _append_context_blocks(
            _ASSEMBLE_PROMPT.format(
                paper_title=plan.paper_title, paper_type=plan.paper_type,
                venue=plan.venue, total_words=plan.total_estimated_words,
                citation_target=plan.citation_target,
                sections_info="\n".join(
                    f"- {s.title}: {s.description} (~{s.estimated_words} words)"
                    for s in plan.sections),
                coherence_report=_check_section_coherence(plan, sources_dir),
                research_summaries=_summaries_text(),
                figures_info="\n".join(
                    f"- {fg.name}: {figures_dir / _sanitize_filename(fg.filename or f'{fg.name}.png', default='figure.png')}"
                    for fg in plan.figures),
                docx_file=docx_file, bib_file=bib_file,
            ),
            idea_block,
            analysis_block,
        ) + instructions_for("assemble")
        try:
            assemble_agent_kw: dict[str, Any] = {
                "auto_continue": False,
                "max_continuations": 12,
            }
            if analysis_block:
                assemble_agent_kw["pinned_context"] = analysis_block
            async for frame in agent_runner(
                "assemble",
                assemble_prompt,
                "Write a complete paper using PaperBuilder via run_python. "
                "Include all figures and references.",
                box,
                **assemble_agent_kw,
            ):
                yield frame
        except Exception as exc:
            err_msg = f"Assembly failed: {exc}"
            session.mark_stage("assemble", "failed", error=str(exc))
            session.finish("failed", budget.snapshot())
            yield _t(f"[Assembly] FAILED: {exc}")
            yield {"type": "result", "status": "failed", "errors": [err_msg], "error": err_msg}
            out_state["terminated"] = True
            return
        assemble_result = box[0]
        if cancelled_fn():
            session.finish("cancelled", budget.snapshot())
            yield _t("Cancelled.")
            out_state["terminated"] = True
            return

    project_bib = work_dir / "references" / "project_library.bib"
    if not bib_file.exists():
        bib_file.parent.mkdir(parents=True, exist_ok=True)
        sources_to_merge: list[str] = []
        for s in plan.sections:
            safe = _sanitize_filename(s.name, default="section")
            p = sources_dir / f"bib_{safe}.bib"
            if p.exists():
                sources_to_merge.append(_read_bib_text(p))
        if project_bib.is_file():
            sources_to_merge.append(_read_bib_text(project_bib))
        bib_file.write_text(_merge_bib_texts_dedup(sources_to_merge), encoding="utf-8")
    elif project_bib.is_file():
        project_bib_text = _read_bib_text(project_bib).strip()
        if project_bib_text:
            existing_bib = _read_bib_text(bib_file)
            merged_bib = _append_missing_bib_entries(existing_bib, project_bib_text)
            if merged_bib != existing_bib:
                bib_file.write_text(merged_bib, encoding="utf-8")

    if (
        not docx_file.exists()
        and not assemble_resumed
        and not cancelled_fn()
        and assemble_result.stop_reason == "max_turns"
        and not getattr(budget, "exceeded", False)
    ):
        yield _p(
            "[Assembly] 组装达到单阶段步数上限但尚未落盘 .docx，启动紧急兜底编译…",
            "writing",
        )
        rescue_box: list[Any] = []
        rescue_prompt = (
            f"EMERGENCY ASSEMBLY RESCUE: The previous assembly run reached max_turns before saving `{docx_file}`.\n"
            f"1. First check `{output_dir}` (and `drafts/`) with `glob_files` to see if an assembly script or partial draft already exists.\n"
            f"2. Do NOT re-read every source file or run exploratory checks. Immediately write and execute a concise `PaperBuilder` Python script via `run_python` to generate `{docx_file}` (incorporating existing summaries in `{sources_dir}`, figures in `{figures_dir}`, and citations in `{bib_file}`).\n"
            f"3. Confirm `{docx_file}` exists on disk and stop."
        )
        try:
            async for frame in agent_runner(
                "assemble_rescue",
                rescue_prompt,
                "Emergency rescue: immediately build and save the Word manuscript (.docx) using PaperBuilder via run_python.",
                rescue_box,
                auto_continue=False,
                max_continuations=3,
            ):
                yield frame
            if rescue_box:
                assemble_result = rescue_box[0]
        except Exception as exc:  # noqa: BLE001
            LOG.warning("Assembly rescue pass failed: %s", exc)

    if not docx_file.exists():
        assemble_err = assemble_result.error or (
            f"{assemble_result.stop_reason} (no docx produced)"
            if assemble_result.stop_reason in ("budget_exceeded", "max_turns", "loop_detected", "max_continuations")
            else "no docx produced"
        )
        session.mark_stage("assemble", "failed", error=assemble_err)
        session.finish("failed", budget.snapshot())
        err_msg = f"Assembly failed: {assemble_err}"
        yield _t(f"[Assembly] FAILED: {assemble_err}")
        yield {"type": "result", "status": "failed", "errors": [err_msg], "error": err_msg}
        out_state["terminated"] = True
        return

    if not assemble_resumed:
        store.register(
            "draft_docx",
            docx_file,
            stage="assemble",
            inputs_hash=assemble_inputs_hash,
            depends_on=assemble_deps,
        )
        if bib_file.exists():
            store.register(
                "references_bib",
                bib_file,
                stage="assemble",
                inputs_hash=assemble_inputs_hash,
                depends_on=assemble_deps,
            )
        session.mark_stage("assemble", "done", artifacts=["draft_docx"])
        yield _t("  [Assembly] Paper written.")

    out_state["terminated"] = False
    out_state["docx_file"] = docx_file
    out_state["bib_file"] = bib_file
    out_state["assemble_resumed"] = assemble_resumed
    out_state["assemble_inputs_hash"] = assemble_inputs_hash
    out_state["assemble_deps"] = assemble_deps
