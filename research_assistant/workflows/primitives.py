"""Code-as-orchestration combinators built over AgentSupervisor and run_agent."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..agent import AgentResult, RunConfig, ToolExecutor, run_agent
from ..kernel.budget import BudgetGuard
from ..kernel.events import HookBus
from ..llm.base import LLMClient
from ..llm.factory import create_llm_client
from ..tools.factory import build_tool_registry_async
from .supervisor import AgentSupervisor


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
