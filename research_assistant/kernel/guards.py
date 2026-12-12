"""Small built-in guard hooks (borrowed from dsh guard/ family).

Guards are ordinary PRE_TOOL_USE handlers; the kernel mounts them by default
so runaway behaviour is stopped without any host configuration.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections import deque

from .events import AgentEvent, HookVerdict

_OUTPUT_FLAG_RE = re.compile(
    r'(?:(?<!\S)(?:--output|--out|-o)(?:=|\s+)|[0-9]*>>?\s*)'
    r'(?:"[^"]*"|\'[^\']*\'|\S+)'
)
_HELP_INFO_FLAG_RE = re.compile(r'(?:^|\s)(?:--help|-h|--model-info)(?=$|\s|["\'])')


def normalize_bash_command(command: str) -> tuple[str, bool]:
    """Strip output target flags and shell redirections from a bash command.

    Returns ``(normalized_command, had_output_target)`` so search/script calls
    that only increment ``-o out_N.md`` still hash to the same canonical form.
    """
    stripped, count = _OUTPUT_FLAG_RE.subn("", command or "")
    normalized = " ".join(stripped.split())
    return normalized, count > 0


def is_search_bash_command(command: str) -> bool:
    """Return True if *command* invokes a literature/web search skill script."""
    low = (command or "").lower()
    if "research_lookup.py" not in low and "parallel_web.py" not in low:
        return False
    if _HELP_INFO_FLAG_RE.search(low):
        return False
    return True


def _canonical_key(tool_name: str, arguments: dict) -> str:
    try:
        payload = json.dumps(arguments, sort_keys=True, ensure_ascii=False,
                             default=str)
    except (TypeError, ValueError):
        payload = repr(arguments)
    return hashlib.sha256(f"{tool_name}\n{payload}".encode()).hexdigest()


def _read_file_target_key(arguments: dict) -> str:
    fp = str(arguments.get("file_path") or "").strip().strip('"').strip("'")
    offset = arguments.get("offset", 0)
    limit = arguments.get("limit", 2000)
    return f"{fp}|{offset}|{limit}"


def _default_max_search_calls() -> int:
    raw = os.getenv("RA_MAX_SEARCH_CALLS_PER_RUN", "24").strip()
    try:
        val = int(raw)
    except ValueError:
        val = 24
    return max(0, val)


class RepeatToolCallGuard:
    """Deny repeated identical, output-renamed, or cyclic tool calls.

    Also caps excessive per-run literature/web search script invocations so
    long sessions converge cleanly into synthesis instead of looping.
    """

    def __init__(self, limit: int = 3, max_search_calls: int | None = None) -> None:
        self.limit = max(int(limit), 1)
        self.max_search_calls = (
            _default_max_search_calls()
            if max_search_calls is None
            else max(0, int(max_search_calls))
        )
        self._last_key: str | None = None
        self._count = 0
        self._recent: deque[tuple[str, str]] = deque(maxlen=24)
        self._output_cmd_counts: dict[str, int] = {}
        self._search_calls = 0

    def reset(self) -> None:
        """清空状态计数，供外部宿主跨 run 复用本 guard 实例时手动重置。"""
        self._last_key = None
        self._count = 0
        self._recent.clear()
        self._output_cmd_counts.clear()
        self._search_calls = 0

    async def __call__(self, event: AgentEvent) -> HookVerdict | None:
        args = event.payload.get("arguments", {})
        if not isinstance(args, dict):
            args = {}
        key = _canonical_key(event.tool_name, args)
        if key == self._last_key:
            self._count += 1
        else:
            self._last_key = key
            self._count = 1

        raw_cmd = str(args.get("command") or "") if event.tool_name == "bash" else ""
        norm_cmd, had_output = (
            normalize_bash_command(raw_cmd) if event.tool_name == "bash" else ("", False)
        )
        if event.tool_name == "read_file":
            window_key = _read_file_target_key(args)
        elif event.tool_name == "bash":
            window_key = norm_cmd
        else:
            window_key = key
        self._recent.append((event.tool_name, window_key))

        if event.tool_name == "read_file":
            recent_same = sum(
                1 for t, wk in list(self._recent)[-10:]
                if t == "read_file" and wk == window_key
            )
            if recent_same >= 4:
                return HookVerdict(
                    allowed=False,
                    reason=(
                        "Detected repetitive read_file loop on the same file without "
                        "advancing offset/limit. Stop slicing temporary files; read the "
                        "source file directly with offset/limit or summarize findings in Python."
                    ),
                )

        if event.tool_name == "bash" and had_output and norm_cmd:
            count = self._output_cmd_counts.get(norm_cmd, 0) + 1
            self._output_cmd_counts[norm_cmd] = count
            if count >= self.limit:
                return HookVerdict(
                    allowed=False,
                    reason=(
                        "Detected repeated bash command with the same query/arguments "
                        f"(only the output path changed, repeated {count} times). "
                        "Do NOT repeat this search or script; synthesize the results "
                        "already saved and proceed to writing your deliverable or final response."
                    ),
                )

        if event.tool_name in ("bash", "run_python") and self._count == 1:
            recent_same = sum(
                1 for t, wk in self._recent
                if t == event.tool_name and wk == window_key
            )
            if recent_same >= self.limit:
                return HookVerdict(
                    allowed=False,
                    reason=(
                        f"Detected interleaved repetitive {event.tool_name} loop "
                        f"(seen {recent_same} times in recent calls). Stop repeating "
                        "the same cycle and synthesize your gathered results into the "
                        "final deliverable or response."
                    ),
                )

        is_search_call = (
            event.tool_name == "academic_search"
            or (event.tool_name == "bash" and is_search_bash_command(raw_cmd))
        )
        if is_search_call and self.max_search_calls > 0:
            self._search_calls += 1
            if self._search_calls > self.max_search_calls:
                return HookVerdict(
                    allowed=False,
                    reason=(
                        f"Per-run literature/web search limit reached ({self.max_search_calls} "
                        "searches completed). You already have sufficient saved sources — "
                        "stop searching now, analyze the saved files if needed, write your "
                        "structured report/plan, and present your final response."
                    ),
                )

        if self._count >= self.limit:
            n, limit = self._count, self.limit
            # Allow every 4th identical call through so a genuinely-idempotent
            # retry loop can make progress instead of dead-locking.
            if n % (limit + 1) == 0:
                return None
            return HookVerdict(
                allowed=False,
                reason=(
                    f"identical {event.tool_name} call repeated {n} times "
                    f"(guard limit {limit}). Inspect the previous result and "
                    "change your approach — vary the arguments or use a "
                    "different tool."
                ),
            )
        return None


def repeat_guard_from_env() -> RepeatToolCallGuard | None:
    """Build the guard from RA_REPEAT_TOOL_LIMIT (0 disables). Default 3."""
    raw = os.getenv("RA_REPEAT_TOOL_LIMIT", "3").strip()
    try:
        limit = int(raw)
    except ValueError:
        limit = 3
    if limit <= 0:
        return None
    return RepeatToolCallGuard(limit=limit)
