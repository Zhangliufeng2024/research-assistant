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
}


def get_template(name: str) -> DocumentTemplate:
    """Return a template by name.  Falls back to 'default' for any unknown name."""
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
