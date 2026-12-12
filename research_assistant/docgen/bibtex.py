"""BibTeX parsing, text cleaning, and reference formatting helpers."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

# ---------------------------------------------------------------------------
# Reference data model & LaTeX/BibTeX text cleaning
# ---------------------------------------------------------------------------

_CJK_TITLE_RE = re.compile(r"[\u4e00-\u9fff]")

_COMBINING_ACCENTS: dict[str, str] = {
    '"': "\u0308",
    "'": "\u0301",
    "`": "\u0300",
    "^": "\u0302",
    "~": "\u0303",
    ".": "\u0307",
    "c": "\u0327",
    "v": "\u030c",
    "u": "\u0306",
    "H": "\u030b",
}

_LATEX_SPECIAL_TOKENS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\{\s*\\AA\s*\}"), "Å"),
    (re.compile(r"\{\s*\\aa\s*\}"), "å"),
    (re.compile(r"\{\s*\\AE\s*\}"), "Æ"),
    (re.compile(r"\{\s*\\ae\s*\}"), "æ"),
    (re.compile(r"\{\s*\\OE\s*\}"), "Œ"),
    (re.compile(r"\{\s*\\oe\s*\}"), "œ"),
    (re.compile(r"\{\s*\\O\s*\}"), "Ø"),
    (re.compile(r"\{\s*\\o\s*\}"), "ø"),
    (re.compile(r"\{\s*\\L\s*\}"), "Ł"),
    (re.compile(r"\{\s*\\l\s*\}"), "ł"),
    (re.compile(r"\{\s*\\ss\s*\}"), "ß"),
    (re.compile(r"\\AA(?![A-Za-z])"), "Å"),
    (re.compile(r"\\aa(?![A-Za-z])"), "å"),
    (re.compile(r"\\AE(?![A-Za-z])"), "Æ"),
    (re.compile(r"\\ae(?![A-Za-z])"), "æ"),
    (re.compile(r"\\OE(?![A-Za-z])"), "Œ"),
    (re.compile(r"\\oe(?![A-Za-z])"), "œ"),
    (re.compile(r"\\O(?![A-Za-z])"), "Ø"),
    (re.compile(r"\\o(?![A-Za-z])"), "ø"),
    (re.compile(r"\\L(?![A-Za-z])"), "Ł"),
    (re.compile(r"\\l(?![A-Za-z])"), "ł"),
    (re.compile(r"\\ss(?![A-Za-z])"), "ß"),
    (re.compile(r"\\i(?![A-Za-z])"), "i"),
)

_ACCENT_BRACED_OUTER_RE = re.compile(r"\{\\([\"'`^~\.])\s*\{\s*\\?([A-Za-z])\s*\}\s*\}")
_ACCENT_BRACED_RE = re.compile(r"\{\\([\"'`^~\.])\s*\\?([A-Za-z])\s*\}")
_ACCENT_CMD_BRACED_RE = re.compile(r"\\([\"'`^~\.])\s*\{\s*\\?([A-Za-z])\s*\}")
_ACCENT_CMD_PLAIN_RE = re.compile(r"\\([\"'`^~\.])([A-Za-z])")
_ACCENT_LETTER_BRACED_RE = re.compile(r"\{\\([cvuH])\s+([A-Za-z])\s*\}")
_ACCENT_LETTER_CMD_RE = re.compile(r"\\([cvuH])\{\s*([A-Za-z])\s*\}")
# Formatting/declaration commands carry no content: drop the command, keep the
# argument. Without this, ``{\em Foo}`` loses its braces and renders literally
# as ``\emFoo`` in the .docx (P2).
_FORMATTING_CMD_RE = re.compile(
    r"\\(?:textit|textbf|textsc|textrm|textsf|texttt|textsuperscript|"
    r"textsubscript|emph|mathrm|mathit|mathbf|mathsf|mathtt|operatorname|url|"
    r"it|bf|em|sc|rm|sf|tt)(?=\s|\{)"
)


def _combine_accent(cmd: str, ch: str) -> str:
    comb = _COMBINING_ACCENTS.get(cmd)
    if not comb:
        return ch
    base = "i" if ch == "ı" else ch
    return unicodedata.normalize("NFC", base + comb)


def _clean_bibtex_text(text: str, *, is_authors: bool = False) -> str:
    """Convert common BibTeX/LaTeX markup into clean publication Unicode text."""
    if not text:
        return ""
    s = text
    for pat, repl in _LATEX_SPECIAL_TOKENS:
        s = pat.sub(repl, s)
    # 先剥格式命令（``\emph{X}`` → ``{X}``），再走重音/转义/括号清理，
    # 否则括号被移除后命令名会粘进正文（``\emphX``）。
    s = _FORMATTING_CMD_RE.sub("", s)

    for pat in (
        _ACCENT_BRACED_OUTER_RE,
        _ACCENT_BRACED_RE,
        _ACCENT_CMD_BRACED_RE,
        _ACCENT_CMD_PLAIN_RE,
        _ACCENT_LETTER_BRACED_RE,
        _ACCENT_LETTER_CMD_RE,
    ):
        s = pat.sub(lambda m: _combine_accent(m.group(1), m.group(2)), s)

    s = s.replace("\\{", "\x00LBRACE\x00").replace("\\}", "\x00RBRACE\x00")
    for esc, lit in (("\\&", "&"), ("\\%", "%"), ("\\_", "_"), ("\\$", "$"), ("\\#", "#")):
        s = s.replace(esc, lit)
    s = s.replace("{", "").replace("}", "")
    s = s.replace("\x00LBRACE\x00", "{").replace("\x00RBRACE\x00", "}")
    s = s.replace("---", "—").replace("--", "–")
    s = re.sub(r"\s+", " ", s).strip()
    if is_authors:
        s = re.sub(r"\s+and\s+others\b", " et al.", s, flags=re.IGNORECASE)
    return s


# -- author name parsing (APA / GB/T 7714) ---------------------------------

_AUTHOR_AND_RE = re.compile(r"\s+and\s+", re.IGNORECASE)
_ET_AL_RE = re.compile(
    r"(?:\s*(?:,|;|&)?\s*\b(?:et\s+al\.?|others)|\s*[，,]?\s*等)\s*$",
    re.IGNORECASE,
)
_PAGE_RANGE_RE = re.compile(r"(\d)\s*[-–—]\s*(\d)")

#: GB/T 7714-2015 document type codes (§4.2), keyed by BibTeX entry type.
_GBT_TYPE_CODES: dict[str, str] = {
    "article": "J",
    "inproceedings": "C",
    "conference": "C",
    "proceedings": "C",
    "book": "M",
    "inbook": "M",
    "incollection": "M",
    "phdthesis": "D",
    "mastersthesis": "D",
    "thesis": "D",
    "techreport": "R",
    "report": "R",
    "patent": "P",
    "standard": "S",
    "online": "EB/OL",
    "webpage": "EB/OL",
    "misc": "Z",
}


def _normalize_page_range(pages: str, dash: str = "–") -> str:
    """Normalise ``45-67`` / ``45--67`` to a single range with *dash*."""
    return _PAGE_RANGE_RE.sub(lambda m: f"{m.group(1)}{dash}{m.group(2)}", pages)


def _split_author_names(authors: str) -> tuple[list[str], bool]:
    """Split a BibTeX author field into individual names.

    Handles ``"Last, First"``, ``"First Last"``, ``;``-separated lists,
    ``and``-separated BibTeX lists, and comma-separated lists of
    ``"Last, First"`` pairs.  Never raises: unparsable input is returned
    verbatim as a single name.

    Returns:
        ``(names, has_et_al)`` where *names* are raw name strings.
    """
    text = _clean_bibtex_text(authors, is_authors=True).strip()
    if not text:
        return [], False

    has_et_al = bool(_ET_AL_RE.search(text))
    if has_et_al:
        text = _ET_AL_RE.sub("", text).strip(" ,;&")
        if not text:
            return [], True

    if _AUTHOR_AND_RE.search(text):
        chunks = _AUTHOR_AND_RE.split(text)
    elif ";" in text:
        chunks = text.split(";")
    elif "," not in text:
        chunks = [text]
    else:
        parts = [p.strip() for p in text.split(",") if p.strip()]
        if len(parts) == 1:
            chunks = parts
        elif len(parts) == 2:
            chunks = [text] if _is_single_last_first(parts[0], parts[1]) else parts
        elif (
            len(parts) % 2 == 0
            and not any(_CJK_TITLE_RE.search(p) for p in parts)
            and all(
                _is_single_last_first(parts[i], parts[i + 1])
                for i in range(0, len(parts), 2)
            )
        ):
            chunks = [f"{parts[i]}, {parts[i + 1]}" for i in range(0, len(parts), 2)]
        else:
            chunks = parts
    return [c.strip() for c in chunks if c.strip()], has_et_al


def _is_single_last_first(family: str, given: str) -> bool:
    """True when *family*, *given* plausibly form one ``Last, First`` author."""
    if _CJK_TITLE_RE.search(family) or _CJK_TITLE_RE.search(given):
        return False
    if _looks_like_given_name(given):
        return True
    # "Smith, John Paul": 1-token ASCII family name followed by multi-word given name.
    return " " not in family and family.isascii() and len(given.split()) <= 3


def _looks_like_given_name(part: str) -> bool:
    """True when *part* plausibly holds given names only (``Gunnar``, ``J. A.``)."""
    tokens = part.split()
    if not tokens:
        return False
    if len(tokens) == 1:
        return True
    return all(len(t.rstrip(".")) <= 2 for t in tokens)


def _parse_author_name(raw: str) -> tuple[str, str]:
    """Split a single raw name into ``(family, given)``.

    On parse failure the whole raw string is returned as *family* so the
    name still appears in the output instead of raising.
    """
    name = raw.strip()
    if not name:
        return "", ""
    if "," in name:
        family, _, given = name.partition(",")
        family, given = family.strip(), given.strip()
        return (family, given) if (family or given) else (name, "")
    tokens = name.split()
    if len(tokens) == 1:
        return tokens[0], ""
    return tokens[-1], " ".join(tokens[:-1])


def _initials(given: str) -> str:
    """Render a given-name string as period-separated initials."""
    out: list[str] = []
    for token in re.split(r"[\s\-]+", given):
        token = token.replace(".", "").strip()
        if not token:
            continue
        if len(token) == 1:
            out.append(f"{token.upper()}.")
        elif token.isupper() and len(token) <= 3:
            out.extend(f"{ch.upper()}." for ch in token)
        else:
            out.append(f"{token[0].upper()}.")
    return " ".join(out)


def _apa_author_list(authors: str) -> str:
    """Author segment in APA 7 order: ``Last, I. I., & Last, I. I.``"""
    names, has_et_al = _split_author_names(authors)
    rendered: list[str] = []
    for raw in names:
        family, given = _parse_author_name(raw)
        if not family and not given:
            continue
        if not family:
            rendered.append(given)
            continue
        ini = _initials(given)
        rendered.append(f"{family}, {ini}" if ini else family)
    if not rendered:
        return ""
    if has_et_al:
        return f"{rendered[0]}, et al."
    if len(rendered) == 1:
        return rendered[0]
    return ", ".join(rendered[:-1]) + ", & " + rendered[-1]


def _gbt_author_list(authors: str) -> str:
    """Author segment in GB/T 7714 order: ``Smith J, Doe A``."""
    names, has_et_al = _split_author_names(authors)
    rendered: list[str] = []
    for raw in names:
        family, given = _parse_author_name(raw)
        if not family and not given:
            continue
        if not family:
            rendered.append(given)
            continue
        if not given or _CJK_TITLE_RE.search(family):
            rendered.append(family)
            continue
        rendered.append(f"{family} {_initials(given).replace('.', '')}".strip())
    if not rendered:
        return ""
    out = ", ".join(rendered)
    return f"{out}, et al" if has_et_al else out


def _reference_style_for(template_name: str) -> str:
    """Map a template name to a reference style: ``apa``, ``gbt`` or ``ieee``."""
    name = (template_name or "").strip().lower()
    if "apa" in name:
        return "apa"
    if "gbt" in name or "gb7714" in name or "gb/t" in name or _CJK_TITLE_RE.search(name):
        return "gbt"
    return "ieee"


@dataclass
class Reference:
    """A single bibliographic reference."""
    key: str
    authors: str
    title: str
    year: int
    journal: str = ""
    volume: str = ""
    pages: str = ""
    doi: str = ""
    url: str = ""
    booktitle: str = ""
    publisher: str = ""
    ref_type: str = "article"
    issue: str = ""

    def format_numbered(self, number: int) -> str:
        """Format as a numbered reference string (IEEE-like)."""
        authors = _clean_bibtex_text(self.authors, is_authors=True)
        title = _clean_bibtex_text(self.title)
        journal = _clean_bibtex_text(self.journal)
        booktitle = _clean_bibtex_text(self.booktitle)
        pages = _clean_bibtex_text(self.pages)
        volume = _clean_bibtex_text(self.volume)

        parts = [f"[{number}]"]
        if authors:
            parts.append(f"{authors}.")
        parts.append(f'"{title}."')
        if journal:
            parts.append(f"{journal},")
        elif booktitle:
            parts.append(f"in {booktitle},")
        if volume:
            vol = f"vol. {volume}"
            if pages:
                vol += f", pp. {pages}"
            parts.append(f"{vol},")
        elif pages:
            parts.append(f"pp. {pages},")
        parts.append(f"{self.year}.")
        if self.doi:
            parts.append(f"DOI: {self.doi}")
        return " ".join(parts)

    def format_ieee(self, number: int) -> str:
        """Format as ``[n] A. Author, "Title," Journal, vol. X, pp. a–b, Year.``"""
        return self.format_numbered(number)

    def format_apa_year(self, number: int | None = None) -> str:
        """Format as an APA 7 author–year entry.

        ``Author, A. A., & Author, B. B. (2020). Title. Journal, 12(3), 45–67.``

        Args:
            number: Accepted for API symmetry with the numbered styles and
                intentionally ignored — APA references carry no ``[n]`` label.
        """
        authors = _apa_author_list(self.authors)
        title = _clean_bibtex_text(self.title)
        journal = _clean_bibtex_text(self.journal)
        booktitle = _clean_bibtex_text(self.booktitle)
        publisher = _clean_bibtex_text(self.publisher)
        volume = _clean_bibtex_text(self.volume)
        issue = _clean_bibtex_text(self.issue)
        pages = _normalize_page_range(_clean_bibtex_text(self.pages), "–")
        year = f"({self.year})" if self.year else "(n.d.)"

        parts: list[str] = [f"{authors} {year}." if authors else f"{year}."]
        if title:
            parts.append(f"{title}.")

        if journal:
            segment = journal
            if volume:
                segment += f", {volume}"
                if issue:
                    segment += f"({issue})"
            if pages:
                segment += f", {pages}"
            parts.append(f"{segment}.")
        elif booktitle:
            segment = f"In {booktitle}"
            if pages:
                segment += f" (pp. {pages})"
            parts.append(f"{segment}.")
            if publisher:
                parts.append(f"{publisher}.")
        elif publisher:
            parts.append(f"{publisher}.")

        if self.doi:
            parts.append(f"https://doi.org/{self.doi}")
        elif self.url:
            parts.append(self.url)
        return " ".join(parts)

    def format_gbt7714(self, number: int) -> str:
        """Format as ``[1] 作者. 题名[J]. 刊名, 2020, 12(3): 45-67.``"""
        authors = _gbt_author_list(self.authors)
        title = _clean_bibtex_text(self.title)
        journal = _clean_bibtex_text(self.journal)
        booktitle = _clean_bibtex_text(self.booktitle)
        publisher = _clean_bibtex_text(self.publisher)
        volume = _clean_bibtex_text(self.volume)
        issue = _clean_bibtex_text(self.issue)
        pages = _normalize_page_range(_clean_bibtex_text(self.pages), "-")
        code = _GBT_TYPE_CODES.get(self.ref_type.lower(), "Z")
        year = str(self.year) if self.year else "n.d."
        year_sep = "" if year.endswith(".") else "."

        out = f"[{number}]"
        if authors:
            out += f" {authors}."
        else:
            out += " 佚名." if _CJK_TITLE_RE.search(title) else " Anon."
        if title:
            out += f" {title}[{code}]."

        if journal:
            segment = f"{journal}, {year}"
            if volume:
                segment += f", {volume}"
                if issue:
                    segment += f"({issue})"
            if pages:
                segment += f": {pages}"
            out += f" {segment}."
        elif booktitle:
            segment = f"//{booktitle}, {year}"
            if pages:
                segment += f": {pages}"
            out += f" {segment}."
        elif publisher:
            out += f" {publisher}, {year}{year_sep}"
        else:
            out += f" {year}{year_sep}"
        if self.doi:
            out += f" DOI: {self.doi}."
        return out

    def format_for_template(self, template_name: str, number: int) -> str:
        """Render this reference with the style implied by *template_name*."""
        style = _reference_style_for(template_name)
        if style == "apa":
            return self.format_apa_year(number)
        if style == "gbt":
            return self.format_gbt7714(number)
        return self.format_ieee(number)


def _format_apa_intext(ref: Reference) -> str:
    """Render an APA 7 in-text citation label such as ``'Smith, 2024'``."""
    names, has_et_al = _split_author_names(ref.authors)
    surnames: list[str] = []
    for raw in names:
        family, given = _parse_author_name(raw)
        surname = family or given
        if surname:
            surnames.append(surname)

    year_str = str(ref.year) if ref.year else "n.d."
    if not surnames:
        label = "佚名" if _CJK_TITLE_RE.search(ref.title or "") else "Anon."
        return f"{label}, {year_str}"

    is_zh = any(_CJK_TITLE_RE.search(s) for s in surnames)
    if has_et_al or len(surnames) >= 3:
        return f"{surnames[0]}等, {year_str}" if is_zh else f"{surnames[0]} et al., {year_str}"
    if len(surnames) == 2:
        return f"{surnames[0]} & {surnames[1]}, {year_str}"
    return f"{surnames[0]}, {year_str}"


# ---------------------------------------------------------------------------
# BibTeX parser (brace-depth entry + field scanners)
# ---------------------------------------------------------------------------

# Locates the *start* of a field: the name and its ``=``.  The value body is
# then consumed by a brace-depth scanner (_parse_fields), because a single
# regex cannot match nested braces such as ``title = {Deep {Learning} ...}``.
_FIELD_NAME_RE = re.compile(r"(\w+)\s*=\s*")


def _scan_braced_value(text: str, start: int) -> tuple[str, int] | None:
    """Scan a ``{...}`` value starting at *start* (which points at ``{``).

    Tracks brace depth so nested braces are kept verbatim in the returned
    inner text; ``\\{`` / ``\\}`` escapes count as literal characters.
    Returns ``(inner_text, index_past_closing_brace)``, or None when the
    value is never terminated.
    """
    depth = 0
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2  # escaped char (e.g. \{ or \\) is literal
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1 : i], i + 1
        i += 1
    return None


def _scan_quoted_value(text: str, start: int) -> tuple[str, int] | None:
    """Scan a ``"..."`` value starting at *start* (which points at ``"``).

    Braces inside quotes are literal characters; ``\\"`` escapes are honoured.
    Returns ``(inner_text, index_past_closing_quote)``, or None when the
    value is never terminated.
    """
    i = start + 1
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == '"':
            return text[start + 1 : i], i + 1
        i += 1
    return None


def _scan_bare_value(text: str, start: int) -> tuple[str, int]:
    """Scan a bare (unbraced, unquoted) value such as ``volume = 17`` or a macro name.

    Reads until a ``,``, ``#``, or newline and returns the stripped token plus
    the index at the terminator.
    """
    i = start
    n = len(text)
    while i < n and text[i] not in ",#\n":
        i += 1
    return text[start:i].strip(), i


def _scan_value_part(
    body: str,
    pos: int,
    macros: dict[str, str] | None = None,
) -> tuple[str, int] | None:
    """Scan one BibTeX value part (braced, quoted, or bare/macro) at *pos*."""
    n = len(body)
    while pos < n and body[pos].isspace():
        pos += 1
    if pos >= n:
        return None
    ch = body[pos]
    if ch == "{":
        return _scan_braced_value(body, pos)
    if ch == '"':
        return _scan_quoted_value(body, pos)
    if ch not in ",#":
        raw, next_pos = _scan_bare_value(body, pos)
        if macros and raw and raw.lower() in macros:
            return macros[raw.lower()], next_pos
        return raw, next_pos
    return None


def _parse_fields(body: str, macros: dict[str, str] | None = None) -> dict[str, str]:
    """Extract ``name = value`` pairs from one BibTeX entry body.

    Supports ``@string`` macro expansion and ``#`` string concatenation.
    Brace-delimited values support nested braces -- only the outermost
    delimiters are stripped, matching standard BibTeX protection semantics.
    Quoted values treat braces as literal characters.  Mildly malformed
    input (an unterminated value) skips that field instead of raising.
    """
    fields: dict[str, str] = {}
    pos = 0
    n = len(body)
    while pos < n:
        m = _FIELD_NAME_RE.match(body, pos)
        if m is None:
            pos += 1
            continue
        name = m.group(1).lower()
        i = m.end()  # trailing \s* in the pattern consumes leading whitespace

        first = _scan_value_part(body, i, macros)
        if first is None:
            ch = body[i] if i < n else ""
            if ch in ("{", '"'):
                break  # unterminated value: skip it; nothing sane follows
            pos = m.end()
            continue

        parts = [first[0]]
        pos = first[1]

        # Handle BibTeX `#` concatenation: e.g. `journal = icml # " (Workshop)"`
        while pos < n:
            j = pos
            while j < n and body[j].isspace():
                j += 1
            if j < n and body[j] == "#":
                nxt = _scan_value_part(body, j + 1, macros)
                if nxt is None:
                    pos = j + 1
                    break
                parts.append(nxt[0])
                pos = nxt[1]
            else:
                break

        fields[name] = "".join(parts).strip()
    return fields


_AT_ENTRY_RE = re.compile(r"@(\w+)\s*\{", re.DOTALL)
_FALLBACK_ENTRY_END_RE = re.compile(r"\n\s*\}")


def parse_bibtex(bib_path: str) -> list[Reference]:
    """Parse a .bib file into a list of Reference objects using brace-depth scanning."""
    path = Path(bib_path)
    if not path.exists():
        return []

    try:
        raw = path.read_bytes()
    except OSError:
        return []

    # 解码兜底：UTF-8 失败时尝试 GB18030（中文存量 .bib 常见），最后以
    # 替换字符兜底——旧实现直接 ``return []``，一个非 UTF-8 字节就静默
    # 丢掉整份参考文献（P2）。
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings: tuple[str, ...] = ("utf-16", "utf-8-sig", "gb18030")
    else:
        encodings = ("utf-8-sig", "gb18030")
    text: str | None = None
    for enc in encodings:
        try:
            text = raw.decode(enc)
            break
        except (UnicodeDecodeError, LookupError):
            continue
    if text is None:
        text = raw.decode("utf-8", errors="replace")

    refs: list[Reference] = []
    macros: dict[str, str] = {}
    pos = 0
    n = len(text)
    while pos < n:
        match = _AT_ENTRY_RE.search(text, pos)
        if match is None:
            break
        ref_type = match.group(1).lower()
        brace_pos = match.end() - 1
        scanned = _scan_braced_value(text, brace_pos)
        if scanned is None:
            fallback_end = _FALLBACK_ENTRY_END_RE.search(text, brace_pos)
            if fallback_end is None:
                pos = match.end()
                continue
            inner = text[brace_pos + 1 : fallback_end.start()]
            next_pos = fallback_end.end()
        else:
            inner, next_pos = scanned
        pos = next_pos

        if ref_type == "string":
            for k, v in _parse_fields(inner, macros=macros).items():
                macros[k.lower()] = v
            continue
        if ref_type in {"comment", "preamble"}:
            continue

        comma_idx = inner.find(",")
        if comma_idx == -1:
            continue
        key = inner[:comma_idx].strip()
        if not key:
            continue
        body = inner[comma_idx + 1 :]

        fields = _parse_fields(body, macros=macros)

        year_str = fields.get("year", "0")
        try:
            year = int(year_str)
        except ValueError:
            year = 0

        refs.append(Reference(
            key=key,
            authors=fields.get("author", ""),
            title=fields.get("title", ""),
            year=year,
            journal=fields.get("journal", ""),
            volume=fields.get("volume", ""),
            pages=fields.get("pages", ""),
            doi=fields.get("doi", ""),
            url=fields.get("url", ""),
            booktitle=fields.get("booktitle", ""),
            publisher=fields.get("publisher", ""),
            ref_type=ref_type,
            issue=fields.get("number", "") or fields.get("issue", ""),
        ))

    return refs
