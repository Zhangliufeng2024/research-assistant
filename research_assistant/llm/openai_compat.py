"""OpenAI-compatible Chat Completions API client using httpx."""

import asyncio
import json
import logging
import re
import uuid
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from ..constants import DEFAULT_OPENAI_MODEL, HTTP_CONNECT_TIMEOUT_SECONDS, HTTP_TIMEOUT_SECONDS
from ..kernel.model_registry import normalize_model_name
from ..models import TokenUsage
from .base import LLMClient, LLMResponse, OnChunkCallback, ToolCall
from .errors import (
    BadRequestError,
    LLMError,
    OverloadedError,
    RateLimitError,
    ServerError,
    classify_response,
)

LOG = logging.getLogger(__name__)

OPENAI_DEFAULT_BASE_URL = "https://api.openai.com"

_VERSIONED_PATH_RE = re.compile(r"/(?:v\d+(?:alpha|beta\d*)?|beta)(?:/|$)")


def _resolve_chat_completions_url(base_url: str) -> str:
    """Resolve the full Chat Completions endpoint URL from a custom or standard base URL."""
    parts = urlsplit(base_url.strip())
    path = parts.path.rstrip("/")
    low_path = path.lower()
    if low_path.endswith("/chat/completions"):
        final_path = path
    elif _VERSIONED_PATH_RE.search(low_path) or "/openai/deployments/" in low_path:
        final_path = f"{path}/chat/completions"
    else:
        final_path = f"{path}/v1/chat/completions"
    return urlunsplit((parts.scheme, parts.netloc, final_path, parts.query, ""))

_STREAM_ERROR_TYPES: dict[str, type[LLMError]] = {
    "overloaded_error": OverloadedError,
    "rate_limit_error": RateLimitError,
    "rate_limit_exceeded": RateLimitError,
    "server_error": ServerError,
    "timeout_error": ServerError,
    "api_error": ServerError,
    "internal_error": ServerError,
}

#: OpenAI finish_reason → 统一 stop_reason（此前在流式/非流式两处各抄一份）。
OPENAI_FINISH_REASON_MAP = {
    "stop": "end_turn",
    "tool_calls": "tool_use",
    "length": "max_tokens",
    "content_filter": "end_turn",
}

# Models that require `max_completion_tokens` and reject custom temperature.
_REASONING_MODEL_PREFIXES = ("o1", "o3", "o4", "gpt-5", "chatgpt-4o")


def uses_completion_tokens(model: str) -> bool:
    """推理系模型（o1/o3/o4/gpt-5 等）需用 max_completion_tokens 且不接受自定义温度。"""
    low = normalize_model_name(model)
    return any(low.startswith(p) for p in _REASONING_MODEL_PREFIXES)


def _parse_openai_usage(usage_data: dict[str, Any] | None) -> TokenUsage:
    """Parse OpenAI-compatible usage payload into Anthropic-aligned exclusive counts.

    In OpenAI/DeepSeek responses, ``prompt_tokens`` includes cached tokens
    reported under ``prompt_tokens_details.cached_tokens`` (or DeepSeek's
    ``prompt_cache_hit_tokens``). Subtract them so ``input_tokens`` holds
    uncached input tokens only—matching ``AnthropicClient``, ``BudgetGuard``
    pricing, and ``agent._compact_if_needed`` without double-counting.
    Direct top-level ``cache_read_input_tokens`` (Anthropic-style passthrough)
    is left additive.
    """
    if not isinstance(usage_data, dict):
        return TokenUsage()
    prompt_tokens = int(usage_data.get("prompt_tokens") or 0)
    details = usage_data.get("prompt_tokens_details")
    cached_tokens = 0
    prompt_includes_cached = False
    if isinstance(details, dict) and details.get("cached_tokens") is not None:
        cached_tokens = int(details["cached_tokens"] or 0)
        prompt_includes_cached = True
    elif usage_data.get("prompt_cache_hit_tokens") is not None:
        cached_tokens = int(usage_data["prompt_cache_hit_tokens"] or 0)
        prompt_includes_cached = True
    elif usage_data.get("cache_read_input_tokens") is not None:
        cached_tokens = int(usage_data["cache_read_input_tokens"] or 0)

    input_tokens = max(0, prompt_tokens - cached_tokens) if prompt_includes_cached else prompt_tokens
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=int(usage_data.get("completion_tokens") or 0),
        cache_read_input_tokens=cached_tokens,
        cache_creation_input_tokens=int(usage_data.get("cache_creation_input_tokens") or 0),
    )


def _convert_tools_to_openai(tools: list[dict] | None) -> list[dict]:
    """Convert unified tool schemas to OpenAI function-calling format."""
    if not tools:
        return []
    result = []
    for t in tools:
        result.append({
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": t.get("parameters", t.get("input_schema", {"type": "object", "properties": {}})),
            },
        })
    return result


# ---------------------------------------------------------------------------
# 多模态（G-3）：统一内部表示 → OpenAI 分格式
#
# 统一内部表示（与 anthropic.py 同一口径）：消息 content 可以是纯字符串，
# 也可以是多部件列表：
#   {"type": "text", "text": ...}
#   {"type": "image", "media_type": "image/png", "data": "<base64>"}
# OpenAI-compat 侧图片部件转成 data URL 形式的 image_url 部件。
# ---------------------------------------------------------------------------


def _part_to_openai(part: dict) -> dict:
    """把统一内部表示的一个部件转成 OpenAI content part。"""
    if part.get("type") == "image":
        media_type = part.get("media_type", "image/png")
        return {
            "type": "image_url",
            "image_url": {"url": f"data:{media_type};base64,{part.get('data', '')}"},
        }
    return {"type": "text", "text": str(part.get("text", ""))}


def _content_to_openai(content: Any) -> Any:
    """把统一 content（str 或部件列表）转成 OpenAI content。"""
    if isinstance(content, list):
        return [_part_to_openai(p) if isinstance(p, dict) else {"type": "text", "text": str(p)}
                for p in content]
    return content


def _build_openai_messages(messages: list[dict], system: str = "") -> list[dict]:
    """Convert unified message format to OpenAI's message format.

    多模态（G-3）：content 为部件列表时逐部件适配；连续 user 消息在此合并
    （与 anthropic.py 同口径——会话层把「图片消息 + 文本 prompt」拆成两条
    user 消息传入，这里并回一条，保证两协议上下文一致）。
    """
    # 注解显式化（G-3）：content 可为 str 或部件列表，推断会让 mypy 把本列表
    # 收窄成 list[dict[str, str]]，合并多部件 user 消息时误报。
    result: list[dict[str, Any]] = []
    if system:
        result.append({"role": "system", "content": system})

    for msg in messages:
        role = msg["role"]
        content = msg.get("content", "")

        if role == "tool":
            result.append({
                "role": "tool",
                "tool_call_id": msg.get("tool_call_id", ""),
                "content": content if isinstance(content, str) else json.dumps(content),
            })
            continue

        if role == "assistant" and msg.get("tool_calls"):
            tc_list = []
            for tc in msg["tool_calls"]:
                args = tc["arguments"]
                if isinstance(args, dict):
                    args = json.dumps(args)
                tc_list.append({
                    "id": tc["id"],
                    "type": "function",
                    "function": {
                        "name": tc["name"],
                        "arguments": args,
                    },
                })
            out: dict[str, Any] = {"role": "assistant", "tool_calls": tc_list}
            if content:
                out["content"] = content
            result.append(out)
            continue

        converted = _content_to_openai(content)
        # 连续 user 消息合并为一条（跳过空文本部件）
        if role == "user" and result and result[-1]["role"] == "user":
            prev = result[-1]["content"]
            prev_parts = (
                [{"type": "text", "text": prev}] if isinstance(prev, str) else list(prev)
            )
            new_parts = (
                [{"type": "text", "text": converted}]
                if isinstance(converted, str)
                else list(converted)
            )
            merged = [*prev_parts, *[p for p in new_parts if p.get("text") != "" or p.get("type") != "text"]]
            result[-1]["content"] = merged
            continue

        result.append({"role": role, "content": converted})
    return result


class OpenAICompatClient(LLMClient):
    """OpenAI-compatible Chat Completions API client."""

    def __init__(self, api_key: str, base_url: str = "", model: str = DEFAULT_OPENAI_MODEL):
        super().__init__()  # initialises per-instance throttle state
        self.api_key = api_key
        self.base_url = (base_url or OPENAI_DEFAULT_BASE_URL).rstrip("/")
        self.model = model
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(HTTP_TIMEOUT_SECONDS, connect=HTTP_CONNECT_TIMEOUT_SECONDS),
        )

    async def chat(
        self,
        messages: list[dict],
        *,
        system: str = "",
        tools: list[dict] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 16384,
        on_chunk: OnChunkCallback | None = None,
        on_activity: Any | None = None,
        on_thought: OnChunkCallback | None = None,
    ) -> LLMResponse:
        """OpenAI Chat Completions 实现（流式回调语义见 :class:`LLMClient.chat`）。"""
        url = _resolve_chat_completions_url(self.base_url)
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        body: dict[str, Any] = {
            "model": self.model,
            "messages": _build_openai_messages(messages, system),
        }
        if uses_completion_tokens(self.model):
            # Reasoning models require the new parameter name and reject
            # sampling controls other than the default temperature.
            body["max_completion_tokens"] = max_tokens
        else:
            body["temperature"] = temperature
            body["max_tokens"] = max_tokens
        openai_tools = _convert_tools_to_openai(tools)
        if openai_tools:
            body["tools"] = openai_tools

        await self._throttle()

        if on_chunk is not None or on_activity is not None:
            body["stream"] = True
            # 缺陷 D：流式默认拿不到 usage——显式要求端点回传计量 chunk
            #（OpenAI 规范字段；不认识的兼容端点由降级逻辑兜底，见下）。
            body["stream_options"] = {"include_usage": True}
            return await self._chat_streaming(url, headers, body, on_chunk, on_activity, on_thought)

        resp = await self._client.post(url, headers=headers, json=body)

        if resp.status_code != 200:
            raise classify_response(resp.status_code, dict(resp.headers), resp.text)

        try:
            data = resp.json()
        except ValueError as exc:
            # 200 + 非 JSON（代理/网关错误页）：按可重试服务端故障上报，
            # 不让 json 解码异常裸奔出重试层
            raise ServerError(
                f"Non-JSON response body (HTTP 200): {resp.text[:300]}"
            ) from exc
        return self._parse_response(data)

    async def _chat_streaming(
        self,
        url: str,
        headers: dict,
        body: dict,
        on_chunk: OnChunkCallback | None,
        on_activity: Any | None = None,
        on_thought: OnChunkCallback | None = None,
    ) -> LLMResponse:
        """Stream the OpenAI-compatible response via SSE, calling on_chunk for text deltas.

        缺陷 D 兜底：个别兼容端点不认识 ``stream_options``（HTTP 400 且报文
        含该字样）——自动去掉该字段重发**一次**，只降一级，防死循环。
        """
        current_body = body
        # 已吐出的正文量：重发会从头再生成一次，若此前已向调用方发布过
        # 增量，重发就会造成内容重复（且不可撤回）。因此只在「尚未发布任何
        # 增量」时才允许那一次降级重发——与 fallback.py 的降级口径一致。
        published: list[bool] = [False]

        async def tracked_chunk(delta: str) -> None:
            if delta and on_chunk is not None:
                published[0] = True
                result = on_chunk(delta)
                if result is not None:
                    await result

        for _ in range(2):  # 首发最多 + 一次去 stream_options 的降级重发
            try:
                return await self._chat_stream_once(
                    url,
                    headers,
                    current_body,
                    tracked_chunk if on_chunk is not None else None,
                    on_activity,
                    on_thought,
                )
            except LLMError as exc:
                already_degraded = current_body is not body
                if (
                    not already_degraded
                    and not published[0]
                    and getattr(exc, "status_code", None) in (400, 422)
                    and "stream_options" in str(exc).lower()
                ):
                    current_body = {
                        k: v for k, v in body.items() if k != "stream_options"
                    }
                    continue
                if (
                    not already_degraded
                    and published[0]
                    and getattr(exc, "status_code", None) in (400, 422)
                    and "stream_options" in str(exc).lower()
                ):
                    LOG.warning(
                        "端点不支持 stream_options，但本次请求已输出正文："
                        "放弃降级重发（避免内容重复），异常原样上抛",
                    )
                raise
        raise LLMError("unreachable: streaming retry loop exited")

    @staticmethod
    def _raise_stream_error(err: dict | str) -> None:
        if isinstance(err, dict):
            error_type = str(err.get("type") or "")
            error_code = str(err.get("code") or "")
            message = str(err.get("message") or "") or json.dumps(
                err, ensure_ascii=False,
            )
        else:
            error_type = ""
            error_code = ""
            message = str(err)
        exc_cls = (
            _STREAM_ERROR_TYPES.get(error_type)
            or _STREAM_ERROR_TYPES.get(error_code)
            or BadRequestError
        )
        raise exc_cls(
            f"OpenAI stream error ({error_type or error_code or 'error'}): {message[:300]}",
            provider_type=error_type,
            provider_code=error_code,
        )

    async def _chat_stream_once(
        self,
        url: str,
        headers: dict,
        body: dict,
        on_chunk: OnChunkCallback | None,
        on_activity: Any | None = None,
        on_thought: OnChunkCallback | None = None,
    ) -> LLMResponse:
        """Issue one streaming request and consume its SSE frames."""
        content_text = ""
        tool_calls_by_index: dict[int, dict] = {}
        synthetic_index_by_id: dict[str, int] = {}
        last_synthetic_index: int | None = None
        stop_reason = "end_turn"
        saw_finish_reason = False
        saw_done = False
        usage = TokenUsage()

        async with self._client.stream("POST", url, headers=headers, json=body) as resp:
            if resp.status_code != 200:
                await resp.aread()
                raise classify_response(resp.status_code, dict(resp.headers), resp.text)

            content_type = (resp.headers.get("content-type") or "").lower()
            if "application/json" in content_type:
                await resp.aread()
                try:
                    data = resp.json()
                except ValueError as exc:
                    raise ServerError(
                        f"Non-JSON response body (HTTP 200): {resp.text[:300]}"
                    ) from exc
                if isinstance(data, dict) and isinstance(data.get("error"), (dict, str)):
                    self._raise_stream_error(data["error"])
                parsed = self._parse_response(data)
                if parsed.content and on_chunk is not None:
                    result = on_chunk(parsed.content)
                    if asyncio.iscoroutine(result):
                        await result
                return parsed

            async for line in resp.aiter_lines():
                if on_activity is not None:
                    on_activity()
                if not line.startswith("data:"):
                    continue
                data_str = line[5:].lstrip(" ").strip()
                if not data_str:
                    continue
                if data_str == "[DONE]":
                    saw_done = True
                    break
                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
                if not isinstance(chunk, dict):
                    continue

                if isinstance(chunk.get("error"), (dict, str)):
                    self._raise_stream_error(chunk["error"])

                if chunk.get("usage"):
                    usage = _parse_openai_usage(chunk["usage"])

                choices = chunk.get("choices") or []
                if not choices:
                    continue

                choice = choices[0] or {}
                delta = choice.get("delta") or {}

                text = delta.get("content")
                if text:
                    content_text += text
                    if on_chunk is not None:
                        result = on_chunk(text)
                        if asyncio.iscoroutine(result):
                            await result

                # R17 思考链（阶段4）：reasoning 模型的思考增量此前未读取。
                # 兼容两类字段名（deepseek 系 reasoning_content / 部分端点
                # reason_content）；走独立回调，绝不混入正文 content_text。
                if on_thought is not None:
                    thought = delta.get("reasoning_content") or delta.get("reason_content")
                    if thought:
                        result = on_thought(str(thought))
                        if asyncio.iscoroutine(result):
                            await result

                for tc_delta in (delta.get("tool_calls") or []):
                    if not isinstance(tc_delta, dict):
                        continue
                    # P1-14：部分兼容端点会显式下发 "index": null（或非 int），此时
                    # get("index", 0) 仍返回 None，后续 sorted() 直接 TypeError。
                    # 按 tc_delta["id"] 分配/追踪合成下标，避免多个并发调用坍缩成 0。
                    raw_idx = tc_delta.get("index")
                    tc_id = tc_delta.get("id")
                    if isinstance(raw_idx, int) and not isinstance(raw_idx, bool):
                        idx = raw_idx
                        if isinstance(tc_id, str) and tc_id:
                            synthetic_index_by_id.setdefault(tc_id, idx)
                    elif isinstance(tc_id, str) and tc_id:
                        if tc_id not in synthetic_index_by_id:
                            synthetic_index_by_id[tc_id] = max(tool_calls_by_index, default=-1) + 1
                        idx = synthetic_index_by_id[tc_id]
                        last_synthetic_index = idx
                    elif last_synthetic_index is not None:
                        idx = last_synthetic_index
                    else:
                        idx = max(tool_calls_by_index, default=-1) + 1
                        last_synthetic_index = idx
                    fn = tc_delta.get("function") or {}
                    if idx not in tool_calls_by_index:
                        tool_calls_by_index[idx] = {
                            "id": tc_id or str(uuid.uuid4()),
                            "name": fn.get("name") or "",
                            "arguments": "",
                        }
                    else:
                        if fn.get("name"):
                            tool_calls_by_index[idx]["name"] = fn["name"]
                        if tc_id:
                            tool_calls_by_index[idx]["id"] = tc_id
                    arg_chunk = fn.get("arguments")
                    if isinstance(arg_chunk, dict):
                        arg_chunk = json.dumps(arg_chunk, ensure_ascii=False)
                    elif arg_chunk is None:
                        arg_chunk = ""
                    elif not isinstance(arg_chunk, str):
                        arg_chunk = str(arg_chunk)
                    if arg_chunk:
                        tool_calls_by_index[idx]["arguments"] += arg_chunk

                finish = choice.get("finish_reason")
                if finish:
                    saw_finish_reason = True
                    stop_reason = OPENAI_FINISH_REASON_MAP.get(finish, finish)

        if not saw_finish_reason and not saw_done:
            raise ServerError("Premature EOF in OpenAI stream (missing finish_reason)")

        tool_calls: list[ToolCall] = []
        for idx in sorted(tool_calls_by_index):
            tc = tool_calls_by_index[idx]
            arg_error: str | None = None
            try:
                args = json.loads(tc["arguments"]) if tc["arguments"] else {}
            except json.JSONDecodeError as exc:
                # P1-14：坏 JSON 绝不能包成 {"raw": ...} 送进工具（bash /
                # run_python 拿到垃圾参数后果严重）。留空参数并标记错误，
                # 由 agent 层回一条 tool error 让模型重发。
                LOG.warning(
                    "OpenAI stream tool_call %r arguments are not valid JSON: %s",
                    tc["name"], exc,
                )
                arg_error = (
                    f"{exc.msg} at char {exc.pos}: {tc['arguments'][:800]}"
                )
                args = {}
            if not isinstance(args, dict):
                LOG.warning(
                    "OpenAI stream tool_call %r arguments decoded to %s instead of dict; wrapping",
                    tc["name"], type(args).__name__,
                )
                args = {"_raw": args} if args is not None else {}
            tool_calls.append(ToolCall(
                id=tc["id"], name=tc["name"], arguments=args,
                argument_error=arg_error,
            ))

        return LLMResponse(
            content=content_text,
            tool_calls=tool_calls,
            stop_reason=stop_reason,
            usage=usage,
        )

    def _parse_response(self, data: dict) -> LLMResponse:
        choices = data.get("choices") or []
        if not choices:
            # 空 choices 不是合法成功响应：上游代理/兼容端点偶发返回
            # ``{"choices": []}``，若当作 end_turn 成功会把空回复固化进
            # 论文正文。抛可重试的 ServerError，交给统一重试层处理。
            raise ServerError(
                "LLM endpoint returned no choices: "
                + json.dumps(data, ensure_ascii=False)[:300]
            )

        choice = choices[0] or {}
        message = choice.get("message") or {}

        content = message.get("content") or ""
        tool_calls: list[ToolCall] = []

        for tc in (message.get("tool_calls") or []):
            if not isinstance(tc, dict):
                continue
            func = tc.get("function") or {}
            raw_val = func.get("arguments")
            args_raw = "{}" if raw_val is None or raw_val == "" else raw_val
            arg_error: str | None = None
            try:
                args = json.loads(args_raw) if isinstance(args_raw, str) else args_raw
            except json.JSONDecodeError as exc:
                # 与流式路径同口径（P1-14）：坏 JSON 标记错误、不执行。
                LOG.warning(
                    "OpenAI tool_call %r arguments are not valid JSON: %s",
                    func.get("name") or "", exc,
                )
                arg_error = (
                    f"{exc.msg} at char {exc.pos}: {str(args_raw)[:800]}"
                )
                args = {}
            if not isinstance(args, dict):
                LOG.warning(
                    "OpenAI tool_call %r arguments decoded to %s instead of dict; wrapping",
                    func.get("name") or "", type(args).__name__,
                )
                args = {"_raw": args} if args is not None else {}
            tool_calls.append(ToolCall(
                id=tc.get("id") or str(uuid.uuid4()),
                name=func.get("name") or "",
                arguments=args,
                argument_error=arg_error,
            ))

        finish_reason = choice.get("finish_reason") or "stop"
        stop_reason = OPENAI_FINISH_REASON_MAP.get(finish_reason, finish_reason)

        usage = _parse_openai_usage(data.get("usage"))

        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            stop_reason=stop_reason,
            usage=usage,
        )

    async def close(self) -> None:
        """释放底层 httpx 连接池。"""
        await self._client.aclose()
