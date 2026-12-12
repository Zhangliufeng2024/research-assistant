"""Context management: token estimation, tool-result externalization, compaction.

Two strategies keep long runs inside the model's context window:

1. **Externalization** — large tool results are written to disk immediately;
   the conversation keeps only a preview plus a file pointer the model can
   ``read_file`` later.
2. **Compaction** — when measured input tokens exceed the trigger fraction of
   the model's window, older messages are replaced by one structured summary.
   Cut points respect tool_use/tool_result pairing so requests stay valid.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..llm.base import LLMClient

SUMMARY_MARKER = "[CONTEXT SUMMARY"
PINNED_CONTEXT_MARKER = "[PINNED RESEARCH CONTEXT]"
EXTERNALIZE_THRESHOLD_CHARS = 4_000
PREVIEW_CHARS = 800
COMPACTION_TRIGGER_FRACTION = 0.7
KEEP_RECENT_MESSAGES = 12
MIN_SPAN_MESSAGES = 6
SUMMARY_MAX_TOKENS = 4_096
IMAGE_BLOCK_TOKEN_ESTIMATE = 1_200

# 窗口数据已收敛到 model_registry（P2-5）：新增/核实模型只改那一处。
# 匹配语义（first-match）与 env 覆盖统一在 model_registry.context_window_for。
from .model_registry import context_window_for  # noqa: E402


@dataclass
class ModelWindow:
    """单模型上下文窗口（输入 token 口径）。"""

    context_window: int


def window_for(model: str) -> int:
    """Return the known context-window size (input tokens) for *model*."""
    return context_window_for(model)


_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af]")


def _estimate_text_tokens(text: str) -> float:
    """Estimate tokens for *text*, weighting CJK at ~1.5 chars/token and Latin at ~4."""
    if not text:
        return 0.0
    cjk_count = len(_CJK_RE.findall(text))
    non_cjk_count = len(text) - cjk_count
    return cjk_count / 1.5 + non_cjk_count / 4.0


def _is_image_block(block: Any) -> bool:
    """Return True if *block* is a multimodal image payload (base64 / data:image URL)."""
    if not isinstance(block, dict):
        return False
    btype = str(block.get("type") or "").lower()
    if btype in ("image", "image_url"):
        return True
    source = block.get("source")
    if isinstance(source, dict) and str(source.get("type") or "").lower() == "base64":
        return True
    image_url = block.get("image_url")
    if isinstance(image_url, dict):
        url = str(image_url.get("url") or "")
        if url.startswith("data:image/") or "base64" in url:
            return True
    elif isinstance(image_url, str) and (image_url.startswith("data:image/") or "base64" in image_url):
        return True
    return False


def _message_tokens(msg: dict) -> float:
    tokens = 0.0
    content = msg.get("content")
    if isinstance(content, str):
        tokens += _estimate_text_tokens(content)
    elif isinstance(content, list):
        for block in content:
            if _is_image_block(block):
                tokens += IMAGE_BLOCK_TOKEN_ESTIMATE
            else:
                tokens += _estimate_text_tokens(json.dumps(block, ensure_ascii=False))
    for tc in msg.get("tool_calls") or []:
        tokens += _estimate_text_tokens(json.dumps(tc.get("arguments", {}), ensure_ascii=False))
    return tokens


def estimate_tokens(messages: list[dict], system: str = "") -> int:
    """Rough token estimate (~1.5 chars/token for CJK, ~4 chars/token otherwise)."""
    total = _estimate_text_tokens(system)
    for msg in messages:
        total += _message_tokens(msg)
    return int(total)


# ---------------------------------------------------------------------------
# Externalization
# ---------------------------------------------------------------------------

def externalize_tool_result(
    result: str,
    tool_name: str,
    turn: int,
    artifacts_dir: Path,
    *,
    threshold: int = EXTERNALIZE_THRESHOLD_CHARS,
) -> str:
    """Write *result* to disk if oversized; return preview-with-pointer either way."""
    if len(result) <= threshold:
        return result

    try:
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(tool_name))[:64] or "tool"
        # 同轮同名工具多次调用不得互相覆盖（审计要求每次产出都可回溯）：
        # 首次落盘沿用旧命名 turn_NNNN_<tool>.txt，碰撞时追加单调递增序号。
        #
        # 用 ``"x"`` 独占创建而不是 exists() 后再 write_text()：两个并行工具
        # 调用（asyncio.gather）之间，exists 检查与写入之间的窗口会让后写者
        # 静默覆盖先写者的审计产物——TOCTOU。独占创建把「选名 + 落盘」压成
        # 一个原子动作，碰撞时换下一个序号重试。
        path = artifacts_dir / f"turn_{turn:04d}_{safe_name}.txt"
        seq = 1
        while True:
            try:
                with path.open("x", encoding="utf-8") as fh:
                    fh.write(result)
                break
            except FileExistsError:
                seq += 1
                path = artifacts_dir / f"turn_{turn:04d}_{safe_name}_{seq}.txt"
    except OSError:
        return result  # best-effort: never lose a tool result over an IO error

    head = result[:PREVIEW_CHARS]
    # 路径加引号：Windows 工作区路径含空格极常见（如 D:\vscode files\），
    # 不加引号时模型（以及按 \S+ 解析的测试）只能拿到被空格截断的残缺路径，
    # 后续 read_file 必然失败——表现为「外置产物永远读不回来」。
    # file_ops 的路径入口会剥掉这对包裹引号，模型照抄即可。
    if tool_name == "read_file":
        return (
            f"{head}\n\n"
            f"[OUTPUT TRUNCATED — full {len(result)}-char result saved to: "
            f'"{path}" (pass offset/limit to read_file on the original file instead of re-reading slices)]'
        )
    return (
        f"{head}\n\n"
        f"[OUTPUT TRUNCATED — full {len(result)}-char result saved to: "
        f'"{path}" (use read_file to view)]'
    )


# ---------------------------------------------------------------------------
# Compaction
# ---------------------------------------------------------------------------

#: 受监督的单次 chat 调用工厂（由 run_agent 注入）。签名对齐
#: ``LLMClient.chat`` 的关键字子集——``messages`` / ``system`` /
#: ``temperature`` / ``max_tokens``，返回 ``LLMResponse``。实现方负责看门狗
#: 击杀、cancel_event 打断与重试，使压缩摘要不再绕过主链路的 LLM 监督设施。
#: ``None`` = 回退裸调 llm_client.chat（兼容旧构造方）。
SupervisedChat = Callable[..., Awaitable[Any]]

_SUMMARY_SYSTEM = (
    "You are compacting an AI agent's conversation history so work can continue "
    "seamlessly in a fresh context. Output ONLY a plain-text markdown summary — "
    "do NOT call any tools, do NOT emit tool_calls or function-call markup. "
    "Produce a dense markdown summary with exactly these sections:\n"
    "## Goal\n## Decisions Made\n## Facts & Data Found\n## Files Created/Modified\n"
    "## Current State & Next Steps\n"
    "Be specific: preserve file paths, section names, numbers, citation keys, and "
    "any pending TODOs. Maximum 800 words."
)


def _is_tool_result(msg: dict) -> bool:
    return msg.get("role") == "tool"


def _has_pending_tool_calls(msg: dict) -> bool:
    return bool(msg.get("tool_calls"))


def find_cut_point(messages: list[dict], keep_recent: int = KEEP_RECENT_MESSAGES) -> int:
    """Find index *cut* such that messages[:cut] can be summarized and dropped.

    The kept tail ``messages[cut:]`` must be self-contained: it may not start
    with a ``tool`` result orphaned from its assistant tool_calls, and the
    message before *cut* may not carry unresolved tool_calls. Returns 0 when
    there is nothing safely compactable.
    """
    cut = len(messages) - keep_recent
    if cut < 2:
        return 0

    # Never start the tail on an orphaned tool result.
    while cut > 0 and _is_tool_result(messages[cut]):
        cut -= 1

    # Never leave an assistant tool_calls message pointing at dropped results.
    while cut > 0 and _has_pending_tool_calls(messages[cut - 1]):
        cut -= 1
        while cut > 0 and _is_tool_result(messages[cut]):
            cut -= 1

    # Span must be meaty enough to be worth an LLM call.
    # messages[0] is the original user prompt and always stays.
    if cut - 1 < MIN_SPAN_MESSAGES:
        return 0
    return cut


def render_span_for_summary(span: list[dict]) -> str:
    """Flatten a message span into readable transcript text for the summarizer."""
    lines: list[str] = []
    for msg in span:
        role = msg.get("role", "?")
        content = msg.get("content") or ""
        if isinstance(content, list):
            sanitized = [
                {"type": "image", "omitted": True} if _is_image_block(b) else b
                for b in content
            ]
            content = json.dumps(sanitized, ensure_ascii=False)[:1500]
        lines.append(f"[{role}] {content}".rstrip())
        for tc in msg.get("tool_calls") or []:
            args = json.dumps(tc.get("arguments", {}), ensure_ascii=False)[:600]
            lines.append(f"[action] Called `{tc.get('name')}` with {args}")
    return "\n".join(lines)


def _fallback_summary(span: list[dict], max_chars: int = 3200) -> str:
    """Deterministic extractive summary when LLM compaction fails repeatedly."""
    user_notes: list[str] = []
    actions: list[str] = []
    tail_notes: list[str] = []

    for msg in span:
        role = msg.get("role", "?")
        content = msg.get("content") or ""
        if isinstance(content, list):
            sanitized = [
                {"type": "image", "omitted": True} if _is_image_block(b) else b
                for b in content
            ]
            content = json.dumps(sanitized, ensure_ascii=False)
        text = " ".join(str(content).split())
        if role == "user" and text:
            user_notes.append(f"- {text[:240]}")
        elif role == "assistant" and text:
            tail_notes.append(f"- {text[:240]}")
        for tc in msg.get("tool_calls") or []:
            name = tc.get("name") or "tool"
            args = tc.get("arguments") or {}
            path = ""
            if isinstance(args, dict):
                path = str(args.get("file_path") or args.get("path") or args.get("command") or "")[:120]
            actions.append(f"- `{name}`" + (f": {path}" if path else ""))

    sections = [
        "## Goal",
        "\n".join(user_notes[:4]) or "- (See opening prompt)",
        "## Decisions Made",
        "- (Extracted via deterministic fallback after summary model error)",
        "## Facts & Data Found",
        "\n".join(tail_notes[-6:]) or "- (No assistant text captured in span)",
        "## Files Created/Modified",
        "\n".join(dict.fromkeys(actions[-12:])) or "- (None recorded)",
        "## Current State & Next Steps",
        "- Continue from the latest messages below.",
    ]
    out = "\n".join(sections)
    return out[:max_chars]


async def summarize_span(
    llm_client: LLMClient,
    span_text: str,
    max_tokens: int = 1600,
    budget: Any | None = None,
    supervised_chat: SupervisedChat | None = None,
) -> str:
    """Summarize one message span; the summary call itself is billable work.

    缺陷 I：此前这里直接 llm_client.chat 绕过计量——摘要调用的 token 用量
    不进预算。传入 *budget*（BudgetGuard 或任何带 record(response) 的对象，
    hasattr 保护）即可把这次调用的用量归集进预算。

    监督接线：*supervised_chat* 提供时摘要走它（看门狗/取消/重试由注入方
    负责，见 :data:`SupervisedChat`）；否则回退裸调 llm_client.chat。
    取消类异常（如主链路的 _TurnCancelled）原样穿出——本层不做降级，
    「压缩失败照常继续」的优雅降级只属于调用方。
    """
    kwargs: dict[str, Any] = dict(
        messages=[{"role": "user", "content": span_text}],
        system=_SUMMARY_SYSTEM,
        temperature=0.2,
        max_tokens=max_tokens,
    )
    if supervised_chat is not None:
        response = await supervised_chat(**kwargs)
    else:
        response = await llm_client.chat(**kwargs)
    if budget is not None and hasattr(budget, "record"):
        try:
            budget.record(response)
        except Exception:
            pass  # 计量失败不影响压缩结果本身
    return response.content.strip()


def normalize_pinned_context(
    pinned_context: str | list[str] | tuple[str, ...] | None,
) -> str:
    """Normalize *pinned_context* (string or list of strings) into one clean block."""
    if pinned_context is None:
        return ""
    if isinstance(pinned_context, str):
        return pinned_context.strip()
    parts = [str(item).strip() for item in pinned_context if str(item).strip()]
    return "\n\n".join(parts)


def is_pinned_message(msg: dict[str, Any]) -> bool:
    """Return True if *msg* is a protected pinned research context anchor."""
    if msg.get("role") != "user":
        return False
    return PINNED_CONTEXT_MARKER in str(msg.get("content") or "")


def make_pinned_message(
    pinned_context: str | list[str] | tuple[str, ...] | None,
) -> dict[str, str] | None:
    """Build the protected user message carrying pinned research context, or None if empty."""
    text = normalize_pinned_context(pinned_context)
    if not text:
        return None
    return {
        "role": "user",
        "content": (
            f"{PINNED_CONTEXT_MARKER} — protected research anchors "
            "(verified BibTeX keys, dataset schemas, locked outline, core metrics). "
            "Never ignore or contradict these anchors:\n\n"
            f"{text}"
        ),
    }


async def maybe_compact(
    messages: list[dict],
    *,
    llm_client: LLMClient,
    model: str,
    last_input_tokens: int = 0,
    keep_recent: int = KEEP_RECENT_MESSAGES,
    trigger_fraction: float = COMPACTION_TRIGGER_FRACTION,
    budget: Any | None = None,
    supervised_chat: SupervisedChat | None = None,
    pinned_context: str | list[str] | tuple[str, ...] | None = None,
) -> tuple[list[dict], bool, dict[str, int] | None]:
    """Compact *messages* in place when nearing the context window.

    Trigger: measured ``last_input_tokens`` when available, otherwise the
    character-based estimate. Returns ``(messages, compacted, info)``.

    The original opening prompt (index 0) and any pinned research context
    anchor are preserved verbatim and never compressed or dropped; any
    previous summary block is replaced so successive compactions stay
    incremental rather than nested.
    """
    window = window_for(model)
    trigger = int(window * trigger_fraction)
    measured = last_input_tokens or estimate_tokens(messages)
    if measured < trigger:
        return messages, False, None

    cut = find_cut_point(messages, keep_recent=keep_recent)
    if not cut:
        return messages, False, None

    existing_pinned_msg = next((dict(m) for m in messages if is_pinned_message(m)), None)
    span = [m for m in messages[1:cut] if not is_pinned_message(m)]
    if not span:
        return messages, False, None
    span_text = render_span_for_summary(span)

    async def _summarize_non_empty() -> str:
        text = await summarize_span(
            llm_client,
            span_text,
            max_tokens=SUMMARY_MAX_TOKENS,
            budget=budget,
            supervised_chat=supervised_chat,
        )
        if not text:
            raise ValueError("compaction summary returned empty content")
        return text

    try:
        summary = await _summarize_non_empty()
    except Exception as exc:
        if (
            type(exc).__name__ in ("_TurnCancelled", "HeartbeatTimeoutError")
            or isinstance(exc, (KeyboardInterrupt, SystemExit, TimeoutError))
        ):
            raise
        # Retry once on transient upstream malformed output or empty summary before falling back.
        try:
            summary = await _summarize_non_empty()
        except Exception as exc2:
            if (
                type(exc2).__name__ in ("_TurnCancelled", "HeartbeatTimeoutError")
                or isinstance(exc2, (KeyboardInterrupt, SystemExit, TimeoutError))
            ):
                raise
            summary = _fallback_summary(span)

    summary_msg = {
        "role": "user",
        "content": (
            f"{SUMMARY_MARKER} — earlier messages were compacted. "
            "This summary replaces them; continue the task from here.\n\n"
            f"{summary}"
        ),
    }

    pinned_msg = make_pinned_message(pinned_context) or existing_pinned_msg
    had_pinned_in_head = any(is_pinned_message(m) for m in messages[:cut])
    had_previous_summary = any(
        SUMMARY_MARKER in str(m.get("content", "")) for m in messages[1:cut]
    )

    before_len = len(messages)
    tail = [m for m in messages[cut:] if not (pinned_msg is not None and is_pinned_message(m))]

    new_head: list[dict] = [messages[0]]
    if pinned_msg is not None:
        new_head.append(pinned_msg)
    new_head.append(summary_msg)

    messages[:] = new_head + tail
    after_len = len(messages)

    appended = 0 if had_previous_summary else 1
    if pinned_msg is not None and not had_pinned_in_head:
        appended += 1
    deleted = before_len + appended - after_len

    info = {
        "appended": appended,
        "deleted": deleted,
        "summary_chars": len(summary),
    }
    return messages, True, info


class ContextManager:
    """Manages incompressible pinned research context and history compaction."""

    def __init__(
        self,
        pinned_context: str | list[str] | tuple[str, ...] | None = None,
    ) -> None:
        self.pinned_context: str = normalize_pinned_context(pinned_context)

    def set_pinned_context(
        self,
        pinned_context: str | list[str] | tuple[str, ...] | None,
    ) -> None:
        self.pinned_context = normalize_pinned_context(pinned_context)

    def inject_pinned(self, messages: list[dict]) -> list[dict]:
        """Insert or refresh the pinned research context anchor right after messages[0]."""
        pinned_msg = make_pinned_message(self.pinned_context)
        if pinned_msg is None:
            return messages
        for idx, msg in enumerate(messages):
            if is_pinned_message(msg):
                messages[idx] = pinned_msg
                return messages
        insert_at = 1 if messages else 0
        messages.insert(insert_at, pinned_msg)
        return messages

    async def maybe_compact(
        self,
        messages: list[dict],
        *,
        llm_client: LLMClient,
        model: str,
        last_input_tokens: int = 0,
        keep_recent: int = KEEP_RECENT_MESSAGES,
        trigger_fraction: float = COMPACTION_TRIGGER_FRACTION,
        budget: Any | None = None,
        supervised_chat: SupervisedChat | None = None,
    ) -> tuple[list[dict], bool, dict[str, int] | None]:
        return await maybe_compact(
            messages,
            llm_client=llm_client,
            model=model,
            last_input_tokens=last_input_tokens,
            keep_recent=keep_recent,
            trigger_fraction=trigger_fraction,
            budget=budget,
            supervised_chat=supervised_chat,
            pinned_context=self.pinned_context or None,
        )
