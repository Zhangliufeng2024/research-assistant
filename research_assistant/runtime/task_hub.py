"""In-process background task hub with durable event replay."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core import safe_resolve
from ..pipeline.artifacts import normalize_pipeline_stage
from ..workflows.registry import get_workflow_registry
from .platform_store import PlatformStore

_ACTIVE_TASK_STATUSES = frozenset({"queued", "running", "stopping", "pending"})


class UnsafeOutputPathError(ValueError):
    """Raised when delete_output targets a path outside allowed output directories."""


def _is_link_or_junction(path: Path) -> bool:
    """Return True if *path* is a symlink or Windows directory junction."""
    if path.is_symlink():
        return True
    is_junc = getattr(path, "is_junction", None)
    return bool(callable(is_junc) and is_junc())

RunnerFactory = Callable[["TaskHandle"], AsyncIterator[dict[str, Any]]]

logger = logging.getLogger(__name__)

PAPER_WORKFLOW = [
    step.to_task_step()
    for step in get_workflow_registry().get_workflow("paper").steps
]

_PIPELINE_STEP_ORDER: tuple[str, ...] = (
    "plan", "analysis", "research", "figures", "assemble", "gates", "finalize",
)
_DOWNSTREAM_STEPS: dict[str, tuple[str, ...]] = {
    "plan": ("analysis", "research", "figures", "assemble", "gates", "finalize"),
    "analysis": ("research", "figures", "assemble", "gates", "finalize"),
    "research": ("assemble", "gates", "finalize"),
    "figures": ("assemble", "gates", "finalize"),
    "assemble": ("gates", "finalize"),
    "gates": ("finalize",),
    "finalize": (),
}
_STAGE_TO_RESET_STEPS: dict[str, tuple[str, ...]] = {
    "plan": ("plan", "analysis", "research", "figures", "assemble", "gates", "finalize"),
    "analysis": ("analysis", "research", "figures", "assemble", "gates", "finalize"),
    "research_figures": ("research", "figures", "assemble", "gates", "finalize"),
    "assemble": ("assemble", "gates", "finalize"),
    "gates": ("gates", "finalize"),
    "finalize": ("finalize",),
}


def _step_for_frame(frame: dict[str, Any]) -> str | None:
    """Normalize existing pipeline progress names into DAG node ids."""
    details = frame.get("details")
    if isinstance(details, dict) and details.get("step_id"):
        return str(details["step_id"])
    stage = str(frame.get("stage") or "").lower()
    if stage in {"planning", "plan"}:
        return "plan"
    if stage == "analysis":
        return "analysis"
    if stage in {"research_figures", "research"}:
        return "research"
    if stage in {"writing", "assemble"}:
        return "assemble"
    if stage in {"finalization", "finalize"}:
        return "finalize"
    return stage if stage in {"figures", "gates"} else None


def _advance_steps(store: PlatformStore, conn: Any, task_id: str, current: str) -> None:
    """Close completed upstream nodes and reopen stale downstream nodes when *current* starts.

    连接级操作（P2-2）：conn 由 _persist_frame 的单事务上下文提供，
    避免每个 step 更新各自建连。
    """
    if current not in _PIPELINE_STEP_ORDER:
        return
    current_index = _PIPELINE_STEP_ORDER.index(current)
    steps = {s["id"]: s for s in store._list_steps_conn(conn, task_id)}
    # Research and figures are parallel branches; analysis precedes both.
    close_before = {
        "research": {"plan", "analysis"},
        "figures": {"plan", "analysis"},
        "assemble": {"analysis", "research", "figures"},
        "gates": {"assemble"},
        "finalize": {"gates"},
    }.get(current)
    if close_before is None:
        close_before = set(_PIPELINE_STEP_ORDER[:current_index])
    for step_id in close_before:
        if steps.get(step_id, {}).get("status") in {"pending", "running"}:
            store._update_step_conn(conn, task_id, step_id, status="done")
    # Allow reopening done/failed/cancelled steps when rerunning from an intermediate stage.
    if steps.get(current, {}).get("status") in {"done", "failed", "cancelled"}:
        store._update_step_conn(conn, task_id, current, status="pending", error="")
    for step_id in _DOWNSTREAM_STEPS[current]:
        if steps.get(step_id, {}).get("status") in {"done", "failed", "cancelled", "running"}:
            store._update_step_conn(conn, task_id, step_id, status="pending", error="")


def reset_steps_from(
    store: PlatformStore,
    task_id: str,
    start_from_stage: str,
) -> list[str]:
    """Reset *task_id* workflow steps from *start_from_stage* onward back to ``pending``."""
    raw = str(start_from_stage or "").strip()
    with store.transaction() as conn:
        steps = {s["id"]: s for s in store._list_steps_conn(conn, task_id)}
        try:
            canonical = normalize_pipeline_stage(raw)
            target_ids = list(_STAGE_TO_RESET_STEPS[canonical])
        except ValueError:
            if raw not in steps:
                raise
            descendants = {raw}
            changed = True
            while changed:
                changed = False
                for step_id, step in steps.items():
                    if step_id not in descendants and any(
                        parent in descendants for parent in (step.get("depends_on") or [])
                    ):
                        descendants.add(step_id)
                        changed = True
            target_ids = [step_id for step_id in steps if step_id in descendants]

        reset_ids: list[str] = []
        for step_id in target_ids:
            if step_id in steps:
                store._update_step_conn(conn, task_id, step_id, status="pending", error="")
                reset_ids.append(step_id)
        return reset_ids


@dataclass
class TaskHandle:
    task_id: str
    query: str
    project_id: str
    thread_id: str | None = None
    turn_id: str | None = None
    #: 该任务写入的产物目录（绝对路径）。阶段重跑用它做「同一目录禁止并发
    #: 双跑」的互斥判定（BUG-WEB-7）——没有这个字段时 getattr 恒为 None，
    #: 互斥检查会静默失效。
    output_dir: str | None = None
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    approvals: asyncio.Queue = field(default_factory=asyncio.Queue)
    steers: asyncio.Queue = field(default_factory=asyncio.Queue)
    subscribers: set[asyncio.Queue] = field(default_factory=set)
    subscriber_watermarks: dict[asyncio.Queue, int] = field(default_factory=dict)
    status: str = "queued"
    approval_request_id: str = ""
    pending_approvals: dict[str, asyncio.Future[bool]] = field(default_factory=dict)
    session_allowed_tools: set[str] = field(default_factory=set)
    approval_tools_by_id: dict[str, str] = field(default_factory=dict)
    task: asyncio.Task | None = None


class BackgroundTaskHub:
    """Own task execution independently from any browser connection."""

    def __init__(self, store: PlatformStore, *, max_concurrency: int | None = None) -> None:
        self.store = store
        self.handles: dict[str, TaskHandle] = {}
        configured = max_concurrency
        if configured is None:
            try:
                configured = int(os.getenv("RA_MAX_CONCURRENT_TASKS", "2"))
            except ValueError:
                configured = 2
        self.max_concurrency = max(1, min(int(configured), 16))
        self._semaphore = asyncio.Semaphore(self.max_concurrency)

    def start(
        self,
        *,
        project_id: str,
        query: str,
        mode: str,
        runner_factory: RunnerFactory,
        output_dir: str | None = None,
        metadata: dict[str, Any] | None = None,
        steps: list[dict[str, Any]] | None = None,
        source_session_id: str | None = None,
    ) -> TaskHandle:
        task_id = uuid.uuid4().hex[:12]
        handle = TaskHandle(
            task_id=task_id, query=query, project_id=project_id,
            output_dir=str(output_dir) if output_dir else None,
        )
        self.handles[task_id] = handle
        task_metadata = dict(metadata or {})
        try:
            self.store.create_task(
                task_id=task_id, project_id=project_id, query=query, mode=mode,
                output_dir=output_dir, metadata=task_metadata,
                source_session_id=source_session_id,
            )
            self.store.create_steps(task_id, steps or [])
            handle.task = asyncio.create_task(self._run_with_limit(handle, runner_factory))
        except Exception:
            self.handles.pop(task_id, None)
            raise
        return handle

    async def _run_with_limit(self, handle: TaskHandle, runner_factory: RunnerFactory) -> None:
        entered_drive = False
        try:
            async with self._semaphore:
                if handle.cancel_event.is_set():
                    handle.status = "cancelled"
                    await asyncio.to_thread(self._finalize_task_records, handle)
                    await self.publish(
                        handle.task_id,
                        {"type": "done", "status": handle.status, "task_id": handle.task_id},
                    )
                    return
                entered_drive = True
                await self._drive(handle, runner_factory)
        except asyncio.CancelledError:
            if not entered_drive:
                handle.status = "cancelled"
                try:
                    await asyncio.to_thread(self._finalize_task_records, handle)
                except Exception:
                    logger.warning("记录取消状态到 SQLite 失败: %s", handle.task_id, exc_info=True)
                try:
                    await self.publish(
                        handle.task_id,
                        {"type": "done", "status": handle.status, "task_id": handle.task_id},
                    )
                except Exception:
                    logger.warning("推送任务取消结束帧失败: %s", handle.task_id, exc_info=True)
            raise
        finally:
            self.handles.pop(handle.task_id, None)

    def _finalize_task_records(self, handle: TaskHandle) -> str | None:
        """Persist final task status, notification, and terminal step states in one transaction."""
        with self.store.transaction() as conn:
            self.store.update_task(handle.task_id, status=handle.status)
            task_record = self.store.get_task(handle.task_id) or {}
            output_dir = task_record.get("output_dir")
            self.store.create_notification(
                project_id=handle.project_id,
                kind="task_complete" if handle.status == "complete" else "task_failed" if handle.status == "failed" else "task_stopped",
                title="研究任务已完成" if handle.status == "complete" else "研究任务需要关注",
                message=f"{handle.query[:160]} · 状态：{handle.status}",
                object_type="task", object_id=handle.task_id,
            )
            if handle.status == "complete":
                for step in self.store._list_steps_conn(conn, handle.task_id):
                    if step["status"] in {"pending", "running"}:
                        self.store._update_step_conn(conn, handle.task_id, step["id"], status="done")
            elif handle.status in {"failed", "cancelled"}:
                for step in self.store._list_steps_conn(conn, handle.task_id):
                    if step["status"] == "running":
                        self.store._update_step_conn(conn, handle.task_id, step["id"], status=handle.status)
            return str(output_dir) if output_dir else None

    async def _drive(self, handle: TaskHandle, runner_factory: RunnerFactory) -> None:
        handle.status = "running"
        running_persist = asyncio.create_task(
            asyncio.to_thread(self.store.update_task, handle.task_id, status="running")
        )
        try:
            async for frame in runner_factory(handle):
                if not running_persist.done():
                    await running_persist
                if frame.get("type") == "result" and frame.get("status") == "failed":
                    handle.status = "failed"
                    err_msg = str(
                        frame.get("error")
                        or "; ".join(str(x) for x in (frame.get("errors") or []))
                        or ""
                    ).strip()
                    if err_msg:
                        await asyncio.to_thread(self.store.update_task, handle.task_id, error=err_msg)
                # 帧级副作用（step 状态/agent_run/event）合并为一次建连一个事务。
                seq = await asyncio.to_thread(self._persist_frame_full, handle, frame)
                message = {**frame, "seq": seq}
                self._broadcast(handle, message)
            if handle.cancel_event.is_set():
                handle.status = "cancelled"
            elif handle.status != "failed":
                handle.status = "complete"
        except asyncio.CancelledError:
            handle.status = "cancelled"
            raise
        except Exception as exc:
            handle.status = "failed"
            logger.exception("后台任务 %s 执行失败", handle.task_id)
            try:
                await asyncio.to_thread(self.store.update_task, handle.task_id, error=str(exc))
            except Exception:
                logger.warning("记录任务失败状态到 SQLite 失败: %s", handle.task_id, exc_info=True)
            try:
                await self.publish(handle.task_id, {"type": "error", "message": str(exc)})
            except Exception:
                logger.warning("持久化或推送任务错误帧失败: %s", handle.task_id, exc_info=True)
        finally:
            if not running_persist.done():
                try:
                    await running_persist
                except Exception:
                    logger.warning("记录任务运行状态到 SQLite 失败: %s", handle.task_id, exc_info=True)
            # 终态收尾：任何一步失败都不能吞掉下面的 done 帧——前端靠它
            # 结束等待（旧实现里 index_task_artifacts 抛错就会永远挂起）。
            try:
                output_dir = await asyncio.to_thread(self._finalize_task_records, handle)
                if output_dir and handle.status in {"complete", "failed"}:
                    # Turn the filesystem result into reviewable, hash-addressed
                    # artifact rows without moving or copying user files.
                    #
                    # 索引是 rglob+stat+hash 的重 IO：放到工作线程执行，避免
                    # 大产物目录把事件循环（所有会话的流式输出）卡住数秒。
                    try:
                        await asyncio.to_thread(
                            self.store.index_task_artifacts,
                            project_id=handle.project_id,
                            output_dir=output_dir,
                            task_id=handle.task_id,
                        )
                    except Exception:
                        logger.exception(
                            "任务产物索引失败（终态通知仍会发出）: %s",
                            handle.task_id,
                        )
            except Exception:
                logger.exception("任务终态收尾失败: %s", handle.task_id)
            finally:
                try:
                    await self.publish(
                        handle.task_id,
                        {"type": "done", "status": handle.status, "task_id": handle.task_id},
                    )
                except Exception:
                    logger.warning("持久化或推送任务结束帧失败: %s", handle.task_id, exc_info=True)
                finally:
                    # 释放 handle（A+ 阶段 1 / C-1：确定性内存泄漏修复）。
                    #
                    # 位置很关键：必须在**最后一次 publish 之后**。publish 靠
                    # self.handles.get(task_id) 找订阅者，提前摘除会让终端的
                    # done 帧发不出去，前端就永远等不到任务结束。
                    #
                    # 终态之后 handle 已无用途：stop/steer/approve 都会先检查
                    # status not in {"queued","running"} 再返回 False；
                    # subscribe / unsubscribe 对 handle is None 有兜底（从
                    # store 回放事件）。因此摘除不影响任何既有行为，只是不再
                    # 让每个已完成任务都常驻一份（subscribers set + 两个队列
                    # + Task 引用）。
                    self.handles.pop(handle.task_id, None)

    def _broadcast(self, handle: TaskHandle, message: dict[str, Any]) -> None:
        msg_seq = message.get("seq")
        for queue in tuple(handle.subscribers):
            min_seq = handle.subscriber_watermarks.get(queue, 0)
            if isinstance(msg_seq, int) and msg_seq <= min_seq:
                continue
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass  # 控制流：腾位与消费方之间的极窄竞态，直接落入下方 put_nowait
            queue.put_nowait(message)

    async def publish(self, task_id: str, frame: dict[str, Any]) -> None:
        seq = await asyncio.to_thread(self._persist_frame, task_id, frame)
        message = {**frame, "seq": seq}
        handle = self.handles.get(task_id)
        if handle is None:
            return
        self._broadcast(handle, message)

    def _persist_frame(self, task_id: str, frame: dict[str, Any]) -> int:
        """Persist one frame off the event loop; callers retain ordering.

        P2-2：整帧的 step 读取/更新与 event 追加合并为**一次建连、一个事务**
        （旧实现逐操作 _connect()，一帧最多 4-5 次建连）。退出时统一 commit，
        任一环节异常则整体回滚——帧持久化要么完整生效、要么不生效。
        """
        step_id = _step_for_frame(frame)
        with self.store.transaction() as conn:
            if step_id:
                details = frame.get("details")
                explicit_status = details.get("status") if isinstance(details, dict) else None
                known_steps = {step["id"] for step in self.store._list_steps_conn(conn, task_id)}
                if step_id in known_steps and explicit_status in {
                    "resumed", "done", "failed", "cancelled", "skipped"
                }:
                    self.store._update_step_conn(
                        conn, task_id, step_id,
                        status="done" if explicit_status == "resumed" else explicit_status,
                    )
                elif step_id in known_steps:
                    _advance_steps(self.store, conn, task_id, step_id)
                    self.store._update_step_conn(conn, task_id, step_id, status="running")
            return self.store._append_event_conn(conn, task_id, frame)

    def _persist_frame_full(self, handle: TaskHandle, frame: dict[str, Any]) -> int:
        """一帧一次建连/一个事务：step 状态 + agent_run + event。

        ``_persist_frame`` 只处理 step + event（供 publish/测试），本方法是
        _drive 热路径的完整版——把 step 更新、agent_run 更新与 append_event
        合并进同一事务，异常时整体回滚。
        """
        task_id = handle.task_id
        step_id = _step_for_frame(frame)
        with self.store.transaction() as conn:
            if step_id:
                details = frame.get("details")
                explicit_status = (
                    details.get("status") if isinstance(details, dict) else None
                )
                known_steps = {
                    step["id"] for step in self.store._list_steps_conn(conn, task_id)
                }
                if step_id in known_steps and explicit_status in {
                    "resumed", "done", "failed", "cancelled", "skipped",
                }:
                    self.store._update_step_conn(
                        conn, task_id, step_id,
                        status="done" if explicit_status == "resumed" else explicit_status,
                    )
                elif step_id in known_steps:
                    _advance_steps(self.store, conn, task_id, step_id)
                    self.store._update_step_conn(conn, task_id, step_id, status="running")
            ftype = frame.get("type")
            agent_id = frame.get("agent_id")
            if agent_id and ftype == "usage" and isinstance(frame.get("budget"), dict):
                self.store._update_agent_run_conn(
                    conn, task_id, str(agent_id), budget=dict(frame["budget"]),
                )
            elif agent_id and ftype == "agent_status":
                self.store._update_agent_run_conn(
                    conn, task_id, str(agent_id),
                    status=str(frame.get("status") or "pending"),
                    role=str(frame.get("role") or "") or None,
                )
            return self.store._append_event_conn(conn, task_id, frame)

    def subscribe(self, task_id: str, after: int = 0) -> asyncio.Queue | None:
        if self.store.get_task(task_id) is None:
            return None
        queue: asyncio.Queue = asyncio.Queue(maxsize=4096)
        handle = self.handles.get(task_id)
        replayed_max_seq = max(0, int(after))
        for event in self.store.read_events(task_id, after=after):
            if queue.full():
                break
            queue.put_nowait(event)
            ev_seq = event.get("seq")
            if isinstance(ev_seq, int) and ev_seq > replayed_max_seq:
                replayed_max_seq = ev_seq
        if handle is not None:
            handle.subscriber_watermarks[queue] = replayed_max_seq
            handle.subscribers.add(queue)
        return queue

    def unsubscribe(self, task_id: str, queue: asyncio.Queue) -> None:
        handle = self.handles.get(task_id)
        if handle is not None:
            handle.subscribers.discard(queue)
            handle.subscriber_watermarks.pop(queue, None)

    async def _escalate_stop(self, handle: TaskHandle, delay: float) -> None:
        await asyncio.sleep(max(0.05, delay))
        if (
            handle.status == "stopping"
            and handle.task is not None
            and not handle.task.done()
        ):
            handle.task.cancel()

    def stop(self, task_id: str, *, grace_seconds: float = 3.0) -> bool:
        handle = self.handles.get(task_id)
        if handle is None or handle.status not in {"queued", "running"}:
            return False
        handle.status = "stopping"
        handle.cancel_event.set()
        for fut in list(handle.pending_approvals.values()):
            if not fut.done():
                fut.set_result(False)
        handle.pending_approvals.clear()
        handle.approvals.put_nowait(None)
        self.store.update_task(task_id, status="stopping")
        try:
            asyncio.get_running_loop().create_task(
                self._escalate_stop(handle, grace_seconds)
            )
        except RuntimeError:
            pass
        return True

    async def stop_and_wait(self, task_id: str, *, grace_seconds: float = 3.0) -> bool:
        """Request cooperative stop and wait until the underlying task exits."""
        handle = self.handles.get(task_id)
        if handle is None:
            return False
        stopped = self.stop(task_id, grace_seconds=grace_seconds)
        task = handle.task
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(
                    asyncio.shield(task),
                    timeout=max(0.1, float(grace_seconds)) + 1.0,
                )
            except BaseException:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        return stopped

    def steer(self, task_id: str, message: str) -> bool:
        handle = self.handles.get(task_id)
        if handle is None or handle.status not in {"queued", "running"}:
            return False
        handle.steers.put_nowait(message)
        return True

    def approve(
        self,
        task_id: str,
        approved: bool,
        request_id: str | None = None,
        note: str = "",
        *,
        remember: bool = False,
    ) -> bool:
        handle = self.handles.get(task_id)
        if handle is None or handle.status not in {"queued", "running"}:
            return False
        if request_id and request_id in handle.pending_approvals:
            fut = handle.pending_approvals.pop(request_id)
            tool_name = handle.approval_tools_by_id.pop(request_id, "")
            if approved and remember and tool_name:
                handle.session_allowed_tools.add(tool_name)
            if not fut.done():
                fut.set_result(bool(approved))
            self.store.resolve_agent_approval(request_id, handle.project_id, approved=approved, note=note)
            if handle.approval_request_id == request_id:
                handle.approval_request_id = ""
            return True
        if not request_id and len(handle.pending_approvals) == 1:
            only_id, fut = handle.pending_approvals.popitem()
            tool_name = handle.approval_tools_by_id.pop(only_id, "")
            if approved and remember and tool_name:
                handle.session_allowed_tools.add(tool_name)
            if not fut.done():
                fut.set_result(bool(approved))
            self.store.resolve_agent_approval(only_id, handle.project_id, approved=approved, note=note)
            if handle.approval_request_id == only_id:
                handle.approval_request_id = ""
            return True
        if request_id and request_id != handle.approval_request_id:
            return False
        if request_id:
            tool_name = handle.approval_tools_by_id.pop(request_id, "")
            if approved and remember and tool_name:
                handle.session_allowed_tools.add(tool_name)
            self.store.resolve_agent_approval(request_id, handle.project_id, approved=approved, note=note)
        handle.approval_request_id = ""
        handle.approvals.put_nowait(bool(approved))
        return True

    def live_task(self, task_id: str) -> TaskHandle | None:
        return self.handles.get(task_id)

    def has_active_output_dir(self, output_dir: Path | str) -> str | None:
        """Return the task_id of a live task targeting *output_dir*, if any."""
        if not output_dir:
            return None
        target = os.path.normcase(str(Path(output_dir).resolve()))
        for handle in list(self.handles.values()):
            other_dir = getattr(handle, "output_dir", None)
            if not other_dir:
                continue
            if getattr(handle, "status", None) not in {"queued", "running", "stopping"}:
                continue
            task = getattr(handle, "task", None)
            if task is not None and task.done():
                continue
            if os.path.normcase(str(Path(other_dir).resolve())) == target:
                return handle.task_id
        store = getattr(self, "store", None)
        if store is not None and hasattr(store, "_lock") and hasattr(store, "_connect"):
            with store._lock, store._connect() as conn:
                rows = conn.execute(
                    "SELECT id, output_dir FROM tasks "
                    "WHERE status IN ('queued', 'running', 'stopping') "
                    "AND output_dir IS NOT NULL AND output_dir != ''"
                ).fetchall()
            for row in rows:
                task_id = str(row["id"])
                if task_id in self.handles:
                    continue
                other_dir = row["output_dir"]
                if not other_dir:
                    continue
                try:
                    if os.path.normcase(str(Path(other_dir).resolve())) == target:
                        return task_id
                except OSError:
                    continue
        return None

    def _validate_deletable_output_dir(
        self,
        task_id: str,
        raw_output_dir: object,
        *,
        project_id: str,
        workspace: str | Path | None,
    ) -> tuple[Path, Path] | None:
        """Resolve and fence-check a task output directory before deletion.

        Returns ``(resolved_target, ws_root)`` when safe to delete, or ``None``
        when no output directory is configured. Raises ``UnsafeOutputPathError``
        if the path escapes ``<workspace>/outputs`` or
        ``<workspace>/writing_outputs``, and ``ValueError`` if occupied.
        """
        raw_text = str(raw_output_dir or "").strip()
        if not raw_text:
            return None

        ws_raw: str | Path | None = workspace
        if ws_raw is None and project_id:
            project = self.store.get_project(project_id)
            if project and project.get("root"):
                ws_raw = str(project["root"])
        if ws_raw is None:
            raise UnsafeOutputPathError("无法确定任务工作区，拒绝删除输出目录")

        ws_root = Path(ws_raw).resolve()
        cand = Path(raw_text)
        if not cand.is_absolute():
            cand = ws_root / cand

        if _is_link_or_junction(cand):
            raise UnsafeOutputPathError("输出目录为符号链接或挂载点，拒绝删除")

        allowed_roots = (
            (ws_root / "outputs").resolve(),
            (ws_root / "writing_outputs").resolve(),
        )
        resolved_target: Path | None = None
        for allowed in allowed_roots:
            try:
                resolved = safe_resolve(cand, allowed)
            except (ValueError, OSError):
                continue
            if resolved == allowed or resolved == ws_root:
                continue
            resolved_target = resolved
            break

        if resolved_target is None:
            raise UnsafeOutputPathError(
                "输出目录越界或不在工作区 outputs/writing_outputs 子目录内，拒绝删除"
            )

        occupant = self.has_active_output_dir(resolved_target)
        if occupant and occupant != task_id:
            raise ValueError("该输出目录正被其他活跃任务占用，无法删除")

        return resolved_target, ws_root

    def delete_task(
        self,
        task_id: str,
        *,
        delete_output: bool = False,
        workspace: str | Path | None = None,
    ) -> dict[str, Any] | None:
        """Delete a non-active task from memory, PlatformStore, and optionally disk."""
        handle = self.handles.get(task_id)
        if handle is not None:
            task_obj = getattr(handle, "task", None)
            if str(getattr(handle, "status", "")).lower() in _ACTIVE_TASK_STATUSES or (
                task_obj is not None and not task_obj.done()
            ):
                raise ValueError("任务正在运行中，请先停止后再删除")

        task_record = self.store.get_task(task_id)
        if task_record is None:
            self.handles.pop(task_id, None)
            return None

        if str(task_record.get("status") or "").lower() in _ACTIVE_TASK_STATUSES:
            raise ValueError("任务正在运行中，请先停止后再删除")

        target_info: tuple[Path, Path] | None = None
        if delete_output:
            target_info = self._validate_deletable_output_dir(
                task_id,
                task_record.get("output_dir"),
                project_id=str(task_record.get("project_id") or ""),
                workspace=workspace,
            )

        output_deleted = False
        if target_info is not None:
            resolved_target, ws_root = target_info
            if resolved_target.exists():
                if not resolved_target.is_dir():
                    raise UnsafeOutputPathError("输出目录路径不是目录，拒绝删除")
                shutil.rmtree(resolved_target, ignore_errors=False)
                output_deleted = True
            try:
                rel_prefix = resolved_target.relative_to(ws_root).as_posix()
            except ValueError:
                rel_prefix = ""
            if rel_prefix and task_record.get("project_id"):
                self.store.purge_artifacts_under_prefix(
                    str(task_record["project_id"]), rel_prefix,
                )

        popped = self.handles.pop(task_id, None)
        if popped is not None:
            popped.subscribers.clear()
            popped.subscriber_watermarks.clear()
            popped.pending_approvals.clear()

        deleted = self.store.delete_task(task_id)
        if deleted is None:
            return None

        return {
            "ok": True,
            "task_id": task_id,
            "output_deleted": output_deleted,
            "task": deleted,
        }
