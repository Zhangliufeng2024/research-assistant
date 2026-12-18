"""Pipeline stage helpers, prompts, tool policies, and Phase 2 stage executors.

从 ``research_assistant/pipeline/runner.py`` 拆分（Phase 5 模块化）。
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from ..agent import AgentResult as LoopResult
from ..config import get_fast_model, get_writing_model
from ..core import atomic_write_text
from ..kernel.budget import BudgetExceededError
from ..llm.errors import AuthError, ContextLimitError, ModelConfigError
from ..models import ProgressStage, ProgressUpdate, TextUpdate
from ..retry import _is_retryable
from .artifacts import ArtifactStore
from .plan import OrchestrationPlan, SectionPlan, _sanitize_filename
from .prompts import _ANALYSIS_PROMPT, _FIGURE_PROMPT, _RESEARCH_PROMPT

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
3. Do not remove content that passed — only fix what failed
4. Directory hygiene: never leave `.bak*` backup copies inside `drafts/` or `.py` scripts inside `figures/`; put any temporary backups or scratch files in `.scratch/` and helper scripts in `scripts/`"""

_REVIEW_PROMPT = """Review the finished paper in {output_dir}.

1. Read the final .docx with the read_document tool (NOT read_file — a .docx is a
   ZIP container and read_file returns binary garbage):
   file_path = {docx_file}
   read_document returns the paragraphs plus tables with paragraph anchors and a
   trailing `[共 N 段，已显示 a-b]` line. If the content is truncated, continue
   reading with offset/limit (offset = index of the next paragraph block).
2. Write {output_dir}/PEER_REVIEW.md — strengths, weaknesses, actionable fixes
3. Write {output_dir}/SUMMARY.md — what was produced, file map, how to edit"""

#: 资料库主动检索工具的提示词说明。仅在注册了该工具时追加到 research 阶段，
#: 避免模型“手里没有工具却被要求去调用”。
_SOURCE_SEARCH_PROMPT_NOTE = (
    "\n\n## 资料库检索\n"
    "如果项目资料库中有相关文献，可调用 `search_project_sources` 按需检索"
    "（可多次、每次换关键词）。检索结果带文件名与页码，引用时请标注锚点。"
    "不要只看开场注入的检索块。"
)

_READONLY_STAGE_EXCLUDED_TOOLS = frozenset({"bash", "run_python"})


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
        return 30
    if stage_name.startswith("figure_"):
        return 26
    if stage_name == "assemble":
        return 45
    if stage_name == "assemble_rescue":
        return 12
    if stage_name.startswith("revision_"):
        return 35
    if stage_name == "review":
        return 10
    return 40


_DELIVERABLE_ACCEPTABLE_STOPS = frozenset({"completed", "max_turns", "max_continuations"})


def _can_accept_deliverable(res: Any) -> bool:
    """True when sub-agent finished normally or hit turn/continuation cap without hard errors."""
    if bool(getattr(res, "success", False)):
        return True
    if getattr(res, "error", None):
        return False
    return getattr(res, "stop_reason", "") in _DELIVERABLE_ACCEPTABLE_STOPS


def _valid_research_files(
    out_sum: Path, out_bib: Path, *, require_bib: bool = True
) -> bool:
    """Check that research summary is non-empty and BibTeX file exists (non-empty when required)."""
    return (
        out_sum.is_file()
        and out_sum.stat().st_size > 0
        and out_bib.is_file()
        and (not require_bib or out_bib.stat().st_size > 0)
    )


def _format_stage_error(res: Any, missing_label: str) -> str:
    err = getattr(res, "error", None)
    if err:
        return str(err)
    stop = str(getattr(res, "stop_reason", "") or "").strip()
    if stop and stop != "completed":
        return f"{stop} ({missing_label})"
    return missing_label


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
    if stage_name == "assemble_rescue":
        return 2
    return None


_DEFAULT_STAGE_TIMEOUT_SECONDS = 600.0
_DEFAULT_STAGE_TIMEOUTS: dict[str, float] = {
    "plan": 300.0,
    "analysis": 600.0,
    "research": 600.0,
    "figures": 600.0,
    "assemble": 900.0,
    "gates": 300.0,
    "revision": 900.0,
    "review": 300.0,
}


def _stage_category(stage_name: str) -> str:
    if stage_name == "research" or stage_name.startswith("research_"):
        return "research"
    if stage_name in ("figure", "figures") or stage_name.startswith("figure_"):
        return "figures"
    if stage_name == "revision" or stage_name.startswith("revision_"):
        return "revision"
    return stage_name


def _parse_positive_float(raw: Any) -> float | None:
    if raw is None:
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    return val if val > 0.0 else None


def _stage_timeout_seconds(
    stage_name: str,
    overrides: Mapping[str, float] | None = None,
) -> float:
    """Resolve configurable per-stage timeout in seconds."""
    cat = _stage_category(stage_name)
    if overrides:
        for key in (stage_name, cat, "figure" if cat == "figures" else ""):
            if key and key in overrides:
                parsed = _parse_positive_float(overrides[key])
                if parsed is not None:
                    return parsed
    env_keys = [f"RA_STAGE_TIMEOUT_{cat.upper()}"]
    if cat == "figures":
        env_keys.append("RA_STAGE_TIMEOUT_FIGURE")
    env_keys.append("RA_STAGE_TIMEOUT_SECONDS")
    for env_key in env_keys:
        parsed = _parse_positive_float(os.getenv(env_key))
        if parsed is not None:
            return parsed
    return _DEFAULT_STAGE_TIMEOUTS.get(cat, _DEFAULT_STAGE_TIMEOUT_SECONDS)


def _stage_max_retries(explicit: int | None = None) -> int:
    """Resolve max transient retries per pipeline stage."""
    if explicit is not None:
        return max(0, int(explicit))
    raw = os.getenv("RA_STAGE_MAX_RETRIES")
    if raw is not None:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    return 2


def _stage_retry_delay(explicit: float | None = None) -> float:
    """Resolve base exponential backoff delay (seconds) for stage retries."""
    if explicit is not None:
        return max(0.0, float(explicit))
    raw = os.getenv("RA_STAGE_RETRY_DELAY_SECONDS")
    if raw is not None:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return 1.0


def _is_stage_transient_error(exc: BaseException) -> bool:
    """Return True if *exc* is a transient failure eligible for stage-level retry."""
    if isinstance(
        exc,
        (
            asyncio.CancelledError,
            KeyboardInterrupt,
            SystemExit,
            AuthError,
            ModelConfigError,
            ContextLimitError,
            BudgetExceededError,
            ValueError,
            TypeError,
            KeyError,
        ),
    ):
        return False
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return True
    return _is_retryable(exc)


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
    artifact_store: Any | None = None,
    analysis_project_id: str | None = None,
) -> Any:
    """阶段工具集：sandbox 恒为工作区根；write_anchor 与 exec_cwd 均归巢论文目录."""
    from ..tools.factory import build_tool_registry

    registry = build_tool_registry(
        work_dir,
        output_dir=write_anchor,
        source_store=source_store,
        enable_mcp=False,
        model=model,
        artifact_store=artifact_store,
        analysis_project_id=analysis_project_id,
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
    output_dir: Path | None = None,
) -> list[Path]:
    """Discover empirical data files from *data_files*, task ``output_dir/data`` and ``work_dir/data``.

    Paper tasks copy user attachments into the task output directory via
    ``process_data_files`` (``data/``); scanning it here keeps pipeline analysis
    aligned with paper attachments even when ``generate_paper`` does not
    forward ``data_files`` into ``run_pipeline``.
    """
    found: list[Path] = []
    seen: set[Path] = set()
    seen_names: set[str] = set()

    def _add(cand: Path, *, track_name: bool = False) -> None:
        try:
            resolved = cand.resolve()
        except OSError:
            return
        if resolved in seen or not resolved.is_file():
            return
        if track_name and resolved.name in seen_names:
            return
        seen.add(resolved)
        found.append(resolved)
        if track_name:
            seen_names.add(resolved.name)

    for raw in data_files or ():
        p = Path(raw)
        if not p.is_absolute():
            p = work_dir / p
        _add(p, track_name=True)

    if output_dir is not None:
        task_data_dir = Path(output_dir) / "data"
        if task_data_dir.is_dir():
            for p in sorted(task_data_dir.rglob("*")):
                if not p.is_file():
                    continue
                rel_parts = p.relative_to(task_data_dir).parts
                if any(part.startswith(".") for part in rel_parts):
                    continue
                _add(p, track_name=True)

    data_dir = work_dir / "data"
    if data_dir.is_dir():
        for p in sorted(data_dir.rglob("*")):
            if not p.is_file():
                continue
            rel_parts = p.relative_to(data_dir).parts
            if any(part.startswith(".") for part in rel_parts):
                continue
            _add(p, track_name=True)

    return found


_ANALYSIS_SNAPSHOT_FILE = "analysis_snapshot.json"
_ANALYSIS_SCRIPT_MAX_FILES = 6
_ANALYSIS_SCRIPT_MAX_CHARS = 20000
_ANALYSIS_SUMMARY_MAX_CHARS = 4000
_ANALYSIS_METRICS_MAX_CHARS = 120000


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _snapshot_path_label(path: Path, roots: Sequence[Path]) -> str:
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    for root in roots:
        try:
            return resolved.relative_to(root.resolve()).as_posix()
        except (ValueError, OSError):
            continue
    return str(resolved)


def _script_dir_state(scripts_dir: Path) -> dict[str, tuple[int, int]]:
    state: dict[str, tuple[int, int]] = {}
    if not scripts_dir.is_dir():
        return state
    for item in scripts_dir.glob("*.py"):
        try:
            if item.is_file():
                st = item.stat()
                state[item.name] = (st.st_size, st.st_mtime_ns)
        except OSError:
            continue
    return state


def _collect_analysis_scripts(
    scripts_dir: Path,
    *,
    output_dir: Path,
    before: dict[str, tuple[int, int]] | None = None,
) -> list[dict[str, Any]]:
    if not scripts_dir.is_dir():
        return []
    scripts: list[dict[str, Any]] = []
    for item in sorted(scripts_dir.glob("*.py")):
        try:
            if not item.is_file():
                continue
            st = item.stat()
            if before is not None and before.get(item.name) == (st.st_size, st.st_mtime_ns):
                continue
            content = item.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        scripts.append({
            "path": _snapshot_path_label(item, [output_dir]),
            "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "size": st.st_size,
            "content": content[:_ANALYSIS_SCRIPT_MAX_CHARS],
            "truncated": len(content) > _ANALYSIS_SCRIPT_MAX_CHARS,
        })
        if len(scripts) >= _ANALYSIS_SCRIPT_MAX_FILES:
            break
    return scripts


def _snapshot_analysis_inputs(
    data_paths: Sequence[Path],
    *,
    work_dir: Path,
    output_dir: Path,
) -> tuple[list[dict[str, Any]], str]:
    inputs: list[dict[str, Any]] = []
    for path in data_paths:
        try:
            if not path.is_file():
                continue
            inputs.append({
                "path": _snapshot_path_label(path, [output_dir, work_dir]),
                "sha256": _sha256_file(path),
                "size": path.stat().st_size,
            })
        except OSError:
            continue
    inputs.sort(key=lambda item: item["path"])
    digest = hashlib.sha256()
    for item in inputs:
        digest.update(f"{item['path']}:{item['sha256']}\n".encode())
    return inputs, digest.hexdigest()


def _read_analysis_metrics(metrics_file: Path) -> Any:
    try:
        raw = metrics_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return {"raw": raw[:_ANALYSIS_METRICS_MAX_CHARS]}
    if isinstance(parsed, dict):
        return parsed
    return {"value": parsed}


def _write_analysis_snapshot(
    *,
    metrics_file: Path,
    summary_file: Path,
    snapshot_file: Path,
    scripts_dir: Path,
    output_dir: Path,
    work_dir: Path,
    data_paths: Sequence[Path],
    scripts_before: dict[str, tuple[int, int]] | None,
    status: str,
) -> tuple[dict[str, Any], str]:
    inputs, inputs_hash = _snapshot_analysis_inputs(
        data_paths, work_dir=work_dir, output_dir=output_dir,
    )
    scripts = _collect_analysis_scripts(
        scripts_dir, output_dir=output_dir, before=scripts_before,
    )
    summary_excerpt = ""
    if summary_file.is_file():
        try:
            summary_excerpt = summary_file.read_text(
                encoding="utf-8", errors="replace",
            ).strip()[:_ANALYSIS_SUMMARY_MAX_CHARS]
        except OSError:
            summary_excerpt = ""
    payload: dict[str, Any] = {
        "version": 1,
        "status": status,
        "inputs": inputs,
        "inputs_hash": inputs_hash,
        "scripts": scripts,
        "metrics": _read_analysis_metrics(metrics_file),
        "metrics_file": _snapshot_path_label(metrics_file, [output_dir, work_dir]),
        "summary_file": _snapshot_path_label(summary_file, [output_dir, work_dir]),
        "summary_excerpt": summary_excerpt,
    }
    atomic_write_text(
        snapshot_file,
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
    )
    return payload, inputs_hash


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


def _is_accidental_abstract_section(section: SectionPlan) -> bool:
    """Return True when a planner section is an accidental standalone abstract entry."""
    import re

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


async def run_analysis_stage(
    *,
    plan: OrchestrationPlan,
    work_dir: Path,
    sources_dir: Path,
    data_files: Sequence[str | Path] | None,
    store: ArtifactStore,
    session: Any,
    budget: Any,
    idea_block: str,
    data_text: str,
    instructions_for: Callable[[str], str],
    agent_runner: Callable[..., AsyncGenerator[dict[str, Any], None]],
    cancelled_fn: Callable[[], bool],
    out_state: dict[str, Any],
) -> AsyncGenerator[dict[str, Any], None]:
    """Execute optional Phase 2a empirical data analysis stage."""
    output_dir = sources_dir.parent
    discovered_data = _discover_data_files(work_dir, data_files, output_dir=output_dir)
    analysis_block = ""
    analysis_dep_keys: list[str] = []
    if not discovered_data:
        yield ProgressUpdate(
            message="[Phase 2a] 未检测到数据文件，跳过实证分析。",
            stage="research",
            details={"step_id": "analysis", "status": "skipped"},
        ).to_dict()
    else:
        metrics_file = sources_dir / "metrics.json"
        analysis_summary_file = sources_dir / "analysis_summary.md"
        snapshot_file = sources_dir / _ANALYSIS_SNAPSHOT_FILE
        scripts_dir = output_dir / "scripts"
        resumed = store.all_valid("analysis_metrics", "analysis_summary") and metrics_file.exists()
        scripts_before: dict[str, tuple[int, int]] | None = None
        snapshot_status = "resumed" if resumed else "complete"
        if resumed:
            store.register("analysis_metrics", metrics_file, stage="analysis")
            if analysis_summary_file.is_file():
                store.register("analysis_summary", analysis_summary_file, stage="analysis")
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
            scripts_before = _script_dir_state(scripts_dir)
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
            ) + instructions_for("analysis")
            try:
                async for frame in agent_runner(
                    "analysis",
                    analysis_prompt,
                    "You are a quantitative data analysis agent. Compute real statistics from data files and write metrics.json.",
                    analysis_box,
                    auto_continue=False,
                    max_continuations=5,
                ):
                    yield frame
            except Exception as exc:
                store.invalidate("analysis_metrics", "analysis_summary", "analysis_snapshot")
                yield _t(f"  [analysis] FAILED: {exc}")
                yield ProgressUpdate(
                    message="[analysis] 实证分析失败，继续后续阶段。",
                    stage="research",
                    details={"step_id": "analysis", "status": "failed"},
                ).to_dict()
            else:
                if cancelled_fn():
                    session.finish("cancelled", budget.snapshot())
                    yield _t("Cancelled.")
                    out_state["cancelled"] = True
                    return
                analysis_res = analysis_box[0]
                if _can_accept_deliverable(analysis_res) and metrics_file.is_file() and metrics_file.stat().st_size > 0:
                    store.register("analysis_metrics", metrics_file, stage="analysis")
                    if analysis_summary_file.exists():
                        store.register("analysis_summary", analysis_summary_file, stage="analysis")
                    analysis_block = _build_analysis_context_block(metrics_file, analysis_summary_file)
                    yield _t(f"  [analysis] OK: {metrics_file.name} ({analysis_res.duration_seconds:.1f}s)")
                    yield ProgressUpdate(
                        message="[analysis] 实证分析完成。",
                        stage="research",
                        details={"step_id": "analysis", "status": "done"},
                    ).to_dict()
                else:
                    store.invalidate("analysis_metrics", "analysis_summary", "analysis_snapshot")
                    yield _t(f"  [analysis] FAILED: {_format_stage_error(analysis_res, 'metrics.json missing')}")
                    yield ProgressUpdate(
                        message="[analysis] 实证分析未产出有效 metrics.json，继续后续阶段。",
                        stage="research",
                        details={"step_id": "analysis", "status": "failed"},
                    ).to_dict()

        if store.is_valid("analysis_metrics") and metrics_file.is_file():
            _, inputs_hash = _snapshot_analysis_inputs(
                discovered_data, work_dir=work_dir, output_dir=output_dir,
            )
            reuse_snapshot = False
            if resumed and snapshot_file.is_file():
                try:
                    existing_snapshot = json.loads(snapshot_file.read_text(encoding="utf-8"))
                    reuse_snapshot = (
                        isinstance(existing_snapshot, dict)
                        and existing_snapshot.get("inputs_hash") == inputs_hash
                        and isinstance(existing_snapshot.get("scripts"), list)
                    )
                except (OSError, json.JSONDecodeError, ValueError):
                    reuse_snapshot = False
            if not reuse_snapshot:
                _, inputs_hash = _write_analysis_snapshot(
                    metrics_file=metrics_file,
                    summary_file=analysis_summary_file,
                    snapshot_file=snapshot_file,
                    scripts_dir=scripts_dir,
                    output_dir=output_dir,
                    work_dir=work_dir,
                    data_paths=discovered_data,
                    scripts_before=scripts_before,
                    status=snapshot_status,
                )
            dep_keys = ["analysis_metrics"]
            if store.is_valid("analysis_summary"):
                dep_keys.append("analysis_summary")
            store.register(
                "analysis_snapshot",
                snapshot_file,
                stage="analysis",
                inputs_hash=inputs_hash,
                depends_on=dep_keys,
            )
        if store.is_valid("analysis_metrics"):
            analysis_dep_keys.append("analysis_metrics")
        if store.is_valid("analysis_summary"):
            analysis_dep_keys.append("analysis_summary")

    out_state["analysis_block"] = analysis_block
    out_state["analysis_dep_keys"] = analysis_dep_keys
    out_state["cancelled"] = False


async def run_research_figures_stage(
    *,
    plan: OrchestrationPlan,
    work_dir: Path,
    sources_dir: Path,
    figures_dir: Path,
    store: ArtifactStore,
    session: Any,
    budget: Any,
    max_parallel_sections: int,
    max_parallel_figures: int,
    idea_block: str,
    retrieval_text: str,
    data_text: str,
    analysis_block: str,
    instructions_for: Callable[[str], str],
    run_stage_fn: Callable[..., Awaitable[LoopResult]],
    cancelled_fn: Callable[[], bool],
    phase2_tasks: list[asyncio.Task[Any]],
    out_state: dict[str, Any],
    live_events: asyncio.Queue[dict[str, Any]] | None = None,
) -> AsyncGenerator[dict[str, Any], None]:
    """Execute Phase 2 parallel research & figure generation agents."""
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

    async def _limited(coro: Any) -> Any:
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

    async def _research_one(s: SectionPlan) -> tuple[str, bool, str, float]:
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
        ) + hygiene_note + instructions_for(f"research_{safe}")
        try:
            r = await run_stage_fn(
                f"research_{safe}",
                research_prompt,
                "You are a research agent. Find REAL papers. Write BibTeX. Never fabricate.",
                auto_continue=False,
                max_continuations=3,
            )
        except Exception as exc:
            store.invalidate(summary_key, bib_key)
            out_sum.unlink(missing_ok=True)
            out_bib.unlink(missing_ok=True)
            return (
                s.name,
                False,
                f"{type(exc).__name__}: {exc}",
                time.time() - started,
            )
        files_ok = _valid_research_files(
            out_sum,
            out_bib,
            require_bib=bool((getattr(plan, "citation_target", 0) or 0) > 0),
        )
        ok = files_ok and _can_accept_deliverable(r)
        if ok:
            store.register(summary_key, out_sum, stage="research")
            store.register(bib_key, out_bib, stage="research")
            status_msg = "ok" if r.success else f"ok (saved before {r.stop_reason})"
        else:
            # 失败产物不得固化：清掉 manifest 条目，并删掉半成品文件。
            store.invalidate(summary_key, bib_key)
            out_sum.unlink(missing_ok=True)
            out_bib.unlink(missing_ok=True)
            status_msg = _format_stage_error(r, "files missing" if not files_ok else "incomplete run")
        return (s.name, bool(ok), status_msg, time.time() - started)

    async def _figure_one(fg: Any) -> tuple[str, bool, str, float]:
        safe = _sanitize_filename(fg.filename or f"{fg.name}.png", default="figure.png")
        key = f"figure_{safe}"
        if store.is_valid(key):
            return (fg.name, True, "resumed", 0.0)
        started = time.time()
        out = figures_dir / safe
        fig_inst = instructions_for(f"figure_{fg.name}")
        if not fig_inst and safe != fg.name:
            fig_inst = instructions_for(f"figure_{safe}")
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
        try:
            r = await run_stage_fn(
                f"figure_{fg.name}",
                figure_prompt,
                "You are a figure generation agent. Generate figures using scripts.",
                auto_continue=False, max_continuations=5,
            )
        except Exception as exc:
            store.invalidate(key)
            out.unlink(missing_ok=True)
            return (
                fg.name,
                False,
                f"{type(exc).__name__}: {exc}",
                time.time() - started,
            )
        file_ok = out.is_file() and out.stat().st_size > 0
        ok = file_ok and _can_accept_deliverable(r)
        if ok:
            store.register(key, out, stage="figures")
            status_msg = "ok" if r.success else f"ok (saved before {r.stop_reason})"
        else:
            store.invalidate(key)
            out.unlink(missing_ok=True)
            status_msg = _format_stage_error(r, "file missing" if not file_ok else "incomplete run")
        return (fg.name, bool(ok), status_msg, time.time() - started)

    phase2_before = budget.snapshot()
    research_tasks = [asyncio.create_task(_limited(_research_one(s))) for s in plan.sections]
    figure_tasks = [asyncio.create_task(_limited(_figure_one(fg))) for fg in plan.figures]
    tasks = research_tasks + figure_tasks
    phase2_tasks.extend(tasks)
    partial = False
    pending = set(tasks)
    while pending:
        if cancelled_fn():
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            session.mark_stage("research_figures", "cancelled")
            session.finish("cancelled", budget.snapshot())
            yield _t("Cancelled.")
            out_state["cancelled"] = True
            return
        done, pending = await asyncio.wait(
            pending, timeout=1.0, return_when=asyncio.FIRST_COMPLETED,
        )
        if live_events is not None:
            while not live_events.empty():
                yield live_events.get_nowait()
        if cancelled_fn():
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            session.mark_stage("research_figures", "cancelled")
            session.finish("cancelled", budget.snapshot())
            yield _t("Cancelled.")
            out_state["cancelled"] = True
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
    if live_events is not None:
        while not live_events.empty():
            yield live_events.get_nowait()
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
    if cancelled_fn():
        session.finish("cancelled", budget.snapshot())
        yield _t("Cancelled.")
        out_state["cancelled"] = True
        return
    out_state["cancelled"] = False
