"""Pure-Python CSL (Citation Style Language) formatter.

Supports five publication styles without external ``citeproc`` dependencies:
- ``ieee``: IEEE numbered, citation-appearance order
- ``gbt7714``: GB/T 7714-2015 numbered, uppercase surnames, 3-author truncation, appearance order
- ``nature``: Nature numbered, citation-appearance order
- ``apa``: APA 7th edition author-year, alphabetical order, italic container/volume
- ``springer``: Springer LNCS/basic numbered, alphabetical order
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .bibtex import (
    _CJK_TITLE_RE,
    _GBT_TYPE_CODES,
    Reference,
    _clean_bibtex_text,
    _format_apa_intext,
    _initials,
    _normalize_page_range,
    _parse_author_name,
    _split_author_names,
)

SUPPORTED_CSL_STYLES: tuple[str, ...] = ("ieee", "apa", "gbt7714", "nature", "springer")
APPEARANCE_ORDER_STYLES: frozenset[str] = frozenset({"ieee", "gbt7714", "nature"})
ALPHABETICAL_ORDER_STYLES: frozenset[str] = frozenset({"apa", "springer"})


def normalize_csl_style(style: str) -> str:
    """Normalize a style or template name to one of :data:`SUPPORTED_CSL_STYLES`."""
    name = (style or "").strip().lower()
    if "apa" in name:
        return "apa"
    if "gbt" in name or "gb7714" in name or "gb/t" in name or _CJK_TITLE_RE.search(name):
        return "gbt7714"
    if "nature" in name:
        return "nature"
    if "springer" in name or "lncs" in name:
        return "springer"
    return "ieee"


def is_numeric_style(style: str) -> bool:
    """Return True for styles using numeric ``[n]`` in-text citations."""
    return normalize_csl_style(style) != "apa"


def compress_numeric_ranges(numbers: Iterable[int], dash: str = "–") -> str:
    """Compress sorted unique integers into ranges of 3+ consecutive numbers.

    Example:
        ``[1, 2, 3, 5]`` -> ``"1–3, 5"``
        ``[1, 2]`` -> ``"1, 2"``
    """
    unique = sorted({int(n) for n in numbers})
    if not unique:
        return ""

    groups: list[str] = []
    start = prev = unique[0]
    for num in unique[1:]:
        if num == prev + 1:
            prev = num
            continue
        groups.append(_format_range_group(start, prev, dash))
        start = prev = num
    groups.append(_format_range_group(start, prev, dash))
    return ", ".join(groups)


def _format_range_group(start: int, end: int, dash: str) -> str:
    if end - start >= 2:
        return f"{start}{dash}{end}"
    if end == start + 1:
        return f"{start}, {end}"
    return str(start)


def expand_numeric_group(group_text: str) -> list[int]:
    """Expand a compressed numeric string like ``'1–3, 5'`` into ``[1, 2, 3, 5]``."""
    nums: list[int] = []
    for part in group_text.split(","):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(\d+)\s*[–\-]\s*(\d+)", part)
        if m:
            lo, hi = int(m.group(1)), int(m.group(2))
            nums.extend(range(min(lo, hi), max(lo, hi) + 1))
        elif part.isdigit():
            nums.append(int(part))
    return nums


@dataclass(frozen=True)
class FormattedSpan:
    """A styled text span within a formatted bibliographic entry."""

    text: str
    italic: bool = False
    bold: bool = False


@dataclass
class FormattedReference:
    """A single formatted bibliography entry plus its in-text label."""

    key: str
    number: int | None
    spans: list[FormattedSpan]
    intext_label: str

    @property
    def text(self) -> str:
        """Plain-text rendering of the entry."""
        return "".join(s.text for s in self.spans)

    @property
    def markdown(self) -> str:
        """Markdown rendering preserving italic/bold spans."""
        parts: list[str] = []
        for s in self.spans:
            if not s.text:
                continue
            if s.bold and s.italic:
                parts.append(f"***{s.text}***")
            elif s.bold:
                parts.append(f"**{s.text}**")
            elif s.italic:
                parts.append(f"*{s.text}*")
            else:
                parts.append(s.text)
        return "".join(parts)


# ---------------------------------------------------------------------------
# Style-specific author formatters
# ---------------------------------------------------------------------------


def format_gbt7714_authors(authors: str) -> str:
    """Format authors per GB/T 7714-2015.

    - Latin surnames are uppercased with dotless initials: ``SMITH J A, DOE B B``.
    - CJK names are preserved verbatim: ``张三, 李四``.
    - More than 3 authors are truncated to the first 3 followed by ``等`` (CJK)
      or ``et al.`` (Latin).
    """
    names, has_et_al = _split_author_names(authors)
    rendered: list[str] = []
    has_cjk = False
    for raw in names:
        family, given = _parse_author_name(raw)
        if not family and not given:
            continue
        if _CJK_TITLE_RE.search(family) or _CJK_TITLE_RE.search(given):
            has_cjk = True
        if not family:
            rendered.append(given)
            continue
        if not given or _CJK_TITLE_RE.search(family):
            rendered.append(family)
            continue
        ini = _initials(given).replace(".", "")
        rendered.append(f"{family.upper()} {ini}".strip())

    if not rendered:
        return ""

    if len(rendered) > 3 or has_et_al:
        head = ", ".join(rendered[:3])
        suffix = "等" if has_cjk else "et al."
        return f"{head}, {suffix}"
    return ", ".join(rendered)


def format_apa7_authors(authors: str) -> str:
    """Format authors per APA 7th edition (up to 20 authors; ellipsis for 21+)."""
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
    if len(rendered) > 20:
        return ", ".join(rendered[:19]) + ", ... " + rendered[-1]
    return ", ".join(rendered[:-1]) + ", & " + rendered[-1]


def format_nature_authors(authors: str) -> str:
    """Format authors in Nature style (``Last, F. M.``, ``et al.`` after 5)."""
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
    if has_et_al or len(rendered) > 5:
        return f"{rendered[0]} et al."
    if len(rendered) == 1:
        return rendered[0]
    return ", ".join(rendered[:-1]) + " & " + rendered[-1]


def format_springer_authors(authors: str) -> str:
    """Format authors in Springer LNCS style (``Last, F.M., Last2, F.M.``)."""
    names, has_et_al = _split_author_names(authors)
    rendered: list[str] = []
    for raw in names:
        family, given = _parse_author_name(raw)
        if not family and not given:
            continue
        if not family:
            rendered.append(given)
            continue
        ini = _initials(given).replace(" ", "")
        rendered.append(f"{family}, {ini}" if ini else family)
    if not rendered:
        return ""
    if has_et_al or len(rendered) > 6:
        return ", ".join(rendered[:3]) + ", et al."
    return ", ".join(rendered)


# ---------------------------------------------------------------------------
# Sorting & filtering
# ---------------------------------------------------------------------------


def _first_author_sort_key(ref: Reference) -> tuple[str, int, str]:
    names, _ = _split_author_names(ref.authors)
    surname = ""
    if names:
        family, given = _parse_author_name(names[0])
        surname = (family or given).lower()
    title = _clean_bibtex_text(ref.title).lower()
    return (surname, ref.year or 0, title)


def sort_references(
    references: Sequence[Reference],
    style: str,
    *,
    cited_keys: Sequence[str] | None = None,
    cited_only: bool = False,
) -> list[Reference]:
    """Order (and optionally filter) *references* according to *style*.

    - Appearance-order styles (``ieee``, ``gbt7714``, ``nature``): ordered by
      first appearance in *cited_keys*, with any uncited references appended
      in their original order (unless ``cited_only=True``).
    - Alphabetical styles (``apa``, ``springer``): sorted by
      ``(first_author_surname, year, title)``.
    """
    norm_style = normalize_csl_style(style)
    cited_lower: list[str] = []
    cited_set: set[str] = set()
    if cited_keys:
        for k in cited_keys:
            kl = k.strip().lower()
            if kl and kl not in cited_set:
                cited_set.add(kl)
                cited_lower.append(kl)

    if cited_only and cited_keys is not None:
        pool = [r for r in references if r.key.lower() in cited_set]
    else:
        pool = list(references)

    if norm_style in ALPHABETICAL_ORDER_STYLES:
        return sorted(pool, key=_first_author_sort_key)

    # Appearance order
    if not cited_lower:
        return pool

    by_key_lower: dict[str, Reference] = {}
    for r in pool:
        kl = r.key.lower()
        if kl not in by_key_lower:
            by_key_lower[kl] = r

    ordered: list[Reference] = []
    used_keys: set[str] = set()
    for kl in cited_lower:
        ref = by_key_lower.get(kl)
        if ref is not None and kl not in used_keys:
            ordered.append(ref)
            used_keys.add(kl)
    if not cited_only:
        for r in pool:
            if r.key.lower() not in used_keys:
                ordered.append(r)
                used_keys.add(r.key.lower())
    return ordered


# ---------------------------------------------------------------------------
# CSLFormatter
# ---------------------------------------------------------------------------


class CSLFormatter:
    """Pure-Python CSL bibliography and in-text citation formatter."""

    def __init__(self, style: str = "ieee") -> None:
        self.style = normalize_csl_style(style)

    def format_reference(self, ref: Reference, number: int | None = None) -> FormattedReference:
        """Format a single :class:`Reference` in the active CSL style."""
        if self.style == "apa":
            return self._format_apa(ref)
        num = number if number is not None else 1
        if self.style == "gbt7714":
            return self._format_gbt7714(ref, num)
        if self.style == "nature":
            return self._format_nature(ref, num)
        if self.style == "springer":
            return self._format_springer(ref, num)
        return self._format_ieee(ref, num)

    def format_bibliography(
        self,
        references: Sequence[Reference],
        *,
        cited_keys: Sequence[str] | None = None,
        cited_only: bool = False,
    ) -> list[FormattedReference]:
        """Sort/filter *references* and format every entry."""
        ordered = sort_references(
            references,
            self.style,
            cited_keys=cited_keys,
            cited_only=cited_only,
        )
        numeric = is_numeric_style(self.style)
        out: list[FormattedReference] = []
        for idx, ref in enumerate(ordered, 1):
            out.append(self.format_reference(ref, number=idx if numeric else None))
        return out

    def format_in_text(
        self,
        keys: Sequence[str],
        entries_by_key: dict[str, FormattedReference],
    ) -> str | None:
        """Format one or more citation *keys* as an in-text citation string.

        Returns ``None`` if any key is unknown.
        """
        resolved: list[FormattedReference] = []
        for k in keys:
            entry = entries_by_key.get(k) or entries_by_key.get(k.lower())
            if entry is None:
                return None
            resolved.append(entry)
        if not resolved:
            return None

        if self.style == "apa":
            labels: list[str] = []
            for e in resolved:
                if e.intext_label not in labels:
                    labels.append(e.intext_label)
            return f"({'; '.join(labels)})"

        nums = [e.number for e in resolved if e.number is not None]
        if not nums:
            return None
        return f"[{compress_numeric_ranges(nums)}]"

    # -- style implementations --

    def _format_ieee(self, ref: Reference, number: int) -> FormattedReference:
        text = ref.format_ieee(number)
        return FormattedReference(
            key=ref.key,
            number=number,
            spans=[FormattedSpan(text=text)],
            intext_label=f"[{number}]",
        )

    def _format_apa(self, ref: Reference) -> FormattedReference:
        authors = format_apa7_authors(ref.authors)
        title = _clean_bibtex_text(ref.title)
        journal = _clean_bibtex_text(ref.journal)
        booktitle = _clean_bibtex_text(ref.booktitle)
        publisher = _clean_bibtex_text(ref.publisher)
        volume = _clean_bibtex_text(ref.volume)
        issue = _clean_bibtex_text(ref.issue)
        pages = _normalize_page_range(_clean_bibtex_text(ref.pages), "–")
        year = f"({ref.year})" if ref.year else "(n.d.)"

        spans: list[FormattedSpan] = []
        head = f"{authors} {year}." if authors else f"{year}."
        spans.append(FormattedSpan(text=head))

        if title:
            spans.append(FormattedSpan(text=f" {title}."))

        if journal:
            spans.append(FormattedSpan(text=" "))
            spans.append(FormattedSpan(text=journal, italic=True))
            if volume:
                spans.append(FormattedSpan(text=", "))
                spans.append(FormattedSpan(text=volume, italic=True))
                if issue:
                    spans.append(FormattedSpan(text=f"({issue})"))
            if pages:
                spans.append(FormattedSpan(text=f", {pages}"))
            spans.append(FormattedSpan(text="."))
        elif booktitle:
            spans.append(FormattedSpan(text=" In "))
            spans.append(FormattedSpan(text=booktitle, italic=True))
            if pages:
                spans.append(FormattedSpan(text=f" (pp. {pages})"))
            spans.append(FormattedSpan(text="."))
            if publisher:
                spans.append(FormattedSpan(text=f" {publisher}."))
        elif publisher:
            spans.append(FormattedSpan(text=f" {publisher}."))

        if ref.doi:
            spans.append(FormattedSpan(text=f" https://doi.org/{ref.doi}"))
        elif ref.url:
            spans.append(FormattedSpan(text=f" {ref.url}"))

        return FormattedReference(
            key=ref.key,
            number=None,
            spans=spans,
            intext_label=_format_apa_intext(ref),
        )

    def _format_gbt7714(self, ref: Reference, number: int) -> FormattedReference:
        authors = format_gbt7714_authors(ref.authors)
        title = _clean_bibtex_text(ref.title)
        journal = _clean_bibtex_text(ref.journal)
        booktitle = _clean_bibtex_text(ref.booktitle)
        publisher = _clean_bibtex_text(ref.publisher)
        volume = _clean_bibtex_text(ref.volume)
        issue = _clean_bibtex_text(ref.issue)
        pages = _normalize_page_range(_clean_bibtex_text(ref.pages), "-")
        code = _GBT_TYPE_CODES.get(ref.ref_type.lower(), "Z")
        year = str(ref.year) if ref.year else "n.d."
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
        if ref.doi:
            out += f" DOI: {ref.doi}."

        return FormattedReference(
            key=ref.key,
            number=number,
            spans=[FormattedSpan(text=out)],
            intext_label=f"[{number}]",
        )

    def _format_nature(self, ref: Reference, number: int) -> FormattedReference:
        authors = format_nature_authors(ref.authors)
        title = _clean_bibtex_text(ref.title)
        journal = _clean_bibtex_text(ref.journal)
        booktitle = _clean_bibtex_text(ref.booktitle)
        volume = _clean_bibtex_text(ref.volume)
        pages = _normalize_page_range(_clean_bibtex_text(ref.pages), "–")
        year = str(ref.year) if ref.year else "n.d."

        spans: list[FormattedSpan] = [FormattedSpan(text=f"[{number}]")]
        if authors:
            spans.append(FormattedSpan(text=f" {authors}"))
        if title:
            spans.append(FormattedSpan(text=f" {title}."))
        if journal:
            spans.append(FormattedSpan(text=" "))
            spans.append(FormattedSpan(text=journal, italic=True))
            if volume:
                spans.append(FormattedSpan(text=" "))
                spans.append(FormattedSpan(text=volume, bold=True))
            if pages:
                spans.append(FormattedSpan(text=f", {pages}"))
            spans.append(FormattedSpan(text=f" ({year})."))
        elif booktitle:
            spans.append(FormattedSpan(text=f" In {booktitle}"))
            if pages:
                spans.append(FormattedSpan(text=f", {pages}"))
            spans.append(FormattedSpan(text=f" ({year})."))
        else:
            spans.append(FormattedSpan(text=f" ({year})."))

        if ref.doi:
            spans.append(FormattedSpan(text=f" https://doi.org/{ref.doi}"))

        return FormattedReference(
            key=ref.key,
            number=number,
            spans=spans,
            intext_label=f"[{number}]",
        )

    def _format_springer(self, ref: Reference, number: int) -> FormattedReference:
        authors = format_springer_authors(ref.authors)
        title = _clean_bibtex_text(ref.title)
        journal = _clean_bibtex_text(ref.journal)
        booktitle = _clean_bibtex_text(ref.booktitle)
        publisher = _clean_bibtex_text(ref.publisher)
        volume = _clean_bibtex_text(ref.volume)
        issue = _clean_bibtex_text(ref.issue)
        pages = _normalize_page_range(_clean_bibtex_text(ref.pages), "–")
        year = str(ref.year) if ref.year else "n.d."

        spans: list[FormattedSpan] = [FormattedSpan(text=f"[{number}]")]
        if authors:
            spans.append(FormattedSpan(text=f" {authors}:"))
        if title:
            spans.append(FormattedSpan(text=f" {title}."))
        if journal:
            spans.append(FormattedSpan(text=f" {journal}"))
            if volume:
                vol = f" {volume}"
                if issue:
                    vol += f"({issue})"
                spans.append(FormattedSpan(text=vol))
            if pages:
                spans.append(FormattedSpan(text=f", {pages}"))
            spans.append(FormattedSpan(text=f" ({year})."))
        elif booktitle:
            spans.append(FormattedSpan(text=f" In: {booktitle}"))
            if pages:
                spans.append(FormattedSpan(text=f", pp. {pages}"))
            spans.append(FormattedSpan(text=f". {publisher} ({year})." if publisher else f" ({year})."))
        elif publisher:
            spans.append(FormattedSpan(text=f" {publisher} ({year})."))
        else:
            spans.append(FormattedSpan(text=f" ({year})."))

        if ref.doi:
            spans.append(FormattedSpan(text=f" https://doi.org/{ref.doi}"))

        return FormattedReference(
            key=ref.key,
            number=number,
            spans=spans,
            intext_label=f"[{number}]",
        )
