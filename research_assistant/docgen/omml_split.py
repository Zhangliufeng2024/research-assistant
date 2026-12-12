"""Math-and-text splitting helpers for the Word OMML converter."""

from __future__ import annotations

import re

_XML_ILLEGAL_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def sanitize_xml_text(text: str) -> str:
    """Strip XML 1.0 illegal control and surrogate characters from *text*."""
    if not text:
        return ""
    return _XML_ILLEGAL_CTRL_RE.sub("", text)


_LATEX_GREEK_MAP: dict[str, str] = {
    "alpha": "\u03b1",
    "beta": "\u03b2",
    "gamma": "\u03b3",
    "delta": "\u03b4",
    "epsilon": "\u03f5",
    "varepsilon": "\u03b5",
    "zeta": "\u03b6",
    "eta": "\u03b7",
    "theta": "\u03b8",
    "vartheta": "\u03d1",
    "iota": "\u03b9",
    "kappa": "\u03ba",
    "lambda": "\u03bb",
    "mu": "\u03bc",
    "nu": "\u03bd",
    "xi": "\u03be",
    "omicron": "\u03bf",
    "pi": "\u03c0",
    "varpi": "\u03d6",
    "rho": "\u03c1",
    "varrho": "\u03f1",
    "sigma": "\u03c3",
    "varsigma": "\u03c2",
    "tau": "\u03c4",
    "upsilon": "\u03c5",
    "phi": "\u03d5",
    "varphi": "\u03c6",
    "chi": "\u03c7",
    "psi": "\u03c8",
    "omega": "\u03c9",
    "Alpha": "\u0391",
    "Beta": "\u0392",
    "Gamma": "\u0393",
    "Delta": "\u0394",
    "Epsilon": "\u0395",
    "Zeta": "\u0396",
    "Eta": "\u0397",
    "Theta": "\u0398",
    "Iota": "\u0399",
    "Kappa": "\u039a",
    "Lambda": "\u039b",
    "Mu": "\u039c",
    "Nu": "\u039d",
    "Xi": "\u039e",
    "Omicron": "\u039f",
    "Pi": "\u03a0",
    "Rho": "\u03a1",
    "Sigma": "\u03a3",
    "Tau": "\u03a4",
    "Upsilon": "\u03a5",
    "Phi": "\u03a6",
    "Chi": "\u03a7",
    "Psi": "\u03a8",
    "Omega": "\u03a9",
}

_LATEX_OPERATOR_MAP: dict[str, str] = {
    "pm": "\u00b1",
    "mp": "\u2213",
    "times": "\u00d7",
    "div": "\u00f7",
    "cdot": "\u00b7",
    "ast": "\u2217",
    "star": "\u22c6",
    "circ": "\u2218",
    "bullet": "\u2022",
    "leq": "\u2264",
    "le": "\u2264",
    "geq": "\u2265",
    "ge": "\u2265",
    "neq": "\u2260",
    "ne": "\u2260",
    "approx": "\u2248",
    "equiv": "\u2261",
    "sim": "\u223c",
    "simeq": "\u2243",
    "cong": "\u2245",
    "propto": "\u221d",
    "ll": "\u226a",
    "gg": "\u226b",
    "infty": "\u221e",
    "sum": "\u2211",
    "prod": "\u220f",
    "int": "\u222b",
    "iint": "\u222c",
    "iiint": "\u222d",
    "oint": "\u222e",
    "partial": "\u2202",
    "nabla": "\u2207",
    "in": "\u2208",
    "notin": "\u2209",
    "ni": "\u220b",
    "subset": "\u2282",
    "subseteq": "\u2286",
    "supset": "\u2283",
    "supseteq": "\u2287",
    "cup": "\u222a",
    "cap": "\u2229",
    "emptyset": "\u2205",
    "varnothing": "\u2205",
    "forall": "\u2200",
    "exists": "\u2203",
    "neg": "\u00ac",
    "lnot": "\u00ac",
    "land": "\u2227",
    "wedge": "\u2227",
    "lor": "\u2228",
    "vee": "\u2228",
    "to": "\u2192",
    "rightarrow": "\u2192",
    "leftarrow": "\u2190",
    "leftrightarrow": "\u2194",
    "Rightarrow": "\u21d2",
    "Leftarrow": "\u21d0",
    "Leftrightarrow": "\u21d4",
    "mapsto": "\u21a6",
    "implies": "\u27f9",
    "iff": "\u27fa",
    "dots": "\u2026",
    "ldots": "\u2026",
    "cdots": "\u22ef",
    "vdots": "\u22ee",
    "ddots": "\u22f1",
    "prime": "\u2032",
    "angle": "\u2220",
    "perp": "\u22a5",
    "parallel": "\u2225",
    "triangle": "\u25b3",
    "degree": "\u00b0",
    "langle": "\u27e8",
    "rangle": "\u27e9",
    "lceil": "\u2308",
    "rceil": "\u2309",
    "lfloor": "\u230a",
    "rfloor": "\u230b",
    "hbar": "\u210f",
    "ell": "\u2113",
    "Re": "\u211c",
    "Im": "\u2111",
    "wp": "\u2118",
    "aleph": "\u2135",
}

_LATEX_SYMBOL_MAP: dict[str, str] = {**_LATEX_GREEK_MAP, **_LATEX_OPERATOR_MAP}

_LATEX_ESCAPED_SYMBOLS: dict[str, str] = {
    "{": "{",
    "}": "}",
    "%": "%",
    "&": "&",
    "_": "_",
    "$": "$",
    "#": "#",
    "|": "\u2016",
    ",": " ",
    ";": " ",
    ":": " ",
    " ": " ",
    "!": "",
    "\\": " ",
}

_MATH_FUNCTIONS: frozenset[str] = frozenset({
    "sin", "cos", "tan", "cot", "sec", "csc",
    "arcsin", "arccos", "arctan", "sinh", "cosh", "tanh",
    "log", "ln", "exp", "lim", "max", "min", "sup", "inf",
    "arg", "det", "dim", "gcd", "Pr", "mod", "bmod", "pmod",
})

_BLACKBOARD_BOLD: dict[str, str] = {
    **{chr(c): chr(0x1D538 + (c - ord("A"))) for c in range(ord("A"), ord("Z") + 1)},
    "C": "\u2102", "H": "\u210d", "N": "\u2115", "P": "\u2119",
    "Q": "\u211a", "R": "\u211d", "Z": "\u2124",
}

_NARY_COMMANDS: dict[str, tuple[str, str]] = {
    "sum": ("\u2211", "undOvr"),
    "prod": ("\u220f", "undOvr"),
    "int": ("\u222b", "subSup"),
    "iint": ("\u222c", "subSup"),
    "iiint": ("\u222d", "subSup"),
    "oint": ("\u222e", "subSup"),
}

_ACCENT_CHARS: dict[str, str] = {
    "hat": "\u0302",
    "widehat": "\u0302",
    "tilde": "\u0303",
    "widetilde": "\u0303",
    "vec": "\u20d7",
    "dot": "\u0307",
    "ddot": "\u0308",
    "check": "\u030c",
    "breve": "\u0306",
    "acute": "\u0301",
    "grave": "\u0300",
}

_SPACE_OP_CHARS: frozenset[str] = frozenset("=+-<>,;")
_SPACE_OP_COMMANDS: frozenset[str] = frozenset({
    "pm", "mp", "times", "div", "cdot", "leq", "le", "geq", "ge",
    "neq", "ne", "approx", "equiv", "sim", "simeq", "cong", "propto",
    "ll", "gg", "in", "notin", "ni", "subset", "subseteq", "supset",
    "supseteq", "cup", "cap", "to", "rightarrow", "leftarrow",
    "leftrightarrow", "Rightarrow", "Leftarrow", "Leftrightarrow",
    "mapsto", "implies", "iff", "land", "wedge", "lor", "vee",
})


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
