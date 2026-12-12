"""Code-as-orchestration combinators built over AgentSupervisor and run_agent."""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Awaitable, Callable, Generator, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Generic, TypeVar

from ..agent import AgentResult, RunConfig, ToolExecutor, run_agent
from ..kernel.budget import BudgetGuard
from ..kernel.events import HookBus
from ..llm.base import LLMClient
from ..llm.factory import create_llm_client
from ..tools.factory import build_tool_registry_async
from .supervisor import AgentSupervisor, AgentTaskResult, AgentTaskSpec

T = TypeVar("T")

ParallelTask = (
    tuple[str, Callable[..., Any] | Awaitable[Any]]
    | tuple[AgentTaskSpec, Callable[[AgentTaskSpec], Awaitable[Any]]]
    | AgentTaskSpec
)
PipelineStage = Callable[..., Any] | tuple[str, Callable[..., Any]]


@dataclass
class WorkflowContext:
    """Shared execution context for composable Python workflows."""

    work_dir: Path
    output_dir: Path | None = None
    model: str = ""
    api_key: str | None = None
    base_url: str | None = None
    provider: str | None = None
    budget: BudgetGuard | None = None
    hooks: HookBus | None = None
    cancel_event: asyncio.Event | None = None
    approver: Any | None = None
    steer_queue: asyncio.Queue | None = None
    session_log: Any | None = None
    max_concurrency: int = 4
    event_sink: Callable[[dict[str, Any]], Any] | None = None
    llm_client_factory: Callable[..., LLMClient] | None = None
    tools_factory: Callable[..., ToolExecutor] | None = None
    source_store: Any | None = None
    platform_store: Any | None = None
    artifact_store: Any | None = None
    analysis_project_id: str | None = None
    analysis_task_id: str | None = None
    artifact_session: str | None = None
    enable_mcp: bool = True
    enable_research_os: bool = True
    enable_vision_tool_results: bool = False
    artifacts: dict[str, Any] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.work_dir = Path(self.work_dir)
        if self.output_dir is not None:
            self.output_dir = Path(self.output_dir)

    def is_cancelled(self) -> bool:
        """Return True when cooperative cancellation has been requested."""
        return self.cancel_event is not None and self.cancel_event.is_set()

    async def emit(self, event: dict[str, Any]) -> None:
        """Record *event* locally and forward it to *event_sink* if attached."""
        self.events.append(event)
        if self.event_sink is None:
            return
        outcome = self.event_sink(event)
        if inspect.isawaitable(outcome):
            await outcome

    def supervisor(self, max_concurrency: int | None = None) -> AgentSupervisor:
        """Create an AgentSupervisor wired to this context's event sink."""
        return AgentSupervisor(
            max_concurrency=max_concurrency or self.max_concurrency,
            event_sink=self.emit,
        )


def _positional_param_count(fn: Callable[..., Any]) -> int | None:
    """Return max positional arg count accepted by *fn*, or None if *args."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return 0
    count = 0
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_POSITIONAL:
            return None
        if param.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            count += 1
    return count


async def _invoke_callable(fn: Callable[..., Any], *args: Any) -> Any:
    """Call *fn* with as many positional *args* as it accepts and await if needed."""
    max_pos = _positional_param_count(fn)
    chosen = args if max_pos is None else args[:max_pos]
    outcome = fn(*chosen)
    if inspect.isawaitable(outcome):
        return await outcome
    return outcome


class _PhaseScope(Generic[T]):
    """Async context manager + awaitable runner for named workflow phases."""

    def __init__(
        self,
        ctx: WorkflowContext,
        name: str,
        fn: Callable[..., Any] | Awaitable[T] | None = None,
    ) -> None:
        self.ctx = ctx
        self.name = name
        self._fn = fn
        self._started = 0.0

    async def __aenter__(self) -> _PhaseScope[T]:
        if self.ctx.is_cancelled():
            await self.ctx.emit({"type": "phase", "phase": self.name, "status": "cancelled"})
            raise asyncio.CancelledError(f"Workflow cancelled before phase {self.name!r}")
        self._started = time.monotonic()
        await self.ctx.emit({"type": "phase", "phase": self.name, "status": "start"})
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        elapsed = round(time.monotonic() - self._started, 3)
        if exc_type is asyncio.CancelledError or self.ctx.is_cancelled():
            await self.ctx.emit({
                "type": "phase",
                "phase": self.name,
                "status": "cancelled",
                "seconds": elapsed,
            })
        elif exc is not None:
            await self.ctx.emit({
                "type": "phase",
                "phase": self.name,
                "status": "failed",
                "error": str(exc),
                "seconds": elapsed,
            })
        else:
            await self.ctx.emit({
                "type": "phase",
                "phase": self.name,
                "status": "complete",
                "seconds": elapsed,
            })

    async def _run(self) -> T:
        if self._fn is None:
            raise RuntimeError("phase() awaited without a callable or awaitable")
        async with self:
            if inspect.isawaitable(self._fn):
                return await self._fn
            return await _invoke_callable(self._fn, self.ctx)

    def __await__(self) -> Generator[Any, None, T]:
        return self._run().__await__()


def phase(
    ctx: WorkflowContext,
    name: str,
    fn: Callable[..., Any] | Awaitable[T] | None = None,
) -> _PhaseScope[T]:
    """Wrap a workflow phase as either ``async with phase(ctx, name):`` or ``await phase(ctx, name, fn)``."""
    return _PhaseScope(ctx, name, fn)


async def parallel(
    ctx: WorkflowContext,
    tasks: Iterable[ParallelTask] | Mapping[str, Callable[..., Any] | Awaitable[Any]],
    execute: Callable[[AgentTaskSpec], Awaitable[Any]] | None = None,
    *,
    max_concurrency: int | None = None,
    role: str = "worker",
    fail_fast: bool = False,
) -> list[AgentTaskResult]:
    """Run independent tasks concurrently via :class:`AgentSupervisor`."""
    raw_items: Iterable[ParallelTask] = tasks.items() if isinstance(tasks, Mapping) else tasks
    specs: list[AgentTaskSpec] = []
    handlers: dict[str, Callable[[AgentTaskSpec], Awaitable[Any]]] = {}

    for item in raw_items:
        if isinstance(item, AgentTaskSpec):
            if execute is None:
                raise ValueError("execute callable is required when passing AgentTaskSpec items")
            specs.append(item)
            handlers[item.id] = execute
        elif isinstance(item, tuple) and len(item) == 2:
            head, body = item
            if isinstance(head, AgentTaskSpec):
                if not callable(body):
                    raise TypeError("Second element of (AgentTaskSpec, fn) must be callable")
                specs.append(head)
                handlers[head.id] = body
            else:
                spec = AgentTaskSpec(id=str(head), role=role)
                specs.append(spec)
                if inspect.isawaitable(body):
                    async def _await_body(_spec: AgentTaskSpec, _aw: Awaitable[Any] = body) -> Any:
                        return await _aw
                    handlers[spec.id] = _await_body
                elif callable(body):
                    async def _call_body(spec_arg: AgentTaskSpec, _fn: Callable[..., Any] = body) -> Any:
                        return await _invoke_callable(_fn, ctx, spec_arg)
                    handlers[spec.id] = _call_body
                else:
                    raise TypeError(f"Task {head!r} must be callable or awaitable")
        else:
            raise TypeError(f"Unsupported parallel task item: {item!r}")

    if not specs:
        return []

    effective_cancel = ctx.cancel_event
    local_cancel: asyncio.Event | None = None
    if fail_fast:
        local_cancel = asyncio.Event()
        if ctx.is_cancelled():
            local_cancel.set()
        effective_cancel = local_cancel

    async def _dispatch(spec: AgentTaskSpec) -> Any:
        if ctx.is_cancelled() and local_cancel is not None:
            local_cancel.set()
            raise asyncio.CancelledError()
        try:
            return await handlers[spec.id](spec)
        except asyncio.CancelledError:
            raise
        except Exception:
            if local_cancel is not None:
                local_cancel.set()
            raise

    supervisor = ctx.supervisor(max_concurrency=max_concurrency)
    results = await supervisor.run_ready(specs, _dispatch, cancel_event=effective_cancel)
    if fail_fast:
        for res in results:
            if res.status == "failed":
                raise RuntimeError(res.error or f"Parallel task {res.task_id!r} failed")
    return results


async def pipeline(
    ctx: WorkflowContext,
    stages: Sequence[PipelineStage],
    initial: Any = None,
) -> Any:
    """Execute stages sequentially, threading each stage's return value to the next."""
    current = initial
    for idx, stage in enumerate(stages):
        if isinstance(stage, tuple) and len(stage) == 2:
            stage_name, fn = stage
        elif callable(stage):
            fn = stage
            stage_name = getattr(fn, "__name__", f"stage_{idx}")
        else:
            raise TypeError(f"Unsupported pipeline stage: {stage!r}")

        async with phase(ctx, stage_name):
            current = await _invoke_callable(fn, current, ctx)
    return current


async def run_typed_agent(
    ctx: WorkflowContext,
    *,
    prompt: str,
    system_prompt: str,
    output_schema: dict[str, Any] | None = None,
    agent_id: str = "",
    agent_role: str = "",
    model: str | None = None,
    llm_client: LLMClient | None = None,
    tools: ToolExecutor | None = None,
    max_turns: int = 20,
    auto_continue: bool = False,
    max_continuations: int = 3,
    temperature: float = 0.5,
    max_tokens: int = 16384,
    write_reminder_turn: int | None = None,
    parser: Callable[[Any], Any] | None = None,
) -> AgentResult:
    """Run an agent with optional JSON schema validation and context wiring."""
    effective_model = model or ctx.model
    owns_client = llm_client is None
    if llm_client is None:
        if ctx.llm_client_factory is not None:
            llm_client = ctx.llm_client_factory(
                api_key=ctx.api_key,
                base_url=ctx.base_url,
                model=effective_model,
                provider=ctx.provider,
            )
        else:
            llm_client = create_llm_client(
                api_key=ctx.api_key,
                base_url=ctx.base_url,
                model=effective_model,
                provider=ctx.provider,
            )

    owns_tools = tools is None
    if tools is None:
        if ctx.tools_factory is not None:
            tools = ctx.tools_factory(ctx)
        else:
            tools = await build_tool_registry_async(
                ctx.work_dir,
                output_dir=ctx.output_dir or ctx.work_dir,
                source_store=ctx.source_store,
                platform_store=ctx.platform_store,
                artifact_store=ctx.artifact_store or ctx.platform_store,
                analysis_project_id=ctx.analysis_project_id,
                analysis_task_id=ctx.analysis_task_id,
                artifact_session=ctx.artifact_session,
                enable_mcp=ctx.enable_mcp,
                enable_research_os=ctx.enable_research_os,
                enable_vision_tool_results=ctx.enable_vision_tool_results,
            )

    try:
        result = await run_agent(
            prompt=prompt,
            system_prompt=system_prompt,
            llm_client=llm_client,
            tools=tools,
            config=RunConfig(
                max_turns=max_turns,
                auto_continue=auto_continue,
                max_continuations=max_continuations,
                temperature=temperature,
                max_tokens=max_tokens,
                budget=ctx.budget,
                hooks=ctx.hooks,
                cancel_event=ctx.cancel_event,
                approver=ctx.approver,
                session_log=ctx.session_log,
                agent_id=agent_id,
                agent_role=agent_role,
                write_reminder_turn=write_reminder_turn,
                output_schema=output_schema,
            ),
            steer_queue=ctx.steer_queue,
        )
        if parser is not None and result.structured_output is not None:
            result.structured_output = parser(result.structured_output)
        await ctx.emit({
            "type": "agent_result",
            "agent_id": agent_id,
            "role": agent_role,
            "success": result.success,
            "stop_reason": result.stop_reason,
            "turns": result.turns,
        })
        return result
    finally:
        if owns_client:
            await llm_client.close()
        if owns_tools:
            close_fn = getattr(tools, "close", None)
            if callable(close_fn):
                closed = close_fn()
                if inspect.isawaitable(closed):
                    await closed
