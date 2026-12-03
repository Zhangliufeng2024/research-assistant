"""Runtime dynamic Python workflow executor built on ``WorkflowContext``.

Allows a coordinator agent (via the ``run_workflow`` tool) or a preset
dynamic workflow run to compose and execute multi-agent research pipelines at
runtime using top-level ``await``, ``phase``, ``agent``, ``parallel``, and
``pipeline`` primitives with shared budget, cancellation, and live UI events.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import time
import traceback
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import get_fast_model, get_writing_model, resolve_model
from ..constants import truncate_tool_output
from ..tools.registry import ToolRegistry
from .primitives import WorkflowContext, run_typed_agent

_ALLOWED_IMPORT_MODULES: frozenset[str] = frozenset({
    "json",
    "re",
    "math",
    "statistics",
    "collections",
    "itertools",
    "datetime",
    "functools",
    "typing",
    "asyncio",
    "dataclasses",
    "string",
    "textwrap",
})

_FORBIDDEN_NAMES: frozenset[str] = frozenset({
    "eval",
    "exec",
    "compile",
    "__import__",
    "open",
    "getattr",
    "setattr",
    "delattr",
    "globals",
    "locals",
    "vars",
    "dir",
    "breakpoint",
    "input",
    "type",
    "object",
})


def _restricted_import(
    name: str,
    globals: dict[str, Any] | None = None,
    locals: dict[str, Any] | None = None,
    fromlist: Sequence[str] = (),
    level: int = 0,
) -> Any:
    if level != 0:
        raise ImportError("安全校验拒绝：禁止使用相对导入")
    top_module = str(name).split(".", 1)[0]
    if top_module not in _ALLOWED_IMPORT_MODULES:
        raise ImportError(f"安全校验拒绝：禁止导入非白名单模块 '{name}'")
    return __import__(name, globals, locals, fromlist, level)


_SAFE_BUILTINS: dict[str, Any] = {
    "__import__": _restricted_import,
    # Constants
    "True": True,
    "False": False,
    "None": None,
    "Ellipsis": Ellipsis,
    "NotImplemented": NotImplemented,
    # Safe basic types & constructors
    "bool": bool,
    "int": int,
    "float": float,
    "complex": complex,
    "str": str,
    "bytes": bytes,
    "bytearray": bytearray,
    "list": list,
    "tuple": tuple,
    "dict": dict,
    "set": set,
    "frozenset": frozenset,
    "slice": slice,
    "range": range,
    "enumerate": enumerate,
    "zip": zip,
    "map": map,
    "filter": filter,
    "reversed": reversed,
    "sorted": sorted,
    # Safe math / collection / iteration helpers
    "abs": abs,
    "all": all,
    "any": any,
    "ascii": ascii,
    "bin": bin,
    "callable": callable,
    "chr": chr,
    "divmod": divmod,
    "format": format,
    "hash": hash,
    "hex": hex,
    "id": id,
    "isinstance": isinstance,
    "issubclass": issubclass,
    "iter": iter,
    "len": len,
    "max": max,
    "min": min,
    "next": next,
    "oct": oct,
    "ord": ord,
    "pow": pow,
    "repr": repr,
    "round": round,
    "sum": sum,
    # Common exceptions
    "BaseException": BaseException,
    "Exception": Exception,
    "ArithmeticError": ArithmeticError,
    "AssertionError": AssertionError,
    "AttributeError": AttributeError,
    "EOFError": EOFError,
    "ImportError": ImportError,
    "IndexError": IndexError,
    "KeyError": KeyError,
    "LookupError": LookupError,
    "MemoryError": MemoryError,
    "NameError": NameError,
    "NotImplementedError": NotImplementedError,
    "OSError": OSError,
    "OverflowError": OverflowError,
    "RecursionError": RecursionError,
    "RuntimeError": RuntimeError,
    "StopIteration": StopIteration,
    "StopAsyncIteration": StopAsyncIteration,
    "SyntaxError": SyntaxError,
    "SystemError": SystemError,
    "TypeError": TypeError,
    "UnboundLocalError": UnboundLocalError,
    "UnicodeError": UnicodeError,
    "ValueError": ValueError,
    "ZeroDivisionError": ZeroDivisionError,
}


@dataclass(frozen=True)
class _SafeWorkflowContextView:
    """Read-only subset of workflow metadata safe to expose to dynamic scripts."""

    work_dir: Path
    output_dir: Path
    model: str
    max_concurrency: int


def _validate_workflow_ast(script: str) -> None:
    """Statically validate *script* AST before compiling and executing."""
    tree = ast.parse(script, filename="<dynamic_workflow>", mode="exec")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top_module = alias.name.split(".", 1)[0]
                if top_module not in _ALLOWED_IMPORT_MODULES:
                    raise ValueError(
                        f"安全校验拒绝：禁止导入非白名单模块 '{alias.name}'（第 {node.lineno} 行）"
                    )
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0 or not node.module:
                raise ValueError(
                    f"安全校验拒绝：禁止使用相对导入（第 {node.lineno} 行）"
                )
            top_module = node.module.split(".", 1)[0]
            if top_module not in _ALLOWED_IMPORT_MODULES:
                raise ValueError(
                    f"安全校验拒绝：禁止导入非白名单模块 '{node.module}'（第 {node.lineno} 行）"
                )
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                raise ValueError(
                    f"安全校验拒绝：禁止访问双下划线属性 '{node.attr}'（第 {node.lineno} 行）"
                )
        elif isinstance(node, ast.Name):
            if node.id in _FORBIDDEN_NAMES or node.id.startswith("__"):
                raise ValueError(
                    f"安全校验拒绝：禁止引用危险内置或双下划线名称 '{node.id}'（第 {node.lineno} 行）"
                )


@dataclass
class DynamicWorkflowResult:
    """Structured result returned by :func:`execute_dynamic_workflow`."""

    success: bool
    result: Any = None
    error: str | None = None
    cancelled: bool = False
    logs: list[str] = field(default_factory=list)
    phases: list[str] = field(default_factory=list)
    agent_results: dict[str, dict[str, Any]] = field(default_factory=dict)
    elapsed_seconds: float = 0.0
    budget_snapshot: dict[str, Any] = field(default_factory=dict)

    def to_summary(self) -> str:
        """Format a concise text summary suitable for returning to an agent."""
        status = (
            "cancelled" if self.cancelled
            else ("success" if self.success else "failed")
        )
        lines = [
            f"Dynamic workflow {status} in {self.elapsed_seconds:.2f}s.",
        ]
        if self.phases:
            lines.append(f"Phases: {' -> '.join(self.phases)}")
        if self.agent_results:
            done_count = sum(
                1 for v in self.agent_results.values() if v.get("status") == "done"
            )
            lines.append(
                f"Agents: {done_count}/{len(self.agent_results)} completed",
            )
        if self.error:
            lines.append(f"Error: {self.error}")
        if self.logs:
            recent_logs = "\n".join(self.logs[-12:])
            lines.append(f"Logs:\n{recent_logs}")
        if self.result is not None:
            if isinstance(self.result, str):
                rendered = self.result
            else:
                try:
                    rendered = json.dumps(self.result, ensure_ascii=False, indent=2, default=str)
                except Exception:
                    rendered = repr(self.result)
            lines.append(f"Result:\n{rendered}")
        return truncate_tool_output("\n\n".join(lines))


class _AgentCall:
    """Lazy awaitable handle returned by the script ``agent(...)`` primitive.

    Keeping ``agent(...)`` lazy allows callers to both ``await agent(...)``
    directly and pass ``[agent(...), agent(...)]`` to ``parallel(...)`` where
    the concurrency semaphore governs actual start times.
    """

    def __init__(self, runner: Callable[[], Coroutine[Any, Any, Any]], agent_id: str, role: str) -> None:
        self._runner = runner
        self.agent_id = agent_id
        self.role = role
        self._task: asyncio.Task[Any] | None = None

    def __await__(self):
        return self.run().__await__()

    async def run(self) -> Any:
        if self._task is None:
            self._task = asyncio.create_task(self._runner())
        return await self._task


def _resolve_dynamic_model(ctx: WorkflowContext, model: str | None) -> str:
    tier = (model or "inherit").strip()
    base = ctx.model or resolve_model(None)
    lower = tier.lower()
    if not lower or lower == "inherit":
        return base
    if lower in {"fast", "flash", "flash_lite"}:
        return get_fast_model(default=base) or base
    if lower in {"writing", "pro"}:
        return get_writing_model(default=base) or base
    return tier


def _extract_script_lineno(exc: BaseException) -> int | None:
    if isinstance(exc, SyntaxError) and exc.lineno:
        return exc.lineno
    tb = exc.__traceback__
    found: int | None = None
    while tb is not None:
        if tb.tb_frame.f_code.co_filename == "<dynamic_workflow>":
            found = tb.tb_lineno
        tb = tb.tb_next
    return found


def _format_script_error(exc: BaseException) -> str:
    lineno = _extract_script_lineno(exc)
    loc = f" (line {lineno})" if lineno is not None else ""
    msg = str(exc).strip()
    return f"{type(exc).__name__}{loc}: {msg}" if msg else f"{type(exc).__name__}{loc}"


async def execute_dynamic_workflow(
    script: str,
    ctx: WorkflowContext,
    *,
    description: str = "",
    args: dict[str, Any] | None = None,
    max_concurrency: int | None = None,
    timeout_seconds: float = 600.0,
) -> DynamicWorkflowResult:
    """Compile and execute a dynamic Python orchestration script inside *ctx*."""
    started = time.monotonic()
    title = description.strip() or "动态工作流"
    logs: list[str] = []
    phases_seen: list[str] = []
    agent_results: dict[str, dict[str, Any]] = {}
    eff_concurrency = max(1, int(max_concurrency or ctx.max_concurrency or 4))

    pending_emits: list[asyncio.Task[Any]] = []

    async def _await_sink(aw: Awaitable[Any]) -> None:
        try:
            await aw
        except Exception:
            pass

    def _emit_nowait(payload: dict[str, Any]) -> None:
        sink = ctx.event_sink
        if sink is None:
            return
        try:
            res = sink(payload)
            if inspect.isawaitable(res):
                pending_emits.append(asyncio.create_task(_await_sink(res)))
        except Exception:
            pass

    async def _flush_emits() -> None:
        while pending_emits:
            batch = list(pending_emits)
            pending_emits.clear()
            await asyncio.gather(*batch, return_exceptions=True)

    async def _emit(payload: dict[str, Any]) -> None:
        await _flush_emits()
        sink = ctx.event_sink
        if sink is None:
            return
        try:
            res = sink(payload)
            if inspect.isawaitable(res):
                await res
        except Exception:
            pass

    imperative_phase: list[str | None] = [None]

    async def _close_imperative_phase(status: str = "done") -> None:
        active = imperative_phase[0]
        if active is not None:
            imperative_phase[0] = None
            await _emit({"type": "phase", "phase": active, "status": status})

    class _PhaseHandle:
        def __init__(self, name: str) -> None:
            self.name = name
            self._entered = False

        async def __aenter__(self) -> _PhaseHandle:
            self._entered = True
            if imperative_phase[0] == self.name:
                imperative_phase[0] = None
            return self

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
            status = "failed" if exc_type is not None else "done"
            await _emit({"type": "phase", "phase": self.name, "status": status})
            return False

    def phase(name: str) -> _PhaseHandle:
        phase_name = str(name).strip() or "Stage"
        prev = imperative_phase[0]
        if prev is not None and prev != phase_name:
            imperative_phase[0] = None
            _emit_nowait({"type": "phase", "phase": prev, "status": "done"})
        if not phases_seen or phases_seen[-1] != phase_name:
            phases_seen.append(phase_name)
        imperative_phase[0] = phase_name
        _emit_nowait({"type": "phase", "phase": phase_name, "status": "running"})
        return _PhaseHandle(phase_name)

    def log(*values: Any, sep: str = " ", end: str = "") -> None:
        text = sep.join(str(v) for v in values) + ("" if end in {"", "\n"} else end)
        for line in (text.splitlines() or [text]):
            clipped = line[:2000]
            logs.append(clipped)
            _emit_nowait({"type": "workflow_log", "message": clipped})

    agent_counter = 0

    def agent(
        prompt: str,
        *,
        role: str = "researcher",
        model: str = "inherit",
        schema: dict[str, Any] | None = None,
        tools: Sequence[str] | None = None,
        max_turns: int = 15,
        name: str = "",
        system_prompt: str | None = None,
    ) -> _AgentCall:
        nonlocal agent_counter
        agent_counter += 1
        seq = agent_counter
        clean_role = str(role).strip() or "researcher"
        agent_id = str(name).strip() or f"{clean_role}_{seq}"

        async def _run() -> Any:
            if ctx.is_cancelled():
                await _emit({
                    "type": "agent_status",
                    "agent_id": agent_id,
                    "role": clean_role,
                    "status": "cancelled",
                })
                raise asyncio.CancelledError()

            t0 = time.monotonic()
            await _emit({
                "type": "agent_status",
                "agent_id": agent_id,
                "role": clean_role,
                "status": "running",
            })

            target_model = _resolve_dynamic_model(ctx, model)
            out_dir = ctx.output_dir or ctx.work_dir
            base_sys = system_prompt or (
                f"You are a specialist research worker acting as '{clean_role}'.\n"
                f"Workspace directory: {ctx.work_dir}\n"
                f"Output directory: {out_dir}\n"
                "Distinguish verified facts from inference, keep outputs reproducible, "
                "and be concise and rigorous."
            )
            if schema is not None:
                base_sys += "\nReturn strictly valid JSON matching the requested schema."

            owns_tools = False
            agent_tools: Any
            if ctx.tools_factory is not None:
                sig = inspect.signature(ctx.tools_factory)
                has_pos = any(
                    p.kind in (
                        inspect.Parameter.POSITIONAL_ONLY,
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                        inspect.Parameter.VAR_POSITIONAL,
                    )
                    for p in sig.parameters.values()
                )
                agent_tools = ctx.tools_factory(ctx) if has_pos else ctx.tools_factory()
            else:
                # Never register run_workflow on child agents (recursion guard).
                agent_tools = ToolRegistry(
                    work_dir=str(ctx.work_dir),
                    write_anchor=str(out_dir),
                    exec_cwd=str(out_dir),
                    allowed_tools=list(tools) if tools else None,
                )
                owns_tools = True

            try:
                res = await run_typed_agent(
                    ctx,
                    prompt=prompt,
                    system_prompt=base_sys,
                    output_schema=schema,
                    agent_id=agent_id,
                    agent_role=clean_role,
                    model=target_model,
                    tools=agent_tools,
                    max_turns=max_turns,
                )
            except asyncio.CancelledError:
                elapsed_s = round(time.monotonic() - t0, 3)
                agent_results[agent_id] = {
                    "role": clean_role,
                    "status": "cancelled",
                    "elapsed": elapsed_s,
                }
                await _emit({
                    "type": "agent_status",
                    "agent_id": agent_id,
                    "role": clean_role,
                    "status": "cancelled",
                    "elapsed": elapsed_s,
                })
                raise
            except Exception as exc:
                elapsed_s = round(time.monotonic() - t0, 3)
                err_msg = str(exc) or type(exc).__name__
                agent_results[agent_id] = {
                    "role": clean_role,
                    "status": "failed",
                    "elapsed": elapsed_s,
                    "error": err_msg,
                }
                await _emit({
                    "type": "agent_status",
                    "agent_id": agent_id,
                    "role": clean_role,
                    "status": "failed",
                    "elapsed": elapsed_s,
                    "error": err_msg,
                })
                raise
            finally:
                if owns_tools:
                    try:
                        await agent_tools.close()
                    except Exception:
                        pass

            elapsed_s = round(time.monotonic() - t0, 3)
            if res.stop_reason == "cancelled":
                agent_results[agent_id] = {
                    "role": clean_role,
                    "status": "cancelled",
                    "elapsed": elapsed_s,
                }
                await _emit({
                    "type": "agent_status",
                    "agent_id": agent_id,
                    "role": clean_role,
                    "status": "cancelled",
                    "elapsed": elapsed_s,
                })
                raise asyncio.CancelledError()

            if not res.success or res.stop_reason in {"budget_exceeded", "error", "loop_detected"}:
                err_msg = res.error or (
                    f"Agent {agent_id} exceeded budget"
                    if res.stop_reason == "budget_exceeded"
                    else f"Agent {agent_id} failed ({res.stop_reason})"
                )
                agent_results[agent_id] = {
                    "role": clean_role,
                    "status": "failed",
                    "elapsed": elapsed_s,
                    "error": err_msg,
                }
                await _emit({
                    "type": "agent_status",
                    "agent_id": agent_id,
                    "role": clean_role,
                    "status": "failed",
                    "elapsed": elapsed_s,
                    "error": err_msg,
                })
                raise RuntimeError(err_msg)

            payload = (
                res.structured_output
                if schema is not None and res.structured_output is not None
                else res.text_output
            )
            summary_raw = (
                res.text_output
                or (json.dumps(payload, ensure_ascii=False) if isinstance(payload, dict) else str(payload))
            ).strip()
            summary = summary_raw[:240]
            agent_results[agent_id] = {
                "role": clean_role,
                "status": "done",
                "elapsed": elapsed_s,
                "summary": summary,
            }
            await _emit({
                "type": "agent_status",
                "agent_id": agent_id,
                "role": clean_role,
                "status": "done",
                "elapsed": elapsed_s,
                "summary": summary,
            })
            return payload

        return _AgentCall(_run, agent_id, clean_role)

    async def parallel(
        tasks: Iterable[Any],
        execute: Callable[[Any], Any] | None = None,
        *,
        max_concurrency: int | None = None,
        fail_fast: bool = False,
    ) -> list[Any]:
        items = list(tasks)
        if not items:
            return []
        limit = max(1, int(max_concurrency or eff_concurrency))
        sem = asyncio.Semaphore(limit)

        async def _run_item(item: Any) -> Any:
            async with sem:
                if ctx.is_cancelled():
                    raise asyncio.CancelledError()
                if execute is not None:
                    out = execute(item)
                elif isinstance(item, _AgentCall):
                    out = item.run()
                elif callable(item):
                    out = item()
                elif inspect.isawaitable(item):
                    out = item
                else:
                    raise TypeError(f"Unsupported parallel item: {item!r}")
                if inspect.isawaitable(out):
                    return await out
                return out

        running = [asyncio.create_task(_run_item(it)) for it in items]
        if fail_fast:
            results: list[Any] = [None] * len(running)
            task_to_idx = {t: i for i, t in enumerate(running)}
            pending = set(running)
            try:
                while pending:
                    done, pending = await asyncio.wait(
                        pending, return_when=asyncio.FIRST_EXCEPTION,
                    )
                    for t in done:
                        exc = t.exception()
                        if exc is not None:
                            for p in pending:
                                p.cancel()
                            if pending:
                                await asyncio.gather(*pending, return_exceptions=True)
                            raise exc
                        results[task_to_idx[t]] = t.result()
                return results
            except asyncio.CancelledError:
                for p in pending:
                    p.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                raise
        return await asyncio.gather(*running, return_exceptions=True)

    async def _invoke_stage(target: Any, current_val: Any, idx: int, stage_raw: Any) -> Any:
        if isinstance(target, _AgentCall):
            return await target
        if callable(target):
            sig = inspect.signature(target)
            positional = [
                p for p in sig.parameters.values()
                if p.kind in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                    inspect.Parameter.VAR_POSITIONAL,
                )
            ]
            out = target(current_val) if positional else target()
            return await out if inspect.isawaitable(out) else out
        if inspect.isawaitable(target):
            return await target
        raise TypeError(f"Unsupported pipeline stage {idx}: {stage_raw!r}")

    async def pipeline(stages: Sequence[Any], initial: Any = None) -> Any:
        current = initial
        for idx, stage in enumerate(stages):
            stage_name: str | None = None
            target: Any = stage
            if isinstance(stage, tuple) and len(stage) == 2:
                stage_name, target = str(stage[0]), stage[1]

            if stage_name is not None:
                async with phase(stage_name):
                    current = await _invoke_stage(target, current, idx, stage)
            else:
                current = await _invoke_stage(target, current, idx, stage)
        return current

    await _emit({
        "type": "workflow_meta",
        "title": title,
        "status": "running",
    })

    try:
        _validate_workflow_ast(script)
        code = compile(
            script,
            "<dynamic_workflow>",
            "exec",
            flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT,
        )
    except (SyntaxError, ValueError) as exc:
        err = _format_script_error(exc)
        elapsed_s = round(time.monotonic() - started, 3)
        await _emit({
            "type": "workflow_meta",
            "title": title,
            "status": "failed",
            "elapsed": elapsed_s,
            "error": err,
        })
        return DynamicWorkflowResult(
            success=False,
            error=err,
            logs=logs,
            phases=phases_seen,
            agent_results=agent_results,
            elapsed_seconds=elapsed_s,
            budget_snapshot=ctx.budget.snapshot() if ctx.budget else {},
        )

    safe_ctx = _SafeWorkflowContextView(
        work_dir=ctx.work_dir,
        output_dir=ctx.output_dir or ctx.work_dir,
        model=ctx.model,
        max_concurrency=eff_concurrency,
    )

    namespace: dict[str, Any] = {
        "__builtins__": dict(_SAFE_BUILTINS),
        "__name__": "__dynamic_workflow__",
        "args": dict(args or {}),
        "ctx": safe_ctx,
        "work_dir": ctx.work_dir,
        "output_dir": ctx.output_dir or ctx.work_dir,
        "phase": phase,
        "agent": agent,
        "parallel": parallel,
        "pipeline": pipeline,
        "log": log,
        "print": log,
        "asyncio": asyncio,
        "json": json,
        "Path": Path,
    }

    async def _exec_script() -> Any:
        res = eval(code, namespace, namespace)  # noqa: S307
        if inspect.isawaitable(res):
            res = await res
        if (
            "result" not in namespace
            and res is None
            and callable(namespace.get("main"))
        ):
            main_res = namespace["main"]()
            if inspect.isawaitable(main_res):
                main_res = await main_res
            if main_res is not None:
                namespace["result"] = main_res
        return namespace.get("result", res)

    exec_task = asyncio.create_task(_exec_script())
    cancel_watcher: asyncio.Task[None] | None = None
    if ctx.cancel_event is not None:
        async def _watch_cancel() -> None:
            assert ctx.cancel_event is not None
            await ctx.cancel_event.wait()
            exec_task.cancel()

        cancel_watcher = asyncio.create_task(_watch_cancel())

    try:
        final_result = await asyncio.wait_for(exec_task, timeout=timeout_seconds)
        await _close_imperative_phase("done")
        elapsed_s = round(time.monotonic() - started, 3)
        await _emit({
            "type": "workflow_meta",
            "title": title,
            "status": "done",
            "elapsed": elapsed_s,
        })
        return DynamicWorkflowResult(
            success=True,
            result=final_result,
            logs=logs,
            phases=phases_seen,
            agent_results=agent_results,
            elapsed_seconds=elapsed_s,
            budget_snapshot=ctx.budget.snapshot() if ctx.budget else {},
        )
    except asyncio.CancelledError:
        await _close_imperative_phase("failed")
        elapsed_s = round(time.monotonic() - started, 3)
        await _emit({
            "type": "workflow_meta",
            "title": title,
            "status": "cancelled",
            "elapsed": elapsed_s,
            "error": "工作流已取消",
        })
        return DynamicWorkflowResult(
            success=False,
            cancelled=True,
            error="工作流已取消",
            logs=logs,
            phases=phases_seen,
            agent_results=agent_results,
            elapsed_seconds=elapsed_s,
            budget_snapshot=ctx.budget.snapshot() if ctx.budget else {},
        )
    except asyncio.TimeoutError:
        exec_task.cancel()
        await asyncio.gather(exec_task, return_exceptions=True)
        await _close_imperative_phase("failed")
        err = f"TimeoutError: workflow exceeded {timeout_seconds:.0f}s"
        elapsed_s = round(time.monotonic() - started, 3)
        await _emit({
            "type": "workflow_meta",
            "title": title,
            "status": "failed",
            "elapsed": elapsed_s,
            "error": err,
        })
        return DynamicWorkflowResult(
            success=False,
            error=err,
            logs=logs,
            phases=phases_seen,
            agent_results=agent_results,
            elapsed_seconds=elapsed_s,
            budget_snapshot=ctx.budget.snapshot() if ctx.budget else {},
        )
    except Exception as exc:
        await _close_imperative_phase("failed")
        err = _format_script_error(exc)
        tb_tail = traceback.format_exc(limit=4).strip()
        if tb_tail:
            logs.append(tb_tail)
        elapsed_s = round(time.monotonic() - started, 3)
        await _emit({
            "type": "workflow_meta",
            "title": title,
            "status": "failed",
            "elapsed": elapsed_s,
            "error": err,
        })
        return DynamicWorkflowResult(
            success=False,
            error=err,
            logs=logs,
            phases=phases_seen,
            agent_results=agent_results,
            elapsed_seconds=elapsed_s,
            budget_snapshot=ctx.budget.snapshot() if ctx.budget else {},
        )
    finally:
        if cancel_watcher is not None and not cancel_watcher.done():
            cancel_watcher.cancel()
            await asyncio.gather(cancel_watcher, return_exceptions=True)
