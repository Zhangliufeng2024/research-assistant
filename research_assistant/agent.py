"""Custom agentic loop — replaces claude-agent-sdk dependency.

Implements a tool-use conversation loop that works with any LLM client
(Anthropic or OpenAI-compatible) and executes tools locally.

Kernel features (all optional, wired via :class:`RunConfig`):
  - hook bus: lifecycle events + PRE_TOOL_USE interception
  - budget guard: token/cost/turn/wall-clock hard caps
  - cancellation: cooperative cancel_event checked between turns and tools
  - activity heartbeat: silence-detection instead of total-duration timeout
  - context management: tool-result externalization + history compaction
"""

import asyncio
import inspect
import json
import logging
import random
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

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

logger = logging.getLogger(__name__)


@dataclass
class AgentResult:
    """Final result from an agent run."""
    success: bool = True
    text_output: str = ""
    files_written: list[str] = field(default_factory=list)
    error: str | None = None
    duration_seconds: float = 0.0
    token_usage: TokenUsage = field(default_factory=TokenUsage)
    turns: int = 0
    #: "completed" | "cancelled" | "budget_exceeded" | "max_turns" | "max_continuations" | "loop_detected"
    stop_reason: str = "completed"
    budget_snapshot: dict[str, Any] = field(default_factory=dict)
    #: 子代理身份（P1 统一：orchestrator 曾自建一份字段不同的 AgentResult，
    #: 现收敛到内核这一份；单代理/CLI 不使用这两个字段，保持默认空串）。
    agent_id: str = ""
    agent_role: str = ""
    structured_output: Any = None


#: 这些 stop_reason 表示本轮没有正常跑完（被取消 / 预算耗尽 / 轮次上限 /
#: 输出被截断 / 检测到死循环），即使没有 schema 错误也不能算成功——
#: 否则 orchestrator / pipeline 会把半成品当成品继续推进。
_NON_SUCCESS_STOP_REASONS = frozenset({
    "cancelled",
    "budget_exceeded",
    "max_turns",
    "max_continuations",
    "loop_detected",
})


OnTextCallback = Callable[[str], Awaitable[None] | None]
OnToolCallback = Callable[[str, dict[str, Any], str], Awaitable[None] | None]
OnToolStartCallback = Callable[[str, dict[str, Any]], Awaitable[None] | None]
OnTurnStartCallback = Callable[[int, float, "TokenUsage"], Awaitable[None] | None]
OnSteerCallback = Callable[[str], Awaitable[None] | None]


@dataclass
class MultimodalToolResult:
    """Tool execution result carrying text and optional base64 image previews."""

    text: str
    images: list[dict[str, str]] = field(default_factory=list)

    def __str__(self) -> str:
        return self.text


def _unpack_tool_result(raw: "str | MultimodalToolResult") -> tuple[str, list[dict[str, str]]]:
    if isinstance(raw, MultimodalToolResult):
        return raw.text, list(raw.images)
    return str(raw), []


class ToolExecutor(Protocol):
    """Minimal tool surface accepted by run_agent (registry or read-only stub)."""

    def get_schemas(self) -> list[dict]: ...
    async def execute(self, name: str, arguments: dict) -> str | MultimodalToolResult: ...


def _conservative_request_token_estimate(
    messages: list[dict], system: str, tools: list[dict] | None,
) -> int:
    """Estimate input tokens with a 1.15x safety margin for budget reservation.

    Uses ``kernel.context.estimate_tokens`` (CJK ~1.5 chars/token, Latin ~4
    chars/token) plus serialized tool schemas so CJK prompts are not
    over-estimated by ~4.5x via raw UTF-8 byte counts.
    """
    base = estimate_tokens(messages, system)
    if tools:
        tools_payload = json.dumps(tools, ensure_ascii=False, default=str)
        base += int(_estimate_text_tokens(tools_payload))
    return max(1, int(base * 1.15))


@dataclass
class RunConfig:
    """Kernel configuration for a single agent run. All fields optional."""

    max_turns: int = 200
    auto_continue: bool = True
    max_continuations: int = DEFAULT_MAX_CONTINUATIONS
    temperature: float = 0.5
    max_tokens: int = 16384
    #: Hard caps; a fresh guard is built from env (RA_MAX_*) when None.
    budget: BudgetGuard | None = None
    auto_budget: bool = True
    #: Lifecycle hooks; a private bus is created when None.
    hooks: HookBus | None = None
    #: Cooperative cancellation; checked between turns and before each tool.
    cancel_event: asyncio.Event | None = None
    #: Optional permission policy mounted as a PRE_TOOL_USE hook. When None,
    #: the default is built from RA_PERMISSION_MODE (deny_dangerous | off).
    permission_policy: Any | None = None
    #: Approver for hooks that return HookVerdict(ask=True). Missing approver,
    #: timeout (approval_timeout), or approver error all resolve to deny.
    approver: Any | None = None
    approval_timeout: float = 120.0
    #: Session-log port: object with ``.log(kind, data)``. Mirrors every
    #: model-visible mutation (see docs/protocol.md).
    session_log: Any | None = None
    #: Repeat-call guard: None=from env (default on, limit 3), False=off,
    #: or a guard instance with ``__call__``.
    repeat_guard: Any | None = None
    #: Write oversized tool results to .ra/tool_outputs/ instead of the history.
    externalize_outputs: bool = True
    #: Summarize old history when nearing the model's context window.
    compaction: bool = True
    heartbeat_timeout: float | None = None
    #: Model-visible conversation prefix restored by the kernel before the
    #: current user prompt.  These messages are included in the audit ledger.
    initial_messages: list[dict] = field(default_factory=list)
    agent_id: str = ""
    agent_role: str = ""
    #: Turn number (1-indexed) at which to nudge the agent to write deliverables if none written yet.
    write_reminder_turn: int | None = None
    #: Optional JSON Schema dict to validate final text output against.
    output_schema: dict[str, Any] | None = None
    #: Incompressible research anchors (verified BibTeX keys, dataset schemas,
    #: locked outline, core metrics) preserved verbatim across compaction.
    pinned_context: str | list[str] = ""


_JSON_TYPE_CHECKS: dict[str, Callable[[Any], bool]] = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}


def _extract_balanced_json(text: str) -> str:
    """Return the first balanced JSON object or array slice in *text*, if any."""
    start = -1
    open_ch = ""
    close_ch = ""
    for idx, ch in enumerate(text):
        if ch == "{":
            start, open_ch, close_ch = idx, "{", "}"
            break
        if ch == "[":
            start, open_ch, close_ch = idx, "[", "]"
            break
    if start == -1:
        return ""
    depth = 0
    in_string = False
    escape = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if escape:
            escape = False
            continue
        if ch == "\\" and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[start : idx + 1]
    return ""


def _extract_json_candidates(text: str) -> list[str]:
    """Collect candidate JSON strings from raw text, fenced blocks, or balanced slices."""
    candidates: list[str] = []
    seen: set[str] = set()

    def _add(raw: str) -> None:
        s = raw.strip()
        if s and s not in seen:
            seen.add(s)
            candidates.append(s)

    _add(text)
    for match in re.findall(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE):
        _add(match)
    _add(_extract_balanced_json(text))
    return candidates


def _validate_json_schema(value: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Validate *value* against a lightweight JSON Schema subset (type, required, properties, items, enum)."""
    errors: list[str] = []
    expected_type = schema.get("type")
    if expected_type is None and ("required" in schema or "properties" in schema):
        expected_type = "object"
    if expected_type is not None:
        type_names = [expected_type] if isinstance(expected_type, str) else list(expected_type)
        if not any(_JSON_TYPE_CHECKS.get(t, lambda _v: True)(value) for t in type_names):
            errors.append(f"{path}: expected type {expected_type!r}, got {type(value).__name__}")
            return errors

    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: value {value!r} not in enum {schema['enum']!r}")

    if isinstance(value, dict):
        for req in schema.get("required", ()):
            if req not in value:
                errors.append(f"{path}: missing required field {req!r}")
        props = schema.get("properties")
        if isinstance(props, dict):
            for key, subschema in props.items():
                if key in value and isinstance(subschema, dict):
                    errors.extend(_validate_json_schema(value[key], subschema, f"{path}.{key}"))

    if isinstance(value, list):
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(value):
                errors.extend(_validate_json_schema(item, item_schema, f"{path}[{idx}]"))

    return errors


def _parse_and_validate_output(text: str, schema: dict[str, Any]) -> tuple[Any, list[str]]:
    """Parse JSON from *text* and validate against *schema*."""
    candidates = _extract_json_candidates(text)
    if not candidates:
        return None, ["Empty text output; expected JSON"]

    last_decode_error: Exception | None = None
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError as exc:
            last_decode_error = exc
            continue
        errors = _validate_json_schema(parsed, schema)
        return (parsed if not errors else None), errors

    return None, [f"Invalid JSON: {last_decode_error}"]


def _is_completion_loop(recent_texts: list[str]) -> bool:
    """Detect if the LLM is stuck repeating similar completion messages.

    Compares the last two text-only responses (no tool calls) using
    character n-gram Jaccard similarity so both Latin and CJK texts are
    handled uniformly.  A score above 0.6 means the model is almost
    certainly saying the same thing again.
    """
    if len(recent_texts) < 2:
        return False
    na = " ".join(recent_texts[-2].lower().split())
    nb = " ".join(recent_texts[-1].lower().split())
    if not na or not nb:
        return False
    if na == nb:
        return True
    n = min(3, len(na), len(nb))
    grams_a = {na[i : i + n] for i in range(len(na) - n + 1)}
    grams_b = {nb[i : i + n] for i in range(len(nb) - n + 1)}
    if not grams_a or not grams_b:
        return False
    jaccard = len(grams_a & grams_b) / len(grams_a | grams_b)
    return jaccard > 0.6


async def _maybe_await(fn: Callable[..., Any] | None, *args: Any) -> None:
    if fn is None:
        return
    result = fn(*args)
    if asyncio.iscoroutine(result):
        await result


def _supports_on_activity(client: LLMClient) -> bool:
    """True when client.chat accepts an on_activity kwarg.

    Kept dynamic so third-party/mock clients with the base signature keep
    working; the watchdog then degrades to a total-duration timeout.
    """
    try:
        return "on_activity" in inspect.signature(client.chat).parameters
    except (TypeError, ValueError):
        return False


class _ActivityWatchdog:
    """Silence detector for one LLM call（R9 重构：两阶段 + 墙钟兜底）.

    - **首字节阶段**（尚无任何 ``on_activity`` 心跳）：连接+TLS+请求排队期间
      没有可续期的心跳，用 *first_byte_timeout* 短窗快失败——旧实现要等满
      静默窗口（300s）才报错，用户面对永久「思考中」；
    - **静默阶段**（已有心跳）：连续 *timeout* 秒无心跳才判死——健康长流不误杀；
    - **墙钟兜底**：单次调用总时长超 *wall_timeout* 即终止。防住「网关每
      <300s 滴一行 keepalive 无限续期」的唯一真·无限挂起路径。
    """

    def __init__(
        self,
        timeout: float,
        first_byte_timeout: float | None = None,
        wall_timeout: float | None = None,
    ) -> None:
        self.timeout = timeout
        self.first_byte_timeout = (
            first_byte_timeout if first_byte_timeout is not None else timeout
        )
        self.wall_timeout = wall_timeout  # None = 不限（保持旧行为）
        self._activity = asyncio.Event()

    def beat(self) -> None:
        self._activity.set()

    @staticmethod
    async def _swallow(task: "asyncio.Task[Any]") -> None:
        # 尽力而为清理：等待已取消的内层任务收尾，其异常（多为 CancelledError）
        # 已由调用方按超时/取消语义另行上报，无需在此重复。
        task.cancel()
        try:
            await task
        except BaseException:  # noqa: BLE001 — 取消路径专用兜底
            pass

    async def call(self, coro_factory: Callable[[], Any]) -> LLMResponse:
        # 每次尝试独立计量：同一重试循环里上一尝试残留的心跳标记不得为
        # 本次首字节窗「续命」（否则流式中断后的重试首字节窗 60s 退化为
        # 静默大窗 300s，快失败语义失效）。
        self._activity.clear()
        task = asyncio.create_task(coro_factory())
        started = time.monotonic()
        ever_beaten = False
        try:
            while True:
                window = self.timeout if ever_beaten else self.first_byte_timeout
                try:
                    return await asyncio.wait_for(asyncio.shield(task), timeout=window)
                except asyncio.TimeoutError:
                    if self._activity.is_set():
                        self._activity.clear()
                        ever_beaten = True
                        # 心跳在续期也要服从墙钟：keepalive 滴流不能无限续命
                        if (
                            self.wall_timeout is not None
                            and time.monotonic() - started >= self.wall_timeout
                        ):
                            await self._swallow(task)
                            raise HeartbeatTimeoutError(
                                self.wall_timeout, phase="总时长"
                            ) from None
                        continue
                    await self._swallow(task)
                    raise HeartbeatTimeoutError(
                        window,
                        phase="" if ever_beaten else "首字节",
                    ) from None
                except asyncio.CancelledError:
                    # 外部（停止/断连）取消：连带杀掉内层请求后原样上抛
                    if not task.done():
                        await self._swallow(task)
                    raise
        finally:
            if not task.done():
                task.cancel()


class _TurnCancelled(Exception):
    """用户停止 / 连接断开打断在途 LLM 调用（run_agent 转为 cancelled 停止）。"""


async def _cancelable(coro: Any, cancel_event: asyncio.Event | None) -> Any:
    """让一次完整 LLM 调用（含重试退避）可被 cancel_event 立即打断。

    旧实现里 cancel_event 只在轮次/工具边界检查——若进程阻塞在流读取或重试
    sleep 中，点「停止」毫无作用（R9 反馈的体感即「只能干等」）。这里把
    等待与 cancel_event.wait() 做成赛跑，先到者赢；被取消路径连内层 httpx
    流一起终止（watchdog 的 finally 会收尾内层任务）。
    """
    if cancel_event is None:
        return await coro
    runner = asyncio.ensure_future(coro)
    waiter = asyncio.ensure_future(cancel_event.wait())
    try:
        done, _ = await asyncio.wait({runner, waiter}, return_when=asyncio.FIRST_COMPLETED)
        if runner in done:
            return runner.result()
        raise _TurnCancelled()
    finally:
        waiter.cancel()
        if not runner.done():
            runner.cancel()
            try:
                await runner
            except BaseException:
                # 尽力而为清理：内层请求已随 cancel_event 终止，
                # 真实原因以 _TurnCancelled 路径为准，这里只等收尾。
                pass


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
                if cfg.max_turns >= 6 and turn == cfg.max_turns - 3:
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


class _SessionMirror:
    """会话日志镜像（"model-visible is logged"）。

    `messages` 的每次变更都经由本类，维护一个长度账本；每次 LLM 请求前
    断言真实列表长度与账本一致，未入账的变更无法悄然溜过（软告警——
    契约见 docs/protocol.md）。A+ 3.1 从 run_agent 内嵌三元组闭包显式化。
    """

    def __init__(self, session_log: Any) -> None:
        self.session_log = session_log
        self.appended = 0
        self.deleted = 0

    @property
    def expected_len(self) -> int:
        return self.appended - self.deleted

    def slog(self, kind: str, **data: Any) -> None:
        if self.session_log is None:
            return
        try:
            self.session_log.log(kind, data)
        except Exception:
            pass  # telemetry must never break the run

    def log_append(self, msg: dict, *, origin: str = "current") -> None:
        self.appended += 1
        seq = self.appended - self.deleted - 1
        content = msg.get("content", "")
        if isinstance(content, list):
            content = json.dumps(content, ensure_ascii=False, default=str)
        self.slog("msg_add", seq=seq, role=msg.get("role", "?"),
                  content=str(content)[:20_000],
                  tool_calls=bool(msg.get("tool_calls")), origin=origin)

    def log_delete(self, n: int) -> None:
        self.deleted += n


@dataclass
class _RunState:
    """run_agent 回合循环的可变状态（A+ 3.1：从 556 行闭包里显式化）。"""

    messages: list[dict]
    mirror: _SessionMirror
    collected_text: str = ""
    files_written: list[str] = field(default_factory=list)
    total_usage: TokenUsage = field(default_factory=TokenUsage)
    n_llm_calls: int = 0
    continuation_count: int = 0
    recent_text_responses: list[str] = field(default_factory=list)
    stop_reason: str = "completed"
    prev_stop_reason: str = ""
    search_calls: int = 0
    search_notice_milestones: set[int] = field(default_factory=set)
    consecutive_denied_turns: int = 0
    write_reminder_sent: bool = False
    structured_output: Any = None
    schema_fix_attempts: int = 0
    schema_error: str | None = None
    run_end_emitted: bool = False
    seen_version_ids: set[str] = field(default_factory=set)
    budget_soft_landed: bool = False


@dataclass
class _RunEnv:
    """run_agent 的运行环境（回调 / 基础设施；一次构建，循环内只读）。"""

    cfg: RunConfig
    hooks: HookBus
    tools: ToolExecutor
    llm_client: LLMClient
    budget: BudgetGuard | None
    heartbeat_timeout: float
    max_retries: int
    base_delay: float
    tool_schemas: list[dict]
    system_prompt: str
    artifacts_dir: Path | None
    use_activity: bool
    streaming: bool
    steer_queue: asyncio.Queue | None
    on_text: OnTextCallback | None
    on_thought: OnTextCallback | None
    on_tool_use: OnToolCallback | None
    on_tool_start: OnToolStartCallback | None
    on_turn_start: OnTurnStartCallback | None
    on_steer_injected: OnSteerCallback | None
    #: 压缩摘要用的受监督 chat；由 run_agent 在闭包内赋值（依赖本地设施）。
    supervised_chat: Callable[..., Any] | None = None
    context_manager: ContextManager = field(default_factory=ContextManager)

    async def emit(self, kind: EventKind, **kw: Any) -> Any:
        """统一事件出口：各阶段函数经此发事件（原 _emit 闭包的显式化）。"""
        return await self.hooks.emit(AgentEvent(kind, **kw))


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
        default_policy = policy_from_env()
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


async def _reserve_budget(
    env: _RunEnv, state: _RunState, turn: int,
) -> tuple[Any, int, bool]:
    """预算门（原 budget gate 段）。

    Returns:
        ``(reservation, request_max_tokens, blocked)``；``blocked=True``
        表示预算已超限（事件已发、stop_reason 已置、文本已附），调用方
        应立即终止运行。
    """
    if env.budget is None:
        return None, env.cfg.max_tokens, False
    try:
        reservation = env.budget.reserve(
            max_output_tokens=env.cfg.max_tokens,
            estimated_input_tokens=_conservative_request_token_estimate(
                state.messages, env.system_prompt, env.tool_schemas,
            ),
            model=getattr(env.llm_client, "model", ""),
        )
    except BudgetExceededError as exc:
        await env.emit(EventKind.BUDGET_EXCEEDED, payload={"report": exc.report})
        state.stop_reason = "budget_exceeded"
        state.collected_text += f"\n[BUDGET EXCEEDED] {exc.report}\n"
        return None, env.cfg.max_tokens, True
    for w in reservation.warnings:
        await env.emit(EventKind.BUDGET_WARNING, payload={"message": w})
    return reservation, reservation.max_output_tokens, False


_SOFT_LANDING_THRESHOLD = 0.85


def _maybe_inject_budget_soft_landing(env: _RunEnv, state: _RunState) -> None:
    """Inject a one-time wrap-up notice when cost or token usage reaches 85%."""
    if env.budget is None or state.budget_soft_landed:
        return
    snap = env.budget.snapshot(include_elapsed=False)
    limits = snap.get("limits") or {}
    max_cost = limits.get("max_cost_usd")
    max_tokens = limits.get("max_total_tokens")
    cost_ratio = (
        float(snap.get("cost_usd", 0.0)) / float(max_cost)
        if max_cost and snap.get("cost_cap_enforceable", True)
        else 0.0
    )
    token_ratio = (
        float(snap.get("total_tokens", 0)) / float(max_tokens)
        if max_tokens
        else 0.0
    )
    peak_ratio = max(cost_ratio, token_ratio)
    if peak_ratio < _SOFT_LANDING_THRESHOLD:
        return
    state.budget_soft_landed = True
    pct = min(99, int(peak_ratio * 100))
    notice = (
        f"[System Notice] Budget usage has reached ~{pct}% of the run limit. "
        "STOP launching new searches or exploratory runs immediately. "
        "Prioritize saving your existing experimental/writing results to disk, "
        "and output a concise summary of completed work and any remaining TODO gaps."
    )
    state.messages.append({"role": "user", "content": notice})
    state.mirror.log_append(state.messages[-1])
    state.mirror.slog("budget_soft_landing", ratio=round(peak_ratio, 3))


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


async def _compact_if_needed(
    env: _RunEnv, state: _RunState, turn: int, response: LLMResponse,
) -> bool:
    """上下文压缩（原 compaction 段）。返回 True = 因取消终止运行。"""
    if not env.cfg.compaction:
        return False
    try:
        usage = response.usage
        total_input_tokens = (
            usage.input_tokens
            + usage.cache_read_input_tokens
            + usage.cache_creation_input_tokens
        )
        state.messages, compacted, compact_info = await env.context_manager.maybe_compact(
            state.messages,
            llm_client=env.llm_client,
            model=getattr(env.llm_client, "model", ""),
            last_input_tokens=total_input_tokens,
            # 压缩用的摘要调用同样计入预算计量（缺陷 I）
            budget=env.budget,
            # 摘要调用复用主链路监督（看门狗/取消/重试）——否则挂死的
            # 摘要请求既不会被击杀也不会被「停止」打断（永久思考中）
            supervised_chat=env.supervised_chat,
        )
        if compacted:
            if compact_info:
                state.mirror.appended += compact_info.get("appended", 0)
                state.mirror.deleted += compact_info.get("deleted", 0)
            await env.emit(EventKind.CONTEXT_COMPACTION, turn=turn + 1,
                           payload=compact_info or {})
            state.mirror.slog("compaction", turn=turn + 1, **(compact_info or {}))
        return False
    except _TurnCancelled:
        # 用户停止打断挂死中的摘要：取消不得被下面的「尽力而为」降级
        # 吞成照常继续——普通异常才允许降级，取消语义与主链路一致。
        state.stop_reason = "cancelled"
        return True
    except Exception as exc:
        # 压缩是尽力而为：失败不杀健康的运行，但静默吞掉会让
        # 「上下文为何爆掉」无从排查（缺陷 I）。
        logger.warning("上下文压缩失败: %s", exc)
        return False


_READ_ONLY_BATCH_TOOLS: frozenset[str] = frozenset({"read_file", "grep_search", "glob_files"})


async def _emit_tool_start(
    env: _RunEnv, state: _RunState, turn: int, tc: Any,
) -> None:
    """Fire pre-execution start callbacks, event hook, and timing log for *tc*."""
    if tc.name == "academic_search" or (
        tc.name == "bash" and is_search_bash_command(str(tc.arguments.get("command") or ""))
    ):
        state.search_calls += 1
    await _maybe_await(env.on_tool_start, tc.name, tc.arguments)
    await env.emit(
        EventKind.TOOL_START, turn=turn + 1,
        tool_name=tc.name, payload={"arguments": tc.arguments},
    )
    state.mirror.slog("tool_call", tool=tc.name, arguments=tc.arguments)


async def _finalize_tool_result(
    env: _RunEnv, state: _RunState, turn: int, tc: Any,
    raw_result_text: str, tool_elapsed: float,
) -> str:
    """Apply rewrite hook, externalization, TOOL_END event, and timing log."""
    result_text = raw_result_text
    rewrite = await env.hooks.first_response(AgentEvent(
        EventKind.TOOL_RESULT_REWRITE, turn=turn + 1,
        tool_name=tc.name,
        payload={"arguments": tc.arguments, "result": raw_result_text},
    ))
    if isinstance(rewrite, str) and rewrite != raw_result_text:
        state.mirror.slog(
            "tool_result_rewrite",
            chars_before=len(raw_result_text),
            chars_after=len(rewrite),
        )
        result_text = rewrite
    if env.artifacts_dir is not None:
        result_text = externalize_tool_result(
            result_text, tc.name, turn + 1, env.artifacts_dir,
            threshold=32_000 if tc.name == "read_file" else 12_000,
        )
    await env.emit(
        EventKind.TOOL_END, turn=turn + 1,
        tool_name=tc.name,
        payload={"result_chars": len(result_text), "elapsed_seconds": tool_elapsed},
    )
    state.mirror.slog(
        "tool_timing", tool=tc.name, turn=turn + 1,
        elapsed_seconds=tool_elapsed,
        result_chars=len(result_text),
    )
    return result_text


async def _append_tool_outcome(
    env: _RunEnv, state: _RunState, tc: Any, result_text: str,
) -> None:
    """Invoke on_tool_use, track written files, and append tool result message."""
    await _maybe_await(env.on_tool_use, tc.name, tc.arguments, result_text)
    if not result_text.startswith(("Error", "[DENIED")):
        if tc.name in ("write_file", "edit_file"):
            fp = tc.arguments.get("file_path", "")
            if fp and fp not in state.files_written:
                state.files_written.append(fp)
        elif tc.name == "apply_patch":
            for patch in (tc.arguments.get("patches") or []):
                if isinstance(patch, dict):
                    fp = patch.get("file_path", "")
                    if fp and fp not in state.files_written:
                        state.files_written.append(fp)
        elif tc.name == "run_python":
            version_store = getattr(env.tools, "version_store", None)
            if version_store is not None:
                try:
                    for rec in reversed(version_store.list(limit=50)):
                        if not isinstance(rec, dict):
                            continue
                        rid = rec.get("id")
                        if not rid or rid in state.seen_version_ids:
                            continue
                        state.seen_version_ids.add(rid)
                        if rec.get("tool") == "run_python" and rec.get("after_exists", True):
                            fp = rec.get("path", "")
                            if fp and fp not in state.files_written:
                                state.files_written.append(fp)
                except Exception:
                    pass

    state.messages.append({
        "role": "tool",
        "tool_call_id": tc.id,
        "content": result_text,
        "is_error": result_text.startswith(
            ("Error", "[DENIED by policy]", "[DENIED by approval]")),
    })
    state.mirror.log_append(state.messages[-1])


async def _run_tool_with_verdict(
    env: _RunEnv, state: _RunState, turn: int, tc: Any, verdict: Any,
    pending_images: list[dict[str, str]] | None = None,
) -> tuple[bool, bool, bool]:
    """Execute or deny a single tool call given its PRE_TOOL_USE *verdict*.

    Returns ``(cancelled, executed, policy_denied)``.
    """
    approved_via_ask = False
    policy_denied = False
    result_text = ""

    if verdict.ask and verdict.allowed:
        request = ToolApprovalRequest(
            tool_name=tc.name, arguments=tc.arguments,
            turn=turn + 1, reason=verdict.reason,
            agent_id=env.cfg.agent_id, agent_role=env.cfg.agent_role,
            request_id=uuid.uuid4().hex,
        )
        await env.emit(
            EventKind.APPROVAL_REQUESTED, turn=turn + 1,
            tool_name=tc.name,
            payload={
                "summary": request.summary(),
                "agent_id": env.cfg.agent_id,
                "role": env.cfg.agent_role,
            },
        )
        approved, note = await resolve_approval(
            env.cfg.approver, request, env.cfg.approval_timeout,
        )
        await env.emit(
            EventKind.APPROVAL_RESOLVED, turn=turn + 1,
            tool_name=tc.name,
            payload={
                "approved": approved, "note": note,
                "agent_id": env.cfg.agent_id,
                "role": env.cfg.agent_role,
            },
        )
        state.mirror.slog("approval", tool=tc.name, approved=approved, note=note)
        if approved:
            approved_via_ask = True
        else:
            result_text = f"[DENIED by approval] {note or verdict.reason}"
    elif not verdict.allowed:
        policy_denied = True
        result_text = f"[DENIED by policy] {verdict.reason}"

    executed = False
    if verdict.allowed and (not verdict.ask or approved_via_ask):
        executed = True
        await _emit_tool_start(env, state, turn, tc)
        tool_started = time.monotonic()
        try:
            raw_result = await _cancelable(
                env.tools.execute(tc.name, tc.arguments),
                env.cfg.cancel_event,
            )
        except _TurnCancelled:
            state.stop_reason = "cancelled"
            return True, executed, policy_denied
        raw_result_text, result_images = _unpack_tool_result(raw_result)
        if pending_images is not None and result_images:
            pending_images.extend(result_images)
        tool_elapsed = round(time.monotonic() - tool_started, 3)
        result_text = await _finalize_tool_result(
            env, state, turn, tc, raw_result_text, tool_elapsed,
        )

    await _append_tool_outcome(env, state, tc, result_text)
    return False, executed, policy_denied


async def _execute_tool_batch(
    env: _RunEnv, state: _RunState, turn: int, response: LLMResponse,
) -> bool:
    """执行本回合的整批工具调用（原 tool batch 段，最大的单一分块）。

    Contiguous runs of 2+ read-only tools (``read_file``, ``grep_search``,
    ``glob_files``) that are all allowed by ``PRE_TOOL_USE`` without approval
    prompts run concurrently via ``asyncio.gather`` while preserving exact
    ``tool_call_id`` message ordering and ``cancel_event`` semantics.

    Returns:
        True = 批中途命中取消（调用方应终止运行）；
        False = 全部执行完毕（调用方进入下一回合）。
    """
    mirror = state.mirror
    assistant_msg: dict[str, Any] = {"role": "assistant", "tool_calls": [
        {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
        for tc in response.tool_calls
    ]}
    if response.content:
        assistant_msg["content"] = response.content
    state.messages.append(assistant_msg)
    mirror.log_append(assistant_msg)

    batch_start_idx = len(state.messages)
    executed_count = 0
    policy_denied_count = 0
    tool_calls = response.tool_calls
    idx = 0
    batch_error: BaseException | None = None
    pending_images: list[dict[str, str]] = []

    def _fill_unpaired_tool_results() -> None:
        paired_ids = {
            m.get("tool_call_id")
            for m in state.messages[batch_start_idx:]
            if m.get("role") == "tool"
        }
        is_cancel = (
            state.stop_reason == "cancelled"
            or isinstance(batch_error, asyncio.CancelledError)
            or (env.cfg.cancel_event is not None and env.cfg.cancel_event.is_set())
        )
        for tc_item in tool_calls:
            if tc_item.id in paired_ids:
                continue
            if is_cancel:
                content = "Error: tool execution cancelled before completion."
            elif batch_error is not None:
                content = (
                    f"Error: tool execution aborted ({type(batch_error).__name__}: "
                    f"{batch_error})"
                )
            else:
                content = "Error: tool execution did not complete."
            msg = {
                "role": "tool",
                "tool_call_id": tc_item.id,
                "content": content,
                "is_error": True,
            }
            state.messages.append(msg)
            mirror.log_append(msg)

    try:
        while idx < len(tool_calls):
            if env.cfg.cancel_event is not None and env.cfg.cancel_event.is_set():
                state.stop_reason = "cancelled"
                return True

            tc = tool_calls[idx]
            arg_error = getattr(tc, "argument_error", None)
            if arg_error:
                # P1-14：模型下发的参数不是合法 JSON。绝不执行（也跳过
                # PRE_TOOL_USE——没有可信参数可供策略判断），回一条 tool error
                # 让模型重发；is_error 由 "Error" 前缀自动置真。
                await _emit_tool_start(env, state, turn, tc)
                error_text = (
                    f"Error: tool call {tc.name!r} was NOT executed because its "
                    f"arguments are not valid JSON. Re-send the call with a single "
                    f"well-formed JSON object. Parse error: {arg_error}"
                )
                final_text = await _finalize_tool_result(
                    env, state, turn, tc, error_text, 0.0,
                )
                await _append_tool_outcome(env, state, tc, final_text)
                idx += 1
                continue

            if tc.name in _READ_ONLY_BATCH_TOOLS:
                run_end = idx + 1
                while (
                    run_end < len(tool_calls)
                    and tool_calls[run_end].name in _READ_ONLY_BATCH_TOOLS
                    and not getattr(tool_calls[run_end], "argument_error", None)
                ):
                    run_end += 1
                if run_end - idx >= 2:
                    pre_pairs: list[tuple[Any, Any]] = []
                    for item in tool_calls[idx:run_end]:
                        if env.cfg.cancel_event is not None and env.cfg.cancel_event.is_set():
                            state.stop_reason = "cancelled"
                            return True
                        verdict = await env.emit(
                            EventKind.PRE_TOOL_USE,
                            turn=turn + 1,
                            tool_name=item.name,
                            payload={"arguments": item.arguments},
                        )
                        pre_pairs.append((item, verdict))

                    if all(v.allowed and not v.ask for _, v in pre_pairs):
                        executed_count += len(pre_pairs)
                        for item, _ in pre_pairs:
                            await _emit_tool_start(env, state, turn, item)

                        async def _run_readonly(tc_item: Any) -> tuple[str | MultimodalToolResult, float]:
                            t0 = time.monotonic()
                            res = await env.tools.execute(tc_item.name, tc_item.arguments)
                            return res, round(time.monotonic() - t0, 3)

                        async def _gather_readonly(items: list[tuple[Any, Any]]) -> list[tuple[str | MultimodalToolResult, float]]:
                            return list(await asyncio.gather(*(_run_readonly(item) for item, _ in items)))

                        try:
                            outcomes = await _cancelable(
                                _gather_readonly(pre_pairs),
                                env.cfg.cancel_event,
                            )
                        except _TurnCancelled:
                            state.stop_reason = "cancelled"
                            return True

                        for (item, _), (raw_res, elapsed) in zip(pre_pairs, outcomes, strict=True):
                            raw_text, raw_imgs = _unpack_tool_result(raw_res)
                            if raw_imgs:
                                pending_images.extend(raw_imgs)
                            final_text = await _finalize_tool_result(
                                env, state, turn, item, raw_text, elapsed,
                            )
                            await _append_tool_outcome(env, state, item, final_text)
                        idx = run_end
                        continue

                    # Mixed verdicts in contiguous slice: fall back sequentially reusing pre_pairs.
                    for item, verdict in pre_pairs:
                        if env.cfg.cancel_event is not None and env.cfg.cancel_event.is_set():
                            state.stop_reason = "cancelled"
                            return True
                        cancelled, executed, denied = await _run_tool_with_verdict(
                            env, state, turn, item, verdict, pending_images,
                        )
                        if cancelled:
                            return True
                        if executed:
                            executed_count += 1
                        if denied:
                            policy_denied_count += 1
                    idx = run_end
                    continue

            verdict = await env.emit(
                EventKind.PRE_TOOL_USE,
                turn=turn + 1,
                tool_name=tc.name,
                payload={"arguments": tc.arguments},
            )
            cancelled, executed, denied = await _run_tool_with_verdict(
                env, state, turn, tc, verdict, pending_images,
            )
            if cancelled:
                return True
            if executed:
                executed_count += 1
            if denied:
                policy_denied_count += 1
            idx += 1
    except BaseException as exc:
        batch_error = exc
        raise
    finally:
        _fill_unpaired_tool_results()

    if pending_images:
        vision_parts: list[dict[str, Any]] = [
            {"type": "text", "text": "[Tool visual output: inspect the generated figure(s) below.]"},
        ]
        for img in pending_images:
            data = str(img.get("data") or "")
            if not data:
                continue
            vision_parts.append({
                "type": "image",
                "media_type": str(img.get("media_type") or "image/png"),
                "data": data,
            })
        if len(vision_parts) > 1:
            vision_msg = {"role": "user", "content": vision_parts}
            state.messages.append(vision_msg)
            mirror.log_append(vision_msg)

    if policy_denied_count > 0 and executed_count == 0:
        state.consecutive_denied_turns += 1
    elif executed_count > 0:
        state.consecutive_denied_turns = 0
    return False


async def _llm_call_with_retry(
    client: LLMClient,
    messages: list[dict],
    system: str,
    tools: list[dict] | None,
    temperature: float,
    max_tokens: int,
    heartbeat_timeout: float,
    max_retries: int,
    base_delay: float,
    on_chunk: OnChunkCallback | None = None,
    extra_kwargs: dict | None = None,
    watchdog: "_ActivityWatchdog | None" = None,
    on_retry: Callable[[int, Exception, bool], Awaitable[None] | None] | None = None,
) -> LLMResponse:
    """Call the LLM with retry on transient errors and a silence watchdog.

    R9：*watchdog* 监督**每次尝试**（而非整个重试循环）——否则心跳超时异常
    会从循环外一击穿、绕过全部重试（retryable 形同虚设）。每次尝试都获得
    完整的首字节窗口 / 静默窗口与墙钟。

    流式直通：on_chunk 实时透传给调用方；重试时绝不向正文流插入提示文本，
    而是通过日志与 ``on_retry`` 状态钩子通知，保证 ``on_chunk`` 与
    ``collected_text`` 语义一致。当 ``not published[0]`` 且存在备选客户端时，
    ``ModelConfigError`` / ``AuthError`` 也会触发 fallback 切换。
    """
    last_exc: BaseException | None = None
    extra_kwargs = extra_kwargs or {}

    if isinstance(client, FallbackLLMClient):
        candidates: list[LLMClient] = list(client.clients)
    else:
        candidates = [client]

    for index, candidate in enumerate(candidates):
        has_next = index < len(candidates) - 1
        for attempt in range(max_retries + 1):
            # 记录本次尝试是否已经向调用方发布过流式 chunk（外部可见、不可回滚）。
            published = [False]

            attempt_callback: OnChunkCallback | None = None
            if on_chunk is not None:

                def _tracked_chunk(text: str, _flag: list[bool] = published, _cb: OnChunkCallback = on_chunk) -> Awaitable[None] | None:
                    _flag[0] = True
                    return _cb(text)

                attempt_callback = _tracked_chunk

            def _one_attempt(
                _cand: LLMClient = candidate,
                attempt_callback: OnChunkCallback | None = attempt_callback,
            ) -> Any:
                return _cand.chat(
                    messages,
                    system=system,
                    tools=tools,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    on_chunk=attempt_callback,
                    **extra_kwargs,
                )

            try:
                if watchdog is not None:
                    response = await watchdog.call(_one_attempt)
                else:
                    response = await _one_attempt()
                if isinstance(client, FallbackLLMClient):
                    if index != client.active_index:
                        label = client.labels[index] if index < len(client.labels) else type(candidate).__name__
                        logger.warning("已切换到备选模型 %s（第 %d 个候选）", label, index + 1)
                    client.active_index = index
                return response
            except Exception as exc:
                last_exc = exc

                if _is_context_limit(exc):
                    raise ContextLimitError(exc) from exc
                if isinstance(exc, ContextLimitError):
                    raise

                if _is_model_error(exc) or isinstance(exc, (ModelConfigError, AuthError)):
                    mapped_exc = (
                        exc
                        if isinstance(exc, (ModelConfigError, AuthError))
                        else ModelConfigError(exc)
                    )
                    last_exc = mapped_exc
                    if not published[0] and has_next:
                        label = (
                            client.labels[index]
                            if isinstance(client, FallbackLLMClient) and index < len(client.labels)
                            else type(candidate).__name__
                        )
                        next_label = (
                            client.labels[index + 1]
                            if isinstance(client, FallbackLLMClient) and index + 1 < len(client.labels)
                            else type(candidates[index + 1]).__name__
                        )
                        logger.warning(
                            "主模型 %s 配置/鉴权失败（%s: %s），切换备选 %s",
                            label, type(mapped_exc).__name__, mapped_exc, next_label,
                        )
                        break
                    if mapped_exc is exc:
                        raise
                    raise mapped_exc from exc

                if isinstance(exc, LLMError) and not exc.retryable:
                    raise

                retryable = _is_retryable(exc) or isinstance(exc, HeartbeatTimeoutError)
                if not retryable:
                    raise

                if attempt < max_retries:
                    if published[0]:
                        logger.warning(
                            "LLM 流式调用在已输出正文后中断（attempt %d/%d: %s），正在自动重试",
                            attempt + 1, max_retries + 1, exc,
                        )
                    if on_retry is not None:
                        await _maybe_await(on_retry, attempt + 1, exc, published[0])

                    delay = base_delay * (2 ** attempt)
                    retry_after = getattr(exc, "retry_after", None)
                    if retry_after:
                        delay = max(delay, float(retry_after))
                    # Add ±25 % jitter to prevent concurrent agents thundering-herd on retry.
                    delay *= 0.75 + random.random() * 0.5
                    await asyncio.sleep(delay)
                    continue

                # Retries exhausted on this candidate: fail over only if no chunks
                # were published yet and there is a next candidate.
                if not published[0] and has_next:
                    label = (
                        client.labels[index]
                        if isinstance(client, FallbackLLMClient) and index < len(client.labels)
                        else type(candidate).__name__
                    )
                    next_label = (
                        client.labels[index + 1]
                        if isinstance(client, FallbackLLMClient) and index + 1 < len(client.labels)
                        else type(candidates[index + 1]).__name__
                    )
                    logger.warning(
                        "主模型 %s 重试耗尽（%s: %s），切换备选 %s",
                        label, type(exc).__name__, exc, next_label,
                    )
                    break
                raise

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("Unexpected: retry loop exited without result or exception")


def _accumulate_usage(total: TokenUsage, response: LLMResponse) -> None:
    """Add response token usage to running total."""
    total.input_tokens += response.usage.input_tokens
    total.output_tokens += response.usage.output_tokens
    total.cache_creation_input_tokens += response.usage.cache_creation_input_tokens
    total.cache_read_input_tokens += response.usage.cache_read_input_tokens


def _drain_steer_queue(
    queue: asyncio.Queue | None,
    messages: list[dict],
) -> list[str]:
    """Drain pending steer messages and inject as a single user message.

    Returns the list of raw steer strings that were injected.
    """
    if queue is None:
        return []

    steers: list[str] = []
    while True:
        try:
            steers.append(queue.get_nowait())
        except asyncio.QueueEmpty:
            break

    if steers:
        combined = "\n".join(f"{STEER_PREFIX} {s}" for s in steers)
        messages.append({"role": "user", "content": combined})

    return steers
