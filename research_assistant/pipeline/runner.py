"""Pipeline state machine — resumable, gated document generation.

Stages:
    PLAN -> RESEARCH(parallel) + FIGURES(parallel) -> ASSEMBLE
         -> GATES -> (REVISION <= N) -> FINALIZE

Every stage writes content-addressed artifacts (see artifacts.ArtifactStore);
on resume, stages whose artifacts are unchanged are skipped. A single
BudgetGuard and cancel_event span all sub-agents. Yields the same
progress/text/result dict shapes as the legacy orchestrator so hosts can
consume either interchangeably.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import importlib.util
import json
import logging
import os
import re
import shutil
import time
import uuid
from collections.abc import AsyncGenerator, Callable, Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ..agent import AgentResult as LoopResult
from ..agent import RunConfig, run_agent
from ..config import get_fast_model, get_writing_model
from ..core import execution_contract_addendum
from ..kernel.approval import ToolApprovalRequest, resolve_approval
from ..kernel.budget import BudgetGuard, BudgetLimits
from ..kernel.events import AgentEvent, EventKind, HookBus
from ..llm.base import LLMClient
from ..llm.factory import create_llm_client
from ..models import IdeaSpec, ProgressStage, ProgressUpdate, TextUpdate
from .artifacts import PIPELINE_STAGE_ORDER, ArtifactStore, normalize_pipeline_stage
from .plan import OrchestrationPlan, SectionPlan, _parse_plan, _sanitize_filename
from .prompts import _ANALYSIS_PROMPT, _FIGURE_PROMPT, _PLANNER_PROMPT, _RESEARCH_PROMPT

LOG = logging.getLogger(__name__)

_ASSEMBLE_PROMPT = """Write the complete paper using python-docx via the run_python tool.

Title: {paper_title}
Type: {paper_type}
Venue: {venue}
Target words: {total_words}
Target citations: {citation_target}

Sections: {sections_info}
Pre-assembly coherence check:
{coherence_report}

Research summaries (read the full files with read_file before writing):
{research_summaries}
Figures: {figures_info}

Merge every BibTeX entry from these files into ONE file: {bib_file}
Then create the .docx at: {docx_file}

Exact PaperBuilder API (do NOT inspect source code with inspect.getsource):
- `PaperBuilder(title: str, authors: list[str] | None = None, abstract: str | None = None, affiliation: str | None = None, template: str = "default", keywords: list[str] | None = None, language: str = "auto")`
- `.add_section(title: str, content: str, level: int = 1, label: str | None = None) -> None`  (inline `**bold**`/`*italic*` supported)
- `.add_figure(image_path: str, caption: str, label: str | None = None, width_inches: float | None = None) -> None`
- `.add_table(headers: list[str], rows: list[list[str]], caption: str | None = None, label: str | None = None) -> None`
- `.add_references_from_bibtex(bib_path: str, deduplicate: bool = True) -> None`  (deduplicates + resolves `[bib_key]` in prose into `[1]`, `[2, 5]`)
- `.save(path: str) -> str`

Strict manuscript quality & formatting rules:
- NEVER use placeholder author/affiliation strings like `"Author Name"`, `"[Author Name]"`, or `"Department of Civil Engineering"`; pass `authors=None, affiliation=None` unless real user-supplied names exist.
- Always supply 4-6 concise `keywords=[...]` alongside `abstract=...` to `PaperBuilder(...)`.
- For Chinese titles, `PaperBuilder` automatically localizes headings/captions (`摘要`, `关键词`, `图1`, `表1`, `参考文献`); pass descriptive captions WITHOUT `"图1 "` / `"表1 "` / `"Figure 1."` / `"Table 1."` prefixes, and NEVER write a duplicate caption paragraph or Markdown `| ... |` table before `add_table`/`add_figure`.
- Insert figures and tables in strictly ascending order (`1, 2, 3, ...`) and ensure EVERY `表N`/`图N` mentioned in prose is actually added via `add_table`/`add_figure`.
- Keep all `[bib_key]` citations consistent with `{bib_file}`; `PaperBuilder.save()` converts them to `[n]` automatically when `add_references_from_bibtex` has been called.
- Write pure formal academic prose ONLY: strip internal drafting/meta notes (e.g. `"摘要与全文组装"`, `"本文核心贡献一"`, `"本文独创小节"`, `"无DOI，正文引述、不入参考文献"`, `"属灰色文献，读者引用时应注意甄别"`).

Recommended low-turn, truncation-safe workflow:
1. Turn 1: run ONE `run_python` script to merge & deduplicate `sources/bib_*.bib` into `{bib_file}` (do NOT print or inspect all entries line-by-line across multiple turns).
2. Turns 2-N: write each section incrementally into small files under `.scratch/sec_<n>.md` (keep every `write_file` call under ~5,000 chars so tool-call JSON never hits the 16k output-token truncation limit).
3. Final build: run ONE `run_python` script using `PaperBuilder`:
```python
from research_assistant.docgen import PaperBuilder
paper = PaperBuilder("{paper_title}", abstract=abstract_text, keywords=keywords_list)
# read .scratch/sec_*.md -> paper.add_section(...), add_table(...), add_figure(...)
paper.add_references_from_bibtex(r"{bib_file}")
paper.save(r"{docx_file}")
```

Cite only papers present in the BibTeX files. Every section must be written in full."""

_REVISION_PROMPT = """The generated paper FAILED quality gates. Fix it.

Paper directory: {output_dir}
Document: {docx_file}
BibTeX: {bib_file}

Gate report:
{gate_report}

Instructions:
1. read_file the gate report details above; fix EVERY listed failure
2. Regenerate the .docx via run_python (increment the version: v{n}_draft.docx is current, write v{n_next}_draft.docx)
3. Do not remove content that passed — only fix what failed"""

_REVIEW_PROMPT = """Review the finished paper in {output_dir}.

1. Read the final .docx with the read_document tool (NOT read_file — a .docx is a
   ZIP container and read_file returns binary garbage):
   file_path = {docx_file}
   read_document returns the paragraphs plus tables with paragraph anchors and a
   trailing `[共 N 段，已显示 a-b]` line. If the content is truncated, continue
   reading with offset/limit (offset = index of the next paragraph block).
2. Write {output_dir}/PEER_REVIEW.md — strengths, weaknesses, actionable fixes
3. Write {output_dir}/SUMMARY.md — what was produced, file map, how to edit"""


_CLIENT_POOL: contextvars.ContextVar[dict[tuple[str, str, str], LLMClient] | None] = (
    contextvars.ContextVar("_ra_pipeline_client_pool", default=None)
)

#: 资料库主动检索工具的提示词说明。仅在注册了该工具时追加到 research 阶段，
#: 避免模型“手里没有工具却被要求去调用”。
_SOURCE_SEARCH_PROMPT_NOTE = (
    "\n\n## 资料库检索\n"
    "如果项目资料库中有相关文献，可调用 `search_project_sources` 按需检索"
    "（可多次、每次换关键词）。检索结果带文件名与页码，引用时请标注锚点。"
    "不要只看开场注入的检索块。"
)


def _is_research_stage(stage_name: str) -> bool:
    """research 阶段名形如 ``research_<section>``；兼容裸 ``research``。"""
    return stage_name == "research" or stage_name.startswith("research_")


def _stage_model(stage_name: str, primary_model: str) -> str:
    """Select per-stage model: fast tier for plan/review, writing tier otherwise."""
    if stage_name in ("plan", "review"):
        return get_fast_model(primary_model) or primary_model
    return get_writing_model(primary_model) or primary_model


def _stage_max_turns(stage_name: str) -> int:
    """Bounded per-stage tool-loop turn ceiling to prevent runaway sub-agents."""
    if stage_name == "plan":
        return 15
    if stage_name == "analysis":
        return 15
    if stage_name.startswith("research_"):
        return 18
    if stage_name.startswith("figure_"):
        return 15
    if stage_name == "assemble":
        return 45
    if stage_name.startswith("revision_"):
        return 35
    if stage_name == "review":
        return 10
    return 40


def _stage_write_reminder_turn(stage_name: str) -> int | None:
    """Turn threshold to nudge sub-agents that haven't written any deliverable yet."""
    if stage_name == "analysis":
        return 7
    if stage_name.startswith("research_"):
        return 8
    if stage_name.startswith("figure_"):
        return 7
    if stage_name == "assemble":
        return 6
    return None


async def _run_stage_agent(
    stage_name: str,
    prompt: str,
    system_prompt: str,
    *,
    model: str,
    work_dir: Path,
    api_key: str | None,
    base_url: str | None,
    provider: str | None,
    budget: BudgetGuard,
    hooks: HookBus,
    cancel_event: asyncio.Event | None,
    auto_continue: bool = True,
    max_continuations: int = 10,
    approver: Any | None = None,
    session_log: Any | None = None,
    steer_queue: asyncio.Queue | None = None,
    write_anchor: str | None = None,
    llm_client: LLMClient | None = None,
    source_store: Any | None = None,
    pinned_context: str | list[str] = "",
) -> LoopResult:
    """One sub-agent run inside the pipeline, sharing budget/hooks/cancel."""
    owns_client = False
    if llm_client is None:
        pool = _CLIENT_POOL.get()
        pool_key = (model, provider or "", base_url or "")
        if pool is not None:
            llm_client = pool.get(pool_key)
            if llm_client is None:
                llm_client = create_llm_client(
                    api_key=api_key, base_url=base_url, model=model, provider=provider,
                )
                pool[pool_key] = llm_client
        else:
            llm_client = create_llm_client(
                api_key=api_key, base_url=base_url, model=model, provider=provider,
            )
            owns_client = True
    tools = _tools_for(
        work_dir,
        write_anchor,
        source_store=source_store,
        stage_name=stage_name,
        model=model,
    )
    from ..mcp_client import attach_configured_mcp

    await attach_configured_mcp(tools)
    _sync_allowed_tools(tools, stage_name=stage_name)
    try:
        # 工具已注册就必须让模型知道（否则第一轮不会想到调用）。资料库检索
        # 只在 research 阶段有实际价值：先搜资料库再补外网检索。
        if source_store is not None and _is_research_stage(stage_name):
            system_prompt = system_prompt + _SOURCE_SEARCH_PROMPT_NOTE
        from ..prompts import RESEARCH_RIGOR_BLOCK, render_available_skills_block

        if "<research_rigor>" not in system_prompt and RESEARCH_RIGOR_BLOCK:
            system_prompt = system_prompt + "\n\n" + RESEARCH_RIGOR_BLOCK
        if "<available_skills>" not in system_prompt:
            skills_block = render_available_skills_block(work_dir)
            if skills_block:
                system_prompt = system_prompt + "\n\n" + skills_block
        return await run_agent(
            prompt=prompt,
            # R12 P1：全部阶段在此单点收口注入执行契约（含 resume 重放）
            system_prompt=system_prompt + execution_contract_addendum(),
            llm_client=llm_client,
            tools=tools,
            config=RunConfig(
                max_turns=_stage_max_turns(stage_name),
                budget=budget,
                hooks=hooks,
                cancel_event=cancel_event,
                auto_continue=auto_continue,
                max_continuations=max_continuations,
                approver=approver,
                session_log=session_log,
                write_reminder_turn=_stage_write_reminder_turn(stage_name),
                pinned_context=pinned_context,
            ),
            steer_queue=steer_queue,  # B4: 中途转向注入当前子代理
        )
    finally:
        if owns_client:
            await llm_client.close()
        await tools.close()


_READONLY_STAGE_EXCLUDED_TOOLS = frozenset({"bash", "run_python"})


def _sync_allowed_tools(registry: Any, *, stage_name: str | None = None) -> None:
    """Sync ``registry.allowed_tools`` for Playwright availability and stage role.

    Excludes ``browser`` when Playwright is absent and excludes ``bash`` and
    ``run_python`` during read-only ``plan`` and ``review`` stages, without
    dropping declarative/MCP extensions.

    Must run after ``attach_configured_mcp(registry)`` as well as in
    ``_tools_for``, because computing a static ``allowed_tools`` set from
    ``TOOL_DEFINITIONS`` before MCP tools attach silently hides all
    ``mcp_*`` extensions.
    """
    excluded: set[str] = set()
    if importlib.util.find_spec("playwright") is None:
        excluded.add("browser")
    if stage_name in ("plan", "review"):
        excluded.update(_READONLY_STAGE_EXCLUDED_TOOLS)
    if excluded:
        from ..tools.registry import TOOL_DEFINITIONS

        allowed = {
            str(td["name"]) for td in TOOL_DEFINITIONS if td.get("name") not in excluded
        }
        allowed.update(registry.extensions.keys())
        registry.allowed_tools = frozenset(allowed)
    else:
        registry.allowed_tools = None


def _tools_for(
    work_dir: Path,
    write_anchor: str | None = None,
    source_store: Any | None = None,
    stage_name: str | None = None,
    *,
    model: str | None = None,
):
    """阶段工具集：sandbox 恒为工作区根；write_anchor 与 exec_cwd 均归巢论文目录。

    ``source_store`` 非 None 时额外注册只读检索工具 ``search_project_sources``
    （见 ``tools/source_tools.py``），让阶段 Agent 在写完前几节后能换关键词重查
    资料库；为 None（未配置资料库）时工具面与旧行为完全一致。
    """
    from ..tools.factory import build_tool_registry

    registry = build_tool_registry(
        work_dir,
        output_dir=write_anchor,
        source_store=source_store,
        enable_mcp=False,
        model=model,
    )
    _sync_allowed_tools(registry, stage_name=stage_name)
    return registry


def _p(msg: str, stage: ProgressStage) -> dict:
    return ProgressUpdate(message=msg, stage=stage).to_dict()


def _t(content: str) -> dict:
    return TextUpdate(content=f"{content}\n").to_dict()


def _append_context_blocks(prompt: str, *blocks: str) -> str:
    """Append non-empty context blocks (idea spec, retrieval, data files) to a stage prompt."""
    extras = [b.strip() for b in blocks if b and b.strip()]
    if not extras:
        return prompt
    return prompt + "\n\n" + "\n\n".join(extras)


def _discover_data_files(
    work_dir: Path,
    data_files: Sequence[str | Path] | None = None,
) -> list[Path]:
    """Discover empirical data files from *data_files* and ``work_dir / 'data'``."""
    found: list[Path] = []
    seen: set[Path] = set()

    def _add(cand: Path) -> None:
        try:
            resolved = cand.resolve()
        except OSError:
            return
        if resolved in seen or not resolved.is_file():
            return
        seen.add(resolved)
        found.append(resolved)

    for raw in data_files or ():
        p = Path(raw)
        if not p.is_absolute():
            p = work_dir / p
        _add(p)

    data_dir = work_dir / "data"
    if data_dir.is_dir():
        for p in sorted(data_dir.rglob("*")):
            if not p.is_file():
                continue
            rel_parts = p.relative_to(data_dir).parts
            if any(part.startswith(".") for part in rel_parts):
                continue
            _add(p)

    return found


def _build_analysis_context_block(metrics_file: Path, summary_file: Path) -> str:
    """Build an upstream context block from ``metrics.json`` and ``analysis_summary.md``."""
    parts = [
        "## Empirical Analysis Results (Upstream Input)",
        f"Metrics JSON: {metrics_file}",
    ]
    if summary_file.is_file():
        parts.append(f"Analysis Summary: {summary_file}")

    if metrics_file.is_file():
        try:
            raw_metrics = metrics_file.read_text(encoding="utf-8")
            parsed = json.loads(raw_metrics)
            if isinstance(parsed, dict):
                core_payload = {
                    k: parsed[k]
                    for k in ("datasets", "metrics", "tables")
                    if k in parsed
                } or parsed
                metrics_snippet = json.dumps(core_payload, indent=2, ensure_ascii=False)[:3500]
            else:
                metrics_snippet = raw_metrics[:3500]
        except Exception:
            metrics_snippet = metrics_file.read_text(encoding="utf-8", errors="replace")[:3500]
        parts.append(f"### Core Metrics (`metrics.json`)\n```json\n{metrics_snippet}\n```")

    if summary_file.is_file():
        summary_text = summary_file.read_text(encoding="utf-8", errors="replace").strip()[:3500]
        if summary_text:
            parts.append(f"### Statistical & Table Summary\n{summary_text}")

    return "\n\n".join(parts)


def _format_stage_instructions(
    stage_instructions: dict[str, str] | str | None,
    stage_key: str,
) -> str:
    """Resolve user revision instructions for *stage_key* and format as prompt addendum."""
    if stage_instructions is None:
        return ""
    if isinstance(stage_instructions, str):
        text = stage_instructions.strip()
        if not text:
            return ""
        return f"\n\n## User Revision Instructions (MUST FOLLOW)\n{text}"
    if not isinstance(stage_instructions, dict):
        return ""

    matched: list[str] = []
    seen: set[str] = set()
    for raw_k, raw_v in stage_instructions.items():
        k = str(raw_k or "").strip()
        v = str(raw_v or "").strip()
        if not k or not v:
            continue
        k_prefix = k.rstrip("_")
        is_match = (
            k == stage_key
            or k in ("*", "all", "global", "default")
            or (k == "planning" and stage_key == "plan")
            or (k == "writing" and stage_key == "assemble")
            or (k == "figures" and stage_key.startswith("figure_"))
            or (k == "research_figures" and stage_key.startswith(("research_", "figure_")))
            or (bool(k_prefix) and stage_key.startswith(f"{k_prefix}_"))
            or stage_key == f"research_{k}"
            or stage_key == f"figure_{k}"
        )
        if is_match and v not in seen:
            seen.add(v)
            matched.append(v)
    if not matched:
        return ""
    return "\n\n## User Revision Instructions (MUST FOLLOW)\n" + "\n".join(matched)


_BIB_KEY_RE = re.compile(r"@\w+\s*\{\s*([^,\s]+)\s*,")
_FIG_REF_NUM_RE = re.compile(r"(?:图|Figure|Fig\.)\s*(\d+)", re.IGNORECASE)
_TAB_REF_NUM_RE = re.compile(r"(?:表|Table|Tab\.)\s*(\d+)", re.IGNORECASE)
_UNVERIFIED_KEY_RE = re.compile(r"UNVERIFIED\s+\[([^\]]+)\]")


def _is_accidental_abstract_section(section: SectionPlan) -> bool:
    """Return True when a planner section is an accidental standalone abstract entry."""
    norm_name = re.sub(r"[\s\-]+", "_", (section.name or "").strip().lower())
    norm_title = re.sub(r"[\s\-]+", "_", (section.title or "").strip().lower())
    return norm_name in {"abstract", "abstract_assembly"} or norm_title in {
        "abstract",
        "abstract_assembly",
        "摘要",
    }


def _filter_abstract_sections(plan: OrchestrationPlan) -> list[str]:
    """Remove accidental abstract sections from *plan.sections* in-place and return removed names."""
    kept: list[SectionPlan] = []
    removed: list[str] = []
    for section in plan.sections:
        if _is_accidental_abstract_section(section):
            removed.append(section.name or section.title)
        else:
            kept.append(section)
    plan.sections = kept
    return removed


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


def _inputs_digest(store: ArtifactStore, keys: list[str]) -> tuple[str, list[str]]:
    """Compute a deterministic hash over existing artifact hashes for *keys*."""
    h = hashlib.sha256()
    deps: list[str] = []
    for key in sorted(keys):
        entry = store.get(key)
        if entry is not None:
            deps.append(key)
            h.update(f"{key}:{entry.sha256}\n".encode())
    return h.hexdigest(), deps


def _budget_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Compute per-stage incremental budget usage from two cumulative snapshots."""
    delta = dict(after)
    for key in (
        "input_tokens",
        "output_tokens",
        "cache_creation_tokens",
        "cache_read_tokens",
        "total_tokens",
        "turns",
    ):
        delta[key] = max(0, int(after.get(key) or 0) - int(before.get(key) or 0))
    delta["cost_usd"] = round(
        max(0.0, float(after.get("cost_usd") or 0.0) - float(before.get("cost_usd") or 0.0)),
        6,
    )
    return delta


def _scale_budget_snapshot(snap: dict[str, Any], ratio: float) -> dict[str, Any]:
    """Scale a delta budget snapshot by *ratio* for parallel Phase 2 attribution."""
    out = dict(snap)
    for key in (
        "input_tokens",
        "output_tokens",
        "cache_creation_tokens",
        "cache_read_tokens",
        "total_tokens",
        "turns",
    ):
        out[key] = int(round(int(snap.get(key) or 0) * ratio))
    out["cost_usd"] = round(float(snap.get("cost_usd") or 0.0) * ratio, 6)
    return out


async def run_pipeline(
    query: str,
    model: str,
    work_dir: Path,
    output_dir: Path,
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    provider: str | None = None,
    max_parallel_sections: int = 4,
    max_parallel_figures: int = 4,
    cancel_event: asyncio.Event | None = None,
    hooks: HookBus | None = None,
    budget_limits: BudgetLimits | None = None,
    approver: Any | None = None,
    max_revision_rounds: int = 3,
    steer_queue: asyncio.Queue | None = None,
    project_instructions: str | None = None,
    retrieval_block: str = "",
    data_context: str = "",
    idea_spec: IdeaSpec | None = None,
    start_from_stage: str | None = None,
    rerun_targets: list[str] | None = None,
    stage_instructions: dict[str, str] | str | None = None,
    pause_after_plan: bool = False,
    run_review: bool = True,
    source_store: Any | None = None,
    task_id: str | None = None,
    data_files: Sequence[str | Path] | None = None,
) -> AsyncGenerator[dict[str, Any], None]:
    """Execute the full generation pipeline, yielding progress updates.

    Args:
        steer_queue: Optional queue with mid-run user steering messages (B4).
            All sub-agents share it — whoever is running at the moment consumes
            the message, mirroring the CLI steer channel semantics.
        source_store: Optional project source library. When provided, every
            stage agent gets the read-only ``search_project_sources`` tool on
            top of the static ``retrieval_block`` injection.
    """
    client_pool: dict[tuple[str, str, str], LLMClient] = {}
    pool_token = _CLIENT_POOL.set(client_pool)
    try:
        async for frame in _run_pipeline_impl(
            query,
            model,
            work_dir,
            output_dir,
            api_key=api_key,
            base_url=base_url,
            provider=provider,
            max_parallel_sections=max_parallel_sections,
            max_parallel_figures=max_parallel_figures,
            cancel_event=cancel_event,
            hooks=hooks,
            budget_limits=budget_limits,
            approver=approver,
            max_revision_rounds=max_revision_rounds,
            steer_queue=steer_queue,
            project_instructions=project_instructions,
            retrieval_block=retrieval_block,
            data_context=data_context,
            idea_spec=idea_spec,
            start_from_stage=start_from_stage,
            rerun_targets=rerun_targets,
            stage_instructions=stage_instructions,
            pause_after_plan=pause_after_plan,
            run_review=run_review,
            source_store=source_store,
            task_id=task_id,
            data_files=data_files,
        ):
            yield frame
    finally:
        try:
            _CLIENT_POOL.reset(pool_token)
        except ValueError:
            _CLIENT_POOL.set(None)
        for pooled_client in client_pool.values():
            try:
                await pooled_client.close()
            except Exception:
                pass


async def _run_pipeline_impl(
    query: str,
    model: str,
    work_dir: Path,
    output_dir: Path,
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    provider: str | None = None,
    max_parallel_sections: int = 4,
    max_parallel_figures: int = 4,
    cancel_event: asyncio.Event | None = None,
    hooks: HookBus | None = None,
    budget_limits: BudgetLimits | None = None,
    approver: Any | None = None,
    max_revision_rounds: int = 3,
    steer_queue: asyncio.Queue | None = None,
    project_instructions: str | None = None,
    retrieval_block: str = "",
    data_context: str = "",
    idea_spec: IdeaSpec | None = None,
    start_from_stage: str | None = None,
    rerun_targets: list[str] | None = None,
    stage_instructions: dict[str, str] | str | None = None,
    pause_after_plan: bool = False,
    run_review: bool = True,
    source_store: Any | None = None,
    task_id: str | None = None,
    data_files: Sequence[str | Path] | None = None,
) -> AsyncGenerator[dict[str, Any], None]:
    from ..api import usage_ticks  # lazy: api 与本模块互相延迟导入避免循环
    from ..constants import OUTPUT_SUBDIRS

    total_start = time.time()
    # 项目长期指令：注入到每个子代理的系统提示（单点收口）。
    from ..kernel.memory import build_memory_store
    from ..tools.memory_tools import memory_prompt_section

    context_text = (project_instructions or "").strip()
    project_context = (
        f"\n\n# 项目长期指令（用户为整个研究项目设定，所有阶段必须遵守）\n{context_text}"
        if context_text
        else ""
    )
    project_context += memory_prompt_section(build_memory_store(work_dir))
    work_dir = Path(work_dir)
    output_dir = Path(output_dir)
    for subdir in OUTPUT_SUBDIRS:
        (output_dir / subdir).mkdir(parents=True, exist_ok=True)

    store = ArtifactStore(output_dir)
    from ..session.store import SessionStore, StageRecord

    normalized_start = normalize_pipeline_stage(start_from_stage) if start_from_stage else None
    has_existing_run = (output_dir / SessionStore.RUN_FILE).exists()
    has_checkpoints = bool(store._entries)
    if has_existing_run and (normalized_start is not None or has_checkpoints):
        session = SessionStore(output_dir)
        if not session.state.session_id:
            session = SessionStore.create(output_dir, query=query, model=model, mode="pipeline")
        else:
            session.state.query = query
            session.state.model = model
            session.state.mode = "pipeline"
            session.state.status = "running"
            session.save()
    else:
        session = SessionStore.create(output_dir, query=query, model=model, mode="pipeline")

    hooks = hooks or HookBus()
    budget = BudgetGuard(limits=budget_limits or BudgetLimits.from_env(), model=model)
    phase2_tasks: list[asyncio.Task[Any]] = []

    try:
        def _cancelled() -> bool:
            return cancel_event is not None and cancel_event.is_set()

        if _cancelled():
            session.finish("cancelled", budget.snapshot())
            yield _t("Cancelled before start.")
            return

        if normalized_start is not None:
            invalidated = store.invalidate_from_stage(normalized_start, targets=rerun_targets)
            session.log_event(
                "stage_invalidated",
                {
                    "stage": normalized_start,
                    "targets": list(rerun_targets or []),
                    "keys": invalidated,
                },
            )
            start_idx = PIPELINE_STAGE_ORDER.index(normalized_start)
            for st in PIPELINE_STAGE_ORDER[start_idx:]:
                session.state.stages[st] = asdict(StageRecord())
            session.save()
            keys_label = ", ".join(invalidated) if invalidated else "(none)"
            yield _p(
                f"[rerun] Invalidated from stage '{normalized_start}': {keys_label}",
                "initialization",
            )

        def _instructions_for(stage_key: str) -> str:
            return _format_stage_instructions(stage_instructions, stage_key)

        def _stage_kwargs(stage_key: str, **kw: Any) -> dict[str, Any]:
            kwargs = dict(
                model=_stage_model(stage_key, model), work_dir=work_dir,
                api_key=api_key, base_url=base_url, provider=provider,
                budget=budget, hooks=hooks, cancel_event=cancel_event,
                approver=approver,
                # B4: 并行研究/图表阶段共享同一转向队列——谁在运行谁消费。
                steer_queue=steer_queue,
                # R12 P2/B5：杂散相对写自然落入论文目录（exec_cwd 不动）
                write_anchor=str(output_dir),
                session_log=session,  # SessionStore has .log()
                **kw,
            )
            # 资料库主动检索（诊断遗留项 ①）。仅在真的配置了资料库时下传，
            # 未配置时保持既有调用形状：既有测试/宿主 monkeypatch 的
            # _run_stage_agent 签名无需感知新参数即可继续工作。
            if source_store is not None:
                kwargs["source_store"] = source_store
            return kwargs

        async def _run_stage(
            stage: str, prompt: str, system_prompt: str, **kw: Any,
        ) -> LoopResult:
            result = await _run_stage_agent(
                stage, prompt, system_prompt + project_context, **_stage_kwargs(stage, **kw),
            )
            session.log_event(f"stage_{stage}", {
                "stop_reason": result.stop_reason, "turns": result.turns,
                "tokens": result.token_usage.input_tokens + result.token_usage.output_tokens,
                "duration_seconds": round(result.duration_seconds, 3),
            })
            return result

        async def _agent(
            stage: str, prompt: str, system_prompt: str, out: list, **kw: Any,
        ) -> AsyncGenerator[dict[str, Any], None]:
            """Run one top-level stage, streaming budget usage frames meanwhile (B5).

            The :class:`LoopResult` is appended to *out* — callers pass a fresh
            one-element list and read ``out[0]`` after the loop (an async generator
            cannot both yield frames and return the result cleanly).
            """
            snap_before = budget.snapshot()
            task = asyncio.ensure_future(_run_stage(stage, prompt, system_prompt, **kw))
            async for frame in usage_ticks(task, budget):
                yield frame
            out.append(task.result())
            snap_after = budget.snapshot()
            stage_agent_id = "gates" if stage == "revision" else stage
            yield {
                "type": "usage",
                "agent_id": stage_agent_id,
                "budget": _budget_delta(snap_before, snap_after),
            }
            yield {"type": "usage", "budget": snap_after}

        idea_block = idea_spec.to_prompt_block() if idea_spec is not None else ""
        retrieval_text = retrieval_block.strip()
        data_text = data_context.strip()

        # ------------------------------------------------------------------ PLAN
        plan: Any = None
        plan_entry = store.get("plan.json")
        if store.is_valid("plan.json") and plan_entry is not None:
            data = json.loads(Path(plan_entry.path).read_text(encoding="utf-8"))
            plan = _parse_plan(json.dumps(data))
            _filter_abstract_sections(plan)
            session.mark_stage("plan", "skipped")
            yield ProgressUpdate(
                message="[resume] Plan loaded from artifacts.",
                stage="planning",
                details={"step_id": "plan", "status": "resumed"},
            ).to_dict()
        else:
            session.mark_stage("plan", "running")
            yield _p("[Phase 1] Planning paper structure...", "planning")
            box: list[LoopResult] = []
            plan_prompt = _append_context_blocks(
                _PLANNER_PROMPT.format(query=query),
                idea_block,
                retrieval_text,
                data_text,
            ) + _instructions_for("plan")
            try:
                async for frame in _agent(
                    "plan", plan_prompt,
                    "You are a planning agent. Output only valid JSON.",
                    box, auto_continue=False, max_continuations=5,
                ):
                    yield frame
            except Exception as exc:
                err_msg = f"Planning failed: {exc}"
                session.mark_stage("plan", "failed", error=str(exc))
                session.finish("failed", budget.snapshot())
                yield _t(err_msg)
                yield {"type": "result", "status": "failed", "errors": [err_msg], "error": err_msg}
                return
            result = box[0]
            if _cancelled():
                session.finish("cancelled", budget.snapshot())
                yield _t("Cancelled.")
                return
            try:
                if not result.success or not result.text_output.strip():
                    raise ValueError(result.error or "empty planner output")
                plan = _parse_plan(result.text_output)
            except Exception as e:
                session.mark_stage("plan", "failed", error=str(e))
                session.finish("failed", budget.snapshot())
                err_msg = f"Planning failed: {e}"
                yield _t(err_msg)
                yield {"type": "result", "status": "failed", "errors": [err_msg], "error": err_msg}
                return
            _filter_abstract_sections(plan)
            plan_file = output_dir / ".ra" / "artifacts" / "plan.json"
            plan_file.parent.mkdir(parents=True, exist_ok=True)
            plan_file.write_text(json.dumps({
                "paper_title": plan.paper_title, "paper_type": plan.paper_type,
                "venue": plan.venue,
                "sections": [{"name": s.name, "title": s.title, "description": s.description,
                              "estimated_words": s.estimated_words,
                              "search_queries": s.search_queries} for s in plan.sections],
                "figures": [{"name": fg.name, "description": fg.description, "type": fg.type,
                             "filename": fg.filename} for fg in plan.figures],
                "total_estimated_words": plan.total_estimated_words,
                "citation_target": plan.citation_target,
            }, indent=2, ensure_ascii=False), encoding="utf-8")
            store.register("plan.json", plan_file, stage="plan")
            session.mark_stage("plan", "done", artifacts=["plan.json"])

        yield _t(f"Plan: {plan.paper_title} "
                 f"({len(plan.sections)} sections, {len(plan.figures)} figures)")

        if pause_after_plan and approver is not None and normalized_start in (None, "plan"):
            req = ToolApprovalRequest(
                tool_name="plan_approval",
                arguments={
                    "paper_title": plan.paper_title,
                    "sections": [s.title for s in plan.sections],
                    "figures": [fg.name for fg in plan.figures],
                    "total_estimated_words": plan.total_estimated_words,
                },
                turn=0,
                reason="Approve paper plan before launching research and figure agents",
                agent_id="pipeline",
                agent_role="planner",
                request_id=uuid.uuid4().hex,
            )
            await hooks.emit(AgentEvent(
                EventKind.APPROVAL_REQUESTED,
                turn=0,
                tool_name="plan_approval",
                payload={"summary": req.summary(), "agent_id": "pipeline", "role": "planner"},
            ))
            session.log_event("plan_approval_requested", req.arguments)
            yield ProgressUpdate(
                message="Waiting for plan approval...",
                stage="planning",
                details={"step_id": "plan_approval", "status": "waiting_approval"},
            ).to_dict()
            approved, approval_note = await resolve_approval(approver, req)
            await hooks.emit(AgentEvent(
                EventKind.APPROVAL_RESOLVED,
                turn=0,
                tool_name="plan_approval",
                payload={"approved": approved, "note": approval_note},
            ))
            session.log_event("plan_approval_resolved", {"approved": approved, "note": approval_note})
            if not approved:
                session.mark_stage("plan", "cancelled", error=approval_note)
                session.finish("cancelled", budget.snapshot())
                yield _t(f"Cancelled: plan not approved ({approval_note}).")
                return

        sources_dir = output_dir / "sources"
        figures_dir = output_dir / "figures"

        # ------------------------------------------------- ANALYSIS (empirical)
        discovered_data = _discover_data_files(work_dir, data_files)
        analysis_block = ""
        analysis_dep_keys: list[str] = []
        if discovered_data:
            metrics_file = sources_dir / "metrics.json"
            analysis_summary_file = sources_dir / "analysis_summary.md"
            if store.all_valid("analysis_metrics", "analysis_summary") and metrics_file.exists():
                analysis_block = _build_analysis_context_block(metrics_file, analysis_summary_file)
                yield ProgressUpdate(
                    message="[resume] Empirical analysis metrics loaded from artifacts.",
                    stage="research",
                    details={"step_id": "analysis", "status": "resumed"},
                ).to_dict()
            else:
                yield ProgressUpdate(
                    message=f"[Phase 2a] Running empirical data analysis ({len(discovered_data)} file(s))...",
                    stage="research",
                    details={"step_id": "analysis"},
                ).to_dict()
                analysis_box: list[LoopResult] = []
                analysis_prompt = _append_context_blocks(
                    _ANALYSIS_PROMPT.format(
                        paper_title=plan.paper_title,
                        venue=plan.venue,
                        data_files="\n".join(f"- {p}" for p in discovered_data),
                        sections_info="\n".join(
                            f"- {s.title}: {s.description}" for s in plan.sections
                        ),
                        figures_info="\n".join(
                            f"- {fg.name}: {fg.description}" for fg in plan.figures
                        ) or "(none)",
                        metrics_file=metrics_file,
                        summary_file=analysis_summary_file,
                    ),
                    idea_block,
                    data_text,
                ) + _instructions_for("analysis")
                try:
                    async for frame in _agent(
                        "analysis",
                        analysis_prompt,
                        "You are a quantitative data analysis agent. Compute real statistics from data files and write metrics.json.",
                        analysis_box,
                        auto_continue=False,
                        max_continuations=5,
                    ):
                        yield frame
                except Exception as exc:
                    store.invalidate("analysis_metrics", "analysis_summary")
                    yield _t(f"  [analysis] FAILED: {exc}")
                else:
                    if _cancelled():
                        session.finish("cancelled", budget.snapshot())
                        yield _t("Cancelled.")
                        return
                    analysis_res = analysis_box[0]
                    if analysis_res.success and metrics_file.exists():
                        store.register("analysis_metrics", metrics_file, stage="research_figures")
                        if analysis_summary_file.exists():
                            store.register("analysis_summary", analysis_summary_file, stage="research_figures")
                        analysis_block = _build_analysis_context_block(metrics_file, analysis_summary_file)
                        yield _t(f"  [analysis] OK: {metrics_file.name} ({analysis_res.duration_seconds:.1f}s)")
                    else:
                        store.invalidate("analysis_metrics", "analysis_summary")
                        yield _t(f"  [analysis] FAILED: {analysis_res.error or 'metrics.json missing'}")

            if store.is_valid("analysis_metrics"):
                analysis_dep_keys.append("analysis_metrics")
            if store.is_valid("analysis_summary"):
                analysis_dep_keys.append("analysis_summary")

        # ------------------------------------------------- RESEARCH + FIGURES
        resumed_sections = sum(
            1
            for s in plan.sections
            if store.all_valid(
                f"summary_{_sanitize_filename(s.name, default='section')}",
                f"bib_{_sanitize_filename(s.name, default='section')}",
            )
        )
        resumed_figures = sum(
            1
            for fg in plan.figures
            if store.is_valid(
                f"figure_{_sanitize_filename(fg.filename or f'{fg.name}.png', default='figure.png')}"
            )
        )
        pending_sections = len(plan.sections) - resumed_sections
        pending_figures = len(plan.figures) - resumed_figures
        resumed_total = resumed_sections + resumed_figures

        session.mark_stage("research_figures", "running")
        if pending_sections == 0 and pending_figures == 0:
            yield ProgressUpdate(
                message=(
                    f"[Phase 2] {pending_sections} research + {pending_figures} figure agents "
                    f"({resumed_total} resumed)..."
                ),
                stage="research",
                details={"step_id": "research", "status": "resumed"},
            ).to_dict()
            if plan.figures:
                yield ProgressUpdate(
                    message="[resume] Figures loaded from artifacts.",
                    stage="research",
                    details={"step_id": "figures", "status": "resumed"},
                ).to_dict()
        elif pending_sections == 0 and pending_figures > 0:
            yield ProgressUpdate(
                message=(
                    f"[Phase 2] {pending_sections} research + {pending_figures} figure agents "
                    f"({resumed_total} resumed)..."
                ),
                stage="research",
                details={"step_id": "figures"},
            ).to_dict()
        elif resumed_total > 0:
            yield _p(
                f"[Phase 2] {pending_sections} research + {pending_figures} figure agents "
                f"({resumed_total} resumed)...",
                "research",
            )
        else:
            yield _p(
                f"[Phase 2] {len(plan.sections)} research + "
                f"{len(plan.figures)} figure agents...",
                "research",
            )

        sem = asyncio.Semaphore(max_parallel_sections + max_parallel_figures)
        phase2_token_cap = (
            int(budget.limits.max_total_tokens * 0.72)
            if budget.limits.max_total_tokens
            else None
        )

        def _phase2_budget_hit() -> bool:
            return (
                phase2_token_cap is not None
                and budget.state.total_tokens >= phase2_token_cap
            )

        async def _limited(coro):
            entered = False
            try:
                async with sem:
                    if _phase2_budget_hit():
                        coro.close()
                        return (
                            "phase2_reserve",
                            False,
                            "skipped (reserved 28% budget for assembly)",
                            0.0,
                        )
                    entered = True
                    return await coro
            except BaseException:
                if not entered:
                    coro.close()
                raise

        async def _research_one(s):
            safe = _sanitize_filename(s.name, default="section")
            summary_key, bib_key = f"summary_{safe}", f"bib_{safe}"
            if store.all_valid(summary_key, bib_key):
                return (s.name, True, "resumed", 0.0)
            started = time.time()
            out_bib = sources_dir / f"bib_{safe}.bib"
            out_sum = sources_dir / f"summary_{safe}.md"
            hygiene_note = (
                "\n\nWorkspace hygiene rules:\n"
                "- If `sources/prior_chat/INDEX.md` exists, read `INDEX.md` first and use `grep_search` for your section's keywords (read at most 2-3 relevant files; NEVER read all `prior_chat` files).\n"
                "- Aim to finish reading within 6 turns and write BOTH target files (BibTeX + summary) by turn 10.\n"
                "- Put any temporary scripts or API cache JSON files inside `.scratch/` (never clutter root).\n"
                f"- Write any citation verification report to `sources/citation_verify_{safe}.md` (never overwrite a shared CITATION_VERIFICATION.md).\n"
                "- Stop immediately once both target files above are written and verified."
            )
            research_prompt = _append_context_blocks(
                _RESEARCH_PROMPT.format(
                    section_title=s.title, paper_title=plan.paper_title,
                    section_description=s.description, venue=plan.venue,
                    search_queries="\n".join(f"- {q}" for q in s.search_queries),
                    output_file=out_bib, summary_file=out_sum,
                ),
                idea_block,
                retrieval_text,
                data_text,
            ) + hygiene_note + _instructions_for(f"research_{safe}")
            r = await _run_stage(
                f"research_{safe}",
                research_prompt,
                "You are a research agent. Find REAL papers. Write BibTeX. Never fabricate.",
                auto_continue=False,
                max_continuations=3,
            )
            ok = out_sum.exists() and out_bib.exists() and r.success
            if ok:
                store.register(summary_key, out_sum, stage="research")
                store.register(bib_key, out_bib, stage="research")
            else:
                # 失败产物不得固化：清掉 manifest 条目，并删掉半成品文件。
                # 否则 assemble 的 sources/bib_*.bib 合并会把半截引用带进终稿，
                # 而 resume 时 all_valid() 又会把它当成功直接跳过。
                store.invalidate(summary_key, bib_key)
                out_sum.unlink(missing_ok=True)
                out_bib.unlink(missing_ok=True)
            return (s.name, bool(ok), "ok" if ok else (r.error or "files missing"),
                    time.time() - started)

        async def _figure_one(fg):
            safe = _sanitize_filename(fg.filename or f"{fg.name}.png", default="figure.png")
            key = f"figure_{safe}"
            if store.is_valid(key):
                return (fg.name, True, "resumed", 0.0)
            started = time.time()
            out = figures_dir / safe
            fig_inst = _instructions_for(f"figure_{fg.name}")
            if not fig_inst and safe != fg.name:
                fig_inst = _instructions_for(f"figure_{safe}")
            figure_prompt = _append_context_blocks(
                _FIGURE_PROMPT.format(
                    paper_title=plan.paper_title, figure_name=fg.name,
                    figure_description=fg.description, figure_type=fg.type,
                    output_file=out, cwd=str(work_dir), description=fg.description,
                ),
                idea_block,
                retrieval_text,
                data_text,
                analysis_block,
            ) + fig_inst
            r = await _run_stage(
                f"figure_{fg.name}",
                figure_prompt,
                "You are a figure generation agent. Generate figures using scripts.",
                auto_continue=False, max_continuations=5,
            )
            ok = out.exists() and out.stat().st_size > 0 and r.success
            if ok:
                store.register(key, out, stage="figures")
            else:
                store.invalidate(key)
                out.unlink(missing_ok=True)
            return (fg.name, bool(ok), "ok" if ok else (r.error or "file missing"),
                    time.time() - started)

        phase2_before = budget.snapshot()
        research_tasks = [asyncio.create_task(_limited(_research_one(s))) for s in plan.sections]
        figure_tasks = [asyncio.create_task(_limited(_figure_one(fg))) for fg in plan.figures]
        tasks = research_tasks + figure_tasks
        phase2_tasks.extend(tasks)
        partial = False
        # Report each completed agent immediately instead of making the UI wait for
        # the slowest sibling.  Budget frames continue through timed queue polls.
        pending = set(tasks)
        while pending:
            if _cancelled():
                for t in pending:
                    t.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                session.mark_stage("research_figures", "cancelled")
                session.finish("cancelled", budget.snapshot())
                yield _t("Cancelled.")
                return
            done, pending = await asyncio.wait(
                pending, timeout=1.0, return_when=asyncio.FIRST_COMPLETED,
            )
            if _cancelled():
                for t in pending:
                    t.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                session.mark_stage("research_figures", "cancelled")
                session.finish("cancelled", budget.snapshot())
                yield _t("Cancelled.")
                return
            if not done:
                if pending and _phase2_budget_hit():
                    for t in pending:
                        t.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)
                    partial = True
                    yield _t(
                        f"[Phase 2] Reached 72% token budget ({budget.state.total_tokens:,}/"
                        f"{budget.limits.max_total_tokens:,}); stopping remaining Phase 2 agents "
                        "to preserve budget for assembly."
                    )
                    break
                yield {"type": "usage", "budget": budget.snapshot()}
                continue
            for completed in done:
                try:
                    outcome = completed.result()
                except Exception as exc:
                    outcome = exc
                if isinstance(outcome, Exception):
                    label = "agent"
                    partial = True
                    yield _t(f"  [{label}] FAILED: {outcome}")
                    continue
                name, ok, note, dur = outcome
                label = name
                if not ok:
                    partial = True
                yield _t(f"  [{label}] {'OK' if ok else 'FAILED'}: {note} ({dur:.1f}s)")
            if pending and _phase2_budget_hit():
                for t in pending:
                    t.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                partial = True
                yield _t(
                    f"[Phase 2] Reached 72% token budget ({budget.state.total_tokens:,}/"
                    f"{budget.limits.max_total_tokens:,}); stopping remaining Phase 2 agents "
                    "to preserve budget for assembly."
                )
                break
        phase2_after = budget.snapshot()
        phase2_delta = _budget_delta(phase2_before, phase2_after)
        n_res = len(research_tasks)
        n_fig = len(figure_tasks)
        n_total = n_res + n_fig
        if n_total > 0 and (phase2_delta.get("total_tokens", 0) > 0 or phase2_delta.get("cost_usd", 0.0) > 0.0):
            if n_res > 0 and n_fig > 0:
                res_ratio = n_res / n_total
                yield {"type": "usage", "agent_id": "research", "budget": _scale_budget_snapshot(phase2_delta, res_ratio)}
                yield {"type": "usage", "agent_id": "figures", "budget": _scale_budget_snapshot(phase2_delta, 1.0 - res_ratio)}
            elif n_res > 0:
                yield {"type": "usage", "agent_id": "research", "budget": phase2_delta}
            else:
                yield {"type": "usage", "agent_id": "figures", "budget": phase2_delta}
        yield {"type": "usage", "budget": phase2_after}
        phase2_tasks.clear()

        session.mark_stage("research_figures", "partial" if partial else "done")
        if _cancelled():
            session.finish("cancelled", budget.snapshot())
            yield _t("Cancelled.")
            return

        # ------------------------------------------------------------- ASSEMBLE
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

        draft_entry = store.get("draft_docx")
        candidate_docx = Path(draft_entry.path) if draft_entry is not None else docx_file
        assemble_resumed = bool(store.is_valid("draft_docx") and candidate_docx.exists())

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
                return

            box = []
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
            ) + _instructions_for("assemble")
            try:
                assemble_agent_kw: dict[str, Any] = {
                    "auto_continue": False,
                    "max_continuations": 12,
                }
                if analysis_block:
                    assemble_agent_kw["pinned_context"] = analysis_block
                async for frame in _agent(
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
                return
            assemble_result = box[0]
            if _cancelled():
                session.finish("cancelled", budget.snapshot())
                yield _t("Cancelled.")
                return

        # Robustness: merge per-section bibs (and project_library.bib) when assembly didn't produce one.
        project_bib = work_dir / "references" / "project_library.bib"
        if not bib_file.exists():
            bib_file.parent.mkdir(parents=True, exist_ok=True)
            merged = []
            for s in plan.sections:
                safe = _sanitize_filename(s.name, default="section")
                p = sources_dir / f"bib_{safe}.bib"
                if p.exists():
                    merged.append(p.read_text(encoding="utf-8"))
            if project_bib.is_file():
                merged.append(project_bib.read_text(encoding="utf-8"))
            bib_file.write_text("\n\n".join(merged), encoding="utf-8")
        elif project_bib.is_file():
            project_bib_text = project_bib.read_text(encoding="utf-8").strip()
            if project_bib_text:
                existing_bib = bib_file.read_text(encoding="utf-8")
                existing_keys = {k.lower() for k in _BIB_KEY_RE.findall(existing_bib)}
                project_keys = _BIB_KEY_RE.findall(project_bib_text)
                if any(k.lower() not in existing_keys for k in project_keys):
                    bib_file.write_text(
                        f"{existing_bib.rstrip()}\n\n{project_bib_text}\n",
                        encoding="utf-8",
                    )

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
            return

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

        # ------------------------------------------------------------ GATES LOOP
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

        expected_sections = [s.title for s in plan.sections]
        expected_fig_names = [
            _sanitize_filename(fg.filename or f"{fg.name}.png", default="figure.png")
            for fg in plan.figures
        ]
        gates_dep_keys = ["draft_docx", "references_bib", *(f"figure_{fn}" for fn in expected_fig_names)]
        gates_inputs_hash, gates_deps = _inputs_digest(store, gates_dep_keys)

        def _vision_inspect_fn() -> Callable[[Path], Any] | None:
            """Build the FigureGate vision hook only when vision is explicitly configured.

            启用条件（两者同时满足，否则返回 ``None``，既有行为完全不变）：
            1. 项目视觉开关未关闭——复用既有约定 ``RA_VISION_DISABLED=1``
               （见 ``web/chat_protocol.py:_vision_enabled``）；
            2. 显式配置了**审图模型** ``RA_VISION_MODEL``。

            为什么不用 ``IMAGE_REVIEW_MODEL``：它是图像生成流水线（.claude 技能脚本）
            的审图模型，``.env.example`` 里默认就有值。用它作开关会让**所有既有部署**
            在质量闸阶段隐式发起逐图 LLM 调用（额外费用与延迟），属于行为变更。
            ``RA_VISION_MODEL`` 默认不存在，因此默认路径仍是 ``inspect_fn=None``。

            审图客户端按需创建（每次审图一个，用后关闭）；任何失败一律降级为
            ``{"ok": True}``，不会阻断发布。
            """
            if os.getenv("RA_VISION_DISABLED", "0") == "1":
                return None
            vision_model = (os.getenv("RA_VISION_MODEL") or "").strip()
            if not vision_model:
                return None
            from ..gates.figure_gate import build_vision_inspect_fn

            def _make_client() -> LLMClient:
                return create_llm_client(
                    api_key=os.getenv("IMAGE_API_KEY") or api_key,
                    base_url=os.getenv("IMAGE_BASE_URL") or base_url,
                    model=vision_model,
                )

            return build_vision_inspect_fn(_make_client)

        figure_inspect_fn = _vision_inspect_fn()

        async def _run_gates(round_no: int) -> GateReport:
            report = GateReport(revision_round=round_no)
            gate_specs: list[tuple[str, Any]] = [
                (
                    "citations",
                    CitationGate(
                        bib_file,
                        report_output=output_dir / "sources" / "CITATION_VERIFICATION.md",
                    ).run({}),
                ),
                (
                    "document",
                    DocGate(
                        docx_file,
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
                    docx_file,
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
            raw_results = await asyncio.gather(
                *(coro for _, coro in gate_specs),
                return_exceptions=True,
            )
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
            gate_report = await _run_gates(round_no=0)
            revision_round = 0

            while not gate_report.passed and revision_round < max_revision_rounds:
                if _cancelled():
                    session.finish("cancelled", budget.snapshot())
                    yield _t("Cancelled.")
                    return
                revision_round += 1
                yield _p(f"[Phase 3b] Quality gates failed — revision round "
                         f"{revision_round}/{max_revision_rounds}", "revision")
                box = []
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
                    output_dir=output_dir, docx_file=docx_file, bib_file=bib_file,
                    gate_report=rendered_report,
                    n=revision_round, n_next=revision_round + 1,
                ) + _instructions_for(f"revision_{revision_round}")
                try:
                    async for frame in _agent(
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
                    return
                latest = output_dir / "drafts" / f"v{revision_round + 1}_draft.docx"
                if latest.exists():
                    docx_file = latest
                    store.register(
                        "draft_docx",
                        docx_file,
                        stage="assemble",
                        inputs_hash=assemble_inputs_hash,
                        depends_on=assemble_deps,
                    )
                gate_report = await _run_gates(revision_round)

            if not gate_report.passed:
                # Blocking gates are a hard finalization boundary.  Keeping a draft
                # available is useful for resume/debugging, but publishing it under
                # ``final/`` would make an invalid manuscript look successful to API
                # consumers and downstream scanners.
                session.mark_stage("gates", "failed", error="; ".join(gate_report.blocking_failures))
                stale_final = output_dir / "final" / "manuscript.docx"
                if stale_final.exists():
                    try:
                        stale_final.unlink()
                    except OSError:
                        # 真实错误上报：陈旧 final 删除失败会让无效稿件继续留在
                        # final/ 下，下游会误读为成功发布。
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
                return

            session.mark_stage("gates", "done")

        # -------------------------------------------------------------- FINALIZE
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

        platform_db = work_dir / ".ra" / "platform.sqlite3"
        if platform_db.is_file():
            try:
                from ..runtime.evidence_trace import generate_evidence_trace
                from ..runtime.platform_store import PlatformStore

                platform_store = PlatformStore(platform_db)
                project = platform_store.ensure_project(work_dir)
                generate_evidence_trace(
                    platform_store,
                    str(project["id"]),
                    output_dir,
                    task_id=task_id,
                )
            except Exception as exc:
                LOG.warning(
                    "生成证据溯源矩阵 EVIDENCE_TRACE.md 失败: %s",
                    exc,
                    exc_info=True,
                )

        if run_review and not _cancelled():
            try:
                box = []
                async for frame in _agent(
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

    except asyncio.CancelledError:
        for t in phase2_tasks:
            if not t.done():
                t.cancel()
        if phase2_tasks:
            await asyncio.gather(*phase2_tasks, return_exceptions=True)
            session.mark_stage("research_figures", "cancelled")
        session.finish("cancelled", budget.snapshot())
        raise
