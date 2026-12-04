"""Document generation helpers for creating Word (.docx) documents.

Provides PaperBuilder — a high-level API for constructing scientific papers
with professional formatting, figure embedding, tables, numbered references,
cross-referencing, and venue-specific templates.
"""

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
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
_ET_AL_RE = re.compile(r"\s*(?:,|;|&)?\s*\b(?:et\s+al\.?|others)\s*$", re.IGNORECASE)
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
        if len(parts) == 2 and not _looks_like_given_name(parts[1]):
            # "First Last, Second Other" — two names written given-first.
            chunks = parts
        elif len(parts) <= 2:
            chunks = [text]
        else:
            chunks = []
            idx = 0
            while idx + 1 < len(parts):
                chunks.append(f"{parts[idx]}, {parts[idx + 1]}")
                idx += 2
            chunks.extend(parts[idx:])
    return [c.strip() for c in chunks if c.strip()], has_et_al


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

    def format_apa(self, number: int | None = None) -> str:
        """Deprecated alias for :meth:`format_apa_year` (RA-CORE-16)."""
        return self.format_apa_year(number)


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _set_cell_shading(cell, color: str) -> None:
    """Set background shading on a table cell."""
    shading = cell._element.get_or_add_tcPr()
    shd = shading.makeelement(qn("w:shd"), {
        qn("w:val"): "clear",
        qn("w:color"): "auto",
        qn("w:fill"): color,
    })
    shading.append(shd)


_CJK_TITLE_RE = re.compile(r"[\u4e00-\u9fff]")
_INLINE_MD_RE = re.compile(r"(\*\*[^*\n]+?\*\*|\*[^*\n]+?\*|`[^`\n]+?`)")
_FIG_CAP_PREFIX_RE = re.compile(r"^(?:Figure|Fig\.?|图)\s*\d+(?:\.\d+)?\s*[\.:：、]?\s*", re.IGNORECASE)
_TAB_CAP_PREFIX_RE = re.compile(r"^(?:Table|Tab\.?|表)\s*\d+(?:\.\d+)?\s*[\.:：、]?\s*", re.IGNORECASE)
_ANGLE_CITE_RE = re.compile(r"<<([^>\n]{1,200})>>")
_BRACKET_CITE_RE = re.compile(r"\[([^\]\n]{1,200})\]")
_ADJACENT_NUM_CITE_RE = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]\s*\[(\d+(?:\s*,\s*\d+)*)\]")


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
        self._section_counters: list[int] = [0, 0, 0]  # level 1, 2, 3
        self._refs = CrossReferenceManager()
        self._cite_key_to_num: dict[str, int] = {}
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
        """Render simple inline Markdown (`**bold**`, `*italic*`, `` `code` ``) to Word runs."""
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

    # -- sections --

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
            content: Body text (inline Markdown supported; double-newlines become new paragraphs).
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
            p = self.doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            if self._lang == "zh" and not para_text.startswith(("注：", "Note:")):
                p.paragraph_format.first_line_indent = Pt(t.body_font_size * 2)
            self._add_formatted_runs(p, para_text, font_size=t.body_font_size, latin_font=t.body_font)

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
                continue

            deduped.append(ref)
            num = len(deduped)
            if norm_doi:
                seen_doi[norm_doi] = num
            if norm_title:
                seen_title_year[(norm_title, ref.year)] = num

        self.add_references(deduped)
        self._cite_key_to_num.update(aliases)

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

    def _resolve_citations_in_text(self, text: str) -> str:
        if not self._cite_key_to_num:
            return text
        resolved_any = False

        def _repl(m: re.Match[str]) -> str:
            nonlocal resolved_any
            nums = self._lookup_cite_tokens(m.group(1))
            if nums is None:
                return m.group(0)
            resolved_any = True
            return f"[{', '.join(str(n) for n in sorted(nums))}]"

        out = _ANGLE_CITE_RE.sub(_repl, text)
        out = _BRACKET_CITE_RE.sub(_repl, out)
        if resolved_any:
            # Merge adjacent [n1][n2] produced by consecutive cite-key resolutions.
            prev = None
            while prev != out:
                prev = out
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
        for run in para.runs:
            txt = run.text
            if "{ref:" in txt:
                txt = self._refs.resolve(txt)
            if self._cite_key_to_num and ("[" in txt or "<<" in txt):
                txt = self._resolve_citations_in_text(txt)
            if txt != run.text:
                run.text = txt

        # Fallback if a marker/citation was split across adjacent runs.
        # Join the *run* texts (not para.text: python-docx includes hyperlink
        # text there that para.runs cannot address, which would misalign
        # offsets), then write back only the changed span.
        runs = para.runs
        full = "".join(r.text for r in runs)
        if runs and ("{ref:" in full or (self._cite_key_to_num and ("[" in full or "<<" in full))):
            resolved_full = self._refs.resolve(full) if "{ref:" in full else full
            resolved_full = self._resolve_citations_in_text(resolved_full)
            if resolved_full != full:
                self._rewrite_changed_span(runs, full, resolved_full)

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
            if not host_done and run_start <= start <= run_end:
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


# ---------------------------------------------------------------------------
# LaTeX export (optional side path — not used by the default pipeline)
# ---------------------------------------------------------------------------

# Characters that must be escaped to keep generated text compilable.
_LATEX_ESCAPES = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}
_LATEX_ESCAPE_RE = re.compile("|".join(re.escape(c) for c in _LATEX_ESCAPES))

# Control sequences that come from the user's own LaTeX (\cite{...}, figures,
# emphasis) and must survive escaping so the output still cites and links.
_LATEX_PASSTHROUGH_RE = re.compile(
    r"\\(?:cite|citep|citet|ref|eqref|label|includegraphics|textbf|textit|emph|url)\*?"
    r"(?:\[[^\]]*\])?(?:\{[^{}]*\})*"
)


def _escape_latex(text: str) -> str:
    r"""Escape LaTeX specials (``& % $ # _ { } ~ ^ \``) in plain text.

    Known citation/reference/figure/emphasis control sequences are preserved
    verbatim so an exported document keeps working ``\cite`` and
    ``\includegraphics`` markup.
    """
    preserved: list[str] = []

    def _stash(match: re.Match[str]) -> str:
        preserved.append(match.group(0))
        return f"\x00{len(preserved) - 1}\x00"

    stashed = _LATEX_PASSTHROUGH_RE.sub(_stash, text)
    escaped = _LATEX_ESCAPE_RE.sub(lambda m: _LATEX_ESCAPES[m.group(0)], stashed)
    for idx, original in enumerate(preserved):
        escaped = escaped.replace(f"\x00{idx}\x00", original)
    return escaped


def _latex_paragraphs(body: str) -> str:
    """Render section body text as escaped LaTeX paragraphs."""
    blocks = [b.strip() for b in re.split(r"\n\s*\n", body) if b.strip()]
    if not blocks:
        return ""
    return "\n\n".join(_escape_latex(b) for b in blocks)


def _latex_section_heading(title: str) -> str:
    escaped = _escape_latex(title)
    return rf"\section{{{escaped}}}"


def export_latex(
    paper_sections: dict[str, str],
    *,
    title: str,
    authors: list[str] | None,
    abstract: str,
    bib_path: str | None,
    out_tex: str | Path,
    out_bib: str | Path | None = None,
) -> Path:
    """Write a minimal compilable ``article`` document plus its bibliography.

    Sections are emitted in ``paper_sections`` order.  When *bib_path* points
    at an existing file it is copied to *out_bib* (default:
    ``references.bib`` next to *out_tex*) and referenced via
    ``\\bibliography{references}`` with the ``plainnat`` style.

    Returns the path of the generated ``.tex`` file.
    """
    import shutil

    tex_path = Path(out_tex)
    tex_path.parent.mkdir(parents=True, exist_ok=True)
    bib_target = Path(out_bib) if out_bib is not None else tex_path.parent / "references.bib"

    lines: list[str] = [
        r"\documentclass[11pt]{article}",
        r"\usepackage{graphicx}",
        r"\usepackage{booktabs}",
        r"\usepackage{natbib}",
        r"\usepackage[T1]{fontenc}",
        r"\usepackage[utf8]{inputenc}",
        "",
        rf"\title{{{_escape_latex(title)}}}",
    ]
    if authors:
        author_tex = r" \and ".join(_escape_latex(a) for a in authors)
        lines.append(rf"\author{{{author_tex}}}")
    else:
        lines.append(r"\author{}")
    lines += ["", r"\begin{document}", r"\maketitle", ""]

    if abstract:
        lines += [
            r"\begin{abstract}",
            _latex_paragraphs(abstract),
            r"\end{abstract}",
            "",
        ]

    for section_title, body in paper_sections.items():
        lines.append(_latex_section_heading(section_title))
        body_tex = _latex_paragraphs(body or "")
        if body_tex:
            lines += ["", body_tex]
        lines.append("")

    if bib_path is not None:
        source = Path(bib_path)
        if source.is_file():
            if source.resolve() != bib_target.resolve():
                bib_target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, bib_target)
        else:
            lines += [rf"% WARNING: bibliography not found: {_escape_latex(str(source))}", ""]
        lines += [
            rf"\bibliography{{{bib_target.stem}}}",
            r"\bibliographystyle{plainnat}",
            "",
        ]

    lines.append(r"\end{document}")
    tex_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return tex_path
