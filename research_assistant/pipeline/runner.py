"""Pipeline state machine — resumable, gated document generation.

Stages:
    PLAN -> RESEARCH(parallel) + FIGURES(parallel) -> ASSEMBLE
         -> GATES -> (REVISION <= N) -> FINALIZE

Every stage writes content-addressed artifacts (see artifacts.ArtifactStore);
on resume, stages whose artifacts are unchanged are skipped. A single
BudgetGuard and cancel_event span all sub-agents. Yields the same
progress/text/result dict shapes as the legacy orchestrator so hosts can
consume either interchangeably.

Phase 5 模块化拆分：阶段提示词/策略/Phase 2 并发执行器位于 ``stages.py``，
质量门禁循环/引用归因/终稿发布位于 ``gates_runner.py``，本模块保留核心编排并
完整 re-export 所有公开与内部符号。
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import time
import uuid
from collections.abc import AsyncGenerator, Mapping, Sequence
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
from .gates_runner import (
    _BIB_KEY_RE,
    _FIG_REF_NUM_RE,
    _TAB_REF_NUM_RE,
    _UNVERIFIED_KEY_RE,
    _apply_citation_blame_routing,
    _build_vision_inspect_hook,
    _check_section_coherence,
    run_assemble_stage,
    run_finalize_stage,
    run_gates_and_revision_loop,
)
from .plan import OrchestrationPlan, SectionPlan, _parse_plan, _sanitize_filename
from .prompts import _ANALYSIS_PROMPT, _FIGURE_PROMPT, _PLANNER_PROMPT, _RESEARCH_PROMPT
from .stages import (
    _ASSEMBLE_PROMPT,
    _READONLY_STAGE_EXCLUDED_TOOLS,
    _REVIEW_PROMPT,
    _REVISION_PROMPT,
    _SOURCE_SEARCH_PROMPT_NOTE,
    _append_context_blocks,
    _budget_delta,
    _build_analysis_context_block,
    _discover_data_files,
    _filter_abstract_sections,
    _format_stage_instructions,
    _inputs_digest,
    _is_accidental_abstract_section,
    _is_research_stage,
    _is_stage_transient_error,
    _p,
    _scale_budget_snapshot,
    _stage_max_retries,
    _stage_max_turns,
    _stage_model,
    _stage_retry_delay,
    _stage_timeout_seconds,
    _stage_write_reminder_turn,
    _sync_allowed_tools,
    _t,
    _tools_for,
    run_analysis_stage,
    run_research_figures_stage,
)

__all__ = [
    "ArtifactStore",
    "BudgetGuard",
    "BudgetLimits",
    "HookBus",
    "IdeaSpec",
    "LLMClient",
    "LoopResult",
    "OrchestrationPlan",
    "PIPELINE_STAGE_ORDER",
    "ProgressStage",
    "ProgressUpdate",
    "RunConfig",
    "SectionPlan",
    "TextUpdate",
    "_ANALYSIS_PROMPT",
    "_ASSEMBLE_PROMPT",
    "_BIB_KEY_RE",
    "_CLIENT_POOL",
    "_FIGURE_PROMPT",
    "_FIG_REF_NUM_RE",
    "_PLANNER_PROMPT",
    "_READONLY_STAGE_EXCLUDED_TOOLS",
    "_RESEARCH_PROMPT",
    "_REVIEW_PROMPT",
    "_REVISION_PROMPT",
    "_SOURCE_SEARCH_PROMPT_NOTE",
    "_TAB_REF_NUM_RE",
    "_UNVERIFIED_KEY_RE",
    "_append_context_blocks",
    "_apply_citation_blame_routing",
    "_budget_delta",
    "_build_analysis_context_block",
    "_build_vision_inspect_hook",
    "_check_section_coherence",
    "_discover_data_files",
    "_filter_abstract_sections",
    "_format_stage_instructions",
    "_inputs_digest",
    "_is_accidental_abstract_section",
    "_is_research_stage",
    "_is_stage_transient_error",
    "_p",
    "_parse_plan",
    "_run_pipeline_impl",
    "_run_stage_agent",
    "_sanitize_filename",
    "_scale_budget_snapshot",
    "_stage_max_retries",
    "_stage_max_turns",
    "_stage_model",
    "_stage_retry_delay",
    "_stage_timeout_seconds",
    "_stage_write_reminder_turn",
    "_sync_allowed_tools",
    "_t",
    "_tools_for",
    "create_llm_client",
    "get_fast_model",
    "get_writing_model",
    "normalize_pipeline_stage",
    "run_agent",
    "run_analysis_stage",
    "run_assemble_stage",
    "run_finalize_stage",
    "run_gates_and_revision_loop",
    "run_pipeline",
    "run_research_figures_stage",
]

LOG = logging.getLogger(__name__)

_CLIENT_POOL: contextvars.ContextVar[dict[tuple[str, str, str], LLMClient] | None] = (
    contextvars.ContextVar("_ra_pipeline_client_pool", default=None)
)
_RETRY_NOTIFY: contextvars.ContextVar[Any] = contextvars.ContextVar(
    "_ra_pipeline_retry_notify", default=None
)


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
    permission_policy: Any | None = None,
    artifact_store: Any | None = None,
    analysis_project_id: str | None = None,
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
        artifact_store=artifact_store,
        analysis_project_id=analysis_project_id,
    )
    from ..mcp_client import attach_configured_mcp

    await attach_configured_mcp(tools)
    _sync_allowed_tools(tools, stage_name=stage_name)
    try:
        # 工具已注册就必须让模型知道（否则第一轮不会想到调用）。资料库检索
        # 只在 research 阶段有实际价值：先搜资料库再补外网检索。
        if source_store is not None and _is_research_stage(stage_name):
            system_prompt = system_prompt + _SOURCE_SEARCH_PROMPT_NOTE
        from ..profiles import render_workspace_profile_block
        from ..prompts import RESEARCH_RIGOR_BLOCK, render_available_skills_block

        if "<research_rigor>" not in system_prompt and RESEARCH_RIGOR_BLOCK:
            system_prompt = system_prompt + "\n\n" + RESEARCH_RIGOR_BLOCK
        if "<available_skills>" not in system_prompt:
            skills_block = render_available_skills_block(work_dir)
            if skills_block:
                system_prompt = system_prompt + "\n\n" + skills_block
        if "<workspace_profile" not in system_prompt:
            profile_block = render_workspace_profile_block(work_dir)
            if profile_block:
                system_prompt = system_prompt + "\n\n" + profile_block
        retry_notify = _RETRY_NOTIFY.get()
        stage_on_retry = (
            (lambda attempt, exc, was_pub: retry_notify(stage_name, attempt, exc, was_pub))
            if retry_notify is not None
            else None
        )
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
                permission_policy=permission_policy,
                session_log=session_log,
                write_reminder_turn=_stage_write_reminder_turn(stage_name),
                pinned_context=pinned_context,
                on_retry=stage_on_retry,
            ),
            steer_queue=steer_queue,  # B4: 中途转向注入当前子代理
        )
    finally:
        if owns_client:
            await llm_client.close()
        await tools.close()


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
    stage_timeouts: Mapping[str, float] | None = None,
    stage_max_retries: int | None = None,
    stage_retry_delay: float | None = None,
    permission_policy: Any | None = None,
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
            stage_timeouts=stage_timeouts,
            stage_max_retries=stage_max_retries,
            stage_retry_delay=stage_retry_delay,
            permission_policy=permission_policy,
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
    stage_timeouts: Mapping[str, float] | None = None,
    stage_max_retries: int | None = None,
    stage_retry_delay: float | None = None,
    permission_policy: Any | None = None,
) -> AsyncGenerator[dict[str, Any], None]:
    from ..api import usage_ticks  # lazy: api 与本模块互相延迟导入避免循环
    from ..constants import OUTPUT_SUBDIRS
    from ..kernel.memory import build_memory_store
    from ..session.store import SessionStore, StageRecord
    from ..tools.memory_tools import memory_prompt_section

    total_start = time.time()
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
    _retry_token: contextvars.Token[Any] | None = None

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

        live_events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

        def _short_retry_reason(exc: Exception) -> str:
            code = getattr(exc, "status_code", None)
            raw = str(exc).splitlines()[0].strip() if str(exc) else type(exc).__name__
            if len(raw) > 100:
                raw = raw[:100] + "…"
            return f"HTTP {code} · {raw}" if code else f"{type(exc).__name__}: {raw}"

        def _push_retry_notice(stage_key: str, message: str) -> None:
            progress_stage: ProgressStage = (
                "planning" if stage_key == "plan"
                else "writing" if stage_key in ("assemble", "assemble_rescue")
                else "research" if (stage_key.startswith("research_") or stage_key.startswith("figure_") or stage_key == "analysis")
                else "revision" if stage_key.startswith("revision")
                else "compilation"
            )
            live_events.put_nowait(_p(message, progress_stage))

        def _on_llm_retry(stage_key: str, attempt: int, exc: Exception, _was_published: bool) -> None:
            _push_retry_notice(
                stage_key,
                f"[{stage_key}] 上游模型暂不可用（{_short_retry_reason(exc)}），正在自动重试（第 {attempt} 次）…",
            )

        _retry_token = _RETRY_NOTIFY.set(_on_llm_retry)

        def _stage_kwargs(stage_key: str, **kw: Any) -> dict[str, Any]:
            kwargs = dict(
                model=_stage_model(stage_key, model), work_dir=work_dir,
                api_key=api_key, base_url=base_url, provider=provider,
                budget=budget, hooks=hooks, cancel_event=cancel_event,
                approver=approver,
                steer_queue=steer_queue,
                write_anchor=str(output_dir),
                session_log=session,
                **kw,
            )
            if permission_policy is not None:
                kwargs["permission_policy"] = permission_policy
            if source_store is not None:
                kwargs["source_store"] = source_store
            return kwargs

        async def _run_stage(
            stage: str, prompt: str, system_prompt: str, **kw: Any,
        ) -> LoopResult:
            timeout_s = _stage_timeout_seconds(stage, overrides=stage_timeouts)
            max_retries = _stage_max_retries(stage_max_retries)
            base_delay = _stage_retry_delay(stage_retry_delay)
            last_exc: Exception | None = None
            for attempt in range(max_retries + 1):
                if _cancelled():
                    raise asyncio.CancelledError
                try:
                    stage_kwargs = _stage_kwargs(stage, **kw)
                    if stage == "analysis":
                        stage_kwargs.setdefault("artifact_store", store)
                        stage_kwargs.setdefault(
                            "analysis_project_id",
                            str(task_id or output_dir.name or "pipeline"),
                        )
                    coro = _run_stage_agent(
                        stage,
                        prompt,
                        system_prompt + project_context,
                        **stage_kwargs,
                    )
                    if timeout_s > 0:
                        result = await asyncio.wait_for(coro, timeout=timeout_s)
                    else:
                        result = await coro
                    session.log_event(f"stage_{stage}", {
                        "stop_reason": result.stop_reason, "turns": result.turns,
                        "tokens": result.token_usage.input_tokens + result.token_usage.output_tokens,
                        "duration_seconds": round(result.duration_seconds, 3),
                        "attempts": attempt + 1,
                    })
                    return result
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    last_exc = exc
                    if _cancelled() or attempt >= max_retries or not _is_stage_transient_error(exc):
                        if isinstance(exc, asyncio.TimeoutError):
                            raise TimeoutError(
                                f"Stage '{stage}' timed out after {timeout_s}s"
                            ) from exc
                        raise
                    delay = base_delay * (2 ** attempt)
                    LOG.warning(
                        "Stage %s attempt %d/%d failed (%s: %s); retrying in %.2fs",
                        stage, attempt + 1, max_retries + 1, type(exc).__name__, exc, delay,
                    )
                    session.log_event(f"stage_{stage}_retry", {
                        "attempt": attempt + 1,
                        "error": f"{type(exc).__name__}: {exc}",
                        "delay_seconds": delay,
                    })
                    _push_retry_notice(
                        stage,
                        f"[{stage}] 阶段暂不可用（{_short_retry_reason(exc)}），将在 {delay:.1f}s 后重试（第 {attempt + 1}/{max_retries + 1} 次）",
                    )
                    if delay > 0:
                        await asyncio.sleep(delay)
            assert last_exc is not None
            raise last_exc

        async def _agent(
            stage: str, prompt: str, system_prompt: str, out: list, **kw: Any,
        ) -> AsyncGenerator[dict[str, Any], None]:
            snap_before = budget.snapshot()
            task = asyncio.ensure_future(_run_stage(stage, prompt, system_prompt, **kw))
            async for frame in usage_ticks(task, budget):
                while not live_events.empty():
                    yield live_events.get_nowait()
                yield frame
            while not live_events.empty():
                yield live_events.get_nowait()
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
        analysis_state: dict[str, Any] = {}
        async for frame in run_analysis_stage(
            plan=plan,
            work_dir=work_dir,
            sources_dir=sources_dir,
            data_files=data_files,
            store=store,
            session=session,
            budget=budget,
            idea_block=idea_block,
            data_text=data_text,
            instructions_for=_instructions_for,
            agent_runner=_agent,
            cancelled_fn=_cancelled,
            out_state=analysis_state,
        ):
            yield frame
        if analysis_state.get("cancelled"):
            return
        analysis_block: str = analysis_state.get("analysis_block", "")
        analysis_dep_keys: list[str] = analysis_state.get("analysis_dep_keys", [])

        # ------------------------------------------------- RESEARCH + FIGURES
        phase2_state: dict[str, Any] = {}
        async for frame in run_research_figures_stage(
            plan=plan,
            work_dir=work_dir,
            sources_dir=sources_dir,
            figures_dir=figures_dir,
            store=store,
            session=session,
            budget=budget,
            max_parallel_sections=max_parallel_sections,
            max_parallel_figures=max_parallel_figures,
            idea_block=idea_block,
            retrieval_text=retrieval_text,
            data_text=data_text,
            analysis_block=analysis_block,
            instructions_for=_instructions_for,
            run_stage_fn=_run_stage,
            cancelled_fn=_cancelled,
            phase2_tasks=phase2_tasks,
            out_state=phase2_state,
            live_events=live_events,
        ):
            yield frame
        if phase2_state.get("cancelled"):
            return

        # ------------------------------------------------------------- ASSEMBLE
        assemble_state: dict[str, Any] = {}
        async for frame in run_assemble_stage(
            plan=plan,
            work_dir=work_dir,
            output_dir=output_dir,
            sources_dir=sources_dir,
            figures_dir=figures_dir,
            store=store,
            session=session,
            budget=budget,
            idea_block=idea_block,
            analysis_block=analysis_block,
            analysis_dep_keys=analysis_dep_keys,
            instructions_for=_instructions_for,
            agent_runner=_agent,
            cancelled_fn=_cancelled,
            out_state=assemble_state,
        ):
            yield frame
        if assemble_state.get("terminated"):
            return
        docx_file = assemble_state["docx_file"]
        bib_file = assemble_state["bib_file"]
        assemble_resumed = assemble_state["assemble_resumed"]
        assemble_inputs_hash = assemble_state["assemble_inputs_hash"]
        assemble_deps = assemble_state["assemble_deps"]

        # ------------------------------------------------------------ GATES LOOP
        gates_state: dict[str, Any] = {}
        async for frame in run_gates_and_revision_loop(
            plan=plan,
            work_dir=work_dir,
            output_dir=output_dir,
            sources_dir=sources_dir,
            figures_dir=figures_dir,
            docx_file=docx_file,
            bib_file=bib_file,
            store=store,
            session=session,
            budget=budget,
            api_key=api_key,
            base_url=base_url,
            source_store=source_store,
            assemble_resumed=assemble_resumed,
            assemble_inputs_hash=assemble_inputs_hash,
            assemble_deps=assemble_deps,
            max_revision_rounds=max_revision_rounds,
            instructions_for=_instructions_for,
            agent_runner=_agent,
            cancelled_fn=_cancelled,
            out_state=gates_state,
        ):
            yield frame
        if gates_state.get("terminated"):
            return
        gate_report = gates_state["gate_report"]
        docx_file = gates_state["docx_file"]

        # -------------------------------------------------------------- FINALIZE
        async for frame in run_finalize_stage(
            work_dir=work_dir,
            output_dir=output_dir,
            docx_file=docx_file,
            gate_report=gate_report,
            store=store,
            session=session,
            budget=budget,
            task_id=task_id,
            run_review=run_review,
            total_start=total_start,
            agent_runner=_agent,
            cancelled_fn=_cancelled,
        ):
            yield frame

    except asyncio.CancelledError:
        for t in phase2_tasks:
            if not t.done():
                t.cancel()
        if phase2_tasks:
            await asyncio.gather(*phase2_tasks, return_exceptions=True)
            session.mark_stage("research_figures", "cancelled")
        session.finish("cancelled", budget.snapshot())
        raise
    finally:
        if _retry_token is not None:
            _RETRY_NOTIFY.reset(_retry_token)
