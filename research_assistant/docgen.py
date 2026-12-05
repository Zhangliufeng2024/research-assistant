"""Document generation helpers for creating Word (.docx) documents.

Provides PaperBuilder — a high-level API for constructing scientific papers
with professional formatting, figure embedding, tables, numbered references,
cross-referencing, and venue-specific templates.
"""

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

# ---------------------------------------------------------------------------
# Document template system
# ---------------------------------------------------------------------------

@dataclass
class DocumentTemplate:
    """Defines page layout, fonts, and formatting for a venue/style."""

    name: str
    display_name: str

    page_width: float = 8.5
    page_height: float = 11.0
    margin_top: float = 1.0
    margin_bottom: float = 1.0
    margin_left: float = 1.0
    margin_right: float = 1.0

    body_font: str = "Times New Roman"
    body_font_size: float = 11.0
    line_spacing: float = 1.15
    space_after_paragraph: float = 6.0

    heading_font: str = "Times New Roman"
    heading1_size: float = 14.0
    heading2_size: float = 12.0
    heading3_size: float = 11.0
    heading_color: tuple[int, int, int] = (0, 0, 0)
    heading_numbered: bool = False

    title_font_size: float = 16.0
    author_font_size: float = 12.0

    abstract_font_size: float = 10.0
    abstract_indent: float = 0.5
    abstract_italic: bool = True

    caption_font_size: float = 10.0
    reference_font_size: float = 10.0

    columns: int = 1

    figure_width: float = 5.5


TEMPLATES: dict[str, DocumentTemplate] = {
    "default": DocumentTemplate(
        name="default",
        display_name="Default (Letter, single column)",
    ),
    "ieee_journal": DocumentTemplate(
        name="ieee_journal",
        display_name="IEEE Transactions Journal",
        margin_top=0.75,
        margin_bottom=0.75,
        margin_left=0.625,
        margin_right=0.625,
        body_font_size=10.0,
        line_spacing=1.0,
        space_after_paragraph=4.0,
        heading1_size=12.0,
        heading2_size=10.0,
        heading3_size=10.0,
        heading_numbered=True,
        title_font_size=24.0,
        author_font_size=11.0,
        abstract_font_size=9.0,
        abstract_indent=0.0,
        abstract_italic=True,
        caption_font_size=8.0,
        reference_font_size=8.0,
        columns=2,
        figure_width=3.25,
    ),
    "ieee_conference": DocumentTemplate(
        name="ieee_conference",
        display_name="IEEE Conference",
        margin_top=0.75,
        margin_bottom=1.0,
        margin_left=0.625,
        margin_right=0.625,
        body_font_size=10.0,
        line_spacing=1.0,
        space_after_paragraph=4.0,
        heading1_size=12.0,
        heading2_size=10.0,
        heading3_size=10.0,
        heading_numbered=True,
        title_font_size=24.0,
        author_font_size=11.0,
        abstract_font_size=9.0,
        abstract_indent=0.0,
        abstract_italic=True,
        caption_font_size=8.0,
        reference_font_size=8.0,
        columns=2,
        figure_width=3.25,
    ),
    "nature": DocumentTemplate(
        name="nature",
        display_name="Nature Article",
        body_font="Arial",
        body_font_size=11.0,
        line_spacing=1.5,
        space_after_paragraph=6.0,
        heading_font="Arial",
        heading1_size=14.0,
        heading2_size=12.0,
        heading3_size=11.0,
        heading_numbered=False,
        title_font_size=18.0,
        author_font_size=12.0,
        abstract_font_size=10.0,
        abstract_indent=0.0,
        abstract_italic=False,
        caption_font_size=10.0,
        reference_font_size=9.0,
        columns=1,
        figure_width=5.5,
    ),
    "apa7": DocumentTemplate(
        name="apa7",
        display_name="APA 7th Edition",
        margin_top=1.0,
        margin_bottom=1.0,
        margin_left=1.0,
        margin_right=1.0,
        body_font="Times New Roman",
        body_font_size=12.0,
        line_spacing=2.0,
        space_after_paragraph=0.0,
        heading_font="Times New Roman",
        heading1_size=12.0,
        heading2_size=12.0,
        heading3_size=12.0,
        heading_numbered=False,
        title_font_size=12.0,
        author_font_size=12.0,
        abstract_font_size=12.0,
        abstract_indent=0.5,
        abstract_italic=False,
        caption_font_size=12.0,
        reference_font_size=12.0,
        columns=1,
        figure_width=5.5,
    ),
    "asce": DocumentTemplate(
        name="asce",
        display_name="ASCE Journal",
        margin_top=1.0,
        margin_bottom=1.0,
        margin_left=1.0,
        margin_right=1.0,
        body_font="Times New Roman",
        body_font_size=12.0,
        line_spacing=2.0,
        space_after_paragraph=0.0,
        heading_font="Times New Roman",
        heading1_size=12.0,
        heading2_size=12.0,
        heading3_size=12.0,
        heading_numbered=False,
        title_font_size=14.0,
        author_font_size=12.0,
        abstract_font_size=12.0,
        abstract_indent=0.5,
        abstract_italic=False,
        caption_font_size=10.0,
        reference_font_size=10.0,
        columns=1,
        figure_width=5.5,
    ),
    "elsevier": DocumentTemplate(
        name="elsevier",
        display_name="Elsevier Journal",
        margin_top=1.0,
        margin_bottom=1.0,
        margin_left=1.0,
        margin_right=1.0,
        body_font="Times New Roman",
        body_font_size=11.0,
        line_spacing=1.5,
        space_after_paragraph=6.0,
        heading_font="Times New Roman",
        heading1_size=14.0,
        heading2_size=12.0,
        heading3_size=11.0,
        heading_numbered=True,
        title_font_size=17.0,
        author_font_size=12.0,
        abstract_font_size=10.0,
        abstract_indent=0.0,
        abstract_italic=False,
        caption_font_size=9.0,
        reference_font_size=9.0,
        columns=1,
        figure_width=5.5,
    ),
    "gbt7714": DocumentTemplate(
        name="gbt7714",
        display_name="GB/T 7714-2015 (中文期刊)",
        margin_top=1.0,
        margin_bottom=1.0,
        margin_left=1.0,
        margin_right=1.0,
        body_font="宋体",
        body_font_size=12.0,
        line_spacing=1.5,
        space_after_paragraph=6.0,
        heading_font="黑体",
        heading1_size=15.0,
        heading2_size=13.0,
        heading3_size=12.0,
        heading_numbered=True,
        title_font_size=18.0,
        author_font_size=12.0,
        abstract_font_size=10.5,
        abstract_indent=0.0,
        abstract_italic=False,
        caption_font_size=10.5,
        reference_font_size=10.5,
        columns=1,
        figure_width=5.5,
    ),
}


def get_template(name: str) -> DocumentTemplate:
    """Return a template by name.  Falls back to 'default' for unknown names."""
    return TEMPLATES.get(name, TEMPLATES["default"])


def list_templates() -> list[str]:
    """Return all available template names."""
    return list(TEMPLATES.keys())


# ---------------------------------------------------------------------------
# Cross-reference manager
# ---------------------------------------------------------------------------

_REF_PATTERN = re.compile(r"\{ref:([^}]+)\}")


@dataclass
class _RefEntry:
    ref_type: str   # "Figure", "Table", "Section"
    number: int | str     # 1, 2, "1.2", ...
    title: str = "" # optional display text


class CrossReferenceManager:
    """Tracks labels for figures, tables, and sections and resolves {ref:label} markers."""

    def __init__(self) -> None:
        self._entries: dict[str, _RefEntry] = {}

    def register(self, label: str, ref_type: str, number: int | str, title: str = "") -> None:
        self._entries[label] = _RefEntry(ref_type=ref_type, number=number, title=title)

    def get(self, label: str) -> _RefEntry | None:
        return self._entries.get(label)

    def format_ref(self, label: str) -> str:
        entry = self._entries.get(label)
        if entry is None:
            return f"[??{label}]"
        return f"{entry.ref_type} {entry.number}"

    def resolve(self, text: str) -> str:
        """Replace all {ref:label} markers in *text* with formatted references."""
        def _repl(m: re.Match) -> str:
            return self.format_ref(m.group(1))
        return _REF_PATTERN.sub(_repl, text)


# ---------------------------------------------------------------------------
# Reference data model
# ---------------------------------------------------------------------------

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


_CJK_TITLE_RE = re.compile(r"[\u4e00-\u9fff]")
_INLINE_MD_RE = re.compile(r"(\*\*[^*\n]+?\*\*|\*[^*\n]+?\*|`[^`\n]+?`)")
_FIG_CAP_PREFIX_RE = re.compile(r"^(?:Figure|Fig\.?|图)\s*\d+(?:\.\d+)?\s*[\.:：、]?\s*", re.IGNORECASE)
_TAB_CAP_PREFIX_RE = re.compile(r"^(?:Table|Tab\.?|表)\s*\d+(?:\.\d+)?\s*[\.:：、]?\s*", re.IGNORECASE)
_ANGLE_CITE_RE = re.compile(r"<<([^>\n]{1,200})>>")
_BRACKET_CITE_RE = re.compile(r"\[([^\]\n]{1,200})\]")
_ADJACENT_NUM_CITE_RE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]\s*\[(\d+(?:\s*,\s*\d+)*)\]")
_ADJACENT_APA_CITE_RE = re.compile(
    r"\(([^()\n]+,\s*(?:\d{4}|n\.d\.))\)\s*\(([^()\n]+,\s*(?:\d{4}|n\.d\.))\)"
)


def _is_cjk(text: str) -> bool:
    return len(_CJK_TITLE_RE.findall(text or "")) >= 4


def _strip_caption_prefix(caption: str, kind: str) -> str:
    text = (caption or "").strip()
    pat = _FIG_CAP_PREFIX_RE if kind == "figure" else _TAB_CAP_PREFIX_RE
    # Strip twice in case an input already carries "Table 1. 表1 ..."
    for _ in range(2):
        stripped = pat.sub("", text).strip()
        if stripped == text:
            break
        text = stripped
    return text or (caption or "").strip()


def _set_east_asia_font(target, ea_font: str) -> None:
    """Attach an East-Asian font face (`w:eastAsia`) on a style or run."""
    rpr = target._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.insert(0, rfonts)
    rfonts.set(qn("w:eastAsia"), ea_font)


def _apply_three_line_borders(table) -> None:
    """Apply clean academic three-line borders (top, header-bottom, table-bottom)."""
    tbl_pr = table._tbl.tblPr
    existing = tbl_pr.find(qn("w:tblBorders"))
    if existing is not None:
        tbl_pr.remove(existing)
    borders = tbl_pr.makeelement(qn("w:tblBorders"), {})
    for side, attrs in (
        ("top", {"val": "single", "sz": "12", "space": "0", "color": "000000"}),
        ("bottom", {"val": "single", "sz": "12", "space": "0", "color": "000000"}),
        ("left", {"val": "none"}),
        ("right", {"val": "none"}),
        ("insideH", {"val": "none"}),
        ("insideV", {"val": "none"}),
    ):
        el = borders.makeelement(qn(f"w:{side}"), {qn(f"w:{k}"): v for k, v in attrs.items()})
        borders.append(el)
    tbl_pr.append(borders)

    if table.rows:
        for cell in table.rows[0].cells:
            tc_pr = cell._element.get_or_add_tcPr()
            old_b = tc_pr.find(qn("w:tcBorders"))
            if old_b is not None:
                tc_pr.remove(old_b)
            tc_b = tc_pr.makeelement(qn("w:tcBorders"), {})
            bot = tc_b.makeelement(
                qn("w:bottom"),
                {
                    qn("w:val"): "single",
                    qn("w:sz"): "6",
                    qn("w:space"): "0",
                    qn("w:color"): "000000",
                },
            )
            tc_b.append(bot)
            tc_pr.append(tc_b)


# ---------------------------------------------------------------------------
# LaTeX to Word OMML converter
# ---------------------------------------------------------------------------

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
    "R": "\u211d",
    "N": "\u2115",
    "Z": "\u2124",
    "Q": "\u211a",
    "C": "\u2102",
    "E": "\U0001d53c",
    "P": "\u2119",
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

_OMML_R_TAG = qn("m:r")
_OMML_RPR_TAG = qn("m:rPr")
_OMML_T_TAG = qn("m:t")
_OMML_STY_TAG = qn("m:sty")
_OMML_VAL_ATTR = qn("m:val")
_XML_SPACE_ATTR = qn("xml:space")


def _make_m_run(text: str, style: str | None = None) -> Any:
    """Build an OMML ``<m:r>`` run element containing ``<m:t>text</m:t>``."""
    r = OxmlElement("m:r")
    if style is not None:
        rpr = OxmlElement("m:rPr")
        sty = OxmlElement("m:sty")
        sty.set(_OMML_VAL_ATTR, style)
        rpr.append(sty)
        r.append(rpr)
    t = OxmlElement("m:t")
    t.text = text
    if text and (text[0].isspace() or text[-1].isspace()):
        t.set(_XML_SPACE_ATTR, "preserve")
    r.append(t)
    return r


def _run_style(el: Any) -> str | None:
    rpr = el.find(_OMML_RPR_TAG)
    if rpr is None:
        return None
    sty = rpr.find(_OMML_STY_TAG)
    return sty.get(_OMML_VAL_ATTR) if sty is not None else None


def _coalesce_omml_runs(nodes: list[Any]) -> list[Any]:
    """Merge adjacent ``<m:r>`` elements sharing identical ``<m:rPr>`` styling."""
    out: list[Any] = []
    for node in nodes:
        if (
            out
            and node.tag == _OMML_R_TAG
            and out[-1].tag == _OMML_R_TAG
            and _run_style(out[-1]) == _run_style(node)
        ):
            prev_t = out[-1].find(_OMML_T_TAG)
            cur_t = node.find(_OMML_T_TAG)
            if prev_t is not None and cur_t is not None:
                merged = (prev_t.text or "") + (cur_t.text or "")
                prev_t.text = merged
                if merged and (merged[0].isspace() or merged[-1].isspace()):
                    prev_t.set(_XML_SPACE_ATTR, "preserve")
                continue
        out.append(node)
    return out


def _append_omml_children(parent: Any, nodes: list[Any]) -> None:
    for child in _coalesce_omml_runs(nodes):
        parent.append(child)


def _apply_style_to_nodes(nodes: list[Any], style: str) -> list[Any]:
    out: list[Any] = []
    for node in nodes:
        if node.tag == _OMML_R_TAG and _run_style(node) is None:
            t_el = node.find(_OMML_T_TAG)
            txt = (t_el.text or "") if t_el is not None else ""
            out.append(_make_m_run(txt, style=style))
        else:
            out.append(node)
    return out


def _build_script_element(
    base: list[Any],
    sub: list[Any] | None,
    sup: list[Any] | None,
) -> Any:
    """Wrap *base* with subscript and/or superscript in ``<m:sSub>`` / ``<m:sSup>`` / ``<m:sSubSup>``."""
    if sub is not None and sup is not None:
        el = OxmlElement("m:sSubSup")
        e = OxmlElement("m:e")
        _append_omml_children(e, base)
        sub_el = OxmlElement("m:sub")
        _append_omml_children(sub_el, sub)
        sup_el = OxmlElement("m:sup")
        _append_omml_children(sup_el, sup)
        el.append(e)
        el.append(sub_el)
        el.append(sup_el)
        return el
    if sub is not None:
        el = OxmlElement("m:sSub")
        e = OxmlElement("m:e")
        _append_omml_children(e, base)
        sub_el = OxmlElement("m:sub")
        _append_omml_children(sub_el, sub)
        el.append(e)
        el.append(sub_el)
        return el
    el = OxmlElement("m:sSup")
    e = OxmlElement("m:e")
    _append_omml_children(e, base)
    sup_el = OxmlElement("m:sup")
    _append_omml_children(sup_el, sup or [])
    el.append(e)
    el.append(sup_el)
    return el


class _LatexOmmlParser:
    """Minimal recursive-descent parser converting LaTeX math into OMML XML nodes."""

    def __init__(self, src: str) -> None:
        self.src = src
        self.n = len(src)
        self.pos = 0

    def parse(self) -> list[Any]:
        return _coalesce_omml_runs(self._parse_sequence(stop_at=None))

    def _skip_ws(self) -> bool:
        skipped = False
        while self.pos < self.n and self.src[self.pos].isspace():
            self.pos += 1
            skipped = True
        return skipped

    def _peek_is_operator(self) -> bool:
        if self.pos >= self.n:
            return False
        ch = self.src[self.pos]
        if ch in _SPACE_OP_CHARS:
            return True
        if ch == "\\":
            j = self.pos + 1
            while j < self.n and self.src[j].isalpha():
                j += 1
            return self.src[self.pos + 1 : j] in _SPACE_OP_COMMANDS
        return False

    def _read_braced_literal(self) -> str:
        """Read ``{...}`` verbatim (preserving whitespace) or one non-brace char."""
        self._skip_ws()
        if self.pos >= self.n:
            return ""
        if self.src[self.pos] != "{":
            ch = self.src[self.pos]
            self.pos += 1
            return ch
        self.pos += 1
        start = self.pos
        depth = 1
        while self.pos < self.n and depth > 0:
            c = self.src[self.pos]
            if c == "\\":
                self.pos += 2
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    txt = self.src[start:self.pos]
                    self.pos += 1
                    return txt
            self.pos += 1
        return self.src[start : self.pos]

    def _parse_sequence(self, stop_at: str | None = None) -> list[Any]:
        items: list[Any] = []
        pending_space = False
        prev_was_alpha_cmd = False
        prev_is_op = False

        while self.pos < self.n:
            ch = self.src[self.pos]
            if stop_at is not None and ch == stop_at:
                self.pos += 1
                break
            if ch.isspace():
                self._skip_ws()
                if items:
                    pending_space = True
                continue
            if ch == "}" and stop_at is None:
                # Stray closing brace in mildly malformed input: skip without aborting.
                self.pos += 1
                continue

            next_is_op = self._peek_is_operator()
            if (
                pending_space
                and items
                and ch not in ("_", "^", "{", "}", "]")
                and (not prev_was_alpha_cmd or prev_is_op or next_is_op)
            ):
                items.append(_make_m_run(" "))
            pending_space = False

            nodes, was_alpha_cmd, is_op = self._parse_atom_with_scripts()
            items.extend(nodes)
            prev_was_alpha_cmd = was_alpha_cmd
            prev_is_op = is_op

        return items

    def _parse_atom_with_scripts(self) -> tuple[list[Any], bool, bool]:
        base, was_alpha_cmd, is_op = self._parse_atom()

        # Handle attached _sub and ^sup (in either order, plus chained scripts).
        while True:
            sub_nodes: list[Any] | None = None
            sup_nodes: list[Any] | None = None
            consumed_script = False

            while True:
                saved_pos = self.pos
                self._skip_ws()
                if self.pos >= self.n:
                    self.pos = saved_pos
                    break
                op = self.src[self.pos]
                if op == "_" and sub_nodes is None:
                    self.pos += 1
                    sub_nodes = self._parse_arg()
                    consumed_script = True
                elif op == "^" and sup_nodes is None:
                    self.pos += 1
                    sup_nodes = self._parse_arg()
                    consumed_script = True
                else:
                    self.pos = saved_pos
                    break

            if not consumed_script:
                break
            base = [_build_script_element(base, sub_nodes, sup_nodes)]
            was_alpha_cmd = False
            is_op = False

        return base, was_alpha_cmd, is_op

    def _parse_arg(self) -> list[Any]:
        self._skip_ws()
        if self.pos >= self.n:
            return []
        ch = self.src[self.pos]
        if ch == "{":
            self.pos += 1
            return self._parse_sequence(stop_at="}")
        if ch == "\\":
            nodes, _, _ = self._parse_atom()
            return nodes
        self.pos += 1
        return [_make_m_run(ch)]

    def _parse_delimiter_token(self) -> str:
        self._skip_ws()
        if self.pos >= self.n:
            return ""
        ch = self.src[self.pos]
        if ch == ".":
            self.pos += 1
            return ""
        if ch == "\\":
            self.pos += 1
            if self.pos >= self.n:
                return ""
            nxt = self.src[self.pos]
            if not nxt.isalpha():
                self.pos += 1
                return _LATEX_ESCAPED_SYMBOLS.get(nxt, nxt)
            start = self.pos
            while self.pos < self.n and self.src[self.pos].isalpha():
                self.pos += 1
            cmd = self.src[start:self.pos]
            return _LATEX_SYMBOL_MAP.get(cmd, cmd)
        self.pos += 1
        return ch

    def _parse_atom(self) -> tuple[list[Any], bool, bool]:
        if self.pos >= self.n:
            return [], False, False
        ch = self.src[self.pos]

        if ch == "{":
            self.pos += 1
            return self._parse_sequence(stop_at="}"), False, False

        if ch in ("_", "^"):
            # Script without preceding base atom: attach to empty base.
            return [], False, False

        if ch == "\\":
            self.pos += 1
            if self.pos >= self.n:
                return [], False, False
            nxt = self.src[self.pos]
            if not nxt.isalpha():
                self.pos += 1
                sym = _LATEX_ESCAPED_SYMBOLS.get(nxt, nxt)
                return ([_make_m_run(sym)] if sym else []), False, False

            start = self.pos
            while self.pos < self.n and self.src[self.pos].isalpha():
                self.pos += 1
            cmd = self.src[start:self.pos]

            if cmd in ("frac", "dfrac", "tfrac", "cfrac"):
                num = self._parse_arg()
                den = self._parse_arg()
                f = OxmlElement("m:f")
                num_el = OxmlElement("m:num")
                _append_omml_children(num_el, num)
                den_el = OxmlElement("m:den")
                _append_omml_children(den_el, den)
                f.append(num_el)
                f.append(den_el)
                return [f], False, False

            if cmd == "binom":
                num = self._parse_arg()
                den = self._parse_arg()
                d = OxmlElement("m:d")
                e = OxmlElement("m:e")
                f = OxmlElement("m:f")
                fpr = OxmlElement("m:fPr")
                ftype = OxmlElement("m:type")
                ftype.set(_OMML_VAL_ATTR, "noBar")
                fpr.append(ftype)
                f.append(fpr)
                num_el = OxmlElement("m:num")
                _append_omml_children(num_el, num)
                den_el = OxmlElement("m:den")
                _append_omml_children(den_el, den)
                f.append(num_el)
                f.append(den_el)
                e.append(f)
                d.append(e)
                return [d], False, False

            if cmd == "sqrt":
                saved = self.pos
                self._skip_ws()
                deg: list[Any] | None = None
                if self.pos < self.n and self.src[self.pos] == "[":
                    self.pos += 1
                    deg = self._parse_sequence(stop_at="]")
                else:
                    self.pos = saved
                expr = self._parse_arg()
                rad = OxmlElement("m:rad")
                if deg is None:
                    rad_pr = OxmlElement("m:radPr")
                    deg_hide = OxmlElement("m:degHide")
                    deg_hide.set(_OMML_VAL_ATTR, "1")
                    rad_pr.append(deg_hide)
                    rad.append(rad_pr)
                deg_el = OxmlElement("m:deg")
                if deg is not None:
                    _append_omml_children(deg_el, deg)
                e_el = OxmlElement("m:e")
                _append_omml_children(e_el, expr)
                rad.append(deg_el)
                rad.append(e_el)
                return [rad], False, False

            if cmd in ("text", "textrm", "mbox"):
                txt = self._read_braced_literal()
                return ([_make_m_run(txt, style="p")] if txt else []), False, False

            if cmd in ("mathrm", "operatorname", "mathsf", "mathtt"):
                inner = self._parse_arg()
                return _apply_style_to_nodes(inner, "p"), False, False

            if cmd in ("mathbf", "boldsymbol", "textbf"):
                inner = self._parse_arg()
                return _apply_style_to_nodes(inner, "b"), False, False

            if cmd == "mathbb":
                raw = self._read_braced_literal()
                mapped = "".join(_BLACKBOARD_BOLD.get(c, c) for c in raw)
                return ([_make_m_run(mapped)] if mapped else []), False, False

            if cmd in ("mathcal", "mathit", "emph", "textit"):
                return self._parse_arg(), False, False

            if cmd in ("left", "right"):
                delim = self._parse_delimiter_token()
                return ([_make_m_run(delim)] if delim else []), False, False

            if cmd in ("big", "Big", "bigg", "Bigg", "bigl", "bigr", "Bigl", "Bigr", "biggl", "biggr"):
                return [], False, False

            if cmd in _ACCENT_CHARS:
                inner = self._parse_arg()
                acc = OxmlElement("m:acc")
                acc_pr = OxmlElement("m:accPr")
                chr_el = OxmlElement("m:chr")
                chr_el.set(_OMML_VAL_ATTR, _ACCENT_CHARS[cmd])
                acc_pr.append(chr_el)
                acc.append(acc_pr)
                e_el = OxmlElement("m:e")
                _append_omml_children(e_el, inner)
                acc.append(e_el)
                return [acc], False, False

            if cmd in ("bar", "overline", "underline"):
                inner = self._parse_arg()
                bar = OxmlElement("m:bar")
                bar_pr = OxmlElement("m:barPr")
                pos_el = OxmlElement("m:pos")
                pos_el.set(_OMML_VAL_ATTR, "bot" if cmd == "underline" else "top")
                bar_pr.append(pos_el)
                bar.append(bar_pr)
                e_el = OxmlElement("m:e")
                _append_omml_children(e_el, inner)
                bar.append(e_el)
                return [bar], False, False

            if cmd in ("quad", "qquad"):
                return [_make_m_run("  " if cmd == "quad" else "    ")], False, False

            if cmd in _LATEX_SYMBOL_MAP:
                return [_make_m_run(_LATEX_SYMBOL_MAP[cmd])], True, (cmd in _SPACE_OP_COMMANDS)

            if cmd in _MATH_FUNCTIONS:
                return [_make_m_run(cmd, style="p")], True, False

            return [_make_m_run(cmd)], True, False

        if ch.isdigit():
            start = self.pos
            while self.pos < self.n and self.src[self.pos].isdigit():
                self.pos += 1
            return [_make_m_run(self.src[start:self.pos])], False, False

        self.pos += 1
        return [_make_m_run(ch)], False, (ch in _SPACE_OP_CHARS)


def latex_to_omml_element(latex: str) -> Any:
    """Convert a LaTeX math expression into a Word OMML ``<m:oMath>`` XML element.

    Emits elements in the ``http://schemas.openxmlformats.org/officeDocument/2006/math``
    (``m:``) namespace without external dependencies. Supports fractions (``\\frac``),
    roots (``\\sqrt``), superscripts/subscripts/combined scripts, Greek letters,
    common math operators, text/font commands, and plain tokens.
    """
    omath = OxmlElement("m:oMath")
    src = (latex or "").strip()
    if not src:
        return omath
    nodes = _LatexOmmlParser(src).parse()
    _append_omml_children(omath, nodes)
    return omath


def _make_omath_para(latex: str) -> Any:
    """Wrap a LaTeX expression in a centered ``<m:oMathPara><m:oMath>...</m:oMath></m:oMathPara>``."""
    omath_para = OxmlElement("m:oMathPara")
    omath_para_pr = OxmlElement("m:oMathParaPr")
    jc = OxmlElement("m:jc")
    jc.set(_OMML_VAL_ATTR, "center")
    omath_para_pr.append(jc)
    omath_para.append(omath_para_pr)
    omath_para.append(latex_to_omml_element(latex))
    return omath_para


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


# ---------------------------------------------------------------------------
# PaperBuilder
# ---------------------------------------------------------------------------

class PaperBuilder:
    """High-level builder for scientific Word documents.

    Usage::

        paper = PaperBuilder("My Title", authors=["Alice", "Bob"])
        paper.add_section("Introduction", "Body text here...")
        paper.add_figure("figures/fig1.png", "System overview.", label="fig:overview")
        paper.add_table(["A", "B"], [["1", "2"]], caption="Results", label="tab:results")
        paper.add_section("Discussion", "As shown in {ref:fig:overview} and {ref:tab:results}...")
        paper.add_references([Reference(key="smith2023", ...)])
        paper.save("final/manuscript.docx")

    Templates::

        paper = PaperBuilder("Title", template="ieee_journal")
        print(PaperBuilder.available_templates())

    Cross-references are resolved automatically during ``save()``.
    Use ``{ref:label}`` in content text to insert "Figure 1", "Table 2", etc.
    """

    def __init__(
        self,
        title: str,
        authors: list[str] | None = None,
        abstract: str | None = None,
        affiliation: str | None = None,
        template: str | DocumentTemplate = "default",
        keywords: list[str] | None = None,
        language: str = "auto",
    ):
        if isinstance(template, str):
            # Keep the requested name: unknown keys (e.g. "gb7714") still fall
            # back to the default layout but must keep their reference style.
            self._template_key = template
            self._template = get_template(template)
        else:
            self._template_key = template.name
            self._template = template

        if language in ("zh", "en"):
            self._lang = language
        else:
            self._lang = "zh" if _is_cjk(title) else "en"

        self.doc = Document()
        self._figure_count = 0
        self._table_count = 0
        self._equation_count = 0
        self._section_counters: list[int] = [0, 0, 0]  # level 1, 2, 3
        self._refs = CrossReferenceManager()
        self._cite_key_to_num: dict[str, int] = {}
        self._cite_key_to_apa: dict[str, str] = {}
        self._setup_styles()
        self._add_title_block(title, authors, affiliation)
        if abstract:
            self._add_abstract(abstract, keywords=keywords)

    # -- public helpers --

    @staticmethod
    def available_templates() -> list[str]:
        """Return all registered template names."""
        return list_templates()

    @property
    def template(self) -> DocumentTemplate:
        return self._template

    @property
    def refs(self) -> CrossReferenceManager:
        """Access the cross-reference manager for manual lookups."""
        return self._refs

    def ref(self, label: str) -> str:
        """Return the formatted reference string for *label* (e.g. ``"Figure 1"``)."""
        return self._refs.format_ref(label)

    # -- font & inline-markdown helpers --

    def _apply_run_font(
        self,
        run,
        latin_font: str | None = None,
        *,
        east_asia_font: str | None = None,
    ) -> None:
        t = self._template
        run.font.name = latin_font or t.body_font
        ea = east_asia_font or ("宋体" if self._lang == "zh" else None)
        if ea:
            _set_east_asia_font(run, ea)

    def _add_markdown_runs(
        self,
        paragraph,
        text: str,
        *,
        font_size: float | None = None,
        base_bold: bool = False,
        base_italic: bool = False,
        latin_font: str | None = None,
        east_asia_font: str | None = None,
    ) -> None:
        """Render inline Markdown (``**bold**``, ``*italic*``, `` `code` ``) to Word runs."""
        pos = 0
        for m in _INLINE_MD_RE.finditer(text):
            if m.start() > pos:
                chunk = text[pos:m.start()]
                r = paragraph.add_run(chunk)
                r.bold = base_bold
                r.italic = base_italic
                if font_size is not None:
                    r.font.size = Pt(font_size)
                self._apply_run_font(r, latin_font, east_asia_font=east_asia_font)
            tok = m.group(0)
            if tok.startswith("**") and tok.endswith("**"):
                inner = tok[2:-2]
                r = paragraph.add_run(inner)
                r.bold = True
                r.italic = base_italic
                if font_size is not None:
                    r.font.size = Pt(font_size)
                self._apply_run_font(r, latin_font, east_asia_font=east_asia_font)
            elif tok.startswith("*") and tok.endswith("*"):
                inner = tok[1:-1]
                r = paragraph.add_run(inner)
                r.bold = base_bold
                r.italic = True
                if font_size is not None:
                    r.font.size = Pt(font_size)
                self._apply_run_font(r, latin_font, east_asia_font=east_asia_font)
            elif tok.startswith("`") and tok.endswith("`"):
                inner = tok[1:-1]
                r = paragraph.add_run(inner)
                r.bold = base_bold
                r.italic = base_italic
                if font_size is not None:
                    r.font.size = Pt(font_size)
                self._apply_run_font(r, "Consolas", east_asia_font=east_asia_font)
            pos = m.end()
        if pos < len(text) or pos == 0:
            tail = text[pos:]
            if tail or pos == 0:
                r = paragraph.add_run(tail)
                r.bold = base_bold
                r.italic = base_italic
                if font_size is not None:
                    r.font.size = Pt(font_size)
                self._apply_run_font(r, latin_font, east_asia_font=east_asia_font)

    def _add_formatted_runs(
        self,
        paragraph,
        text: str,
        *,
        font_size: float | None = None,
        base_bold: bool = False,
        base_italic: bool = False,
        latin_font: str | None = None,
        east_asia_font: str | None = None,
    ) -> None:
        """Render inline Markdown (``**bold**``, ``*italic*``, `` `code` ``) and LaTeX OMML math."""
        if not text:
            self._add_markdown_runs(
                paragraph,
                "",
                font_size=font_size,
                base_bold=base_bold,
                base_italic=base_italic,
                latin_font=latin_font,
                east_asia_font=east_asia_font,
            )
            return

        tokens: list[tuple[str, str]] = []
        for kind, segment in _split_math_and_text(text):
            if kind != "text":
                tokens.append((kind, segment))
                continue
            for part in _MD_TOKEN_SPLIT_RE.split(segment):
                if not part:
                    continue
                if part in ("***", "**", "*"):
                    tokens.append(("delim", part))
                elif part == "\n":
                    tokens.append(("newline", part))
                else:
                    tokens.append(("text", part))

        def _emit_text_run(
            chunk: str,
            *,
            bold: bool,
            italic: bool,
            font: str | None = None,
        ) -> None:
            r = paragraph.add_run(chunk)
            r.bold = bold
            r.italic = italic
            if font_size is not None:
                r.font.size = Pt(font_size)
            self._apply_run_font(r, font or latin_font, east_asia_font=east_asia_font)

        def _render_tokens(toks: list[tuple[str, str]], *, bold: bool, italic: bool) -> None:
            idx = 0
            while idx < len(toks):
                tk, tv = toks[idx]
                if tk == "delim" and not _is_infix_space_delim(toks, idx):
                    close_idx = _find_closing_delim(toks, idx, tv)
                    if close_idx != -1:
                        _render_tokens(
                            toks[idx + 1 : close_idx],
                            bold=bold or (tv in ("**", "***")),
                            italic=italic or (tv in ("*", "***")),
                        )
                        idx = close_idx + 1
                        continue
                    _emit_text_run(tv, bold=bold, italic=italic)
                elif tk == "delim":
                    _emit_text_run(tv, bold=bold, italic=italic)
                elif tk == "inline_math":
                    paragraph._element.append(latex_to_omml_element(tv))
                elif tk == "display_math":
                    paragraph._element.append(_make_omath_para(tv))
                elif tk == "code":
                    _emit_text_run(tv, bold=bold, italic=italic, font="Consolas")
                else:
                    _emit_text_run(tv, bold=bold, italic=italic)
                idx += 1

        _render_tokens(tokens, bold=base_bold, italic=base_italic)

    # -- styles --

    def _setup_styles(self) -> None:
        """Configure page layout and text styles from the active template."""
        t = self._template

        for section in self.doc.sections:
            section.page_width = Inches(t.page_width)
            section.page_height = Inches(t.page_height)
            section.top_margin = Inches(t.margin_top)
            section.bottom_margin = Inches(t.margin_bottom)
            section.left_margin = Inches(t.margin_left)
            section.right_margin = Inches(t.margin_right)

            if t.columns > 1:
                sect_pr = section._sectPr
                # A w:sectPr may already carry a w:cols child (python-docx creates
                # one for every section); appending another yields invalid OOXML
                # with duplicate w:cols. Replace it instead of stacking.
                for old in sect_pr.findall(qn("w:cols")):
                    sect_pr.remove(old)
                cols_elem = sect_pr.makeelement(qn("w:cols"), {
                    qn("w:num"): str(t.columns),
                    qn("w:space"): "720",
                })
                sect_pr.append(cols_elem)

        style = self.doc.styles["Normal"]
        style.font.size = Pt(t.body_font_size)
        style.font.name = t.body_font
        style.paragraph_format.line_spacing = t.line_spacing
        style.paragraph_format.space_after = Pt(t.space_after_paragraph)
        if self._lang == "zh":
            _set_east_asia_font(style, "宋体")

        for level in range(1, 4):
            name = f"Heading {level}"
            if name in self.doc.styles:
                h = self.doc.styles[name]
                h.font.name = t.heading_font
                h.font.color.rgb = RGBColor(*t.heading_color)
                if self._lang == "zh":
                    _set_east_asia_font(h, "黑体")
                if level == 1:
                    h.font.size = Pt(t.heading1_size)
                    h.font.bold = True
                elif level == 2:
                    h.font.size = Pt(t.heading2_size)
                    h.font.bold = True
                else:
                    h.font.size = Pt(t.heading3_size)
                    h.font.bold = True
                    h.font.italic = self._lang != "zh"

    # -- title block --

    def _add_title_block(
        self,
        title: str,
        authors: list[str] | None,
        affiliation: str | None,
    ) -> None:
        t = self._template

        p = self.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(title)
        run.bold = True
        run.font.size = Pt(t.title_font_size)
        self._apply_run_font(run, t.heading_font, east_asia_font="黑体" if self._lang == "zh" else None)
        p.paragraph_format.space_after = Pt(4)

        if authors:
            p = self.doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = p.add_run(", ".join(authors))
            run.font.size = Pt(t.author_font_size)
            self._apply_run_font(run, t.body_font)
            p.paragraph_format.space_after = Pt(2)

        if affiliation:
            p = self.doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = p.add_run(affiliation)
            run.font.size = Pt(10)
            run.font.italic = self._lang != "zh"
            self._apply_run_font(run, t.body_font)
            p.paragraph_format.space_after = Pt(12)

    # -- abstract --

    def _add_abstract(self, text: str, keywords: list[str] | None = None) -> None:
        t = self._template

        p = self.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        heading = "摘要" if self._lang == "zh" else "Abstract"
        run = p.add_run(heading)
        run.bold = True
        run.font.size = Pt(t.body_font_size)
        self._apply_run_font(run, t.heading_font, east_asia_font="黑体" if self._lang == "zh" else None)
        p.paragraph_format.space_after = Pt(4)

        p = self.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        self._add_formatted_runs(
            p,
            text,
            font_size=t.abstract_font_size,
            base_italic=False if self._lang == "zh" else t.abstract_italic,
            latin_font=t.body_font,
        )
        pf = p.paragraph_format
        if t.abstract_indent > 0 and self._lang != "zh":
            pf.left_indent = Inches(t.abstract_indent)
            pf.right_indent = Inches(t.abstract_indent)
        pf.space_after = Pt(6 if keywords else 12)

        if keywords:
            kw_clean = [k.strip() for k in keywords if k and k.strip()]
            if kw_clean:
                kp = self.doc.add_paragraph()
                kp.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
                label = "关键词：" if self._lang == "zh" else "Keywords: "
                sep = "；" if self._lang == "zh" else "; "
                r_lbl = kp.add_run(label)
                r_lbl.bold = True
                r_lbl.font.size = Pt(t.abstract_font_size)
                self._apply_run_font(r_lbl, t.heading_font, east_asia_font="黑体" if self._lang == "zh" else None)
                r_val = kp.add_run(sep.join(kw_clean))
                r_val.font.size = Pt(t.abstract_font_size)
                self._apply_run_font(r_val, t.body_font)
                kp.paragraph_format.space_after = Pt(12)

    # -- paragraphs, equations & sections --

    def add_paragraph(
        self,
        text: str,
        *,
        alignment: WD_ALIGN_PARAGRAPH | None = None,
        indent: bool | None = None,
    ) -> Any:
        """Add a paragraph supporting inline Markdown and LaTeX OMML math.

        If the trimmed text is a standalone display equation ``$$...$$``,
        emits a centered ``<m:oMathPara><m:oMath>...</m:oMath></m:oMathPara>``.
        Otherwise, inline ``$...$`` spans are converted to inline ``<m:oMath>``
        while preserving escaped ``\\$`` and currency amounts like ``$100`` or
        ``$50.5``.
        """
        t = self._template
        stripped = text.strip()
        if (
            stripped.startswith("$$")
            and stripped.endswith("$$")
            and len(stripped) > 4
            and "$$" not in stripped[2:-2]
        ):
            p = self.doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p._element.append(_make_omath_para(stripped[2:-2].strip()))
            return p

        p = self.doc.add_paragraph()
        p.alignment = alignment if alignment is not None else WD_ALIGN_PARAGRAPH.JUSTIFY
        should_indent = (
            indent
            if indent is not None
            else (self._lang == "zh" and not stripped.startswith(("注：", "Note:")))
        )
        if should_indent:
            p.paragraph_format.first_line_indent = Pt(t.body_font_size * 2)
        self._add_formatted_runs(p, text, font_size=t.body_font_size, latin_font=t.body_font)
        return p

    def add_equation(self, latex: str, label: str = "") -> Any:
        """Add a centered display equation as ``<m:oMathPara>`` with an optional label.

        Args:
            latex: LaTeX math expression (with or without outer ``$`` / ``$$``).
            label: Optional equation number label (e.g. ``"(1)"`` or ``"eq:energy"``).
        """
        self._equation_count += 1
        expr = latex.strip()
        if expr.startswith("$$") and expr.endswith("$$") and len(expr) >= 4:
            expr = expr[2:-2].strip()
        elif expr.startswith("$") and expr.endswith("$") and len(expr) >= 2:
            expr = expr[1:-1].strip()

        p = self.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(4)
        p.paragraph_format.space_after = Pt(6)
        p._element.append(_make_omath_para(expr))

        clean_label = label.strip()
        if clean_label:
            if ":" in clean_label:
                self._refs.register(clean_label, "Equation", self._equation_count)
                display_label = f"({self._equation_count})"
            elif clean_label.startswith("(") and clean_label.endswith(")"):
                display_label = clean_label
            elif re.fullmatch(r"\d+(?:\.\d+)*[a-zA-Z]?", clean_label):
                display_label = f"({clean_label})"
            else:
                display_label = clean_label
                self._refs.register(clean_label, "Equation", self._equation_count)
            run = p.add_run(f"   {display_label}")
            run.font.size = Pt(self._template.body_font_size)
            self._apply_run_font(run, self._template.body_font)

        return p

    def add_section(
        self,
        title: str,
        content: str,
        level: int = 1,
        label: str | None = None,
    ) -> None:
        """Add a section with heading and body text.

        Args:
            title: Section heading text.
            content: Body text (inline Markdown & LaTeX math supported; double-newlines become new paragraphs).
            level: Heading level (1, 2, or 3).
            label: Optional label for cross-referencing (e.g. ``"sec:intro"``).
        """
        level = max(1, min(3, level))
        t = self._template

        # Update counters for numbered headings
        self._section_counters[level - 1] += 1
        for deeper in range(level, 3):
            self._section_counters[deeper] = 0

        sec_number = ".".join(
            str(self._section_counters[i]) for i in range(level)
        )

        if label:
            self._refs.register(label, "Section", sec_number, title=title)

        heading_text = f"{sec_number}. {title}" if t.heading_numbered else title
        self.doc.add_heading(heading_text, level=level)

        for para_text in content.split("\n\n"):
            para_text = para_text.strip()
            if not para_text:
                continue
            self.add_paragraph(para_text)

    # -- figures --

    def add_figure(
        self,
        image_path: str,
        caption: str,
        label: str | None = None,
        width_inches: float | None = None,
    ) -> None:
        """Add a figure with auto-numbered caption.

        Args:
            image_path: Path to the image file.
            caption: Caption text (any redundant Figure/图 N prefix is stripped).
            label: Optional label for cross-referencing (e.g. ``"fig:overview"``).
            width_inches: Image width.  Defaults to the template's ``figure_width``.
        """
        path = Path(image_path)
        if not path.exists():
            p = self.doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = p.add_run(f"[Missing figure: {image_path}]")
            run.italic = True
            return

        self._figure_count += 1
        t = self._template
        width = width_inches if width_inches is not None else t.figure_width

        if label:
            self._refs.register(label, "Figure", self._figure_count)

        p = self.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(12)
        run = p.add_run()
        run.add_picture(str(path), width=Inches(width))

        clean_cap = _strip_caption_prefix(caption, "figure")
        cap = self.doc.add_paragraph()
        cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
        if self._lang == "zh":
            cap_text = f"图{self._figure_count} {clean_cap}"
            run = cap.add_run(cap_text)
            run.bold = True
            self._apply_run_font(run, t.body_font, east_asia_font="黑体")
        else:
            cap_text = f"Figure {self._figure_count}. {clean_cap}"
            run = cap.add_run(cap_text)
            run.italic = True
            self._apply_run_font(run, t.body_font)
        run.font.size = Pt(t.caption_font_size)
        cap.paragraph_format.space_after = Pt(12)

    # -- tables --

    def add_table(
        self,
        headers: list[str],
        rows: list[list[str]],
        caption: str | None = None,
        label: str | None = None,
    ) -> None:
        """Add an academic three-line table with optional auto-numbered caption.

        Args:
            headers: Column header strings.
            rows: List of rows, each a list of cell strings.
            caption: Optional caption text (any redundant Table/表 N prefix is stripped).
            label: Optional label for cross-referencing (e.g. ``"tab:results"``).
        """
        self._table_count += 1
        t = self._template

        if label:
            self._refs.register(label, "Table", self._table_count)

        if caption:
            clean_cap = _strip_caption_prefix(caption, "table")
            cap = self.doc.add_paragraph()
            cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
            cap.paragraph_format.space_before = Pt(12)
            cap_text = (
                f"表{self._table_count} {clean_cap}"
                if self._lang == "zh"
                else f"Table {self._table_count}. {clean_cap}"
            )
            run = cap.add_run(cap_text)
            run.bold = True
            run.font.size = Pt(t.caption_font_size)
            self._apply_run_font(
                run, t.body_font, east_asia_font="黑体" if self._lang == "zh" else None,
            )

        n_cols = len(headers)
        table = self.doc.add_table(rows=1, cols=n_cols)
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.style = "Table Grid"

        for i, header in enumerate(headers):
            cell = table.rows[0].cells[i]
            cell.text = ""
            para = cell.paragraphs[0]
            self._add_formatted_runs(
                para,
                str(header),
                font_size=t.caption_font_size,
                base_bold=True,
                latin_font=t.body_font,
                east_asia_font="黑体" if self._lang == "zh" else None,
            )

        for row_data in rows:
            row = table.add_row()
            for i, cell_text in enumerate(row_data):
                if i < n_cols:
                    cell = row.cells[i]
                    cell.text = ""
                    para = cell.paragraphs[0]
                    self._add_formatted_runs(
                        para,
                        str(cell_text),
                        font_size=t.caption_font_size,
                        latin_font=t.body_font,
                    )

        _apply_three_line_borders(table)

        p = self.doc.add_paragraph()
        p.paragraph_format.space_after = Pt(6)

    # -- references --

    def add_references(self, references: list[Reference]) -> None:
        """Add a References section formatted per the active template.

        The citation label style is chosen by template: ``apa*`` →
        author–year, ``gbt``/``gb7714``/Chinese → GB/T 7714, everything else
        (``ieee*``, ``nature``, ``default``) → IEEE numbered.

        Args:
            references: List of Reference objects to format.
        """
        t = self._template
        style = _reference_style_for(self._template_key)
        heading = "参考文献" if self._lang == "zh" else "References"
        self.doc.add_heading(heading, level=1)

        for i, ref in enumerate(references, 1):
            self._cite_key_to_num[ref.key] = i
            self._cite_key_to_num[ref.key.lower()] = i
            apa_label = _format_apa_intext(ref)
            self._cite_key_to_apa[ref.key] = apa_label
            self._cite_key_to_apa[ref.key.lower()] = apa_label
            if style == "apa":
                text = ref.format_apa_year()
            elif style == "gbt":
                text = ref.format_gbt7714(i)
            else:
                text = ref.format_ieee(i)
            p = self.doc.add_paragraph()
            p.paragraph_format.left_indent = Inches(0.4)
            p.paragraph_format.first_line_indent = Inches(-0.4)
            p.paragraph_format.space_after = Pt(4)
            run = p.add_run(text)
            run.font.size = Pt(t.reference_font_size)
            self._apply_run_font(run, t.body_font)

    def add_references_from_bibtex(
        self, bib_path: str, *, deduplicate: bool = True,
    ) -> None:
        """Parse a .bib file, optionally deduplicate, and add numbered references."""
        refs = parse_bibtex(bib_path)
        if not refs:
            return
        if not deduplicate:
            self.add_references(refs)
            return

        seen_doi: dict[str, int] = {}
        seen_title_year: dict[tuple[str, int], int] = {}
        deduped: list[Reference] = []
        aliases: dict[str, int] = {}
        apa_aliases: dict[str, str] = {}
        for ref in refs:
            norm_doi = ref.doi.strip().lower()
            norm_title = re.sub(
                r"[^a-z0-9\u4e00-\u9fff]+", "", _clean_bibtex_text(ref.title).lower(),
            )
            matched_num: int | None = None
            if norm_doi and norm_doi in seen_doi:
                matched_num = seen_doi[norm_doi]
            elif norm_title and (norm_title, ref.year) in seen_title_year:
                matched_num = seen_title_year[(norm_title, ref.year)]

            if matched_num is not None:
                aliases[ref.key] = matched_num
                aliases[ref.key.lower()] = matched_num
                apa_label = _format_apa_intext(deduped[matched_num - 1])
                apa_aliases[ref.key] = apa_label
                apa_aliases[ref.key.lower()] = apa_label
                continue

            deduped.append(ref)
            num = len(deduped)
            if norm_doi:
                seen_doi[norm_doi] = num
            if norm_title:
                seen_title_year[(norm_title, ref.year)] = num

        self.add_references(deduped)
        self._cite_key_to_num.update(aliases)
        self._cite_key_to_apa.update(apa_aliases)

    # -- cross-reference & citation resolution --

    def _lookup_cite_tokens(self, inner: str) -> list[int] | None:
        """Return sorted reference numbers if *inner* consists solely of known cite keys."""
        if not self._cite_key_to_num:
            return None
        tokens = [t.strip() for t in re.split(r"[,;]", inner) if t.strip()]
        if not tokens:
            return None
        nums: list[int] = []
        for tok in tokens:
            num = self._cite_key_to_num.get(tok) or self._cite_key_to_num.get(tok.lower())
            if num is None:
                return None
            if num not in nums:
                nums.append(num)
        return nums

    def _lookup_apa_tokens(self, inner: str) -> list[str] | None:
        """Return deduplicated APA in-text labels if *inner* consists solely of known cite keys."""
        if not self._cite_key_to_apa:
            return None
        tokens = [t.strip() for t in re.split(r"[,;]", inner) if t.strip()]
        if not tokens:
            return None
        labels: list[str] = []
        for tok in tokens:
            label = self._cite_key_to_apa.get(tok) or self._cite_key_to_apa.get(tok.lower())
            if label is None:
                return None
            if label not in labels:
                labels.append(label)
        return labels

    def _resolve_citations_in_text(self, text: str) -> str:
        is_apa = _reference_style_for(self._template_key) == "apa" and bool(self._cite_key_to_apa)
        if not self._cite_key_to_num and not is_apa:
            return text
        resolved_any = False

        def _repl(m: re.Match[str]) -> str:
            nonlocal resolved_any
            inner = m.group(1)
            if is_apa:
                labels = self._lookup_apa_tokens(inner)
                if labels is not None:
                    resolved_any = True
                    return f"({'; '.join(labels)})"
            nums = self._lookup_cite_tokens(inner)
            if nums is None:
                return m.group(0)
            resolved_any = True
            return f"[{', '.join(str(n) for n in sorted(nums))}]"

        out = _ANGLE_CITE_RE.sub(_repl, text)
        out = _BRACKET_CITE_RE.sub(_repl, out)
        if resolved_any:
            # Merge adjacent citations produced by consecutive cite-key resolutions.
            prev = None
            while prev != out:
                prev = out
                if is_apa:
                    def _merge_adj_apa(m: re.Match[str]) -> str:
                        parts: list[str] = []
                        for item in (m.group(1) + "; " + m.group(2)).split("; "):
                            item = item.strip()
                            if item and item not in parts:
                                parts.append(item)
                        return f"({'; '.join(parts)})"
                    out = _ADJACENT_APA_CITE_RE.sub(_merge_adj_apa, out)
                else:
                    def _merge_adj(m: re.Match[str]) -> str:
                        nums = sorted({int(x.strip()) for x in (m.group(1) + "," + m.group(2)).split(",")})
                        return f"[{', '.join(str(n) for n in nums)}]"
                    out = _ADJACENT_NUM_CITE_RE.sub(_merge_adj, out)
        return out

    def _resolve_all_references(self) -> None:
        """Scan every paragraph and table cell, resolving {ref:label} and [cite_key]."""
        for para in self.doc.paragraphs:
            self._resolve_paragraph(para)
        for table in self.doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    for para in cell.paragraphs:
                        self._resolve_paragraph(para)

    def _resolve_paragraph(self, para) -> None:
        from docx.text.run import Run

        has_cites = bool(self._cite_key_to_num or self._cite_key_to_apa)
        run_tag = qn("w:r")
        groups: list[list[Any]] = []
        current_group: list[Any] = []
        elem = getattr(para, "_element", None)
        if elem is not None:
            for child in elem:
                if child.tag == run_tag:
                    current_group.append(Run(child, para))
                elif current_group:
                    groups.append(current_group)
                    current_group = []
            if current_group:
                groups.append(current_group)
        elif para.runs:
            groups.append(list(para.runs))

        for group in groups:
            for run in group:
                txt = run.text
                if "{ref:" in txt:
                    txt = self._refs.resolve(txt)
                if has_cites and ("[" in txt or "<<" in txt):
                    txt = self._resolve_citations_in_text(txt)
                if txt != run.text:
                    run.text = txt

            # Fallback if a marker/citation was split across adjacent runs within
            # the same contiguous <w:r> group (split at non-run elements such as
            # <m:oMath>, <m:oMathPara>, <w:hyperlink> so post-equation text never
            # teleports across an equation).
            full = "".join(r.text for r in group)
            if "{ref:" in full or (has_cites and ("[" in full or "<<" in full)):
                resolved_full = self._refs.resolve(full) if "{ref:" in full else full
                resolved_full = self._resolve_citations_in_text(resolved_full)
                if resolved_full != full:
                    self._rewrite_changed_span(group, full, resolved_full)

    @staticmethod
    def _rewrite_changed_span(runs, full: str, resolved: str) -> None:
        """Write only the changed span of *resolved* back into *runs*.

        The old fallback assigned the whole resolved paragraph to ``runs[0]``
        and blanked the rest, flattening bold/italic/superscript formatting
        for the entire paragraph whenever a citation marker straddled a run
        boundary. Diffing the common prefix/suffix lets us touch only the runs
        the changed span actually covers, so untouched runs keep both text and
        formatting.
        """
        limit = min(len(full), len(resolved))
        start = 0
        while start < limit and full[start] == resolved[start]:
            start += 1
        end_full, end_res = len(full), len(resolved)
        while end_full > start and end_res > start and full[end_full - 1] == resolved[end_res - 1]:
            end_full -= 1
            end_res -= 1
        replacement = resolved[start:end_res]

        inserted = False
        host_done = False
        offset = 0
        for run in runs:
            txt = run.text
            run_start = offset
            run_end = offset + len(txt)
            offset = run_end
            if run_end < start or run_start > end_full:
                continue
            before = txt[: max(0, start - run_start)]
            after = txt[min(len(txt), max(0, end_full - run_start)) :]
            if not host_done and run_start <= start < run_end:
                run.text = before + replacement + after
                host_done = True
                inserted = True
            else:
                run.text = before + after
        if not inserted and runs:
            runs[-1].text += replacement

    # -- save --

    def save(self, path: str) -> str:
        """Save the document.  Cross-references and citations are resolved before writing.

        Returns:
            Absolute path to the saved file.
        """
        self._resolve_all_references()
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self.doc.save(str(p))
        return str(p.resolve())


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
    """Scan a bare (unbraced, unquoted) value such as ``volume = 17``.

    Reads until a ``,`` or newline and returns the stripped token plus the
    index at the terminator.
    """
    i = start
    n = len(text)
    while i < n and text[i] not in ",\n":
        i += 1
    return text[start:i].strip(), i


def _parse_fields(body: str) -> dict[str, str]:
    """Extract ``name = value`` pairs from one BibTeX entry body.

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
        ch = body[i] if i < n else ""

        if ch == "{":
            scanned = _scan_braced_value(body, i)
            if scanned is None:
                break  # unterminated value: skip it; nothing sane follows
            value, pos = scanned
        elif ch == '"':
            scanned = _scan_quoted_value(body, i)
            if scanned is None:
                break
            value, pos = scanned
        elif ch and ch != ",":
            value, pos = _scan_bare_value(body, i)
        else:
            # ``name = `` with no value at all (malformed): skip the field.
            pos = m.end()
            continue

        fields[name] = value.strip()
    return fields


_ENTRY_HEAD_RE = re.compile(r"@(\w+)\s*\{\s*([^,\s]+)\s*,", re.DOTALL)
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
    pos = 0
    n = len(text)
    while pos < n:
        match = _ENTRY_HEAD_RE.search(text, pos)
        if match is None:
            break
        ref_type = match.group(1).lower()
        key = match.group(2)
        brace_pos = text.find("{", match.start())
        if brace_pos == -1:
            pos = match.end()
            continue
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
        if ref_type in {"comment", "preamble", "string"}:
            continue
        comma_idx = inner.find(",")
        body = inner[comma_idx + 1 :] if comma_idx != -1 else ""

        fields = _parse_fields(body)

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
