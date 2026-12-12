"""Unified factory for constructing configured ``ToolRegistry`` instances.

All entrypoints (chat, workflows, pipeline, API, CLI) should build tool
registries through :func:`build_tool_registry` or
:func:`build_tool_registry_async` instead of duplicating ``ToolRegistry(...)``
wiring, extension registration, and MCP attachment inline.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .memory_tools import build_memory_extensions
from .registry import _RESEARCH_LEDGER_TOOLS, TOOL_DEFINITIONS, ToolRegistry
from .source_tools import build_source_store_extension

if TYPE_CHECKING:
    from ..context.sources import SourceStore
    from ..pipeline.artifacts import ArtifactStore
    from ..runtime.platform_store import PlatformStore
    from .exec_provider import ExecProvider

__all__ = ["build_tool_registry", "build_tool_registry_async"]


def _resolve_allowed_tools(
    registry: ToolRegistry,
    *,
    allowed_tools: Iterable[str] | None,
    enable_research_os: bool,
) -> frozenset[str] | None:
    if allowed_tools is not None:
        filtered = {str(name) for name in allowed_tools}
        if not enable_research_os:
            filtered -= _RESEARCH_LEDGER_TOOLS
        return frozenset(filtered)
    if not enable_research_os:
        allowed = {
            str(td["name"])
            for td in TOOL_DEFINITIONS
            if td.get("name") not in _RESEARCH_LEDGER_TOOLS
        }
        allowed.update(registry.extensions.keys())
        return frozenset(allowed)
    return None


def build_tool_registry(
    work_dir: str | Path,
    *,
    output_dir: str | Path | None = None,
    source_store: SourceStore | None = None,
    platform_store: PlatformStore | None = None,
    memory_store: Any | None = None,
    analysis_project_id: str | None = None,
    artifact_store: ArtifactStore | None = None,
    enable_mcp: bool = True,
    enable_research_os: bool = True,
    enable_memory_tools: bool = False,
    allowed_tools: Iterable[str] | None = None,
    approval_tools: Iterable[str] | None = None,
    include_mcp_when_filtered: bool = True,
    extra_extensions: Iterable[Any] | None = None,
    artifact_session: str | None = None,
    analysis_task_id: str | None = None,
    exec_provider: ExecProvider | None = None,
    stateful_python: bool | None = None,
    enable_vision_tool_results: bool = False,
) -> ToolRegistry:
    """Build a :class:`ToolRegistry` synchronously with all local extensions.

    Note:
        MCP server attachment is asynchronous. Callers in async contexts should
        either use :func:`build_tool_registry_async` or ``await attach_configured_mcp(registry)``
        when ``enable_mcp`` is True.
    """
    work_dir_path = Path(work_dir)
    work_dir_str = str(work_dir_path)
    output_dir_str = str(output_dir) if output_dir is not None else None
    exec_cwd = output_dir_str if output_dir_str is not None else work_dir_str
    resolved_artifact_store: Any = (
        artifact_store if artifact_store is not None else platform_store
    )

    registry = ToolRegistry(
        work_dir=work_dir_str,
        exec_provider=exec_provider,
        write_anchor=output_dir_str,
        exec_cwd=exec_cwd,
        allowed_tools=None,
        artifact_store=resolved_artifact_store,
        artifact_session=artifact_session,
        analysis_project_id=analysis_project_id,
        analysis_task_id=analysis_task_id,
        stateful_python=stateful_python,
        enable_vision_tool_results=enable_vision_tool_results,
    )

    if source_store is not None:
        registry.register_extension(build_source_store_extension(source_store))

    if enable_memory_tools and memory_store is not None:
        for ext in build_memory_extensions(work_dir_path, store=memory_store):
            registry.register_extension(ext)

    if extra_extensions is not None:
        for ext in extra_extensions:
            registry.register_extension(ext)

    registry.allowed_tools = _resolve_allowed_tools(
        registry,
        allowed_tools=allowed_tools,
        enable_research_os=enable_research_os,
    )
    registry.approval_tools = (
        frozenset(str(item) for item in approval_tools) if approval_tools else frozenset()
    )
    return registry


async def build_tool_registry_async(
    work_dir: str | Path,
    *,
    output_dir: str | Path | None = None,
    source_store: SourceStore | None = None,
    platform_store: PlatformStore | None = None,
    memory_store: Any | None = None,
    analysis_project_id: str | None = None,
    artifact_store: ArtifactStore | None = None,
    enable_mcp: bool = True,
    enable_research_os: bool = True,
    enable_memory_tools: bool = False,
    allowed_tools: Iterable[str] | None = None,
    approval_tools: Iterable[str] | None = None,
    include_mcp_when_filtered: bool = True,
    extra_extensions: Iterable[Any] | None = None,
    artifact_session: str | None = None,
    analysis_task_id: str | None = None,
    exec_provider: ExecProvider | None = None,
    stateful_python: bool | None = None,
    enable_vision_tool_results: bool = False,
) -> ToolRegistry:
    """Async counterpart to :func:`build_tool_registry` that also attaches MCP."""
    registry = build_tool_registry(
        work_dir,
        output_dir=output_dir,
        source_store=source_store,
        platform_store=platform_store,
        memory_store=memory_store,
        analysis_project_id=analysis_project_id,
        artifact_store=artifact_store,
        enable_mcp=enable_mcp,
        enable_research_os=enable_research_os,
        enable_memory_tools=enable_memory_tools,
        allowed_tools=allowed_tools,
        approval_tools=approval_tools,
        include_mcp_when_filtered=include_mcp_when_filtered,
        extra_extensions=extra_extensions,
        artifact_session=artifact_session,
        analysis_task_id=analysis_task_id,
        exec_provider=exec_provider,
        stateful_python=stateful_python,
        enable_vision_tool_results=enable_vision_tool_results,
    )
    if enable_mcp:
        from ..mcp_client import attach_configured_mcp

        await attach_configured_mcp(registry)
        if include_mcp_when_filtered and registry.allowed_tools is not None:
            mcp_names = [name for name in registry.extensions if name.startswith("mcp_")]
            if mcp_names:
                registry.allowed_tools = registry.allowed_tools | frozenset(mcp_names)
    return registry
