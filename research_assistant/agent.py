"""Custom agentic loop — replaces claude-agent-sdk dependency.

Implements a tool-use conversation loop that works with any LLM client
(Anthropic or OpenAI-compatible) and executes tools locally.

Kernel features (all optional, wired via :class:`RunConfig`):
  - hook bus: lifecycle events + PRE_TOOL_USE interception
  - budget guard: token/cost/turn/wall-clock hard caps
  - cancellation: cooperative cancel_event checked between turns and tools
  - activity heartbeat: silence-detection instead of total-duration timeout
  - context management: tool-result externalization + history compaction

Phase 5 模块化拆分：类型/Schema 校验与状态容器位于 ``agent_schema.py``，
看门狗/取消/重试/工具批/预算门与压缩监督位于 ``agent_supervision.py``，
本模块完整 re-export 所有公开与内部符号以保持 100% 向后兼容。
"""

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any

from .agent_schema import (
    _JSON_TYPE_CHECKS,
    _NON_SUCCESS_STOP_REASONS,
    AgentResult,
    MultimodalToolResult,
    OnSteerCallback,
    OnTextCallback,
    OnToolCallback,
    OnToolStartCallback,
    OnTurnStartCallback,
    RunConfig,
    ToolExecutor,
    _accumulate_usage,
    _conservative_request_token_estimate,
    _drain_steer_queue,
    _extract_balanced_json,
    _extract_json_candidates,
    _is_completion_loop,
    _maybe_await,
    _parse_and_validate_output,
    _RunEnv,
    _RunState,
    _SessionMirror,
    _unpack_tool_result,
    _validate_json_schema,
)
from .agent_supervision import (
    _READ_ONLY_BATCH_TOOLS,
    _SOFT_LANDING_THRESHOLD,
    _ActivityWatchdog,
    _append_tool_outcome,
    _cancelable,
    _compact_if_needed,
    _emit_tool_start,
    _execute_tool_batch,
    _finalize_tool_result,
    _llm_call_with_retry,
    _maybe_inject_budget_soft_landing,
    _reserve_budget,
    _run_tool_with_verdict,
    _supports_on_activity,
    _TurnCancelled,
)
from .constants import DEFAULT_MAX_CONTINUATIONS, STEER_PREFIX, TASK_COMPLETE_MARKER
from .kernel.approval import ToolApprovalRequest, resolve_approval
from .kernel.budget import BudgetExceededError, BudgetGuard
from .kernel.context import (
    ContextManager,
    _estimate_text_tokens,
    estimate_tokens,
    externalize_tool_result,
)
from .kernel.events import AgentEvent, EventKind, HookBus
from .kernel.guards import is_search_bash_command, repeat_guard_from_env
from .llm.base import LLMClient, LLMResponse, OnChunkCallback
from .llm.errors import AuthError, HeartbeatTimeoutError, LLMError
from .llm.fallback import FallbackLLMClient
from .models import TokenUsage
from .retry import (
    ContextLimitError,
    ModelConfigError,
    _is_context_limit,
    _is_model_error,
    _is_retryable,
    get_attempt_wall_timeout,
    get_first_byte_timeout,
    get_heartbeat_timeout,
    get_max_retries,
    get_retry_base_delay,
)

__all__ = [
    "AgentEvent",
    "AgentResult",
    "AuthError",
    "BudgetExceededError",
    "BudgetGuard",
    "ContextLimitError",
    "ContextManager",
    "DEFAULT_MAX_CONTINUATIONS",
    "EventKind",
    "FallbackLLMClient",
    "HeartbeatTimeoutError",
    "HookBus",
    "LLMClient",
    "LLMError",
    "LLMResponse",
    "ModelConfigError",
    "MultimodalToolResult",
    "OnChunkCallback",
    "OnSteerCallback",
    "OnTextCallback",
    "OnToolCallback",
    "OnToolStartCallback",
    "OnTurnStartCallback",
    "RunConfig",
    "STEER_PREFIX",
    "TASK_COMPLETE_MARKER",
    "TokenUsage",
    "ToolApprovalRequest",
    "ToolExecutor",
    "_JSON_TYPE_CHECKS",
    "_NON_SUCCESS_STOP_REASONS",
    "_READ_ONLY_BATCH_TOOLS",
    "_SOFT_LANDING_THRESHOLD",
    "_ActivityWatchdog",
    "_RunEnv",
    "_RunState",
    "_SessionMirror",
    "_TurnCancelled",
    "_accumulate_usage",
    "_append_continuation",
    "_append_tool_outcome",
    "_call_llm_turn",
    "_cancelable",
    "_compact_if_needed",
    "_conservative_request_token_estimate",
    "_drain_steer_and_announce",
    "_drain_steer_queue",
    "_emit_tool_start",
    "_estimate_text_tokens",
    "_execute_tool_batch",
    "_extract_balanced_json",
    "_extract_json_candidates",
    "_finalize_tool_result",
    "_is_completion_loop",
    "_is_context_limit",
    "_is_model_error",
    "_is_retryable",
    "_llm_call_with_retry",
    "_maybe_await",
    "_maybe_inject_budget_soft_landing",
    "_parse_and_validate_output",
    "_prepare_run",
    "_reserve_budget",
    "_run_tool_with_verdict",
    "_supports_on_activity",
    "_unpack_tool_result",
    "_validate_json_schema",
    "estimate_tokens",
    "externalize_tool_result",
    "is_search_bash_command",
    "resolve_approval",
    "run_agent",
]

logger = logging.getLogger(__name__)


async def run_agent(
    prompt: str,
    system_prompt: str,
    llm_client: LLMClient,
    tools: ToolExecutor,
    *,
    config: RunConfig | None = None,
    max_turns: int = 200,
    auto_continue: bool = True,
    max_continuations: int = DEFAULT_MAX_CONTINUATIONS,
    temperature: float = 0.5,
    max_tokens: int = 16384,
    on_text: OnTextCallback | None = None,
    on_thought: OnTextCallback | None = None,
    on_tool_use: OnToolCallback | None = None,
    on_tool_start: OnToolStartCallback | None = None,
    on_turn_start: OnTurnStartCallback | None = None,
    steer_queue: asyncio.Queue | None = None,
    on_steer_injected: OnSteerCallback | None = None,
) -> AgentResult:
    """Run an agentic conversation loop to completion.

    A+ 阶段 3 / A-1 拆分后的编排壳：本函数只保留**顺序决策**（回合循环、
    各阶段衔接、终止判定），可变的运行状态显式化为 :class:`_RunState`，
    运行环境为 :class:`_RunEnv`，各阶段（预算门 / LLM 调用 / 压缩 / 工具批 /
    steer 注入）各自成模块级函数。所有错误都以 ``Error …`` 语义经
    ``AgentResult``/异常上抛路径返回，行为与拆分前逐分支等价。

    Args:
        prompt: The user's initial request.
        system_prompt: System instructions for the LLM.
        llm_client: The LLM client to use.
        tools: Tool registry for executing tool calls.
        config: Kernel configuration. When given, supersedes the individual
            legacy keyword arguments below.
        max_turns: Maximum number of LLM call rounds.
        auto_continue: If True, send "Continue." when the LLM stops naturally.
        max_continuations: Max auto-continue attempts.
        temperature: LLM temperature.
        max_tokens: Max tokens per LLM response.
        on_text: Callback for streaming text output.
        on_thought: Callback for streaming reasoning/thinking deltas (R17).
            Delivered on a separate channel; never part of the reply text.
        on_tool_use: Callback(tool_name, arguments, result) after tool execution.
        on_tool_start: Callback(tool_name, arguments) before tool execution.
        on_turn_start: Callback(turn, elapsed, usage) at start of each LLM call.
        steer_queue: asyncio.Queue for mid-execution user messages.
        on_steer_injected: Callback(message) when a steer is consumed.

    Returns:
        AgentResult with collected output, metadata, and stop_reason.
    """
    env, state = _prepare_run(
        prompt=prompt, system_prompt=system_prompt, llm_client=llm_client,
        tools=tools, config=config, max_turns=max_turns,
        auto_continue=auto_continue, max_continuations=max_continuations,
        temperature=temperature, max_tokens=max_tokens,
        on_text=on_text, on_thought=on_thought, on_tool_use=on_tool_use,
        on_tool_start=on_tool_start, on_turn_start=on_turn_start,
        steer_queue=steer_queue, on_steer_injected=on_steer_injected,
    )
    cfg = env.cfg
    mirror = state.mirror
    start_time = time.time()

    async def _emit(kind: EventKind, **kw: Any) -> Any:
        return await env.hooks.emit(AgentEvent(kind, **kw))

    # --- RUN_START + 历史镜像入账（原 setup 段尾部，需 await 故留在编排壳） ---
    await _emit(EventKind.RUN_START, payload={"prompt_chars": len(prompt)})
    for restored in state.messages[:-1]:
        mirror.log_append(restored, origin="history")
    mirror.log_append(state.messages[-1], origin="current")

    async def _supervised_chat(
        *,
        messages: list[dict],
        system: str,
        temperature: float,
        max_tokens: int,
    ) -> LLMResponse:
        """带完整监督的单次 chat 调用，注入给压缩摘要（kernel/context）。

        复用主链路同一套设施——_ActivityWatchdog 两阶段看门狗（活动标记在
        每尝试入口自清）、_llm_call_with_retry 指数退避重试、_cancelable 停止
        打断（_TurnCancelled 语义与主链路一致）——不自建第二套监督。
        """
        watchdog = _ActivityWatchdog(
            env.heartbeat_timeout,
            # 显式配置的静默窗若小于首字节默认值，则以其为准（不放宽调用方契约）
            first_byte_timeout=min(env.heartbeat_timeout, get_first_byte_timeout()),
            wall_timeout=get_attempt_wall_timeout(),
        )
        kwargs: dict[str, Any] = (
            {"on_activity": watchdog.beat} if env.use_activity else {}
        )
        return await _cancelable(
            _llm_call_with_retry(
                llm_client, messages, system, None,
                temperature, max_tokens, env.heartbeat_timeout,
                env.max_retries, env.base_delay,
                extra_kwargs=kwargs,
                watchdog=watchdog,
            ),
            cfg.cancel_event,
        )
    env.supervised_chat = _supervised_chat

    run_end_emitted = False
    try:
        turn = -1
        for turn in range(cfg.max_turns):
            # --- cooperative cancellation -------------------------------------
            if cfg.cancel_event is not None and cfg.cancel_event.is_set():
                state.stop_reason = "cancelled"
                break

            await _drain_steer_and_announce(env, state)

            await _maybe_await(
                env.on_turn_start, turn + 1, time.time() - start_time,
                state.total_usage,
            )
            await _emit(EventKind.TURN_START, turn=turn + 1)

            # --- budget gate ---------------------------------------------------
            reservation, request_max_tokens, blocked = await _reserve_budget(
                env, state, turn,
            )
            if blocked:
                break

            _maybe_inject_budget_soft_landing(env, state)

            # --- LLM call ------------------------------------------------------
            try:
                response = await _call_llm_turn(
                    env, state, turn, request_max_tokens, reservation,
                )
            except _TurnCancelled:
                state.stop_reason = "cancelled"
                break
            # BudgetExceededError / Exception / BaseException 的清理与事件已在
            # _call_llm_turn 内完成（归还预留 + RUN_END），这里原样上抛。

            # --- context compaction (after measuring real usage) ---------------
            if await _compact_if_needed(env, state, turn, response):
                break

            if response.content:
                if (
                    state.collected_text
                    and state.prev_stop_reason != "max_tokens"
                    and not state.collected_text.endswith("\n")
                    and not response.content.startswith("\n")
                ):
                    state.collected_text += "\n\n"
                state.collected_text += response.content
                if not env.streaming:
                    await _maybe_await(env.on_text, response.content)
            state.prev_stop_reason = response.stop_reason

            if response.tool_calls:
                if await _execute_tool_batch(env, state, turn, response):
                    # cancel hit mid-tool-batch
                    break
                state.recent_text_responses.clear()
                if state.consecutive_denied_turns >= 4:
                    state.stop_reason = "loop_detected"
                    break
                if cfg.max_turns >= 12 and cfg.write_reminder_turn is not None and turn == cfg.max_turns - 6:
                    state.messages.append({
                        "role": "user",
                        "content": (
                            "[System Notice] You have 5 turns left before the turn limit. "
                            "Stop starting broad new searches; wrap up verification and write "
                            "your required deliverable file(s) NOW so they are saved cleanly before the limit."
                        ),
                    })
                    mirror.log_append(state.messages[-1])
                elif cfg.max_turns >= 6 and turn == cfg.max_turns - 3:
                    if cfg.write_reminder_turn is not None:
                        notice = (
                            "[System Notice] You have only 2 turns left before the turn limit. "
                            "Do NOT inspect more files or run exploration scripts. Immediately invoke "
                            "write_file or run_python (keeping each call concise to avoid output "
                            "truncation) to save your required output deliverable file NOW."
                        )
                    else:
                        notice = (
                            "[System Notice] You are approaching the per-turn tool limit. "
                            "Stop calling tools now and immediately present your complete "
                            "structured synthesis and plan based on the gathered results."
                        )
                    state.messages.append({"role": "user", "content": notice})
                    mirror.log_append(state.messages[-1])
                elif state.consecutive_denied_turns == 2:
                    state.messages.append({
                        "role": "user",
                        "content": (
                            "[System Notice] Your last 2 turns were blocked by the repetition/budget guard. "
                            "Do NOT retry the blocked tool call. Immediately synthesize the files and "
                            "results you already gathered and output your final response (or write your "
                            "final deliverable file)."
                        ),
                    })
                    mirror.log_append(state.messages[-1])
                else:
                    reminded_this_turn = False
                    for milestone in (12, 20):
                        if state.search_calls >= milestone and milestone not in state.search_notice_milestones:
                            state.search_notice_milestones.add(milestone)
                            state.messages.append({
                                "role": "user",
                                "content": (
                                    f"[System Notice] You have completed {state.search_calls} literature/web "
                                    "searches in this run. You already have ample source material saved. "
                                    "Stop launching broad searches and now synthesize the gathered papers, "
                                    "compare existing reviews, save any structured report/plan files, and "
                                    "deliver your final response."
                                ),
                            })
                            mirror.log_append(state.messages[-1])
                            reminded_this_turn = True
                            break
                    if (
                        not reminded_this_turn
                        and cfg.write_reminder_turn is not None
                        and (turn + 1) >= cfg.write_reminder_turn
                        and not state.files_written
                        and not state.write_reminder_sent
                    ):
                        state.write_reminder_sent = True
                        state.messages.append({
                            "role": "user",
                            "content": (
                                f"[System Notice] You have used {turn + 1} turns and have not written "
                                "any output file yet. STOP reading additional source files or running "
                                "broad searches immediately. Synthesize the evidence you already have "
                                "and write your required output files NOW."
                            ),
                        })
                        mirror.log_append(state.messages[-1])
                continue

            if response.stop_reason == "max_tokens":
                await _append_continuation(
                    env, state, content=response.content,
                    nudge="Continue from where you left off.",
                )
                if state.continuation_count >= cfg.max_continuations:
                    state.stop_reason = "max_continuations"
                    break
                continue

            if cfg.output_schema is not None and response.stop_reason != "max_tokens":
                primary_text = (
                    (response.content or "")
                    if state.schema_fix_attempts > 0 and (response.content or "").strip()
                    else state.collected_text
                )
                if primary_text.strip():
                    parsed, schema_errors = _parse_and_validate_output(primary_text, cfg.output_schema)
                    if (
                        schema_errors
                        and primary_text != (response.content or "")
                        and (response.content or "").strip()
                    ):
                        parsed_alt, errors_alt = _parse_and_validate_output(
                            response.content, cfg.output_schema,
                        )
                        if not errors_alt:
                            parsed, schema_errors = parsed_alt, errors_alt
                    if not schema_errors:
                        state.structured_output = parsed
                        state.schema_error = None
                        break
                    if state.schema_fix_attempts < 1 and (turn + 1) < cfg.max_turns:
                        state.schema_fix_attempts += 1
                        state.messages.append({"role": "assistant", "content": response.content or ""})
                        mirror.log_append(state.messages[-1])
                        fix_notice = (
                            "[System Notice] Your output did not match the required JSON schema.\n"
                            f"Validation errors: {'; '.join(schema_errors)}\n"
                            f"Expected JSON schema: {json.dumps(cfg.output_schema, ensure_ascii=False)}\n"
                            "Respond with ONLY valid JSON matching the schema."
                        )
                        state.messages.append({"role": "user", "content": fix_notice})
                        mirror.log_append(state.messages[-1])
                        continue
                    state.structured_output = None
                    state.schema_error = f"Output schema validation failed: {'; '.join(schema_errors)}"
                    break

            if response.stop_reason == "end_turn":
                if TASK_COMPLETE_MARKER in (response.content or ""):
                    break

                if response.content and not response.tool_calls:
                    state.recent_text_responses.append(response.content.strip())
                    if len(state.recent_text_responses) > 5:
                        state.recent_text_responses.pop(0)

                if _is_completion_loop(state.recent_text_responses):
                    break

                if cfg.auto_continue and state.continuation_count < cfg.max_continuations:
                    await _append_continuation(
                        env, state, content=response.content, nudge="Continue.",
                    )
                    continue
                break

            break
        else:
            state.stop_reason = "max_turns"

        run_end_emitted = True
        state.run_end_emitted = True
        await _emit(EventKind.RUN_END, payload={
            "stop_reason": state.stop_reason,
            "turns": state.n_llm_calls,
        })
        mirror.slog("run_end", stop_reason=state.stop_reason, turns=state.n_llm_calls)
    except BudgetExceededError:
        state.stop_reason = "budget_exceeded"
        raise
    except asyncio.CancelledError:
        state.stop_reason = "cancelled"
        raise
    except BaseException:
        state.stop_reason = "error"
        raise
    finally:
        if not run_end_emitted and not state.run_end_emitted:
            run_end_emitted = True
            state.run_end_emitted = True
            try:
                await _emit(EventKind.RUN_END, payload={
                    "stop_reason": state.stop_reason,
                    "turns": state.n_llm_calls,
                })
                mirror.slog("run_end", stop_reason=state.stop_reason, turns=state.n_llm_calls)
            except BaseException:
                pass

    duration = time.time() - start_time
    if (
        cfg.output_schema is not None
        and state.structured_output is None
        and state.schema_error is None
        and state.stop_reason not in ("cancelled", "budget_exceeded")
    ):
        if state.collected_text.strip():
            parsed, schema_errors = _parse_and_validate_output(
                state.collected_text, cfg.output_schema,
            )
            if not schema_errors:
                state.structured_output = parsed
            else:
                state.schema_error = f"Output schema validation failed: {'; '.join(schema_errors)}"
        else:
            state.schema_error = "Empty output; expected JSON matching schema"

    return AgentResult(
        success=(
            state.schema_error is None
            and state.stop_reason not in _NON_SUCCESS_STOP_REASONS
        ),
        text_output=state.collected_text,
        files_written=state.files_written,
        error=state.schema_error,
        duration_seconds=duration,
        token_usage=state.total_usage,
        turns=state.n_llm_calls,
        stop_reason=state.stop_reason,
        agent_id=cfg.agent_id,
        agent_role=cfg.agent_role,
        structured_output=state.structured_output,
        budget_snapshot=cfg.budget.snapshot() if cfg.budget is not None else {},
    )


def _prepare_run(
    *,
    prompt: str,
    system_prompt: str,
    llm_client: LLMClient,
    tools: ToolExecutor,
    config: RunConfig | None,
    max_turns: int,
    auto_continue: bool,
    max_continuations: int,
    temperature: float,
    max_tokens: int,
    on_text: OnTextCallback | None,
    on_thought: OnTextCallback | None,
    on_tool_use: OnToolCallback | None,
    on_tool_start: OnToolStartCallback | None,
    on_turn_start: OnTurnStartCallback | None,
    steer_queue: asyncio.Queue | None,
    on_steer_injected: OnSteerCallback | None,
) -> tuple[_RunEnv, _RunState]:
    """装配运行环境与初始状态（原 run_agent 的 323-427 行 setup 段）。"""
    if config is not None:
        cfg = config
    else:
        cfg = RunConfig(
            max_turns=max_turns,
            auto_continue=auto_continue,
            max_continuations=max_continuations,
            temperature=temperature,
            max_tokens=max_tokens,
        )

    # A supplied bus contains host observers.  Fork it before mounting
    # per-run permission and repeat-call guards so parallel agents do not
    # mutate one another's handler lists or share guard state.
    hooks = cfg.hooks.fork() if cfg.hooks is not None else HookBus()

    # Mount the permission policy (default from env) unless explicitly off.
    if cfg.permission_policy is not None:
        hooks.on(EventKind.PRE_TOOL_USE, cfg.permission_policy.as_hook)
    else:
        from .tools.permissions import policy_from_env
        default_policy = policy_from_env(work_dir=getattr(tools, "work_dir", None))
        if default_policy is not None:
            hooks.on(EventKind.PRE_TOOL_USE, default_policy.as_hook)
    if cfg.budget is not None:
        budget = cfg.budget
    elif cfg.auto_budget:
        budget = BudgetGuard(model=getattr(llm_client, "model", ""))
    else:
        budget = None
    heartbeat_timeout = (
        cfg.heartbeat_timeout
        if cfg.heartbeat_timeout is not None
        else get_heartbeat_timeout()
    )

    context_manager = ContextManager(cfg.pinned_context)
    messages: list[dict] = [dict(message) for message in cfg.initial_messages]
    messages.append({"role": "user", "content": prompt})
    context_manager.inject_pinned(messages)
    tool_schemas = tools.get_schemas()

    mirror = _SessionMirror(cfg.session_log)

    # Mount the repeat-call guard (env-tunable, on by default).
    if cfg.repeat_guard is not False:
        guard = (cfg.repeat_guard if callable(cfg.repeat_guard)
                 else repeat_guard_from_env())
        if guard is not None:
            hooks.on(EventKind.PRE_TOOL_USE, guard)

    # Per-run scratch space for externalized tool outputs.
    artifacts_dir: Path | None = None
    if cfg.externalize_outputs:
        work_dir = getattr(tools, "work_dir", None)
        if work_dir:
            artifacts_dir = Path(work_dir) / ".ra" / "tool_outputs"

    env = _RunEnv(
        cfg=cfg, hooks=hooks, tools=tools, llm_client=llm_client,
        budget=budget, heartbeat_timeout=heartbeat_timeout,
        max_retries=get_max_retries(), base_delay=get_retry_base_delay(),
        tool_schemas=tool_schemas, system_prompt=system_prompt,
        artifacts_dir=artifacts_dir,
        use_activity=_supports_on_activity(llm_client),
        streaming=on_text is not None,
        steer_queue=steer_queue,
        on_text=on_text, on_thought=on_thought, on_tool_use=on_tool_use,
        on_tool_start=on_tool_start, on_turn_start=on_turn_start,
        on_steer_injected=on_steer_injected,
        context_manager=context_manager,
    )
    state = _RunState(messages=messages, mirror=mirror)
    version_store = getattr(tools, "version_store", None)
    if version_store is not None:
        try:
            state.seen_version_ids = {
                r["id"]
                for r in version_store.list(limit=200)
                if isinstance(r, dict) and r.get("id")
            }
        except Exception:
            pass
    return env, state


async def _drain_steer_and_announce(env: _RunEnv, state: _RunState) -> list[str]:
    """回合开始处消费 steer 队列并广播（原回合开头段，三处重复中第一处）。"""
    injected = _drain_steer_queue(env.steer_queue, state.messages)
    if injected:
        state.mirror.log_append(state.messages[-1])
    for s in injected:
        await _maybe_await(env.on_steer_injected, s)
        await env.emit(EventKind.STEER_INJECTED, payload={"message": s})
        state.mirror.slog("steer", message=s[:2000])
    return injected


async def _append_continuation(
    env: _RunEnv, state: _RunState, *, content: str, nudge: str,
) -> None:
    """max_tokens 续跑与 auto_continue 共用（原两处近乎相同的块）：
    追加 assistant 消息 → 注入 steer 或追加续跑提示 → 计数。"""
    state.messages.append({"role": "assistant", "content": content})
    state.mirror.log_append(state.messages[-1])
    injected = _drain_steer_queue(env.steer_queue, state.messages)
    if not injected:
        state.messages.append({"role": "user", "content": nudge})
        state.mirror.log_append(state.messages[-1])
    else:
        state.mirror.log_append(state.messages[-1])
        for s in injected:
            await _maybe_await(env.on_steer_injected, s)
            await env.emit(EventKind.STEER_INJECTED, payload={"message": s})
            state.mirror.slog("steer", message=s[:2000])
    state.continuation_count += 1


async def _call_llm_turn(
    env: _RunEnv, state: _RunState, turn: int,
    request_max_tokens: int, reservation: Any,
) -> LLMResponse:
    """单次 LLM 调用 + 用量入账 + 计时事件（原 LLM call + accounting 段）。

    失败路径在本函数内完成清理（归还预算预留、补发 RUN_END）后**原样上抛**；
    调用方只负责把异常映射为 ``stop_reason``/终止（_TurnCancelled → cancelled，
    BudgetExceededError 与其余异常照原语义上抛）。
    """
    mirror = state.mirror
    expected_len = mirror.expected_len
    if len(state.messages) != expected_len:
        await env.emit(EventKind.INVARIANT_WARNING, payload={
            "expected": expected_len, "actual": len(state.messages),
        })
        mirror.slog("invariant_warning", expected=expected_len,
                    actual=len(state.messages))

    watchdog = _ActivityWatchdog(
        env.heartbeat_timeout,
        # 显式配置的静默窗若小于首字节默认值，则以其为准（不放宽调用方契约）
        first_byte_timeout=min(env.heartbeat_timeout, get_first_byte_timeout()),
        wall_timeout=get_attempt_wall_timeout(),
    )

    llm_started = time.monotonic()
    call_first_chunk_at: float | None = None

    async def _stream_chunk(chunk: str) -> None:
        nonlocal call_first_chunk_at
        if call_first_chunk_at is None:
            call_first_chunk_at = time.monotonic()
        await _maybe_await(env.on_text, chunk)

    async def _stream_thought(chunk: str) -> None:
        # R17：思考增量直通，不进重试发布追踪（thought 无需重发标注，
        # 也绝不混入 reply 正文）。
        await _maybe_await(env.on_thought, chunk)

    def _on_retry(attempt: int, exc: Exception, was_published: bool) -> None:
        mirror.slog(
            "llm_retry",
            turn=turn + 1,
            attempt=attempt,
            published=was_published,
            error=str(exc),
        )
        cb = env.cfg.on_retry
        if cb is not None:
            try:
                cb(attempt, exc, was_published)
            except Exception:  # noqa: BLE001
                pass

    async def _do_call() -> LLMResponse:
        kwargs: dict[str, Any] = {}
        if env.use_activity:
            kwargs["on_activity"] = watchdog.beat
        if env.on_thought is not None:
            kwargs["on_thought"] = _stream_thought
        # watchdog 传入重试循环内部：监督每次尝试（R9，见函数 docstring）
        return await _llm_call_with_retry(
            env.llm_client, state.messages, env.system_prompt, env.tool_schemas,
            env.cfg.temperature, request_max_tokens, env.heartbeat_timeout,
            env.max_retries, env.base_delay,
            on_chunk=_stream_chunk if env.streaming else None,
            extra_kwargs=kwargs,
            watchdog=watchdog,
            on_retry=_on_retry,
        )

    await env.emit(EventKind.LLM_REQUEST, turn=turn + 1,
                   payload={"messages": len(state.messages)})
    try:
        # _cancelable：停止/断连可立即打断在途调用（含尝试间退避期）
        response = await _cancelable(_do_call(), env.cfg.cancel_event)
    except _TurnCancelled:
        if reservation is not None and env.budget is not None:
            env.budget.release(reservation)
        raise
    except BudgetExceededError:
        if reservation is not None and env.budget is not None:
            env.budget.release(reservation)
        raise
    except Exception as exc:
        if reservation is not None and env.budget is not None:
            env.budget.release(reservation)
        await env.emit(EventKind.ERROR, payload={"error": str(exc)})
        # RUN_END must fire even when the run dies mid-loop.
        state.run_end_emitted = True
        await env.emit(EventKind.RUN_END, payload={
            "stop_reason": "error", "turns": state.n_llm_calls,
        })
        raise
    except BaseException:
        # 缺陷 A：asyncio.CancelledError 是 BaseException，旧实现直接穿堂——
        # supervisor.wait_for 超时、断连兜底 task.cancel() 后预算预留永久
        # 滞留 BudgetGuard、RUN_END 缺失。这里先归还预留（同步方法），再
        # 尽力补发 RUN_END(cancelled) 让前端收尾，最后原样上抛取消。
        if reservation is not None and env.budget is not None:
            env.budget.release(reservation)
        state.run_end_emitted = True
        try:
            await env.emit(EventKind.RUN_END, payload={
                "stop_reason": "cancelled", "turns": state.n_llm_calls,
            })
        except BaseException:
            pass  # 取消路径上的收尾尽力而为；原始异常优先上抛
        raise

    _accumulate_usage(state.total_usage, response)
    state.n_llm_calls += 1
    if env.budget is not None:
        active_model = getattr(env.llm_client, "model", "")
        if (
            isinstance(env.llm_client, FallbackLLMClient)
            and active_model
            and active_model != getattr(env.budget, "model", "")
            and hasattr(env.budget, "set_model")
        ):
            env.budget.set_model(active_model)
        if reservation is not None:
            env.budget.commit(reservation, response, model=active_model)
        else:
            env.budget.record(response, model=active_model)
    await env.emit(EventKind.LLM_RESPONSE, turn=turn + 1, payload={
        "stop_reason": response.stop_reason,
        "tool_calls": len(response.tool_calls),
        "input_tokens": response.usage.input_tokens,
        "output_tokens": response.usage.output_tokens,
        "elapsed_seconds": round(time.monotonic() - llm_started, 3),
        "first_chunk_seconds": (
            round(call_first_chunk_at - llm_started, 3)
            if call_first_chunk_at is not None
            else None
        ),
    })
    mirror.slog(
        "llm_timing", turn=turn + 1,
        elapsed_seconds=round(time.monotonic() - llm_started, 3),
        first_chunk_seconds=(
            round(call_first_chunk_at - llm_started, 3)
            if call_first_chunk_at is not None
            else None
        ),
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
        cache_read_tokens=response.usage.cache_read_input_tokens,
        cache_creation_tokens=response.usage.cache_creation_input_tokens,
    )
    return response
