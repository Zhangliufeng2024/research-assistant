"""Reusable multi-agent workflow definitions and execution helpers."""

from .dynamic_runner import DynamicWorkflowResult, execute_dynamic_workflow
from .primitives import (
    ParallelTask,
    PipelineStage,
    WorkflowContext,
    parallel,
    phase,
    pipeline,
    run_typed_agent,
)
from .registry import (
    AgentRole,
    WorkflowDefinition,
    WorkflowRegistry,
    WorkflowStep,
    get_workflow_registry,
    resolve_role_model,
)
from .supervisor import AgentSupervisor, AgentTaskResult, AgentTaskSpec

__all__ = [
    "AgentRole",
    "DynamicWorkflowResult",
    "ParallelTask",
    "PipelineStage",
    "WorkflowContext",
    "WorkflowDefinition",
    "AgentSupervisor",
    "AgentTaskResult",
    "AgentTaskSpec",
    "WorkflowRegistry",
    "WorkflowStep",
    "execute_dynamic_workflow",
    "get_workflow_registry",
    "parallel",
    "phase",
    "pipeline",
    "resolve_role_model",
    "run_typed_agent",
]
