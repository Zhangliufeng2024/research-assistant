"""Math-and-text splitting helpers for the Word OMML converter."""

from __future__ import annotations

import re

_LEADING_NUMBER_RE = re.compile(r"^\d+(?:,\d{3})*(?:\.\d+)?")
_CURRENCY_PREFIX_RE = re.compile(
    r"^\d+(?:,\d{3})*(?:\.\d+)?\s+(?P<rest>.+)$",
)
_MATH_OPERATORS = frozenset("+-=^_\\*/<>")
_TRAILING_BRIDGE_PUNCT = ("(", "–", "—", "-", "/", ",")


def _has_unmatched_open_paren(text: str) -> bool:
    depth = 0
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
    return depth > 0


def _is_currency_span(inner: str) -> bool:
    """Return True when candidate ``$...$`` content looks like currency rather than math."""
    if not _LEADING_NUMBER_RE.match(inner):
        return False
    if _has_unmatched_open_paren(inner) or inner.rstrip().endswith(_TRAILING_BRIDGE_PUNCT):
        return True
    match = _CURRENCY_PREFIX_RE.match(inner)
    if match:
        rest = match.group("rest")
        if not any(op in rest for op in _MATH_OPERATORS) and re.search(r"[A-Za-z]{2,}", rest):
            return True
    return False


def _split_math_and_text(text: str) -> list[tuple[str, str]]:
    """Split *text* into ``('text'|'code'|'inline_math'|'display_math', content)`` segments.

    Preserves escaped ``\\$`` (rendered as literal ``$``) and currency amounts
    such as ``$100`` or ``$50.5`` (including pairs like ``$100 to $200`` or
    ``$50.5 ($x$ items)``) while extracting valid ``$...$`` and ``$$...$$`` spans.
    """
    segments: list[tuple[str, str]] = []
    buf: list[str] = []
    n = len(text)
    i = 0

    def _flush() -> None:
        if buf:
            segments.append(("text", "".join(buf)))
            buf.clear()

    while i < n:
        ch = text[i]

        # Backtick code span: keep literal without interpreting $ inside it.
        if ch == "`":
            end_bt = text.find("`", i + 1)
            if end_bt != -1 and "\n" not in text[i + 1 : end_bt]:
                _flush()
                segments.append(("code", text[i + 1 : end_bt]))
                i = end_bt + 1
                continue
            buf.append(ch)
            i += 1
            continue

        # Escaped dollar sign (\$ -> literal $) or escaped backslash (\\).
        if ch == "\\" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "$":
                buf.append("$")
                i += 2
                continue
            if nxt == "\\":
                buf.append("\\\\")
                i += 2
                continue
            buf.append(ch)
            i += 1
            continue

        # Inline $$...$$ display math span.
        if text.startswith("$$", i):
            k = i + 2
            found_end = -1
            while k < n - 1:
                if text[k] == "\\":
                    k += 2
                    continue
                if text.startswith("$$", k):
                    found_end = k
                    break
                k += 1
            if found_end > i + 2:
                _flush()
                segments.append(("display_math", text[i + 2 : found_end].strip()))
                i = found_end + 2
                continue
            buf.append("$$")
            i += 2
            continue

        # Candidate inline $...$ span.
        if ch == "$":
            if i + 1 >= n or text[i + 1].isspace():
                buf.append(ch)
                i += 1
                continue

            k = i + 1
            matched_end = -1
            while k < n:
                ck = text[k]
                if ck == "\\":
                    k += 2
                    continue
                if ck == "$":
                    # Double $$ or whitespace before $ or digit after $ -> not a valid closer.
                    if (
                        text.startswith("$$", k)
                        or text[k - 1].isspace()
                        or (k + 1 < n and text[k + 1].isdigit())
                    ):
                        break
                    inner = text[i + 1 : k]
                    if _is_currency_span(inner):
                        break
                    matched_end = k
                    break
                k += 1

            if matched_end != -1:
                _flush()
                segments.append(("inline_math", text[i + 1 : matched_end]))
                i = matched_end + 1
                continue

            buf.append(ch)
            i += 1
            continue

        buf.append(ch)
        i += 1

    _flush()
    return segments


_MD_TOKEN_SPLIT_RE = re.compile(r"(\*\*\*|\*\*|\*|\n)")


def _is_infix_space_delim(tokens: list[tuple[str, str]], idx: int) -> bool:
    prev_space = idx > 0 and tokens[idx - 1][0] == "text" and tokens[idx - 1][1][-1].isspace()
    next_space = (
        idx + 1 < len(tokens)
        and tokens[idx + 1][0] == "text"
        and tokens[idx + 1][1][0].isspace()
    )
    return prev_space and next_space


def _find_closing_delim(tokens: list[tuple[str, str]], start: int, delim: str) -> int:
    for j in range(start + 1, len(tokens)):
        tk, tv = tokens[j]
        if tk in ("newline", "display_math"):
            return -1
        if tk == "delim" and tv == delim and not _is_infix_space_delim(tokens, j):
            if j > start + 1:
                return j
    return -1
