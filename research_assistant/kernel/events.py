"""Agent event bus and hook protocol.

The HookBus lets hosts (CLI, web) and built-in policies observe and
influence the agent loop. A ``PRE_TOOL_USE`` handler may return a
``HookVerdict(allowed=False, reason=...)`` to block a tool call; the loop
then feeds ``[DENIED by policy] <reason>`` back to the model as the tool
result instead of executing it.

Example::

    bus = HookBus()

    async def no_rm_rf(event: AgentEvent) -> HookVerdict:
        cmd = event.payload.get("arguments", {}).get("command", "")
        if "rm -rf" in cmd:
            return HookVerdict(allowed=False, reason="destructive command")
        return None

    bus.on(EventKind.PRE_TOOL_USE, no_rm_rf)
"""

from __future__ import annotations

import enum
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any


class EventKind(str, enum.Enum):
    """Lifecycle events emitted by the agent loop."""

    RUN_START = "run_start"
    TURN_START = "turn_start"
    LLM_REQUEST = "llm_request"
    LLM_RESPONSE = "llm_response"
    PRE_TOOL_USE = "pre_tool_use"
    TOOL_START = "tool_start"
    TOOL_END = "tool_end"
    TOOL_RESULT_REWRITE = "tool_result_rewrite"
    APPROVAL_REQUESTED = "approval_requested"
    APPROVAL_RESOLVED = "approval_resolved"
    STEER_INJECTED = "steer_injected"
    CONTEXT_COMPACTION = "context_compaction"
    BUDGET_WARNING = "budget_warning"
    BUDGET_EXCEEDED = "budget_exceeded"
    INVARIANT_WARNING = "invariant_warning"
    ERROR = "error"
    RUN_END = "run_end"


@dataclass
class AgentEvent:
    """A single observable occurrence inside the agent loop."""

    kind: EventKind
    turn: int = 0
    tool_name: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)


@dataclass
class HookVerdict:
    """Decision returned by a PRE_TOOL_USE hook.

    ``ask=True`` routes the call to the run's approver (see
    kernel/approval.py). When no approver is attached — or the approver
    times out / errors — the call is denied (dsh rule: "absent or
    unanswerable: deny").
    """

    allowed: bool = True
    reason: str = ""
    ask: bool = False


#: Handlers may be sync or async. Returning a HookVerdict with allowed=False
#: blocks the action; returning None means "no opinion".
HookHandler = Callable[[AgentEvent], "Awaitable[HookVerdict | None] | HookVerdict | None"]


class HookBus:
    """Registry and dispatcher for agent lifecycle hooks."""

    def __init__(self) -> None:
        self._handlers: dict[EventKind, list[HookHandler]] = {}

    def on(self, kind: EventKind, handler: HookHandler) -> None:
        """Register *handler* for *kind*. Multiple handlers run in registration order."""
        self._handlers.setdefault(kind, []).append(handler)

    def fork(self) -> HookBus:
        """Return an independent bus containing the current observers.

        Hosts may reuse one bus across concurrent agents.  Each run mounts
        private policy/guard hooks, so sharing the original mutable handler
        lists would accumulate handlers and leak guard state between agents.
        """
        child = HookBus()
        child._handlers = {
            kind: list(handlers) for kind, handlers in self._handlers.items()
        }
        return child

    def off(self, kind: EventKind, handler: HookHandler) -> None:
        """Remove a previously registered handler (no-op if absent)."""
        try:
            self._handlers.get(kind, []).remove(handler)
        except ValueError:
            pass  # 控制流：handler 未注册时 off 本就是 no-op（见 docstring）

    async def emit(self, event: AgentEvent) -> HookVerdict:
        """Dispatch *event* to all handlers of its kind.

        Returns the first denying verdict, or an allowing verdict when all
        handlers approve (or have no opinion).

        Security contract: ``PRE_TOOL_USE`` hooks are **Fail-Closed** — if any
        ``PRE_TOOL_USE`` handler raises an exception, an error is logged and
        ``HookVerdict(allowed=False, reason=...)`` is returned immediately so
        a crashing security policy can never silently allow a tool call.
        Observer events (all other kinds) still log a warning and continue.
        """
        first_ask: HookVerdict | None = None
        for handler in self._handlers.get(event.kind, []):
            try:
                result = handler(event)
                if hasattr(result, "__await__"):
                    result = await result  # type: ignore[misc]
            except Exception as exc:  # noqa: BLE001 — hooks are untrusted
                import logging

                if event.kind is EventKind.PRE_TOOL_USE:
                    logging.getLogger(__name__).error(
                        "PRE_TOOL_USE hook %r failed (fail-closed): %s",
                        handler,
                        exc,
                        exc_info=True,
                    )
                    return HookVerdict(
                        allowed=False,
                        reason=(
                            f"PRE_TOOL_USE hook error (fail-closed): "
                            f"{type(exc).__name__}: {exc}"
                        ),
                    )
                logging.getLogger(__name__).warning(
                    "hook %r failed on %s: %s", handler, event.kind.value, exc
                )
                continue
            if isinstance(result, HookVerdict):
                if not result.allowed:
                    return result
                if result.ask and first_ask is None:
                    first_ask = result
        return first_ask if first_ask is not None else HookVerdict()

    async def first_response(self, event: AgentEvent) -> Any | None:
        """Run handlers of *kind* in order; return the first non-verdict value.

        Used for rewriting-style events such as TOOL_RESULT_REWRITE where a
        handler contributes replacement content rather than a decision.
        """
        for handler in self._handlers.get(event.kind, []):
            try:
                result = handler(event)
                if hasattr(result, "__await__"):
                    result = await result  # type: ignore[misc]
            except Exception as exc:  # noqa: BLE001
                import logging

                logging.getLogger(__name__).warning(
                    "hook %r failed on %s: %s", handler, event.kind.value, exc
                )
                continue
            if result is not None and not isinstance(result, HookVerdict):
                return result
        return None
