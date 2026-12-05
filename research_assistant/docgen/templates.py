"""Document templates and cross-reference tracking for PaperBuilder."""

from __future__ import annotations

import re
from dataclasses import dataclass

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
