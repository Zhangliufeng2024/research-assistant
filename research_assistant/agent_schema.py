"""Agent runtime types, JSON output schema validation, and session state helpers.

从 ``research_assistant/agent.py`` 拆分（Phase 5 模块化）。
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .constants import DEFAULT_MAX_CONTINUATIONS, STEER_PREFIX
from .kernel.budget import BudgetGuard
from .kernel.context import ContextManager, _estimate_text_tokens, estimate_tokens
from .kernel.events import AgentEvent, EventKind, HookBus
from .llm.base import LLMClient, LLMResponse
from .models import TokenUsage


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
OnTurnStartCallback = Callable[[int, float, TokenUsage], Awaitable[None] | None]
OnSteerCallback = Callable[[str], Awaitable[None] | None]


@dataclass
class MultimodalToolResult:
    """Tool execution result carrying text and optional base64 image previews."""

    text: str
    images: list[dict[str, str]] = field(default_factory=list)

    def __str__(self) -> str:
        return self.text


def _unpack_tool_result(raw: str | MultimodalToolResult) -> tuple[str, list[dict[str, str]]]:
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
    #: Optional callback invoked when the LLM call retries on transient errors
    #: (attempt: 1-based retry index, exc, was_published).
    on_retry: Callable[[int, Exception, bool], None] | None = None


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
    last_validation_errors: list[str] | None = None
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError as exc:
            last_decode_error = exc
            continue
        errors = _validate_json_schema(parsed, schema)
        if not errors:
            return parsed, []
        last_validation_errors = errors

    if last_validation_errors is not None:
        return None, last_validation_errors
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
