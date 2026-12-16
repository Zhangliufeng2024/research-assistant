"""Agent supervision: activity watchdog, cooperative cancellation, retry loop, and tool batch execution.

从 ``research_assistant/agent.py`` 拆分（Phase 5 模块化）。
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import random
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from .agent_schema import (
    MultimodalToolResult,
    _conservative_request_token_estimate,
    _maybe_await,
    _RunEnv,
    _RunState,
    _unpack_tool_result,
)
from .kernel.approval import ToolApprovalRequest, resolve_approval
from .kernel.budget import BudgetExceededError
from .kernel.context import externalize_tool_result
from .kernel.events import AgentEvent, EventKind
from .kernel.guards import is_search_bash_command
from .llm.base import LLMClient, LLMResponse, OnChunkCallback
from .llm.errors import AuthError, HeartbeatTimeoutError, LLMError
from .llm.fallback import FallbackLLMClient
from .retry import (
    ContextLimitError,
    ModelConfigError,
    _is_context_limit,
    _is_model_error,
    _is_retryable,
)

logger = logging.getLogger(__name__)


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
    async def _swallow(task: asyncio.Task[Any]) -> None:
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
    watchdog: _ActivityWatchdog | None = None,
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
        n_candidates = len(candidates)
        start_idx = client.active_index % n_candidates if n_candidates else 0
        ordered_indices = [(start_idx + offset) % n_candidates for offset in range(n_candidates)]
    else:
        candidates = [client]
        ordered_indices = [0]

    for pos, index in enumerate(ordered_indices):
        candidate = candidates[index]
        has_next = pos < len(ordered_indices) - 1
        next_index = ordered_indices[pos + 1] if has_next else index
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
                            client.labels[next_index]
                            if isinstance(client, FallbackLLMClient) and next_index < len(client.labels)
                            else type(candidates[next_index]).__name__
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
                        client.labels[next_index]
                        if isinstance(client, FallbackLLMClient) and next_index < len(client.labels)
                        else type(candidates[next_index]).__name__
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


_SOFT_LANDING_THRESHOLD = 0.85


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
