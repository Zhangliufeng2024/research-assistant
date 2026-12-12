"""Document completeness gate — no placeholders, sections present, figures exist."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .base import Gate, GateResult

_PLACEHOLDER_RE = re.compile(
    r"\bTODO\b|\bTBD\b|\bFIXME\b|PLACEHOLDER|Lorem ipsum|\[citation needed\]|"
    r"\[INSERT|\[Missing figure:|\[待补充\]|"
    r"\[Author Name\]|\[Affiliation\]|\[\?\?[^\]]+\]",
    re.IGNORECASE,
)
_GENERIC_AUTHOR_LINE_RE = re.compile(
    r"^Author Name$",
    re.MULTILINE,
)
_RAW_MD_BOLD_RE = re.compile(r"\*\*[^*\n]{1,80}\*\*")
_DOUBLE_CAPTION_RE = re.compile(
    r"(?:Figure|Fig\.)\s*\d+[\.:]?\s*(?:图|Figure|Fig\.)\s*\d+"
    r"|(?:Table|Tab\.)\s*\d+[\.:]?\s*(?:表|Table|Tab\.)\s*\d+"
    r"|图\s*\d+\s*图\s*\d+"
    r"|表\s*\d+\s*表\s*\d+",
    re.IGNORECASE,
)
_RAW_LATEX_RE = re.compile(
    r"\\&|\{\\AA\}|\\[\"'`~^]\s*\{?[A-Za-z]\}?|\{\\c\s+[A-Za-z]\}|\band others\."
)
_BRACKET_TOKEN_RE = re.compile(r"\[([^\]\n]{1,200})\]")
_TABLE_REF_NUM_RE = re.compile(
    r"(?:(?:^|[\s\W]|详见|见|如|据|按|看|附|与|和|及|第)表|\bTable)\s*(\d+)"
)
_FIGURE_REF_NUM_RE = re.compile(
    r"(?:(?:^|[\s\W]|详见|见|如|据|按|看|附|与|和|及|第)图|\b(?:Figure|Fig\.))\s*(\d+)"
)
_LOOKS_LIKE_BIB_KEY_RE = re.compile(
    r"^(?:[A-Za-z][A-Za-z0-9_:-]*\d{2,4}[A-Za-z0-9_:-]*|[A-Za-z]+_[A-Za-z0-9_]+)$"
)
_FIGURE_REF_RE = re.compile(r"figures/([\w.\-]+\.(?:png|jpg|jpeg|svg))", re.IGNORECASE)
_CJK_CHAR_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_REFERENCES_HEADINGS = frozenset({
    "references",
    "bibliography",
    "参考文献",
    "works cited",
    "literature cited",
})


def _normalize_heading_text(text: str) -> str:
    cleaned = re.sub(r"^#+\s*", "", (text or "").strip())
    cleaned = re.sub(r"^(?:\d+(?:\.\d+)*\.?|[IVXLCDM]+\.)\s+", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def _read_docx_details(
    docx_path: str | Path,
) -> tuple[str, str, str, list[str], set[str], int]:
    """Return ``(full_text, body_text, refs_text, heading_texts, standalone_lines, table_count)``."""
    from docx import Document

    doc = Document(str(docx_path))
    full_parts: list[str] = []
    body_parts: list[str] = []
    refs_parts: list[str] = []
    heading_texts: list[str] = []
    standalone_lines: set[str] = set()
    in_references = False

    for p in doc.paragraphs:
        text = p.text
        full_parts.append(text)
        raw = (text or "").strip()
        style_name = str(getattr(getattr(p, "style", None), "name", "") or "").lower()
        is_heading_style = (
            style_name.startswith("heading")
            or style_name.startswith("标题")
            or style_name in ("title", "subtitle")
        )
        if raw:
            norm_h = _normalize_heading_text(raw)
            if is_heading_style:
                heading_texts.append(norm_h)
                if norm_h in _REFERENCES_HEADINGS:
                    in_references = True
                elif in_references and style_name in ("heading 1", "title", "标题 1"):
                    in_references = False
            elif len(raw) <= 120 and "\n" not in raw:
                standalone_lines.add(norm_h)
                if norm_h in _REFERENCES_HEADINGS:
                    in_references = True

        if in_references:
            refs_parts.append(text)
        else:
            body_parts.append(text)

    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                full_parts.append(cell.text)
                body_parts.append(cell.text)

    return (
        "\n".join(full_parts),
        "\n".join(body_parts),
        "\n".join(refs_parts),
        heading_texts,
        standalone_lines,
        len(doc.tables),
    )


def _read_docx_stats(docx_path: str | Path) -> tuple[str, int]:
    """Return concatenated paragraph/table text and number of Word tables."""
    full_text, _, _, _, _, table_count = _read_docx_details(docx_path)
    return full_text, table_count


def extract_docx_text(docx_path: str | Path) -> str:
    """Concatenated paragraph text of a .docx file."""
    text, _ = _read_docx_stats(docx_path)
    return text


def count_words(text: str) -> int:
    cjk_count = len(_CJK_CHAR_RE.findall(text))
    non_cjk = _CJK_CHAR_RE.sub(" ", text)
    return cjk_count + len(re.findall(r"\S+", non_cjk))


class DocGate(Gate):
    """Check a generated .docx for completeness and publication hygiene.

    Blocking checks:
      - file exists and is readable
      - every expected section title appears in the document text
      - figure paths referenced in the text exist on disk
      - no placeholder markers (TODO / [Author Name] / [??label] ...)
      - no unresolved BibTeX citation keys (when ``bib_path`` is provided)
      - no raw Markdown ``**bold**`` or double-prefixed figure/table captions
      - no raw LaTeX bibliography artifacts (``\\&``, ``{\\AA}``, ``and others.``)
      - no referenced table number exceeding actual Word table count
      - word count >= ratio * target_words (when target_words given)
    """

    name = "document"

    def __init__(
        self,
        docx_path: str | Path,
        expected_sections: list[str] | None = None,
        figures_dir: str | Path | None = None,
        target_words: int | None = None,
        min_words_ratio: float = 0.8,
        bib_path: str | Path | None = None,
    ) -> None:
        self.docx_path = Path(docx_path)
        self.expected_sections = expected_sections or []
        self.figures_dir = Path(figures_dir) if figures_dir else None
        self.target_words = target_words
        self.min_words_ratio = min_words_ratio
        self.bib_path = Path(bib_path) if bib_path else None

    async def run(self, context: dict[str, Any]) -> GateResult:
        failures: list[str] = []
        details: dict[str, Any] = {"docx": str(self.docx_path)}

        if not self.docx_path.exists():
            return self._result(False, [f"document not found: {self.docx_path}"])

        try:
            (
                text,
                body_text,
                refs_text,
                heading_texts,
                standalone_lines,
                table_count,
            ) = _read_docx_details(self.docx_path)
        except Exception as e:
            return self._result(False, [f"cannot read document: {e}"])

        # 1. Sections present (via heading styles or standalone heading lines)
        missing: list[str] = []
        for s in self.expected_sections:
            norm_s = _normalize_heading_text(s)
            if not norm_s:
                continue
            in_headings = any(norm_s == h or norm_s in h for h in heading_texts)
            in_standalone = norm_s in standalone_lines
            if not (in_headings or in_standalone):
                missing.append(s)
        if missing:
            failures.append(f"missing sections: {', '.join(missing)}")
        details["sections_expected"] = len(self.expected_sections)
        details["sections_missing"] = missing

        # 2. Referenced figures exist
        referenced = _FIGURE_REF_RE.findall(text)
        missing_figs = []
        if self.figures_dir is not None:
            for name in sorted(set(referenced)):
                if not (self.figures_dir / name).exists():
                    missing_figs.append(name)
            if missing_figs:
                failures.append(f"figures referenced but missing on disk: {', '.join(missing_figs)}")
        details["figures_referenced"] = sorted(set(referenced))
        details["figures_missing"] = missing_figs

        # 3. Placeholders & generic author lines
        placeholders = _PLACEHOLDER_RE.findall(text) + _GENERIC_AUTHOR_LINE_RE.findall(text)
        if placeholders:
            failures.append(
                f"placeholder text found ({len(placeholders)}x): "
                f"{sorted(set(p.upper() for p in placeholders))}"
            )
        details["placeholders"] = len(placeholders)

        # 4. Manuscript-to-.bib citation alignment
        unresolved_keys: list[str] = []
        undefined_keys: list[str] = []
        uncited_keys: list[str] = []
        if self.bib_path is not None and self.bib_path.exists():
            from ..docgen import parse_bibtex

            bib_entries = [r for r in parse_bibtex(str(self.bib_path)) if r.key]
            bib_keys = {r.key.lower(): r.key for r in bib_entries}
            cited_lower: set[str] = set()
            seen_bad: set[str] = set()
            seen_undef: set[str] = set()

            for m in _BRACKET_TOKEN_RE.finditer(text):
                raw_bracket = m.group(0)
                if _PLACEHOLDER_RE.search(raw_bracket):
                    continue
                tokens = [t.strip() for t in re.split(r"[,;]", m.group(1)) if t.strip()]
                if not tokens:
                    continue
                if bib_keys and all(t.lower() in bib_keys for t in tokens):
                    for t in tokens:
                        kl = t.lower()
                        cited_lower.add(kl)
                        orig = bib_keys[kl]
                        if orig not in seen_bad:
                            seen_bad.add(orig)
                            unresolved_keys.append(orig)
                else:
                    for t in tokens:
                        if _LOOKS_LIKE_BIB_KEY_RE.match(t) and t.lower() not in bib_keys:
                            if t not in seen_undef:
                                seen_undef.add(t)
                                undefined_keys.append(t)

            if unresolved_keys:
                sample = ", ".join(unresolved_keys[:10])
                failures.append(
                    f"unresolved BibTeX citation keys ({len(unresolved_keys)}): {sample}"
                )
            if undefined_keys:
                sample = ", ".join(undefined_keys[:10])
                failures.append(
                    f"undefined BibTeX citation keys ({len(undefined_keys)}): {sample}"
                )

            # Check for uncited .bib entries (not referenced via [key] or author+year)
            search_haystack = (refs_text or body_text).lower()
            body_lower = body_text.lower()
            for r in bib_entries:
                kl = r.key.lower()
                if kl in cited_lower:
                    continue
                year_str = str(r.year) if getattr(r, "year", 0) else ""
                authors_raw = str(getattr(r, "authors", "") or "").strip()
                first_author = re.split(r"\band\b|[,;]", authors_raw)[0].strip()
                surname_parts = re.findall(r"[A-Za-z]+|[\u4e00-\u9fff]{2,}", first_author)
                surname = surname_parts[-1].lower() if surname_parts else ""
                if surname and year_str and (
                    (surname in search_haystack and year_str in search_haystack)
                    or (surname in body_lower and year_str in body_lower)
                ):
                    continue
                if not surname and r.title:
                    title_prefix = r.title[:30].strip().lower()
                    if title_prefix and title_prefix in search_haystack:
                        continue
                uncited_keys.append(r.key)

            if uncited_keys:
                sample = ", ".join(uncited_keys[:10])
                failures.append(
                    f"uncited BibTeX keys ({len(uncited_keys)}): {sample}"
                )

        details["unresolved_cite_keys"] = unresolved_keys
        details["undefined_cite_keys"] = undefined_keys
        details["uncited_bib_keys"] = uncited_keys

        # 5. Raw Markdown bold / double-prefixed captions / raw LaTeX artifacts
        raw_md = _RAW_MD_BOLD_RE.findall(text)
        if raw_md:
            failures.append(
                f"raw Markdown bold syntax leaked ({len(raw_md)}x): {raw_md[:3]}"
            )
        dbl_caps = _DOUBLE_CAPTION_RE.findall(text)
        if dbl_caps:
            failures.append(
                f"duplicate figure/table caption prefix ({len(dbl_caps)}x): {dbl_caps[:3]}"
            )
        raw_latex = _RAW_LATEX_RE.findall(text)
        if raw_latex:
            failures.append(
                f"raw LaTeX syntax leaked in document ({len(raw_latex)}x): {raw_latex[:5]}"
            )

        # 6. Table numbering exceeds actual tables
        # P1-15：不得以 table_count > 0 为前提——正文写"Table 1"而文档
        # 实际 0 张表时，旧实现整段跳过校验，Gate 全绿放行。
        bad_table_nums = sorted({
            int(n) for n in _TABLE_REF_NUM_RE.findall(text)
            if int(n) > table_count and int(n) < 100
        })
        if bad_table_nums:
            failures.append(
                f"referenced table number(s) {bad_table_nums} exceed actual Word table count ({table_count})"
            )
        details["table_count"] = table_count

        # 6b. Figure numbering monotonicity (first-seen order must be 1..N)
        fig_nums = [
            int(n) for n in _FIGURE_REF_NUM_RE.findall(body_text or text)
            if 0 < int(n) < 100
        ]
        unique_fig_nums = list(dict.fromkeys(fig_nums))
        details["figure_numbers"] = unique_fig_nums
        if unique_fig_nums != list(range(1, len(unique_fig_nums) + 1)):
            failures.append(
                f"non-monotonic figure numbering: {unique_fig_nums} "
                f"(expected {list(range(1, len(unique_fig_nums) + 1))})"
            )

        # 7. Word count (body only, excluding References section)
        words = count_words(body_text)
        details["word_count"] = words
        details["total_word_count"] = count_words(text)
        if self.target_words:
            floor = int(self.min_words_ratio * self.target_words)
            details["target_words"] = self.target_words
            details["word_floor"] = floor
            if words < floor:
                failures.append(
                    f"word count {words} below floor {floor} "
                    f"({self.min_words_ratio:.0%} of target {self.target_words})"
                )

        return self._result(not failures, failures or None, details)
