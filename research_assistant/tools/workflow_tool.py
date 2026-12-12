"""Declarative ``run_workflow`` ToolExtension for runtime multi-agent orchestration."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

from ..workflows.dynamic_runner import execute_dynamic_workflow
from ..workflows.primitives import WorkflowContext
from .registry import ToolExtension

WORKFLOW_TOOL_DESCRIPTION = """\
Execute a dynamic multi-agent Python orchestration script when a task benefits from \
parallel research fan-out, staged synthesis pipelines, or custom multi-agent coordination.

Available globals inside ``script`` (top-level ``await`` is enabled):
- ``phase(name)``: track stage progress (supports both ``phase("Discover")`` and ``async with phase("Discover"):``)
- ``agent(prompt, *, role="researcher", model="inherit", schema=None, tools=None, max_turns=15, name="")``: \
create a lazy worker handle (``await agent(...)`` or pass multiple to ``parallel([...])``). \
Model tiers: ``"fast"`` (light/fast lookup), ``"writing"`` (synthesis/writing), ``"inherit"`` (default). \
If ``schema`` (JSON Schema dict) is passed, returns parsed ``dict``; otherwise returns ``str``.
- ``parallel(tasks, execute=None, *, max_concurrency=None, fail_fast=False)``: run agent calls or callables concurrently.
- ``pipeline(stages, initial=None)``: run ``[(stage_name, fn), ...]`` sequentially, passing prior output forward.
- ``log(...)`` / ``print(...)``: emit live progress logs.
- ``args`` (dict), ``ctx`` (read-only context), ``work_dir`` (fenced Path), ``output_dir`` (fenced Path), \
``json``, ``asyncio`` (safe subset: ``gather``, ``sleep``, ``wait_for``, ``wait``, ``shield``, \
``create_task``, ``Event``, ``Lock``, ``Semaphore``, ``TimeoutError``), ``Path`` (fenced to ``work_dir``/``output_dir``).

Allowed ``import`` whitelist (sandboxed read-only proxies):
``json``, ``re``, ``math``, ``statistics``, ``collections`` (and ``collections.abc``), \
``itertools``, ``datetime``, ``functools``, ``typing``, ``asyncio``, ``dataclasses``, ``textwrap``, ``time``.

Sandbox restrictions:
- Non-whitelisted modules (such as ``os``, ``sys``, ``subprocess``, ``shutil``, ``pathlib``, \
``socket``, ``urllib``, ``requests``) are FORBIDDEN and will be rejected.
- Builtins ``open``, ``eval``, ``exec``, ``compile``, ``getattr``, ``setattr``, ``delattr``, \
``globals``, ``locals`` are also forbidden.
- Use ``Path`` / ``work_dir`` / ``output_dir`` (e.g. ``(output_dir / "out.md").write_text(...)``) \
for file operations instead of ``os``, ``shutil``, ``pathlib``, or ``open``.
- Child agents run through the unified ``ToolRegistry`` with role policies, budget gates, \
capped concurrency (max 8), and recursion guards (``run_workflow`` stripped).

Assign the final output to ``result = ...`` so it is returned cleanly in the summary.\
"""


def build_workflow_extension(
    ctx_factory: Callable[[], WorkflowContext],
) -> ToolExtension:
    """Create the ``run_workflow`` ToolExtension bound to *ctx_factory*."""

    async def _handle_run_workflow(
        script: str = "",
        description: str = "",
        args: dict[str, Any] | None = None,
        max_concurrency: int | None = None,
        timeout_seconds: float | None = None,
    ) -> str:
        code = (script or "").strip()
        if not code:
            return "Error: 'script' must be a non-empty Python orchestration script."
        ctx = ctx_factory()
        raw_timeout = 600.0
        if timeout_seconds is not None:
            try:
                parsed_timeout = float(timeout_seconds)
            except (TypeError, ValueError):
                parsed_timeout = 600.0
            if math.isnan(parsed_timeout):
                raw_timeout = 600.0
            else:
                raw_timeout = parsed_timeout
        timeout = max(1.0, min(3600.0, raw_timeout))
        wf_result = await execute_dynamic_workflow(
            code,
            ctx,
            description=str(description or "").strip(),
            args=args if isinstance(args, dict) else {},
            max_concurrency=max_concurrency,
            timeout_seconds=timeout,
        )
        summary = wf_result.to_summary()
        if not wf_result.success:
            return f"Error: {summary}"
        return summary

    return ToolExtension(
        name="run_workflow",
        description=WORKFLOW_TOOL_DESCRIPTION,
        schema={
            "type": "object",
            "properties": {
                "script": {
                    "type": "string",
                    "description": (
                        "Python orchestration script supporting top-level await and "
                        "phase / agent / parallel / pipeline / log primitives. "
                        "Pre-injected: args, ctx, work_dir, output_dir, json, asyncio, Path. "
                        "Only whitelisted imports (json, re, math, statistics, collections, "
                        "itertools, datetime, functools, typing, asyncio, dataclasses, textwrap, time) "
                        "are allowed; os/sys/subprocess/shutil/open are forbidden (use Path/work_dir/output_dir)."
                    ),
                },
                "description": {
                    "type": "string",
                    "description": "Short human-readable summary of the workflow goal.",
                },
                "args": {
                    "type": "object",
                    "description": "Optional dictionary passed as globals['args'] to the script.",
                },
                "max_concurrency": {
                    "type": "integer",
                    "description": "Optional override for parallel agent concurrency.",
                },
                "timeout_seconds": {
                    "type": "number",
                    "description": "Optional execution timeout in seconds (default 600, clamped to 1-3600).",
                },
            },
            "required": ["script"],
        },
        handler=_handle_run_workflow,
    )
