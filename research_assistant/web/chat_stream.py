"""WebSocket chat session connection, streaming outbox pump, and turn lifecycle.

从 ``research_assistant/web/chat.py`` 拆分（Phase 5 模块化）。
所有可被单测 monkeypatch 的符号均经 ``_chat_override`` 动态读取 ``web.chat``，
保持 100% 向后兼容。
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import time
import traceback
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import WebSocket

from ..agent import RunConfig, run_agent
from ..api import usage_ticks
from ..config import build_llm_client, resolve_model
from ..kernel.approval import QueueApprover, ToolApprovalRequest
from ..kernel.events import HookBus
from ..kernel.memory import extract_memory_candidates
from ..kernel.tracing import maybe_attach_tracing
from ..tools.memory_tools import memory_prompt_section
from ..tools.permissions import CANONICAL_PERMISSION_MODES, policy_from_env
from ..tools.registry import ToolRegistry
from .chat_mentions import (
    _chat_override,
    _format_pending_context_entry,
    _is_safe_skill_name,
    _parse_rerun_slash,
    _resolve_mention_context,
    trigger_session_stage_rerun,
)
from .chat_protocol import (
    COMMAND_HELP_TEXT,
    MAX_STEER_LENGTH,
    MAX_USER_LENGTH,
    OUTBOX_MAXSIZE,
    PREVIEW_LIMIT,
    _apply_budget_override,
    _attachment_text_block,
    _budget_limits_summary,
    _content_for_llm,
    _image_parts_from_entry,
    _is_network_error,
    _jsonable_arguments,
    _planner_instructions,
    _PlannerTools,
    _prepare_attachments,
    _split_slash,
    bounded_put,
    extract_artifact_paths,
)
from .chat_state import (
    _ACTIVE,
    _LIVE,
    _SESSIONS,
    _SINKS,
    _outputs_root,
    _read_history,
    _TurnHandle,
    _write_history,
)

LOG = logging.getLogger("ra.web.chat")

PLAN_DECISION_TIMEOUT_S = 600.0
_WS_HEARTBEAT_INTERVAL_S = 25.0
_NETWORK_HINT = (
    "——无法连接模型端点。请检查：① Base URL 是否正确（设置页「测试连接」可验证）；"
    "② 本机网络能否直连该端点——境内服务请确认代理已关闭，"
    "境外服务需网络可达或设置 HTTPS_PROXY 环境变量后重启应用。"
)

_ORIG_RUN_AGENT = run_agent
_ORIG_BUILD_LLM_CLIENT = build_llm_client
_ORIG_WRITE_HISTORY = _write_history
_ORIG_RESOLVE_MENTION_CONTEXT = _resolve_mention_context
_ORIG_FORMAT_PENDING_CONTEXT = _format_pending_context_entry
_ORIG_TRIGGER_RERUN = trigger_session_stage_rerun


def _make_outbox() -> asyncio.Queue[Any]:
    maxsize = int(_chat_override("OUTBOX_MAXSIZE", OUTBOX_MAXSIZE))
    return asyncio.Queue(maxsize=maxsize)


@dataclass
class _ChatSessionConn:
    """Encapsulates one /ws/chat connection, outbox pump, and turn lifecycle."""

    websocket: WebSocket
    outbox: asyncio.Queue = field(default_factory=_make_outbox)
    outbox_dropped: list[int] = field(default_factory=lambda: [0])
    resync_gap: dict[str, Any] = field(
        default_factory=lambda: {"pending": False, "dropped": 0, "last_seq": 0}
    )
    cwd: Path = field(default_factory=Path.cwd)
    ws_key: str = ""
    sid: str = ""
    run_dir: Path = field(default_factory=Path.cwd)
    outputs_abs: Path = field(default_factory=Path.cwd)
    store: Any = None
    rt: dict[str, Any] = field(default_factory=dict)
    budget: Any = None
    tools: ToolRegistry | None = None
    memory_store: Any = None
    platform_store: Any = None
    project_id: str | None = None
    system_instructions: str = ""
    sink_fn: Any = None
    watching: list[_TurnHandle] = field(default_factory=list)
    tools_tasks: set[asyncio.Task[Any]] = field(default_factory=set)
    card_seq: Any = field(default_factory=lambda: itertools.count(1))
    ws_closed: bool = False
    tools_closed: bool = False
    pump_task: asyncio.Task[None] | None = None
    heartbeat_task: asyncio.Task[None] | None = None
    pump_failed: asyncio.Event = field(default_factory=asyncio.Event)
    pump_error: BaseException | None = None
    _main_task: asyncio.Task[Any] | None = field(default=None, repr=False)

    def make_sink(self) -> Any:
        conn = self
        try:
            cur = asyncio.current_task()
        except RuntimeError:
            cur = None
        if cur is not None and getattr(cur.get_coro(), "__name__", "") == "ws_chat":
            self._main_task = cur

        def _post(frame: dict) -> None:
            conn.post(frame)

        _post.__self__ = self.outbox  # type: ignore[attr-defined]
        self.sink_fn = _post
        return _post

    def post(self, frame: dict) -> None:
        """Non-blocking enqueue into bounded outbox; drops oldest on backpressure."""
        evicted_seq: int | None = None
        if self.outbox.full():
            raw_queue = getattr(self.outbox, "_queue", None)
            if raw_queue:
                oldest = raw_queue[0]
                if isinstance(oldest, dict) and oldest.get("seq") is not None:
                    try:
                        evicted_seq = int(oldest["seq"])
                    except (TypeError, ValueError):
                        evicted_seq = None
        if bounded_put(self.outbox, frame):
            self.outbox_dropped[0] += 1
            if evicted_seq is not None:
                self.resync_gap["pending"] = True
                self.resync_gap["dropped"] += 1
                if evicted_seq > self.resync_gap["last_seq"]:
                    self.resync_gap["last_seq"] = evicted_seq
            if self.outbox_dropped[0] == 1 or self.outbox_dropped[0] % 500 == 0:
                LOG.warning(
                    "出站信箱已满，丢弃最旧帧 sid=%s 累计丢弃=%d",
                    self.sid, self.outbox_dropped[0],
                )

    async def send(self, frame: dict) -> None:
        if frame.get("type") == "connected" and "status" not in frame and self.sid:
            active = _ACTIVE.get_scoped(self.ws_key, self.sid)
            if active is not None and not (active.task is not None and active.task.done()):
                frame = {**frame, "status": active.status or "running"}
        self.post(frame)

    async def emit(self, handle: _TurnHandle, frame: dict) -> None:
        stamped = handle.next_seq(frame)
        sink = _SINKS.get_scoped(self.ws_key, self.sid)
        if sink is not None:
            sink(stamped)

    async def pump(self) -> None:
        while True:
            frame = await self.outbox.get()
            try:
                if self.resync_gap["pending"]:
                    gap_notice = {
                        "type": "resync_gap",
                        "resync_required": True,
                        "dropped": self.resync_gap["dropped"],
                        "last_dropped_seq": self.resync_gap["last_seq"],
                    }
                    self.resync_gap["pending"] = False
                    self.resync_gap["dropped"] = 0
                    await self.websocket.send_json(gap_notice)
                await self.websocket.send_json(frame)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.ws_closed = True
                self.pump_error = exc
                self.pump_failed.set()
                LOG.warning(
                    "WS 出站泵发送失败，主动关闭连接 sid=%s: %s",
                    self.sid,
                    str(exc)[:200],
                )
                if self.sid and _LIVE.get_scoped(self.ws_key, self.sid) is self.websocket:
                    _LIVE.pop_scoped(self.ws_key, self.sid, None)
                if self.sink_fn is not None and _SINKS.get_scoped(self.ws_key, self.sid) is self.sink_fn:
                    _SINKS.pop_scoped(self.ws_key, self.sid, None)
                if self.heartbeat_task is not None and not self.heartbeat_task.done():
                    self.heartbeat_task.cancel()
                close_ok = False
                try:
                    await asyncio.wait_for(
                        self.websocket.close(code=1011, reason="outbound send failed"),
                        timeout=2.0,
                    )
                    close_ok = True
                except Exception:
                    pass
                main_task = self._main_task
                if (
                    main_task is not None
                    and not main_task.done()
                    and main_task is not asyncio.current_task()
                ):
                    if not close_ok:
                        main_task.cancel()
                    else:
                        def _wake_main_loop(t: asyncio.Task[Any] = main_task) -> None:
                            if not t.done():
                                t.cancel()

                        asyncio.get_running_loop().call_later(0.25, _wake_main_loop)
                break

    async def heartbeat(self) -> None:
        while not self.ws_closed and self.pump_task is not None and not self.pump_task.done():
            interval = float(_chat_override("_WS_HEARTBEAT_INTERVAL_S", _WS_HEARTBEAT_INTERVAL_S))
            if interval <= 0:
                return
            await asyncio.sleep(interval)
            if self.ws_closed or (self.pump_task is not None and self.pump_task.done()):
                break
            self.post({"type": "heartbeat"})

    async def drain(self) -> None:
        for _ in range(200):
            if self.outbox.empty():
                return
            await asyncio.sleep(0)

    def observe(self, handle: _TurnHandle) -> None:
        if handle.orphan_task is not None:
            handle.orphan_task.cancel()
            handle.orphan_task = None
        handle.observers += 1
        if handle not in self.watching:
            self.watching.append(handle)

    def release(self, handle: _TurnHandle) -> None:
        if handle not in self.watching:
            return
        self.watching.remove(handle)
        handle.observers = max(0, handle.observers - 1)
        if (
            handle.observers == 0
            and _ACTIVE.get_scoped(self.ws_key, self.sid) is handle
            and handle.orphan_task is None
            and not handle.task.done()
        ):
            from . import chat as chat_mod

            handle.orphan_task = asyncio.get_running_loop().create_task(
                chat_mod._orphan_reap(self.sid, handle, ws_key=self.ws_key)
            )

    async def close_tools_if_idle(self) -> None:
        if self.tools_closed or not self.ws_closed or self.tools is None:
            return
        if any(not t.done() for t in self.tools_tasks):
            return
        self.tools_closed = True
        await self.tools.close()

    async def _on_text(self, handle: _TurnHandle, delta: str) -> None:
        if delta:
            handle.partial_text += delta
            await self.emit(handle, {"type": "text", "delta": delta})

    async def _on_thought(self, handle: _TurnHandle, delta: str) -> None:
        if delta:
            await self.emit(handle, {"type": "text", "delta": delta, "channel": "thought"})

    async def _on_plan_text(self, handle: _TurnHandle, delta: str) -> None:
        if delta:
            handle.plan_text += delta
            await self.emit(handle, {"type": "text", "delta": delta, "channel": "plan"})

    async def _build_turn_context(
        self, text: str, user_entry: dict[str, Any], messages: list[dict],
    ) -> tuple[str, str, list[dict]]:
        model_now = self.rt.get("model_override") or resolve_model(None)
        self.budget.set_model(model_now)
        mem_section = await asyncio.to_thread(memory_prompt_section, self.memory_store)
        system_now = self.system_instructions + mem_section
        project_instructions = ""
        try:
            live_project = getattr(self.websocket.app.state, "project", None) or {}
            if self.platform_store is not None and str(live_project.get("id") or ""):
                refresh = getattr(self.platform_store, "ensure_project", None)
                if refresh is not None:
                    live_project = await asyncio.to_thread(refresh, self.cwd) or live_project
            project_instructions = str((live_project or {}).get("instructions") or "").strip()
        except Exception:  # noqa: BLE001
            project_instructions = ""
        if project_instructions:
            system_now += "\n\n## 项目长期指令（用户设定，必须遵守）\n" + project_instructions
        pending_ctx = self.rt.pop("pending_context", [])
        if pending_ctx:
            fmt_pending = _chat_override(
                "_format_pending_context_entry",
                _format_pending_context_entry,
                _ORIG_FORMAT_PENDING_CONTEXT,
            )
            lines = "\n".join(
                fmt_pending(kind, value, self.cwd)
                for kind, value in pending_ctx
            )
            system_now += f"\n\n## 本回合 slash 命令追加上下文\n{lines}"
        app_state = getattr(getattr(self.websocket, "app", None), "state", None)
        source_store = getattr(app_state, "source_store", None) if app_state is not None else None
        resolve_mentions = _chat_override(
            "_resolve_mention_context",
            _resolve_mention_context,
            _ORIG_RESOLVE_MENTION_CONTEXT,
        )
        mention_ctx = await asyncio.to_thread(
            resolve_mentions,
            text,
            cwd=self.cwd,
            source_store=source_store,
            platform_store=self.platform_store,
            project_id=self.project_id,
        )
        if mention_ctx:
            system_now += mention_ctx
        uploads_root = _outputs_root(self.cwd) / self.sid / "uploads"
        history_prefix = [
            _content_for_llm(m, fence_root=uploads_root) for m in messages[:-1]
        ]
        current_images = _image_parts_from_entry(user_entry, fence_root=uploads_root)
        if current_images:
            history_prefix.append({"role": "user", "content": current_images})
        return model_now, system_now, history_prefix

    async def _wait_plan_decision(self, active: _TurnHandle) -> str:
        recv = asyncio.ensure_future(active.plans.get())
        stop_wait = asyncio.ensure_future(active.cancel_event.wait())
        timeout_s = float(_chat_override("PLAN_DECISION_TIMEOUT_S", PLAN_DECISION_TIMEOUT_S))
        done, pending_set = await asyncio.wait(
            {recv, stop_wait},
            timeout=timeout_s,
            return_when=asyncio.FIRST_COMPLETED,
        )
        for t in pending_set:
            t.cancel()
        if recv in done:
            return str(recv.result())
        return "cancel" if stop_wait in done else "timeout"

    async def _run_plan_gate(
        self,
        handle: _TurnHandle,
        query: str,
        *,
        model_now: str,
        system_now: str,
        history_prefix: list[dict],
        messages: list[dict],
    ) -> tuple[bool, str]:
        plan_text = ""
        assert self.tools is not None
        build_client = _chat_override("build_llm_client", build_llm_client, _ORIG_BUILD_LLM_CLIENT)
        run_agent_fn = _chat_override("run_agent", run_agent, _ORIG_RUN_AGENT)
        write_history_fn = _chat_override("_write_history", _write_history, _ORIG_WRITE_HISTORY)
        llm_client = build_client(model=model_now)
        plan_hooks = HookBus()
        plan_tracer = maybe_attach_tracing(plan_hooks)
        try:
            result = await run_agent_fn(
                prompt=query,
                system_prompt=_planner_instructions(system_now),
                llm_client=llm_client,
                tools=_PlannerTools(),
                config=RunConfig(
                    auto_continue=False,
                    budget=self.budget,
                    cancel_event=handle.cancel_event,
                    session_log=self.store,
                    initial_messages=history_prefix,
                    hooks=plan_hooks,
                ),
                on_text=lambda delta: self._on_plan_text(handle, delta),
            )
            plan_text = (
                (getattr(result, "text_output", "") or "") or handle.plan_text
            ).strip()
        finally:
            if plan_tracer is not None:
                plan_tracer.close()
            try:
                await llm_client.close()
            except Exception:
                pass
        plan_id = uuid.uuid4().hex
        handle.ask_state["plan"] = plan_id
        await self.emit(handle, {"type": "plan_proposal", "id": plan_id, "plan": plan_text})
        decision = await self._wait_plan_decision(handle)
        handle.ask_state["plan"] = ""
        await asyncio.to_thread(
            self.store.log_event, "plan_decision",
            {"decision": decision, "chars": len(plan_text)},
        )
        if decision != "approve":
            note = "\n\n——计划未获批准（或确认超时），本轮不执行。"
            handle.partial_text += note
            await self.emit(handle, {"type": "text", "delta": note})
            plan_text = (plan_text + note).strip()
        if plan_text:
            messages.append({"role": "assistant", "content": plan_text})
            await asyncio.to_thread(write_history_fn, self.run_dir, messages)
            if decision == "approve":
                def _write_plan_md() -> None:
                    plan_file = self.outputs_abs / "sources" / "chat_plan.md"
                    plan_file.parent.mkdir(parents=True, exist_ok=True)
                    plan_file.write_text(plan_text, encoding="utf-8")

                try:
                    await asyncio.to_thread(_write_plan_md)
                except OSError:
                    pass
        return decision == "approve", plan_text

    async def _invoke_agent(
        self,
        handle: _TurnHandle,
        user_prompt: str,
        *,
        model_now: str,
        system_now: str,
        history_prefix: list[dict],
        pending_cards: deque[str],
    ) -> Any:
        async def _on_tool_start(tool: str, args: dict) -> None:
            cid = f"c{next(self.card_seq)}"
            pending_cards.append(cid)
            await self.emit(handle, {
                "type": "tool_card", "id": cid, "tool": tool,
                "arguments": _jsonable_arguments(args),
                "status": "running", "result_preview": "", "files": [],
            })

        async def _on_tool_use(tool: str, args: dict, result: object) -> None:
            text_out = result if isinstance(result, str) else str(result)
            cid = pending_cards.popleft() if pending_cards else f"c{next(self.card_seq)}"
            status = "error" if text_out.startswith(("Error", "[DENIED")) else "done"
            await self.emit(handle, {
                "type": "tool_card", "id": cid, "tool": tool,
                "arguments": _jsonable_arguments(args),
                "status": status, "result_preview": text_out[:PREVIEW_LIMIT],
                "files": extract_artifact_paths(tool, args, text_out),
            })

        assert self.tools is not None
        build_client = _chat_override("build_llm_client", build_llm_client, _ORIG_BUILD_LLM_CLIENT)
        run_agent_fn = _chat_override("run_agent", run_agent, _ORIG_RUN_AGENT)
        llm_client = build_client(model=model_now)
        run_hooks = HookBus()
        tracer = maybe_attach_tracing(run_hooks)
        try:
            return await run_agent_fn(
                prompt=user_prompt,
                system_prompt=system_now,
                llm_client=llm_client,
                tools=self.tools,
                config=RunConfig(
                    auto_continue=False,
                    budget=self.budget,
                    cancel_event=handle.cancel_event,
                    approver=handle.approver,
                    permission_policy=policy_from_env(
                        mode_override=self.rt.get("permission_mode"),
                        work_dir=self.cwd,
                        session_allowed_tools=self.rt.setdefault("allowed_tools", set()),
                    ),
                    session_log=self.store,
                    initial_messages=history_prefix,
                    hooks=run_hooks,
                ),
                on_text=lambda delta: self._on_text(handle, delta),
                on_thought=lambda delta: self._on_thought(handle, delta),
                on_tool_start=_on_tool_start,
                on_tool_use=_on_tool_use,
                steer_queue=handle.steers,
            )
        finally:
            if tracer is not None:
                tracer.close()
            try:
                await llm_client.close()
            except Exception:
                pass

    async def _persist_turn_usage(
        self, *, model_now: str, elapsed_seconds: float, turns_used: int,
    ) -> None:
        if self.platform_store is None or not self.project_id:
            return
        record_fn = getattr(self.platform_store, "record_chat_usage", None)
        if record_fn is None:
            return
        try:
            snap = self.budget.snapshot()
            prev = getattr(self.budget, "_last_persisted_snap", None) or {}
            delta_cost = max(0.0, float(snap.get("cost_usd") or 0.0) - float(prev.get("cost_usd") or 0.0))
            delta_tokens = max(0, int(snap.get("total_tokens") or 0) - int(prev.get("total_tokens") or 0))
            new_snap = {
                "cost_usd": float(snap.get("cost_usd") or 0.0),
                "total_tokens": int(snap.get("total_tokens") or 0),
            }
            await asyncio.to_thread(
                record_fn,
                project_id=str(self.project_id),
                session_id=self.sid,
                cost_usd=delta_cost,
                total_tokens=delta_tokens,
                turns=max(1, turns_used),
                elapsed_seconds=elapsed_seconds,
                model=model_now,
            )
            self.budget._last_persisted_snap = new_snap
        except Exception:  # noqa: BLE001 - 遥测写库失败绝不阻断对话收尾
            LOG.warning("记录对话用量失败 sid=%s", self.sid, exc_info=True)

    async def _finalize_turn(
        self,
        handle: _TurnHandle,
        *,
        text: str,
        messages: list[dict],
        agent_result: Any,
        failure: BaseException | None,
        plan_denied: bool,
        turn_t0: float,
        model_now: str,
    ) -> None:
        write_history_fn = _chat_override("_write_history", _write_history, _ORIG_WRITE_HISTORY)
        if plan_denied:
            if failure is None:
                failure = asyncio.CancelledError()
            reply, stop_reason = "", "cancelled"
        elif failure is None:
            reply = ((getattr(agent_result, "text_output", "") or "") or handle.partial_text).strip()
            stop_reason = str(getattr(agent_result, "stop_reason", "") or "")
        elif isinstance(failure, asyncio.CancelledError):
            reply, stop_reason = handle.partial_text.strip(), "cancelled"
        else:
            reply, stop_reason = handle.partial_text.strip(), "error"
        turns_used = int(getattr(agent_result, "turns", 0) or 0)
        if stop_reason in {"max_turns", "budget_exceeded"} and not reply:
            reply = (
                f"已达到单轮工具调用上限（{turns_used} 轮）或预算限制，本轮执行已自动停止。"
                "已生成的中间产物保存在产物目录中，你可以继续发送指令让我基于已有文件直接汇总结论。"
            )
            await self.emit(handle, {"type": "text", "delta": reply})
        elif stop_reason == "loop_detected" and not reply:
            reply = (
                f"检测到工具调用陷入重复循环（共执行 {turns_used} 轮），系统已自动中止重复执行。"
                "已检索保存的文献与中间产物保留在产物目录中，你可以直接发送「基于已有 sources 文件汇总并输出综述对比与写作计划」继续完成后续整理。"
            )
            await self.emit(handle, {"type": "text", "delta": reply})
        cancelled = stop_reason == "cancelled" or isinstance(failure, asyncio.CancelledError)
        errored = (failure is not None and not isinstance(failure, asyncio.CancelledError)) or stop_reason == "error"
        status = "cancelled" if cancelled else ("failed" if errored else "complete")
        partial_flag = bool(reply) and (
            cancelled or errored or stop_reason in {"max_turns", "budget_exceeded", "loop_detected"}
        )
        if reply:
            done_entry: dict[str, Any] = {"role": "assistant", "content": reply}
            if partial_flag:
                done_entry["partial"] = True
            messages.append(done_entry)
            await asyncio.to_thread(write_history_fn, self.run_dir, messages)
        elapsed = time.monotonic() - turn_t0
        LOG.info("回合结束 sid=%s 状态=%s 用时=%.1fs 字数=%d", self.sid, status, elapsed, len(reply))
        await asyncio.to_thread(self.store.finish, status, self.budget.snapshot())
        await self._persist_turn_usage(model_now=model_now, elapsed_seconds=elapsed, turns_used=turns_used)

        if status == "complete":
            candidates = extract_memory_candidates(text, reply)
            if candidates:
                pending = self.rt.setdefault("memory_candidates", {})
                for candidate in candidates:
                    pending[candidate["id"]] = candidate
                await self.emit(handle, {"type": "memory_candidates", "candidates": candidates})
        if errored and failure is not None:
            message = str(failure) + (_NETWORK_HINT if _is_network_error(failure) else "")
            LOG.warning("回合失败 sid=%s 用时=%.1fs：%s", self.sid, elapsed, str(failure)[:300])
            await self.emit(handle, {
                "type": "error", "message": message,
                "traceback": "".join(traceback.format_exception(failure))[-4000:],
            })
        await self.emit(handle, {
            "type": "result", "stop_reason": stop_reason, "turns": turns_used,
        })
        handle.status = status

    async def _run_turn_main(
        self,
        handle: _TurnHandle,
        *,
        text: str,
        attachments: list[dict],
        plan_query: str | None,
        turn_t0: float,
    ) -> None:
        write_history_fn = _chat_override("_write_history", _write_history, _ORIG_WRITE_HISTORY)

        def _init_turn_files() -> list[dict]:
            msgs = _read_history(self.run_dir)
            entry: dict[str, Any] = {"role": "user", "content": text}
            if attachments:
                entry["attachments"] = attachments
            msgs.append(entry)
            write_history_fn(self.run_dir, msgs)
            self.store.save()
            self.store.log_event("turn_start", {"chars": len(text)})
            return msgs

        messages = await asyncio.to_thread(_init_turn_files)
        user_entry = messages[-1]
        model_now, system_now, history_prefix = await self._build_turn_context(
            text, user_entry, messages,
        )
        LOG.info(
            "回合开始 sid=%s 字数=%d 模型=%s%s",
            self.sid, len(text), model_now, " [plan]" if plan_query is not None else "",
        )
        pending_cards: deque[str] = deque()
        agent_result: Any = None
        failure: BaseException | None = None
        plan_text = ""
        plan_denied = False

        async def _feeder(agent_task: asyncio.Task[Any]) -> None:
            async for frame in usage_ticks(agent_task, self.budget):
                await self.emit(handle, frame)

        try:
            att_block = _attachment_text_block(attachments)
            if plan_query is not None:
                approved, plan_text = await self._run_plan_gate(
                    handle, f"{plan_query}{att_block}",
                    model_now=model_now, system_now=system_now,
                    history_prefix=history_prefix, messages=messages,
                )
                if not approved:
                    plan_denied = True
                else:
                    handle.partial_text = ""
            if not plan_denied:
                model_prompt = f"{text}{att_block}"
                if plan_query is not None and plan_text:
                    model_prompt = (
                        f"{text}{att_block}\n\n[已确认的执行计划]\n{plan_text}\n\n"
                        "请严格按上述计划执行，完成后汇报结果与产物路径。"
                    )
                agent_task = asyncio.ensure_future(
                    self._invoke_agent(
                        handle, model_prompt,
                        model_now=model_now, system_now=system_now,
                        history_prefix=history_prefix, pending_cards=pending_cards,
                    )
                )
                handle.feeder = asyncio.ensure_future(_feeder(agent_task))
                agent_result = await agent_task
        except asyncio.CancelledError:
            failure = asyncio.CancelledError()
        except Exception as exc:
            failure = exc
        finally:
            if handle.feeder is not None and not handle.feeder.done():
                done, _ = await asyncio.wait({handle.feeder}, timeout=0.5)
                if not done:
                    handle.feeder.cancel()
                    try:
                        await handle.feeder
                    except BaseException:
                        pass
            handle.feeder = None

        await self._finalize_turn(
            handle, text=text, messages=messages, agent_result=agent_result,
            failure=failure, plan_denied=plan_denied, turn_t0=turn_t0, model_now=model_now,
        )

    async def start_turn(
        self, text: str, attachments: list[dict], plan_query: str | None = None,
    ) -> None:
        from . import chat as chat_mod

        turn_t0 = time.monotonic()
        if chat_mod._has_active_turn(self.sid, cwd=self.cwd):
            LOG.warning("拒绝并发回合：sid=%s 已有活动回合", self.sid)
            return
        handle = _TurnHandle(cancel_event=asyncio.Event(), budget=self.budget)
        prev_handle = self.rt.get("last")
        if prev_handle is not None:
            handle.seq = prev_handle.seq

        def _push_approval(req: ToolApprovalRequest) -> None:
            ask_id = req.request_id or uuid.uuid4().hex
            handle.ask_state["current"] = ask_id
            if req.tool_name:
                handle.approval_tools_by_id[ask_id] = req.tool_name
            asyncio.get_running_loop().create_task(
                self.emit(handle, {
                    "type": "approval_request", "id": ask_id,
                    "tool": req.tool_name, "summary": req.summary(),
                    "agent_id": req.agent_id, "role": req.agent_role,
                })
            )

        handle.approver = QueueApprover(
            handle.approvals,
            timeout=120.0,
            on_request=_push_approval,
            waiters=handle.approval_waiters,
            on_settle=lambda rid: (
                handle.ask_state.__setitem__("current", "")
                if handle.ask_state.get("current") == rid
                else None
            ),
        )

        async def _turn_main_wrapped() -> None:
            try:
                await self._run_turn_main(
                    handle, text=text, attachments=attachments,
                    plan_query=plan_query, turn_t0=turn_t0,
                )
            finally:
                if _ACTIVE.get_scoped(self.ws_key, self.sid) is handle:
                    _ACTIVE.pop_scoped(self.ws_key, self.sid, None)
                tasks_reg = getattr(self.websocket.app.state, "active_tasks", None)
                if isinstance(tasks_reg, dict):
                    reg = tasks_reg.get(f"chat:{self.sid}")
                    if isinstance(reg, dict) and reg.get("task") is handle.task:
                        tasks_reg.pop(f"chat:{self.sid}", None)
                cur = asyncio.current_task()
                if cur is not None:
                    self.tools_tasks.discard(cur)
                await self.close_tools_if_idle()

        handle.task = asyncio.ensure_future(_turn_main_wrapped())
        self.tools_tasks.add(handle.task)
        _ACTIVE.set_scoped(self.ws_key, self.sid, handle)
        self.rt["last"] = handle
        tasks_reg = getattr(self.websocket.app.state, "active_tasks", None)
        if isinstance(tasks_reg, dict):
            tasks_reg[f"chat:{self.sid}"] = {
                "status": "running", "query": text[:100],
                "cancel_event": handle.cancel_event,
                "approvals": handle.approvals, "steers": handle.steers,
                "task": handle.task,
            }
        self.observe(handle)

    async def handle_attach(self, msg: dict) -> None:
        try:
            after = max(0, int(msg.get("after") or 0))
        except (TypeError, ValueError):
            after = 0
        target = (
            _ACTIVE.get_scoped(self.ws_key, self.sid)
            or (_SESSIONS.get_scoped(self.ws_key, self.sid) or {}).get("last")
        )
        if target is None:
            await self.send({"type": "replay_empty"})
            return
        already = target in self.watching
        if not already:
            self.observe(target)
        first_seq = (
            int(target.frames[0].get("seq", 0)) if target.frames else target.seq + 1
        )
        self.post({
            "type": "replay_begin", "last_seq": target.seq,
            "first_seq": first_seq, "status": target.status,
        })
        for frame in list(target.frames):
            if frame.get("seq", 0) > after:
                self.post(frame)
        self.post({
            "type": "replay_end", "status": target.status, "last_seq": target.seq,
        })
        if already:
            LOG.debug("重复 attach 同一回合 sid=%s after=%d", self.sid, after)

    async def handle_command(self, name: str, rest: str, raw: str) -> None:
        if name == "help":
            await self.send({"type": "command", "command": "help", "message": COMMAND_HELP_TEXT, "raw": raw})
        elif name == "budget":
            error = _apply_budget_override(self.budget, rest)
            if error:
                await self.send({"type": "error", "message": error})
            else:
                await self.send({
                    "type": "command", "command": "budget",
                    "message": _budget_limits_summary(self.budget), "raw": raw,
                })
        elif name == "model":
            parts = rest.split()
            if not parts:
                await self.send({"type": "error", "message": "用法：/model <模型名>"})
            else:
                value = parts[0]
                self.rt["model_override"] = value
                self.budget.set_model(value)
                await self.send({
                    "type": "command", "command": "model",
                    "message": f"本会话后续回合将使用模型 {value}。", "raw": raw,
                })
        elif name in ("role", "skill"):
            parts = rest.split()
            if not parts:
                await self.send({"type": "error", "message": f"用法：/{name} <名称>（下一回合生效）"})
            elif name == "skill" and not _is_safe_skill_name(parts[0]):
                await self.send({
                    "type": "error",
                    "message": "无效技能名称：仅允许单个安全目录名（禁止包含 /、\\ 或 ..）。",
                })
            else:
                self.rt.setdefault("pending_context", []).append((name, parts[0]))
                await self.send({
                    "type": "command", "command": name,
                    "message": f"/{name} {parts[0]} 将在下一回合注入系统上下文。", "raw": raw,
                })
        elif name == "rerun":
            rerun_fn = _chat_override(
                "trigger_session_stage_rerun", trigger_session_stage_rerun, _ORIG_TRIGGER_RERUN,
            )
            try:
                stage, targets, instructions = _parse_rerun_slash(rest)
                outcome = await rerun_fn(
                    self.websocket.app.state, self.cwd, self.sid,
                    start_from_stage=stage, rerun_targets=targets, stage_instructions=instructions,
                )
            except (ValueError, LookupError, RuntimeError) as exc:
                await self.send({"type": "error", "message": str(exc)})
            else:
                ref = outcome.get("task_id") or outcome.get("job_id") or ""
                await self.send({
                    "type": "command", "command": "rerun",
                    "message": f"已触发从阶段 {stage} 重跑（{ref}）。", "raw": raw, **outcome,
                })
        else:
            await self.send({
                "type": "error",
                "message": f"未知命令: /{name}（输入 /help 查看可用命令）",
            })

    async def dispatch(self, msg: dict) -> None:
        from . import chat as chat_mod

        action = msg.get("action")
        handle = _ACTIVE.get_scoped(self.ws_key, self.sid)
        if action == "approval":
            if handle is None:
                return
            ask_id = str(msg.get("id") or "")
            if not ask_id:
                return
            was_current = ask_id == handle.ask_state.get("current")
            if was_current:
                handle.ask_state["current"] = ""
            approved = bool(msg.get("approved"))
            remember = bool(msg.get("remember"))
            tool_name = handle.approval_tools_by_id.pop(ask_id, "")
            if approved and remember and tool_name:
                self.rt.setdefault("allowed_tools", set()).add(tool_name)
            waiter = handle.approval_waiters.pop(ask_id, None)
            if waiter is not None and not waiter.done():
                waiter.set_result(approved)
            elif waiter is None and was_current:
                handle.approvals.put_nowait(str(approved).lower())
        elif action == "set_permission_mode":
            pm = str(msg.get("permission_mode") or "").strip().lower()
            if pm in CANONICAL_PERMISSION_MODES:
                self.rt["permission_mode"] = pm
        elif action == "steer":
            message = str(msg.get("message") or "").strip()
            if not message:
                await self.send({"type": "error", "message": "steer 内容不能为空"})
            elif len(message) > MAX_STEER_LENGTH:
                await self.send({"type": "error", "message": f"steer 过长（最大 {MAX_STEER_LENGTH} 字符）"})
            elif handle is None:
                await self.send({"type": "error", "message": "当前没有运行中的回合"})
            else:
                handle.steers.put_nowait(message)
        elif action == "stop":
            chat_mod._cancel_turn_handle(handle)
        elif action == "plan_decision":
            if handle is not None:
                pid = str(msg.get("id") or "")
                if pid and pid == handle.ask_state.get("plan", ""):
                    handle.ask_state["plan"] = ""
                    handle.plans.put_nowait("approve" if msg.get("approved") else "deny")
        elif action == "memory_decision":
            candidate_id = str(msg.get("id") or "")
            pending = self.rt.setdefault("memory_candidates", {})
            candidate = pending.pop(candidate_id, None)
            if candidate is not None and msg.get("approved"):
                scope = "user" if msg.get("scope") == "user" else "workspace"
                saved = await asyncio.to_thread(
                    self.memory_store.add, candidate["text"],
                    tag=candidate.get("tag", "fact"), scope=scope,
                )
                await self.send({
                    "type": "memory_candidate_resolved", "id": candidate_id,
                    "saved": True, "memory_id": saved["id"], "scope": scope,
                })
            else:
                await self.send({
                    "type": "memory_candidate_resolved", "id": candidate_id, "saved": False,
                })
        elif action == "command":
            raw = str(msg.get("text") or "").strip()
            if not raw.startswith("/"):
                await self.send({"type": "error", "message": "命令必须以 / 开头"})
            else:
                name, rest = _split_slash(raw)
                await self.handle_command(name, rest, raw)
        elif action == "attach":
            await self.handle_attach(msg)
        else:
            await self.send({"type": "error", "message": f"未知 action: {action}"})

    async def handle_user_message(self, msg: dict) -> None:
        raw_pm = msg.get("permission_mode")
        if isinstance(raw_pm, str) and raw_pm.strip().lower() in CANONICAL_PERMISSION_MODES:
            self.rt["permission_mode"] = raw_pm.strip().lower()
        text = str(msg.get("text") or "").strip()
        if not text:
            await self.send({"type": "error", "message": "消息不能为空", "reset_phase": True})
            return
        if len(text) > MAX_USER_LENGTH:
            await self.send({
                "type": "error",
                "message": f"消息过长（最大 {MAX_USER_LENGTH} 字符）",
                "reset_phase": True,
            })
            return
        active = _ACTIVE.get_scoped(self.ws_key, self.sid)
        if active is not None and not (active.task is not None and active.task.done()):
            active.steers.put_nowait(text[:MAX_STEER_LENGTH])
            return
        atts_meta, att_err = _prepare_attachments(self.cwd, self.sid, msg.get("attachments"))
        if att_err:
            await self.send({"type": "error", "message": att_err, "reset_phase": True})
            return
        if text.startswith("/"):
            name, rest = _split_slash(text)
            if name == "plan":
                if not rest:
                    await self.send({
                        "type": "error",
                        "message": "用法：/plan <请求内容>——执行规划：先给出可执行步骤规划，确认后再执行",
                        "reset_phase": True,
                    })
                else:
                    await self.start_turn(text, atts_meta, plan_query=rest)
            else:
                await self.handle_command(name, rest, text)
            return
        await self.start_turn(text, atts_meta)
