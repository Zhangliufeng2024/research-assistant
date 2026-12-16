"""平台任务审批请求的持久化 + 广播（工程债：三处 _push_approval 收敛）。"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from ..kernel.approval import ToolApprovalRequest

logger = logging.getLogger(__name__)
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()


def _on_task_done(task: asyncio.Task[Any]) -> None:
    _BACKGROUND_TASKS.discard(task)
    if task.cancelled():
        return
    try:
        exc = task.exception()
    except asyncio.CancelledError:
        return
    if exc is not None:
        logger.error(
            "后台审批推送任务异常退出",
            exc_info=(type(exc), exc, exc.__traceback__),
        )


def push_platform_approval(
    *,
    store: Any,
    hub: Any,
    handle: Any,
    project_id: str,
    task_metadata: dict[str, Any] | None,
    request: ToolApprovalRequest,
) -> None:
    """把一次工具审批请求落库并广播给任务订阅者。

    旧实现（ws.py / scheduler_dispatcher.py）各抄一份：置 ``handle`` 的
    ``approval_request_id``、写 agent_approvals 行、经 hub 发 approval_request
    帧。三份曾漂移（任务元数据字段名、project_id 来源）。本函数是唯一实现，
    两个宿主在 on_request 回调里各调一次。
    """
    metadata = task_metadata or {}
    frame = {
        "type": "approval_request", "id": request.request_id or handle.task_id,
        "tool": request.tool_name, "summary": request.summary(),
        "agent_id": getattr(request, "agent_id", ""),
        "role": getattr(request, "agent_role", ""),
    }

    try:
        store.create_agent_approval(
            project_id=project_id, task_id=handle.task_id,
            thread_id=metadata.get("thread_id"), turn_id=metadata.get("turn_id"),
            agent_id=request.agent_id, role=request.agent_role,
            tool_name=request.tool_name, arguments=request.arguments,
            summary=request.summary(), approval_id=request.request_id,
        )
    except Exception:
        logger.exception(
            "审批请求持久化或广播失败 (task_id=%s, request_id=%s)",
            handle.task_id,
            request.request_id,
        )

    handle.approval_request_id = request.request_id
    if request.request_id and getattr(request, "tool_name", ""):
        tools_map = getattr(handle, "approval_tools_by_id", None)
        if isinstance(tools_map, dict):
            tools_map[request.request_id] = request.tool_name

    async def _publish() -> None:
        try:
            await hub.publish(handle.task_id, frame)
        except Exception:
            logger.exception(
                "审批请求广播失败 (task_id=%s, request_id=%s)",
                handle.task_id,
                request.request_id,
            )

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        try:
            if hasattr(hub, "_persist_frame") and hasattr(hub, "_broadcast"):
                seq = hub._persist_frame(handle.task_id, frame)
                hub._broadcast(handle, {**frame, "seq": seq})
            else:
                asyncio.run(hub.publish(handle.task_id, frame))
        except Exception:
            logger.exception(
                "同步审批请求广播失败 (task_id=%s, request_id=%s)",
                handle.task_id,
                request.request_id,
            )
    else:
        task = loop.create_task(_publish())
        _BACKGROUND_TASKS.add(task)
        task.add_done_callback(_on_task_done)
