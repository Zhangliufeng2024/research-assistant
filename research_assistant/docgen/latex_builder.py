"""LaTeX manuscript + BibTeX generator for academic venues.

Produces clean, compilable ``.tex`` and ``.bib`` files for:
- ``ieee`` (``IEEEtran``)
- ``elsevier`` (``elsarticle``)
- ``springer`` (``sn-jnl``)
- ``acm`` (``acmart``)
- ``cn_xelatex`` (``ctexart``)
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .bibtex import _CJK_TITLE_RE, Reference, parse_bibtex
from .omml import _split_math_and_text

_INLINE_MD_TOKEN_RE = re.compile(r"(\*\*[^*\n]+?\*\*|\*[^*\n]+?\*)")
_REF_MARKER_RE = re.compile(r"\{ref:([^}]+)\}")
_BRACKET_KEY_RE = re.compile(r"\[([A-Za-z0-9_:\-]+(?:\s*,\s*[A-Za-z0-9_:\-]+)*)\]")
_LATEX_CMD_SPAN_RE = re.compile(r"(\\(?:cite[pt]?(?:author|year)?|ref|eqref|label)\{[^}]+\})")


@dataclass(frozen=True)
class LatexVenueConfig:
    """Document-class and package configuration for a LaTeX venue."""

    name: str
    document_class: str
    class_options: str
    bib_style: str
    packages: tuple[str, ...]
    is_chinese: bool = False


LATEX_VENUES: dict[str, LatexVenueConfig] = {
    "ieee": LatexVenueConfig(
        name="ieee",
        document_class="IEEEtran",
        class_options="conference",
        bib_style="IEEEtran",
        packages=("cite", "amsmath", "amssymb", "graphicx", "booktabs", "hyperref"),
    ),
    "elsevier": LatexVenueConfig(
        name="elsevier",
        document_class="elsarticle",
        class_options="preprint,12pt",
        bib_style="elsarticle-num",
        packages=("amsmath", "amssymb", "graphicx", "booktabs", "hyperref"),
    ),
    "springer": LatexVenueConfig(
        name="springer",
        document_class="sn-jnl",
        class_options="sn-mathphys,Numbered",
        bib_style="sn-mathphys",
        packages=("amsmath", "amssymb", "graphicx", "booktabs", "hyperref"),
    ),
    "acm": LatexVenueConfig(
        name="acm",
        document_class="acmart",
        class_options="sigconf",
        bib_style="ACM-Reference-Format",
        packages=("amsmath", "graphicx", "booktabs"),
    ),
    "cn_xelatex": LatexVenueConfig(
        name="cn_xelatex",
        document_class="ctexart",
        class_options="UTF8",
        bib_style="gbt7714-numerical",
        packages=("amsmath", "amssymb", "graphicx", "booktabs", "hyperref", "geometry"),
        is_chinese=True,
    ),
}

_VENUE_ALIASES: dict[str, str] = {
    "ieee": "ieee",
    "ieee_journal": "ieee",
    "ieee_conference": "ieee",
    "ieeetran": "ieee",
    "elsevier": "elsevier",
    "elsarticle": "elsevier",
    "springer": "springer",
    "sn-jnl": "springer",
    "acm": "acm",
    "acmart": "acm",
    "cn_xelatex": "cn_xelatex",
    "ctexart": "cn_xelatex",
    "gbt7714": "cn_xelatex",
}


def resolve_latex_venue(name: str) -> LatexVenueConfig:
    """Resolve a venue name or alias to a :class:`LatexVenueConfig`."""
    key = _VENUE_ALIASES.get((name or "").strip().lower(), "ieee")
    return LATEX_VENUES[key]


def _escape_latex_plain(text: str) -> str:
    """Escape LaTeX special characters in plain prose (outside math/commands)."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in ("$", "%", "&", "#", "_", "{", "}"):
            out.append(text[i : i + 2])
            i += 2
            continue
        if ch in ("&", "%", "#", "_"):
            out.append("\\" + ch)
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _format_prose_segment(text: str, known_keys: set[str]) -> str:
    """Convert Markdown bold/italic, ``{ref:...}``, and ``[cite_key]`` in prose."""
    def _replace_refs_and_cites(chunk: str) -> str:
        chunk = _REF_MARKER_RE.sub(lambda m: f"\\ref{{{m.group(1)}}}", chunk)
        if known_keys:
            def _bracket_repl(m: re.Match[str]) -> str:
                tokens = [t.strip() for t in m.group(1).split(",") if t.strip()]
                if tokens and all(t.lower() in known_keys for t in tokens):
                    return f"\\cite{{{', '.join(tokens)}}}"
                return m.group(0)
            chunk = _BRACKET_KEY_RE.sub(_bracket_repl, chunk)
        return chunk

    # Preserve existing \cite{...}, \ref{...}, \label{...} commands verbatim.
    parts = _LATEX_CMD_SPAN_RE.split(text)
    rendered: list[str] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            rendered.append(part)
            continue
        sub = _replace_refs_and_cites(part)
        # Re-split in case _replace_refs_and_cites introduced \ref / \cite
        sub_parts = _LATEX_CMD_SPAN_RE.split(sub)
        for s_idx, s_part in enumerate(sub_parts):
            if s_idx % 2 == 1:
                rendered.append(s_part)
                continue
            md_parts = _INLINE_MD_TOKEN_RE.split(s_part)
            for m_idx, mp in enumerate(md_parts):
                if not mp:
                    continue
                if m_idx % 2 == 1:
                    if mp.startswith("**") and mp.endswith("**"):
                        rendered.append(f"\\textbf{{{_escape_latex_plain(mp[2:-2])}}}")
                    elif mp.startswith("*") and mp.endswith("*"):
                        rendered.append(f"\\textit{{{_escape_latex_plain(mp[1:-1])}}}")
                else:
                    rendered.append(_escape_latex_plain(mp))
    return "".join(rendered)


def _latex_inline(text: str, known_keys: set[str]) -> str:
    """Render inline Markdown, math, and citations to LaTeX."""
    if not text:
        return ""
    out: list[str] = []
    for kind, seg in _split_math_and_text(text):
        if kind == "inline_math":
            out.append(f"${seg}$")
        elif kind == "display_math":
            out.append(f"\\[{seg}\\]")
        elif kind == "code":
            out.append(f"\\texttt{{{_escape_latex_plain(seg)}}}")
        else:
            out.append(_format_prose_segment(seg, known_keys))
    return "".join(out)


def _reference_to_bibtex(ref: Reference) -> str:
    """Serialize a :class:`Reference` into a clean BibTeX entry."""
    entry_type = (ref.ref_type or "article").strip().lower()
    fields: list[tuple[str, str]] = []
    if ref.authors:
        fields.append(("author", ref.authors))
    if ref.title:
        fields.append(("title", f"{{{ref.title}}}"))
    if ref.journal:
        fields.append(("journal", ref.journal))
    if ref.booktitle:
        fields.append(("booktitle", ref.booktitle))
    if ref.publisher:
        fields.append(("publisher", ref.publisher))
    if ref.year:
        fields.append(("year", str(ref.year)))
    if ref.volume:
        fields.append(("volume", ref.volume))
    if ref.issue:
        fields.append(("number", ref.issue))
    if ref.pages:
        fields.append(("pages", ref.pages))
    if ref.doi:
        fields.append(("doi", ref.doi))
    if ref.url:
        fields.append(("url", ref.url))

    lines = [f"@{entry_type}{{{ref.key},"]
    for idx, (k, v) in enumerate(fields):
        comma = "," if idx < len(fields) - 1 else ""
        lines.append(f"  {k} = {{{v}}}{comma}")
    lines.append("}")
    return "\n".join(lines)


class LatexPaperBuilder:
    """High-level builder generating compilable ``.tex`` and ``.bib`` manuscripts."""

    def __init__(
        self,
        title: str,
        authors: list[str] | None = None,
        abstract: str | None = None,
        affiliation: str | None = None,
        template: str = "ieee",
        keywords: list[str] | None = None,
        language: str = "auto",
    ) -> None:
        self.title = title
        self.authors = list(authors or [])
        self.abstract = abstract or ""
        self.affiliation = affiliation or ""
        self.keywords = [k.strip() for k in (keywords or []) if k and k.strip()]
        self._venue = resolve_latex_venue(template)
        if language in ("zh", "en"):
            self._lang = language
        elif self._venue.is_chinese or _CJK_TITLE_RE.search(title):
            self._lang = "zh"
        else:
            self._lang = "en"

        self._body_blocks: list[tuple[str, tuple]] = []
        self._references: list[Reference] = []

    @staticmethod
    def available_templates() -> list[str]:
        """Return all supported LaTeX venue template names."""
        return list(LATEX_VENUES.keys())

    @property
    def venue(self) -> LatexVenueConfig:
        return self._venue

    def add_section(
        self,
        title: str,
        content: str,
        level: int = 1,
        label: str | None = None,
    ) -> None:
        """Add a section (level 1-3) with body paragraphs."""
        level = max(1, min(3, level))
        self._body_blocks.append(("section", (title, content, level, label)))

    def add_paragraph(self, text: str) -> None:
        """Add a standalone paragraph."""
        self._body_blocks.append(("paragraph", (text,)))

    def add_equation(self, latex: str, label: str = "") -> None:
        """Add a display equation environment."""
        expr = latex.strip()
        if expr.startswith("$$") and expr.endswith("$$") and len(expr) >= 4:
            expr = expr[2:-2].strip()
        elif expr.startswith("$") and expr.endswith("$") and len(expr) >= 2:
            expr = expr[1:-1].strip()
        self._body_blocks.append(("equation", (expr, label.strip())))

    def add_figure(
        self,
        image_path: str,
        caption: str,
        label: str | None = None,
        width: str = r"0.9\linewidth",
    ) -> None:
        """Add a ``figure`` environment with ``\\includegraphics`` and ``\\caption``."""
        self._body_blocks.append(("figure", (image_path, caption, label, width)))

    def add_table(
        self,
        headers: list[str],
        rows: list[list[str]],
        caption: str | None = None,
        label: str | None = None,
    ) -> None:
        """Add a ``booktabs`` three-line ``table`` environment."""
        self._body_blocks.append(("table", (list(headers), [list(r) for r in rows], caption, label)))

    def add_references(self, references: list[Reference]) -> None:
        """Register references to be written to the companion ``.bib`` file."""
        self._references = list(references)

    def add_references_from_bibtex(self, bib_path: str) -> None:
        """Load references from an existing ``.bib`` file."""
        refs = parse_bibtex(bib_path)
        if refs:
            self._references = refs

    def render_bib(self) -> str:
        """Render all registered references as BibTeX."""
        return "\n\n".join(_reference_to_bibtex(r) for r in self._references) + (
            "\n" if self._references else ""
        )

    def render_tex(self, bib_stem: str = "references") -> str:
        """Render the complete LaTeX document source."""
        v = self._venue
        known_keys = {r.key.lower() for r in self._references}
        lines: list[str] = [
            f"\\documentclass[{v.class_options}]{{{v.document_class}}}",
        ]
        for pkg in v.packages:
            lines.append(f"\\usepackage{{{pkg}}}")
        lines.append("")

        if v.name == "elsevier":
            lines.extend(self._render_elsevier_frontmatter(known_keys))
        else:
            lines.extend(self._render_standard_frontmatter(known_keys))

        for kind, payload in self._body_blocks:
            if kind == "section":
                title, content, level, label = payload
                cmd = {1: "section", 2: "subsection", 3: "subsubsection"}[level]
                lines.append(f"\\{cmd}{{{_latex_inline(title, known_keys)}}}")
                if label:
                    lines.append(f"\\label{{{label}}}")
                for para in content.split("\n\n"):
                    para = para.strip()
                    if para:
                        lines.append(_latex_inline(para, known_keys))
                        lines.append("")
            elif kind == "paragraph":
                (text,) = payload
                stripped = text.strip()
                if stripped.startswith("$$") and stripped.endswith("$$") and len(stripped) > 4:
                    lines.append("\\[")
                    lines.append(stripped[2:-2].strip())
                    lines.append("\\]")
                elif stripped:
                    lines.append(_latex_inline(stripped, known_keys))
                lines.append("")
            elif kind == "equation":
                expr, label = payload
                lines.append("\\begin{equation}")
                if label:
                    lines.append(f"  \\label{{{label}}}")
                lines.append(f"  {expr}")
                lines.append("\\end{equation}")
                lines.append("")
            elif kind == "figure":
                img, caption, label, width = payload
                lines.append("\\begin{figure}[htbp]")
                lines.append("  \\centering")
                lines.append(f"  \\includegraphics[width={width}]{{{img}}}")
                lines.append(f"  \\caption{{{_latex_inline(caption, known_keys)}}}")
                if label:
                    lines.append(f"  \\label{{{label}}}")
                lines.append("\\end{figure}")
                lines.append("")
            elif kind == "table":
                headers, rows, caption, label = payload
                col_spec = "l" * max(1, len(headers))
                lines.append("\\begin{table}[htbp]")
                lines.append("  \\centering")
                if caption:
                    lines.append(f"  \\caption{{{_latex_inline(caption, known_keys)}}}")
                if label:
                    lines.append(f"  \\label{{{label}}}")
                lines.append(f"  \\begin{{tabular}}{{{col_spec}}}")
                lines.append("    \\toprule")
                lines.append(
                    "    " + " & ".join(_latex_inline(str(h), known_keys) for h in headers) + r" \\"
                )
                lines.append("    \\midrule")
                for row in rows:
                    cells = [_latex_inline(str(c), known_keys) for c in row[: len(headers)]]
                    lines.append("    " + " & ".join(cells) + r" \\")
                lines.append("    \\bottomrule")
                lines.append("  \\end{tabular}")
                lines.append("\\end{table}")
                lines.append("")

        if self._references:
            lines.append(f"\\bibliographystyle{{{v.bib_style}}}")
            lines.append(f"\\bibliography{{{bib_stem}}}")
            lines.append("")

        lines.append("\\end{document}")
        return "\n".join(lines)

    def _render_standard_frontmatter(self, known_keys: set[str]) -> list[str]:
        v = self._venue
        lines: list[str] = [f"\\title{{{_latex_inline(self.title, known_keys)}}}"]
        if self.authors:
            if v.name == "acm":
                for auth in self.authors:
                    lines.append(f"\\author{{{_escape_latex_plain(auth)}}}")
                    if self.affiliation:
                        lines.append(
                            f"\\affiliation{{\\institution{{{_escape_latex_plain(self.affiliation)}}}}}"
                        )
            else:
                sep = r" \and "
                auth_str = sep.join(_escape_latex_plain(a) for a in self.authors)
                if self.affiliation:
                    auth_str += f" \\\\ \\small {_escape_latex_plain(self.affiliation)}"
                lines.append(f"\\author{{{auth_str}}}")
        if v.is_chinese:
            lines.append("\\date{}")
        lines.append("")
        lines.append("\\begin{document}")
        lines.append("\\maketitle")
        lines.append("")
        if self.abstract:
            lines.append("\\begin{abstract}")
            lines.append(_latex_inline(self.abstract, known_keys))
            lines.append("\\end{abstract}")
            lines.append("")
        if self.keywords:
            kw_str = ", ".join(_escape_latex_plain(k) for k in self.keywords)
            if v.name == "ieee":
                lines.append(f"\\begin{{IEEEkeywords}}\n{kw_str}\n\\end{{IEEEkeywords}}")
            elif v.is_chinese:
                lines.append(f"\\noindent\\textbf{{关键词：}}{'；'.join(_escape_latex_plain(k) for k in self.keywords)}")
            else:
                lines.append(f"\\keywords{{{kw_str}}}")
            lines.append("")
        return lines

    def _render_elsevier_frontmatter(self, known_keys: set[str]) -> list[str]:
        lines: list[str] = ["\\begin{document}", "\\begin{frontmatter}"]
        lines.append(f"\\title{{{_latex_inline(self.title, known_keys)}}}")
        for auth in self.authors:
            lines.append(f"\\author{{{_escape_latex_plain(auth)}}}")
        if self.affiliation:
            lines.append(f"\\affiliation{{organization={{{_escape_latex_plain(self.affiliation)}}}}}")
        if self.abstract:
            lines.append("\\begin{abstract}")
            lines.append(_latex_inline(self.abstract, known_keys))
            lines.append("\\end{abstract}")
        if self.keywords:
            lines.append("\\begin{keyword}")
            lines.append(" \\sep ".join(_escape_latex_plain(k) for k in self.keywords))
            lines.append("\\end{keyword}")
        lines.append("\\end{frontmatter}")
        lines.append("")
        return lines

    def save(self, tex_path: str, bib_path: str | None = None) -> tuple[str, str]:
        """Write ``.tex`` and companion ``.bib`` to disk and return resolved paths."""
        tex_p = Path(tex_path)
        tex_p.parent.mkdir(parents=True, exist_ok=True)
        bib_p = Path(bib_path) if bib_path else tex_p.with_suffix(".bib")
        bib_p.parent.mkdir(parents=True, exist_ok=True)

        tex_p.write_text(self.render_tex(bib_stem=bib_p.stem), encoding="utf-8")
        bib_p.write_text(self.render_bib(), encoding="utf-8")
        return str(tex_p.resolve()), str(bib_p.resolve())
