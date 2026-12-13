"""PaperBuilder and Word document formatting helpers."""

from __future__ import annotations

import io
import logging
import re
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

from .bibtex import (
    _CJK_TITLE_RE,
    Reference,
    _clean_bibtex_text,
    _format_apa_intext,
    parse_bibtex,
)
from .csl import (
    CSLFormatter,
    compress_numeric_ranges,
    expand_numeric_group,
    normalize_csl_style,
)
from .omml import (
    _MD_TOKEN_SPLIT_RE,
    _find_closing_delim,
    _is_infix_space_delim,
    _make_omath_para,
    _split_math_and_text,
    latex_to_omml_element,
)
from .omml_split import sanitize_xml_text
from .templates import (
    CrossReferenceManager,
    DocumentTemplate,
    _apply_three_line_borders,
    _strip_caption_prefix,
    apply_explicit_fonts,
    convert_svg_to_png_bytes,
    get_template,
    list_templates,
    resolve_page_size,
    strip_theme_fonts,
)

_INLINE_MD_RE = re.compile(r"(\*\*[^*\n]+?\*\*|\*[^*\n]+?\*|`[^`\n]+?`)")
_ANGLE_CITE_RE = re.compile(r"<<([^>\n]{1,200})>>")
_BRACKET_CITE_RE = re.compile(r"\[([^\]\n]{1,200})\]")
_LATEX_CITE_RE = re.compile(r"\\cite[pt]?(?:author|year)?\{([^}\n]{1,200})\}")
_ADJACENT_NUM_CITE_RE = re.compile(r"\[(\d+(?:[–\-]\d+)?(?:\s*,\s*\d+(?:[–\-]\d+)?)*)\]\s*\[(\d+(?:[–\-]\d+)?(?:\s*,\s*\d+(?:[–\-]\d+)?)*)\]")
_ADJACENT_APA_CITE_RE = re.compile(
    r"\(([^()\n]+,\s*(?:\d{4}|n\.d\.))\)\s*\(([^()\n]+,\s*(?:\d{4}|n\.d\.))\)"
)
logger = logging.getLogger(__name__)


def _is_cjk(text: str) -> bool:
    return len(_CJK_TITLE_RE.findall(text or "")) >= 4


def _set_east_asia_font(target, ea_font: str) -> None:
    """Attach an East-Asian font face (`w:eastAsia`) on a style or run."""
    rpr = target._element.get_or_add_rPr()
    apply_explicit_fonts(rpr, east_asia_font=ea_font)


def _resolve_initial_csl_style(template_key: str, lang: str, csl_style: str | None) -> str:
    if csl_style is not None and csl_style.strip():
        return normalize_csl_style(csl_style)
    tname = (template_key or "").strip().lower()
    if any(
        tok in tname
        for tok in ("apa", "gbt", "gb7714", "gb/t", "nature", "springer", "lncs", "ieee")
    ) or _CJK_TITLE_RE.search(tname):
        return normalize_csl_style(template_key)
    return "gbt7714" if lang == "zh" else "ieee"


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
        csl_style: str | None = None,
        page_size: str | None = None,
    ):
        if isinstance(template, str):
            # Keep the requested name: unknown keys (e.g. "gb7714") still fall
            # back to the default layout but must keep their reference style.
            self._template_key = template
            self._template = get_template(template)
        else:
            self._template_key = template.name
            self._template = template

        clean_title = sanitize_xml_text(title)
        if language in ("zh", "en"):
            self._lang = language
        else:
            self._lang = "zh" if _is_cjk(clean_title) else "en"

        self._csl_style = _resolve_initial_csl_style(self._template_key, self._lang, csl_style)
        self._page_width, self._page_height = resolve_page_size(
            page_size, self._template, self._lang,
        )

        self.doc = Document()
        self._figure_count = 0
        self._table_count = 0
        self._equation_count = 0
        self._section_counters: list[int] = [0, 0, 0]  # level 1, 2, 3
        self._refs = CrossReferenceManager(language=self._lang)
        self._cite_key_to_num: dict[str, int] = {}
        self._cite_key_to_apa: dict[str, str] = {}
        self._setup_styles()
        self._add_title_block(clean_title, authors, affiliation)
        if abstract:
            self._add_abstract(abstract, keywords=keywords)
        if self._template.columns > 1:
            body_section = self.doc.add_section(WD_SECTION.CONTINUOUS)
            self._configure_section_layout(body_section, columns=self._template.columns)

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
        latin = latin_font or t.body_font
        run.font.name = latin
        ea = east_asia_font or ("宋体" if self._lang == "zh" else None)
        apply_explicit_fonts(run._element.get_or_add_rPr(), latin, east_asia_font=ea)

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
            r = paragraph.add_run("")
            r.bold = base_bold
            r.italic = base_italic
            if font_size is not None:
                r.font.size = Pt(font_size)
            self._apply_run_font(r, latin_font, east_asia_font=east_asia_font)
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
            r = paragraph.add_run(sanitize_xml_text(chunk))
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

    def _configure_section_layout(self, section, *, columns: int = 1) -> None:
        """Apply page dimensions, margins, and column count to a Word section."""
        t = self._template
        section.page_width = Inches(self._page_width)
        section.page_height = Inches(self._page_height)
        section.top_margin = Inches(t.margin_top)
        section.bottom_margin = Inches(t.margin_bottom)
        section.left_margin = Inches(t.margin_left)
        section.right_margin = Inches(t.margin_right)

        sect_pr = section._sectPr
        for old in sect_pr.findall(qn("w:cols")):
            sect_pr.remove(old)
        if columns > 1:
            cols_elem = sect_pr.makeelement(qn("w:cols"), {
                qn("w:num"): str(columns),
                qn("w:space"): "720",
            })
            sect_pr.append(cols_elem)

    def _setup_styles(self) -> None:
        """Configure page layout and text styles from the active template."""
        t = self._template

        for section in self.doc.sections:
            self._configure_section_layout(section, columns=1)

        ea_body = "宋体" if self._lang == "zh" else None
        ea_head = "黑体" if self._lang == "zh" else None

        rpr_default = self.doc.styles.element.find(".//" + qn("w:rPrDefault"))
        if rpr_default is not None:
            def_rpr = rpr_default.find(qn("w:rPr"))
            if def_rpr is not None:
                apply_explicit_fonts(def_rpr, t.body_font, east_asia_font=ea_body)

        style = self.doc.styles["Normal"]
        style.font.size = Pt(t.body_font_size)
        style.font.name = t.body_font
        style.paragraph_format.line_spacing = t.line_spacing
        style.paragraph_format.space_after = Pt(t.space_after_paragraph)
        apply_explicit_fonts(style._element.get_or_add_rPr(), t.body_font, east_asia_font=ea_body)

        for level in range(1, 4):
            name = f"Heading {level}"
            if name in self.doc.styles:
                h = self.doc.styles[name]
                h.font.name = t.heading_font
                h.font.color.rgb = RGBColor(*t.heading_color)
                apply_explicit_fonts(h._element.get_or_add_rPr(), t.heading_font, east_asia_font=ea_head)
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

        for extra_name in ("Title", "Subtitle"):
            if extra_name in self.doc.styles:
                es = self.doc.styles[extra_name]
                es.font.name = t.heading_font
                apply_explicit_fonts(es._element.get_or_add_rPr(), t.heading_font, east_asia_font=ea_head)

        for rfonts in self.doc.styles.element.iter(qn("w:rFonts")):
            strip_theme_fonts(rfonts)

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
            run = p.add_run(sanitize_xml_text(", ".join(authors)))
            run.font.size = Pt(t.author_font_size)
            self._apply_run_font(run, t.body_font)
            p.paragraph_format.space_after = Pt(2)

        if affiliation:
            p = self.doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = p.add_run(sanitize_xml_text(affiliation))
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
            sanitize_xml_text(text),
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
            kw_clean = [sanitize_xml_text(k.strip()) for k in keywords if k and k.strip()]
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
        text = sanitize_xml_text(text)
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

        clean_label = sanitize_xml_text(label.strip())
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

        clean_title = sanitize_xml_text(title)
        if label:
            self._refs.register(label, "Section", sec_number, title=clean_title)

        heading_text = f"{sec_number}. {clean_title}" if t.heading_numbered else clean_title
        self.doc.add_heading(heading_text, level=level)

        for para_text in content.split("\n\n"):
            para_text = sanitize_xml_text(para_text.strip())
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
            run = p.add_run(sanitize_xml_text(f"[Missing figure: {image_path}]"))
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
        if path.suffix.lower() == ".svg":
            png_bytes = convert_svg_to_png_bytes(path, dpi=300)
            if png_bytes is not None:
                run.add_picture(io.BytesIO(png_bytes), width=Inches(width))
            else:
                run.text = sanitize_xml_text(f"[SVG figure: {path.name}]")
                run.italic = True
                self._apply_run_font(run, t.body_font)
        else:
            run.add_picture(str(path), width=Inches(width))

        clean_cap = sanitize_xml_text(_strip_caption_prefix(caption, "figure"))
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
            clean_cap = sanitize_xml_text(_strip_caption_prefix(caption, "table"))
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

        n_cols = max([len(headers), *(len(r) for r in rows)], default=0)
        if n_cols > len(headers):
            logger.warning(
                "Table row has %d columns, exceeding headers length %d; padding headers.",
                n_cols,
                len(headers),
            )
            padded_headers = [*headers, *([""] * (n_cols - len(headers)))]
        else:
            padded_headers = list(headers)

        table = self.doc.add_table(rows=1, cols=n_cols)
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.style = "Table Grid"

        for i, header in enumerate(padded_headers):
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

    def _collect_cited_keys(
        self,
        known_keys: set[str],
        alias_map: dict[str, str] | None = None,
    ) -> list[str]:
        """Scan document paragraphs and tables for cited keys in appearance order."""
        found: list[str] = []
        seen: set[str] = set()

        def _scan_text(txt: str) -> None:
            matches = [
                m
                for pat in (_ANGLE_CITE_RE, _BRACKET_CITE_RE, _LATEX_CITE_RE)
                for m in pat.finditer(txt)
            ]
            matches.sort(key=lambda m: m.start())
            for m in matches:
                for tok in re.split(r"[,;]", m.group(1)):
                    kl = tok.strip().lower()
                    if not kl:
                        continue
                    if alias_map and kl in alias_map:
                        kl = alias_map[kl]
                    if kl in known_keys and kl not in seen:
                        seen.add(kl)
                        found.append(kl)

        for para in self.doc.paragraphs:
            _scan_text(para.text)
        for table in self.doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    for para in cell.paragraphs:
                        _scan_text(para.text)
        return found

    def add_references(
        self,
        references: list[Reference],
        *,
        cited_only: bool = False,
        style: str | None = None,
        _alias_map: dict[str, str] | None = None,
    ) -> None:
        """Add a References section formatted per the active template/CSL style.

        The citation label style is chosen by *style* or template: ``apa*`` →
        author–year (alphabetical), ``springer*`` → Springer numbered
        (alphabetical), ``gbt``/``gb7714``/Chinese → GB/T 7714 (appearance order),
        ``nature`` → Nature numbered (appearance order), ``ieee*``/``default``
        → IEEE numbered (appearance order).

        Args:
            references: List of Reference objects to format.
            cited_only: When True, omit references not cited in the document body.
            style: Optional explicit CSL style override.
        """
        t = self._template
        if style is not None and style.strip():
            self._csl_style = normalize_csl_style(style)
        csl_style = self._csl_style
        formatter = CSLFormatter(csl_style)
        known_keys = {r.key.lower() for r in references}
        cited_keys = self._collect_cited_keys(known_keys, alias_map=_alias_map)

        formatted = formatter.format_bibliography(
            references,
            cited_keys=cited_keys,
            cited_only=cited_only,
        )

        heading = "参考文献" if self._lang == "zh" else "References"
        self.doc.add_heading(heading, level=1)

        ref_by_key = {r.key.lower(): r for r in references}
        for entry in formatted:
            if entry.number is not None:
                self._cite_key_to_num[entry.key] = entry.number
                self._cite_key_to_num[entry.key.lower()] = entry.number
            ref_obj = ref_by_key.get(entry.key.lower())
            apa_label = _format_apa_intext(ref_obj) if ref_obj is not None else entry.intext_label
            self._cite_key_to_apa[entry.key] = apa_label
            self._cite_key_to_apa[entry.key.lower()] = apa_label

            p = self.doc.add_paragraph()
            p.paragraph_format.left_indent = Inches(0.4)
            p.paragraph_format.first_line_indent = Inches(-0.4)
            p.paragraph_format.space_after = Pt(4)
            for span in entry.spans:
                if not span.text:
                    continue
                run = p.add_run(sanitize_xml_text(span.text))
                run.italic = span.italic
                run.bold = span.bold
                run.font.size = Pt(t.reference_font_size)
                self._apply_run_font(run, t.body_font)

    def add_references_from_bibtex(
        self,
        bib_path: str,
        *,
        deduplicate: bool = True,
        cited_only: bool = False,
        style: str | None = None,
    ) -> None:
        """Parse a .bib file, optionally deduplicate, and add references."""
        refs = parse_bibtex(bib_path)
        if not refs:
            return
        if not deduplicate:
            self.add_references(refs, cited_only=cited_only, style=style)
            return

        seen_doi: dict[str, Reference] = {}
        seen_title_year: dict[tuple[str, int], Reference] = {}
        deduped: list[Reference] = []
        alias_to_canonical: list[tuple[str, Reference]] = []
        alias_lower_map: dict[str, str] = {}
        for ref in refs:
            norm_doi = ref.doi.strip().lower()
            norm_title = re.sub(
                r"[^a-z0-9\u4e00-\u9fff]+", "", _clean_bibtex_text(ref.title).lower(),
            )
            matched: Reference | None = None
            if norm_doi and norm_doi in seen_doi:
                matched = seen_doi[norm_doi]
            elif norm_title and (norm_title, ref.year) in seen_title_year:
                matched = seen_title_year[(norm_title, ref.year)]

            if matched is not None:
                alias_to_canonical.append((ref.key, matched))
                alias_lower_map[ref.key.lower()] = matched.key.lower()
                continue

            deduped.append(ref)
            if norm_doi:
                seen_doi[norm_doi] = ref
            if norm_title:
                seen_title_year[(norm_title, ref.year)] = ref

        self.add_references(
            deduped,
            cited_only=cited_only,
            style=style,
            _alias_map=alias_lower_map,
        )
        for alias_key, canonical in alias_to_canonical:
            num = self._cite_key_to_num.get(canonical.key)
            if num is not None:
                self._cite_key_to_num[alias_key] = num
                self._cite_key_to_num[alias_key.lower()] = num
            apa_label = self._cite_key_to_apa.get(canonical.key) or _format_apa_intext(canonical)
            self._cite_key_to_apa[alias_key] = apa_label
            self._cite_key_to_apa[alias_key.lower()] = apa_label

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
        is_apa = self._csl_style == "apa" and bool(self._cite_key_to_apa)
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
            return f"[{compress_numeric_ranges(nums)}]"

        out = _ANGLE_CITE_RE.sub(_repl, text)
        out = _LATEX_CITE_RE.sub(_repl, out)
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
                        nums = expand_numeric_group(m.group(1)) + expand_numeric_group(m.group(2))
                        return f"[{compress_numeric_ranges(nums)}]"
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
                if has_cites and ("[" in txt or "<<" in txt or "\\cite" in txt):
                    txt = self._resolve_citations_in_text(txt)
                if txt != run.text:
                    run.text = sanitize_xml_text(txt)

            # Fallback if a marker/citation was split across adjacent runs within
            # the same contiguous <w:r> group (split at non-run elements such as
            # <m:oMath>, <m:oMathPara>, <w:hyperlink> so post-equation text never
            # teleports across an equation).
            full = "".join(r.text for r in group)
            if "{ref:" in full or (has_cites and ("[" in full or "<<" in full or "\\cite" in full)):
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
