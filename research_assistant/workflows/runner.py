"""Executor for declarative, non-paper research workflows."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

from ..agent import AgentResult, RunConfig, run_agent
from ..core import atomic_write_text
from ..kernel.budget import BudgetExceededError, BudgetGuard, BudgetLimits
from ..kernel.events import EventKind, HookBus, HookVerdict
from ..llm.factory import create_llm_client
from ..tools.factory import build_tool_registry_async
from .registry import (
    WorkflowDefinition,
    WorkflowStep,
    get_workflow_registry,
    resolve_role_model,
)
from .supervisor import AgentSupervisor, AgentTaskSpec

_SECTION_SPLIT_RE = re.compile(r"\n\n(?=\[[^\n]+\]\n)")


def _truncate_context_balanced(context: str, max_chars: int = 12_000) -> str:
    """Truncate multi-parent upstream context with balanced per-parent budgets."""
    if len(context) <= max_chars:
        return context
    sections = _SECTION_SPLIT_RE.split(context)
    if len(sections) <= 1:
        return context[-max_chars:]

    sep_cost = 2 * (len(sections) - 1)
    budget = max(0, max_chars - sep_cost)
    lengths = [len(sec) for sec in sections]
    allocations = [0] * len(sections)
    remaining = set(range(len(sections)))

    while remaining and budget > 0:
        share = max(1, budget // len(remaining))
        settled = [idx for idx in remaining if lengths[idx] <= share]
        if not settled:
            per = budget // len(remaining)
            rem = budget % len(remaining)
            for pos, idx in enumerate(sorted(remaining)):
                allocations[idx] = per + (1 if pos < rem else 0)
            break
        for idx in settled:
            allocations[idx] = lengths[idx]
            budget -= lengths[idx]
            remaining.remove(idx)

    trimmed: list[str] = []
    marker = "...[truncated]...\n"
    for sec, alloc in zip(sections, allocations, strict=True):
        if len(sec) <= alloc:
            trimmed.append(sec)
            continue
        if "\n" in sec:
            header, body = sec.split("\n", 1)
            overhead = len(header) + 1 + len(marker)
            if alloc > overhead + 16:
                keep = alloc - overhead
                trimmed.append(f"{header}\n{marker}{body[-keep:]}")
                continue
        trimmed.append(sec[:alloc])
    return "\n\n".join(trimmed)


def _progress(step: WorkflowStep, message: str, status: str = "running") -> dict[str, Any]:
    return {
        "type": "progress",
        "stage": step.id,
        "message": message,
        "details": {"step_id": step.id, "status": status, "role": step.role},
    }


def _state_path(output_dir: Path, step_id: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in step_id)
    return output_dir / ".ra" / "workflow" / f"{safe}.json"


def _query_fingerprint(query: str) -> str:
    """查询指纹（缺陷 H2）：同一 output_dir 换查询时旧 checkpoint 不再复用。"""
    return hashlib.sha256(query.encode("utf-8")).hexdigest()


def _load_checkpoint(path: Path, query_hash: str) -> str | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        stored = data.get("query_hash")
        if stored is not None and stored != query_hash:
            # 查询已变：旧 checkpoint 的答案与新任务无关，视为待跑。
            return None
        if data.get("status") == "complete" and isinstance(data.get("text"), str):
            return data["text"]
    except (OSError, json.JSONDecodeError, TypeError):
        return None
    return None


def _aggregate_step_usage(top: BudgetGuard, snapshot: dict[str, Any]) -> None:
    """把单个节点的用量聚合进顶层预算（缺陷 H1）。

    此前顶层 BudgetGuard 从未被喂入用量——每节点只有独立 step_budget，
    全局帽形同虚设。这里直接累加 state 字段并采用节点快照里按角色模型
    价格算出的 cost_usd（比用顶层价格表重算更准）；不走 record()，因为
    那会把整个节点记成一「轮」，破坏顶层轮次上限的语义。调度在事件循环
    内串行进行，无需持锁。
    """
    state = top.state
    state.input_tokens += int(snapshot.get("input_tokens", 0))
    state.output_tokens += int(snapshot.get("output_tokens", 0))
    state.cache_creation_tokens += int(snapshot.get("cache_creation_tokens", 0))
    state.cache_read_tokens += int(snapshot.get("cache_read_tokens", 0))
    state.turns += int(snapshot.get("turns", 0))
    state.cost_usd += float(snapshot.get("cost_usd", 0.0))


def _step_budget_limits(top: BudgetGuard, role: Any, *, wave_size: int = 1) -> BudgetLimits:
    """Derive per-step BudgetLimits from remaining top-level budget intersected with *role*.

    扣除顶层预算已消耗的 cost_usd / total_tokens / turns / elapsed，并对并行波
    按 wave_size 均分可消耗额度（wall-clock 并行共享不均分），再与角色限额取 min，
    避免并行波与跨波次多倍突破全局硬上限（BUG-CORE-5）。
    """
    lim = top.limits
    state = top.state
    divisor = max(1, int(wave_size))

    rem_cost: float | None = None
    if lim.max_cost_usd:
        rem_cost = max(1e-6, (lim.max_cost_usd - state.cost_usd) / divisor)

    rem_tokens: int | None = None
    if lim.max_total_tokens:
        rem_tokens = max(1, int((lim.max_total_tokens - state.total_tokens) // divisor))

    rem_turns: int | None = None
    if lim.max_turns:
        rem_turns = max(1, int((lim.max_turns - state.turns) // divisor))

    rem_wall: float | None = None
    if lim.max_wall_seconds:
        elapsed = time.monotonic() - top.started_at
        rem_wall = max(0.001, lim.max_wall_seconds - elapsed)

    remaining_global = BudgetLimits(
        max_cost_usd=rem_cost,
        max_total_tokens=rem_tokens,
        max_turns=rem_turns,
        max_wall_seconds=rem_wall,
    )
    return role.budget_limits(remaining_global)


def _make_dynamic_ctx_factory(
    *,
    work_dir: Path,
    output_dir: Path,
    model: str,
    api_key: str | None,
    base_url: str | None,
    provider: str | None,
    budget: BudgetGuard,
    hooks: HookBus,
    cancel_event: asyncio.Event | None,
    approver: Any | None,
    steer_queue: asyncio.Queue | None,
    live_queue: asyncio.Queue[dict[str, Any] | None],
    source_store: Any | None = None,
    artifact_store: Any | None = None,
    analysis_project_id: str | None = None,
    analysis_task_id: str | None = None,
) -> Any:
    """Build a WorkflowContext factory forwarding live events into *live_queue*."""
    from .primitives import WorkflowContext

    def _emit_to_queue(ev: dict[str, Any]) -> None:
        live_queue.put_nowait({"type": "workflow_event", "event": ev})

    def _factory() -> WorkflowContext:
        return WorkflowContext(
            work_dir=work_dir,
            output_dir=output_dir,
            model=model,
            api_key=api_key,
            base_url=base_url,
            provider=provider,
            budget=budget,
            hooks=hooks,
            cancel_event=cancel_event,
            approver=approver,
            steer_queue=steer_queue,
            event_sink=_emit_to_queue,
            source_store=source_store,
            platform_store=artifact_store,
            artifact_store=artifact_store,
            analysis_project_id=analysis_project_id,
            analysis_task_id=analysis_task_id,
        )

    return _factory


async def _run_step(
    step: WorkflowStep,
    role_prompt: str,
    *,
    query: str,
    context: str,
    model: str,
    work_dir: Path,
    output_dir: Path,
    api_key: str | None,
    base_url: str | None,
    provider: str | None,
    budget: BudgetGuard,
    hooks: HookBus,
    cancel_event: asyncio.Event | None,
    approver: Any | None,
    steer_queue: asyncio.Queue | None,
    max_continuations: int,
    allowed_tools: tuple[str, ...] = (),
    approval_tools: tuple[str, ...] = (),
    extra_extensions: tuple[Any, ...] = (),
    artifact_store: Any | None = None,
    analysis_project_id: str | None = None,
    analysis_task_id: str | None = None,
    source_store: Any | None = None,
) -> AgentResult:
    client = create_llm_client(
        api_key=api_key, base_url=base_url, model=model, provider=provider,
    )
    bounded_context = _truncate_context_balanced(context)
    prompt = (
        f"研究任务：{query}\n\n"
        f"当前工作流节点：{step.title}\n"
        f"节点要求：{step.prompt or '完成该节点并留下可审计的研究记录。'}\n\n"
        f"上游节点结果（可能为空）：\n{bounded_context}"
    )
    from ..kernel.memory import build_memory_store
    from ..prompts import compose_role_system_prompt
    from ..tools.memory_tools import memory_prompt_section

    mem_section = memory_prompt_section(build_memory_store(work_dir))
    workflow_note = (
        "<workflow_context>\n"
        f"你属于一个可恢复的科研工作流（节点：{step.id}，角色：{step.role}）。"
        "结论必须区分事实、推断和不确定性；优先使用工作区工具保存可复现产物。\n"
        f"工作流产物目录：{output_dir}\n"
        "</workflow_context>"
    )
    system = compose_role_system_prompt(
        role_prompt,
        work_dir=work_dir,
        output_dir=output_dir,
        include_skills=True,
        include_rigor=True,
        include_tool_tree=(step.role == "coordinator"),
        include_execution_contract=True,
        extra_sections=(workflow_note, mem_section),
    )
    step_hooks = hooks.fork()
    approval_mode = os.getenv("RA_APPROVAL_MODE", "").strip().lower()
    if approval_tools and approval_mode not in {"off", "none"}:
        async def _require_role_approval(event: Any) -> HookVerdict | None:
            if event.tool_name in approval_tools:
                return HookVerdict(allowed=True, ask=True, reason="该 Agent 角色要求人工审批")
            return None
        step_hooks.on(EventKind.PRE_TOOL_USE, _require_role_approval)
    step_tools = await build_tool_registry_async(
        work_dir,
        output_dir=output_dir,
        source_store=source_store,
        artifact_store=artifact_store,
        analysis_project_id=analysis_project_id,
        analysis_task_id=analysis_task_id,
        allowed_tools=allowed_tools or None,
        approval_tools=approval_tools or None,
        extra_extensions=extra_extensions or None,
        enable_mcp=True,
        include_mcp_when_filtered=True,
    )
    try:
        result = await run_agent(
            prompt=prompt,
            system_prompt=system,
            llm_client=client,
            tools=step_tools,
            config=RunConfig(
                budget=budget,
                hooks=step_hooks,
                cancel_event=cancel_event,
                approver=approver,
                max_continuations=max_continuations,
                session_log=None,
                agent_id=step.id,
                agent_role=step.role,
            ),
            steer_queue=steer_queue,
        )
        result.budget_snapshot = budget.snapshot()
        return result
    finally:
        await client.close()
        await step_tools.close()


async def run_registered_workflow(
    workflow: WorkflowDefinition,
    query: str,
    model: str,
    work_dir: Path,
    output_dir: Path,
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    provider: str | None = None,
    data_files: list[str] | None = None,
    cancel_event: asyncio.Event | None = None,
    budget_limits: BudgetLimits | None = None,
    approver: Any | None = None,
    steer_queue: asyncio.Queue | None = None,
    project_instructions: str = "",
    retrieval_block: str = "",
    source_store: Any | None = None,
    artifact_store: Any | None = None,
    analysis_project_id: str | None = None,
    analysis_task_id: str | None = None,
) -> AsyncGenerator[dict[str, Any], None]:
    """Execute any declarative workflow with parallel ready nodes.

    Completed node checkpoints are JSON records under the durable output root;
    restarting the task therefore skips nodes that already produced a result.
    The paper workflow deliberately uses its specialized executor instead.
    """
    registry = get_workflow_registry()
    workflow.validate(registry.roles)
    output_dir.mkdir(parents=True, exist_ok=True)
    if artifact_store is None or analysis_project_id is None:
        platform_db = Path(work_dir) / ".ra" / "platform.sqlite3"
        if platform_db.is_file():
            try:
                from ..runtime.platform_store import PlatformStore

                platform_store = PlatformStore(platform_db)
                project = platform_store.ensure_project(work_dir)
                artifact_store = artifact_store or platform_store
                analysis_project_id = analysis_project_id or str(project["id"])
            except Exception:
                pass
    budget = BudgetGuard(limits=budget_limits or BudgetLimits.from_env(), model=model)
    hooks = HookBus()
    completed: dict[str, str] = {}
    pending = {step.id: step for step in workflow.steps}
    project_context = (
        f"\n\n项目长期指令：\n{project_instructions.strip()}"
        if project_instructions.strip() else ""
    )
    retrieval_context = f"\n\n{retrieval_block.strip()}" if retrieval_block.strip() else ""
    locked_plan_anchor = (
        "\n\n[锁定计划契约] 本任务存在用户审定锁定的执行计划（详见 `sources/prior_chat/LOCKED_PLAN.md`），"
        "请严格对齐其范围、方法与交付物清单执行。"
        if "LOCKED_PLAN.md" in retrieval_context
        else ""
    )
    data_context = ""
    if data_files:
        from ..core import get_data_files, process_data_files

        resolved_data = get_data_files(work_dir, data_files)
        if resolved_data:
            process_data_files(work_dir, resolved_data, str(output_dir), delete_originals=False)
            data_context = "\n\n[用户附带数据文件]\n" + "\n".join(f"- {p}" for p in resolved_data)
        else:
            data_context = "\n\n[用户附带数据文件]\n" + "\n".join(f"- {p}" for p in data_files)
    try:
        concurrency = int(os.getenv("RA_AGENT_CONCURRENCY", "4"))
    except ValueError:
        concurrency = 4
    supervisor_events: list[dict[str, Any]] = []
    supervisor = AgentSupervisor(max_concurrency=concurrency, event_sink=supervisor_events.append)

    # Restore node-level checkpoints before scheduling new work.
    query_hash = _query_fingerprint(query)
    for step in workflow.steps:
        text = _load_checkpoint(_state_path(output_dir, step.id), query_hash)
        if text is not None:
            completed[step.id] = text
            pending.pop(step.id, None)
            yield _progress(step, f"已恢复节点：{step.title}", "resumed")

    while pending:
        if cancel_event is not None and cancel_event.is_set():
            yield {"type": "progress", "stage": "cancelled", "message": "工作流已取消"}
            return
        # 全局预算闸门（缺陷 H1）：上一波聚合后的用量若已触顶，终止而不是
        # 继续调度烧钱。check() 硬 breach 抛 BudgetExceededError。
        try:
            budget.check()
        except BudgetExceededError as exc:
            yield {
                "type": "result", "status": "failed", "workflow_id": workflow.id,
                "error": f"全局预算超限：{exc.report}",
            }
            return
        ready = [
            step for step in pending.values()
            if all(parent in completed for parent in step.depends_on)
        ]
        if not ready:
            raise RuntimeError(f"workflow {workflow.id} cannot make progress; dependency cycle or missing node")
        for step in ready:
            yield _progress(step, f"开始：{step.title}")

        live_queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        is_dynamic_wave = workflow.id == "dynamic" or any(s.role == "coordinator" for s in ready)

        async def execute(
            step: WorkflowStep,
            step_live_queue: asyncio.Queue[dict[str, Any] | None] = live_queue,
            wave_size: int = len(ready),
        ) -> tuple[WorkflowStep, AgentResult, float]:
            started = time.monotonic()
            upstream = "\n\n".join(
                f"[{parent}]\n{completed[parent]}" for parent in step.depends_on
            )
            if (
                not step.depends_on
                or step.id in ("evidence", "analysis_run")
                or step.role == "data_analyst"
            ):
                upstream += retrieval_context + data_context
            elif locked_plan_anchor:
                upstream += locked_plan_anchor
            role = registry.get_role(step.role)
            step_model = resolve_role_model(model, role.model_tier)
            step_budget = BudgetGuard(
                limits=_step_budget_limits(budget, role, wave_size=wave_size),
                model=step_model,
            )
            extra_exts: tuple[Any, ...] = ()
            if workflow.id == "dynamic" or step.role == "coordinator":
                from ..tools.workflow_tool import build_workflow_extension

                extra_exts = (
                    build_workflow_extension(
                        _make_dynamic_ctx_factory(
                            work_dir=work_dir,
                            output_dir=output_dir,
                            model=step_model,
                            api_key=api_key,
                            base_url=base_url,
                            provider=provider,
                            budget=step_budget,
                            hooks=hooks,
                            cancel_event=cancel_event,
                            approver=approver,
                            steer_queue=steer_queue,
                            live_queue=step_live_queue,
                            source_store=source_store,
                            artifact_store=artifact_store,
                            analysis_project_id=analysis_project_id,
                            analysis_task_id=analysis_task_id,
                        ),
                    ),
                )
            result = await _run_step(
                step,
                role.system_prompt + project_context,
                query=query,
                context=upstream,
                model=step_model,
                work_dir=work_dir,
                output_dir=output_dir,
                api_key=api_key,
                base_url=base_url,
                provider=provider,
                budget=step_budget,
                hooks=hooks,
                cancel_event=cancel_event,
                approver=approver,
                steer_queue=steer_queue,
                max_continuations=role.max_continuations,
                allowed_tools=role.tool_allowlist,
                approval_tools=role.approval_tools,
                extra_extensions=extra_exts,
                artifact_store=artifact_store,
                analysis_project_id=analysis_project_id,
                analysis_task_id=analysis_task_id,
                source_store=source_store,
            )
            return step, result, time.monotonic() - started

        specs = [AgentTaskSpec(
            step.id, step.role, tuple(step.depends_on),
            metadata={"workflow_id": workflow.id, "title": step.title},
            timeout_seconds=step.timeout_seconds,
        ) for step in ready]
        ready_by_id = {step.id: step for step in ready}
        async def execute_spec(spec: AgentTaskSpec, ready_steps: dict[str, WorkflowStep] = ready_by_id) -> Any:
            return await execute(ready_steps[spec.id])

        if is_dynamic_wave:
            async def _run_wave(
                wave_specs: list[AgentTaskSpec] = specs,
                exec_fn: Any = execute_spec,
                q: asyncio.Queue[dict[str, Any] | None] = live_queue,
            ) -> Any:
                try:
                    return await supervisor.run_ready(wave_specs, exec_fn, cancel_event=cancel_event)
                finally:
                    q.put_nowait(None)

            wave_task = asyncio.create_task(_run_wave())
            while True:
                ev = await live_queue.get()
                if ev is None:
                    break
                yield ev
            results = await wave_task
        else:
            results = await supervisor.run_ready(specs, execute_spec, cancel_event=cancel_event)
        for event in supervisor_events:
            yield event
        supervisor_events.clear()
        result_by_id = {item.task_id: item for item in results}
        for step in ready:
            agent_result = result_by_id[step.id]
            if agent_result.status == "cancelled":
                yield _progress(step, f"{step.title} 已取消", "cancelled")
                yield {"type": "progress", "stage": "cancelled", "message": "工作流已取消"}
                return
            if agent_result.status == "failed":
                yield _progress(step, agent_result.error or f"{step.title} 失败", "failed")
                yield {
                    "type": "result", "status": "failed", "workflow_id": workflow.id,
                    "failed_step": step.id, "error": agent_result.error or "agent failed",
                }
                return
            step, result, elapsed = await _normalize_supervised_result(step, agent_result)
            if result.stop_reason == "cancelled":
                yield _progress(step, f"{step.title} 已取消", "cancelled")
                yield {"type": "progress", "stage": "cancelled", "message": "工作流已取消"}
                return
            if not result.success or result.stop_reason == "budget_exceeded":
                err_msg = result.error or (
                    f"{step.title} 因预算超限未完成"
                    if result.stop_reason == "budget_exceeded"
                    else f"{step.title} 失败 ({result.stop_reason})"
                )
                yield _progress(step, err_msg, "failed")
                yield {
                    "type": "result", "status": "failed", "workflow_id": workflow.id,
                    "failed_step": step.id, "error": err_msg,
                }
                return
            text = result.text_output.strip()
            completed[step.id] = text
            pending.pop(step.id, None)
            # 缺陷 H1：把该节点的真实用量聚合进顶层预算，供下一波的闸门检查。
            _aggregate_step_usage(budget, result.budget_snapshot or {})
            state = {
                "status": "complete", "workflow_id": workflow.id,
                "step_id": step.id, "role": step.role, "text": text,
                "seconds": round(elapsed, 3), "updated_at": time.time(),
                "query_hash": query_hash,
            }
            atomic_write_text(
                _state_path(output_dir, step.id),
                json.dumps(state, ensure_ascii=False, indent=2),
            )
            yield _progress(step, f"完成：{step.title}", "done")
            if text:
                yield {"type": "text", "content": f"[{step.title}]\n{text}\n"}
            yield {"type": "usage", "budget": result.budget_snapshot or budget.snapshot(), "agent_id": step.id, "role": step.role}

    yield {
        "type": "result", "status": "success", "workflow_id": workflow.id,
        "output_dir": str(output_dir), "steps": list(completed),
    }


async def _normalize_supervised_result(step: WorkflowStep, result: Any) -> tuple[WorkflowStep, AgentResult, float]:
    """Keep the runner's historical tuple contract behind the supervisor."""
    _step, agent_result, elapsed = result.value
    return _step, agent_result, float(elapsed)
