"""Document templates and cross-reference tracking for PaperBuilder."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from docx.oxml.ns import qn

logger = logging.getLogger(__name__)

A4_WIDTH_INCHES: float = 210.0 / 25.4
A4_HEIGHT_INCHES: float = 297.0 / 25.4
LETTER_WIDTH_INCHES: float = 8.5
LETTER_HEIGHT_INCHES: float = 11.0

_THEME_FONT_ATTRS: tuple[str, ...] = (
    "w:asciiTheme",
    "w:eastAsiaTheme",
    "w:hAnsiTheme",
    "w:csTheme",
    "w:cstheme",
)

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
}


def get_template(name: str) -> DocumentTemplate:
    """Return a template by name.  Falls back to 'default' for any unknown name."""
    return TEMPLATES.get(name, TEMPLATES["default"])


def list_templates() -> list[str]:
    """Return all available template names."""
    return list(TEMPLATES.keys())


_FIG_CAP_PREFIX_RE = re.compile(
    r"^(?:Figure|Fig\.?|图)\s*\d+(?:\.\d+)?\s*[\.:：、]?\s*", re.IGNORECASE,
)
_TAB_CAP_PREFIX_RE = re.compile(
    r"^(?:Table|Tab\.?|表)\s*\d+(?:\.\d+)?\s*[\.:：、]?\s*", re.IGNORECASE,
)


def _strip_caption_prefix(caption: str, kind: str) -> str:
    text = (caption or "").strip()
    pat = _FIG_CAP_PREFIX_RE if kind == "figure" else _TAB_CAP_PREFIX_RE
    for _ in range(2):
        stripped = pat.sub("", text).strip()
        if stripped == text:
            break
        text = stripped
    return text or (caption or "").strip()


def _apply_three_line_borders(table: Any) -> None:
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


def resolve_page_size(
    page_size: str | None,
    template: DocumentTemplate,
    lang: str,
) -> tuple[float, float]:
    """Resolve ``(width_inches, height_inches)`` for *page_size*, *template*, and *lang*."""
    norm = (page_size or "").strip().lower()
    if norm == "a4":
        return (A4_WIDTH_INCHES, A4_HEIGHT_INCHES)
    if norm in ("letter", "us_letter", "us-letter"):
        return (LETTER_WIDTH_INCHES, LETTER_HEIGHT_INCHES)
    if template.page_width != LETTER_WIDTH_INCHES or template.page_height != LETTER_HEIGHT_INCHES:
        return (template.page_width, template.page_height)
    if lang == "zh":
        return (A4_WIDTH_INCHES, A4_HEIGHT_INCHES)
    return (template.page_width, template.page_height)


def strip_theme_fonts(rfonts: Any) -> None:
    """Remove Word theme font override attributes from a ``<w:rFonts>`` element."""
    if rfonts is None:
        return
    for attr in _THEME_FONT_ATTRS:
        key = qn(attr)
        if key in rfonts.attrib:
            del rfonts.attrib[key]


def apply_explicit_fonts(
    rpr: Any,
    latin_font: str | None = None,
    *,
    east_asia_font: str | None = None,
) -> None:
    """Set explicit ``<w:rFonts>`` families on *rpr* and strip theme overrides."""
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.insert(0, rfonts)
    strip_theme_fonts(rfonts)
    if latin_font:
        rfonts.set(qn("w:ascii"), latin_font)
        rfonts.set(qn("w:hAnsi"), latin_font)
        rfonts.set(qn("w:cs"), latin_font)
    if east_asia_font:
        rfonts.set(qn("w:eastAsia"), east_asia_font)


def convert_svg_to_png_bytes(svg_path: Path, dpi: int = 300) -> bytes | None:
    """Convert an SVG file to PNG bytes at *dpi*, returning None if unavailable or invalid."""
    try:
        import cairosvg

        png_bytes = cairosvg.svg2png(url=str(svg_path), dpi=dpi)
        if png_bytes:
            return bytes(png_bytes)
    except Exception:
        pass
    try:
        import fitz

        with fitz.open(str(svg_path)) as svg_doc:
            if len(svg_doc) > 0:
                pix = svg_doc[0].get_pixmap(dpi=dpi)
                png_bytes = pix.tobytes("png")
                if png_bytes:
                    return bytes(png_bytes)
    except Exception:
        pass
    return None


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

    def __init__(self, language: str = "en") -> None:
        self._entries: dict[str, _RefEntry] = {}
        self.language = "zh" if language == "zh" else "en"
        self.unresolved: list[str] = []

    def register(self, label: str, ref_type: str, number: int | str, title: str = "") -> None:
        self._entries[label] = _RefEntry(ref_type=ref_type, number=number, title=title)
        if label in self.unresolved:
            self.unresolved.remove(label)

    def get(self, label: str) -> _RefEntry | None:
        return self._entries.get(label)

    def format_ref(self, label: str) -> str:
        entry = self._entries.get(label)
        if entry is None:
            if label not in self.unresolved:
                self.unresolved.append(label)
            return f"[??{label}]"
        if self.language == "zh":
            if entry.ref_type == "Figure":
                return f"图 {entry.number}"
            if entry.ref_type == "Table":
                return f"表 {entry.number}"
            if entry.ref_type == "Equation":
                return f"式 ({entry.number})"
            if entry.ref_type == "Section":
                return f"第 {entry.number} 节"
        return f"{entry.ref_type} {entry.number}"

    def resolve(self, text: str, strict: bool = False) -> str:
        """Replace all {ref:label} markers in *text* with formatted references."""
        def _repl(m: re.Match[str]) -> str:
            label = m.group(1)
            if self._entries.get(label) is None:
                logger.warning("Unresolved cross-reference label: %s", label)
                if strict:
                    if label not in self.unresolved:
                        self.unresolved.append(label)
                    raise KeyError(f"Unresolved cross-reference label: {label}")
            return self.format_ref(label)
        return _REF_PATTERN.sub(_repl, text)
