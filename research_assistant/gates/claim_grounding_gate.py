"""Claim-grounding gate — verifies that cited claims match their cited sources."""

from __future__ import annotations

import inspect
import re
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..docgen.bibtex import (
    Reference,
    _clean_bibtex_text,
    _parse_author_name,
    _scan_braced_value,
    _scan_quoted_value,
    _split_author_names,
    parse_bibtex,
)
from .base import Gate, GateResult

_LATEX_CITE_RE = re.compile(r"\\cite[a-zA-Z*]*\s*(?:\[[^\]]*\]\s*)*\{([^}]+)\}")
_BRACKET_CITE_RE = re.compile(r"\[([^\[\]\n]{1,200})\]")
_NUMBERED_CITE_BRACKET_RE = re.compile(r"\[(\d+(?:\s*[-–,]\s*\d+)*)\]")
_NUMBERED_REF_LINE_RE = re.compile(r"^\s*\[(\d+)\]\s*(.+)$", re.MULTILINE)
_DOT_NUMBERED_REF_LINE_RE = re.compile(r"^\s*(\d+)\.\s+(.+)$", re.MULTILINE)
_LOOKS_LIKE_BIB_KEY_RE = re.compile(
    r"^(?:[A-Za-z][A-Za-z0-9_:-]*\d{2,4}[A-Za-z0-9_:-]*|[A-Za-z]+_[A-Za-z0-9_]+)$"
)
_PAREN_GROUP_RE = re.compile(r"[\(（]([^()（）\n]{4,180})[\)）]")
_LATIN_UPPER = r"A-Z\u00C0-\u00D6\u00D8-\u00DE\u0100-\u024F"
_LATIN_CHAR = r"A-Za-z\u00C0-\u00D6\u00D8-\u00F6\u00F8-\u024F\u1E00-\u1EFF'’.-"
_EN_AUTHOR_TOKEN = rf"[{_LATIN_UPPER}][{_LATIN_CHAR}]{{1,30}}"
_EN_PAREN_AUTHOR_YEAR_RE = re.compile(
    rf"^({_EN_AUTHOR_TOKEN}"
    rf"(?:\s+(?:et\s+al\.?|,\s*(?:and|&)\s+{_EN_AUTHOR_TOKEN}|(?:and|&)\s+{_EN_AUTHOR_TOKEN}"
    rf"|(?:,\s*{_EN_AUTHOR_TOKEN})+,?\s*(?:and|&)\s+{_EN_AUTHOR_TOKEN}))?)"
    r"\s*,?\s*((?:19|20)\d{2})[a-z]?$"
)
_ZH_PAREN_AUTHOR_YEAR_RE = re.compile(
    r"^([\u4e00-\u9fff]{2,5}(?:\s*等|\s*[、与和及&]\s*[\u4e00-\u9fff]{2,5})?)"
    r"\s*[,，]\s*((?:19|20)\d{2})[a-z]?$"
)
_EN_NARRATIVE_CITE_RE = re.compile(
    rf"\b({_EN_AUTHOR_TOKEN}(?:\s+(?:et\s+al\.?|(?:and|&)\s+{_EN_AUTHOR_TOKEN}))?)"
    r"\s*[\(（]\s*((?:19|20)\d{2})[a-z]?\s*[\)）]"
)
_ZH_NARRATIVE_CITE_RE = re.compile(
    r"([\u4e00-\u9fff]{2,5}(?:\s*等)?)\s*[\(（]\s*((?:19|20)\d{2})[a-z]?\s*[\)）]"
)
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]{3,}")
_STANDARD_CODE_RE = re.compile(
    r"\b(?:GB(?:/T)?|JGJ(?:/T)?|JG(?:/T)?|CJJ(?:/T)?|CECS|T/[A-Z]{2,10}"
    r"|DB\d{2}(?:/T)?|ISO|IEC|EN|ASTM|ACI|ASCE|AASHTO|BS|DIN|JIS)"
    r"\s*[A-Z]?\d+(?:[.\-–—]\d+)*(?::\d{2,4})?\b",
    re.IGNORECASE,
)


def _is_cross_lingual_cjk_latin(a: str, b: str) -> bool:
    """Return True when one text is predominantly Chinese and the other predominantly English."""
    def _lang_profile(txt: str) -> tuple[int, int]:
        cleaned = _LATEX_CITE_RE.sub(" ", txt or "")
        cleaned = _BRACKET_CITE_RE.sub(" ", cleaned)
        return len(_CJK_CHAR_RE.findall(cleaned)), len(_LATIN_WORD_RE.findall(cleaned))

    a_cjk, a_lat = _lang_profile(a)
    b_cjk, b_lat = _lang_profile(b)
    a_zh = a_cjk >= 6 and a_cjk > a_lat * 2
    b_en = b_lat >= 4 and b_cjk <= 2
    b_zh = b_cjk >= 6 and b_cjk > b_lat * 2
    a_en = a_lat >= 4 and a_cjk <= 2
    return (a_zh and b_en) or (b_zh and a_en)


_NON_AUTHOR_WORDS: frozenset[str] = frozenset({
    "figure", "fig", "table", "tab", "section", "sec", "eq", "equation",
    "chapter", "appendix", "case", "phase", "stage", "model", "step", "run",
    "test", "version", "ver", "january", "february", "march", "april", "may",
    "june", "july", "august", "september", "october", "november", "december",
    "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct",
    "nov", "dec", "spring", "summer", "fall", "autumn", "winter", "copyright",
    "circa", "since", "from", "until", "before", "after", "year", "years",
    "gb", "iso", "astm", "aci", "aashto", "asce", "jgj", "cjj", "jtg", "en",
})
_REFERENCES_HEADINGS: frozenset[str] = frozenset({
    "references",
    "bibliography",
    "参考文献",
    "works cited",
    "literature cited",
})
_DOI_IN_TEXT_RE = re.compile(r"10\.\d{4,9}/[^\s,;\]\"'>]+", re.IGNORECASE)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?。！？])\s+|\n+")
_WORD_RE = re.compile(r"[a-zA-Z0-9]+|[\u4e00-\u9fff]{2,}")
_ALNUM_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*")
_P_VALUE_RE = re.compile(r"\bp\s*([<>≤≥=]=?)\s*(\d+(?:\.\d+)?)\b", re.IGNORECASE)
_PERCENT_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)\s*(?:\\?%|percent(?![A-Za-z0-9_]))",
    re.IGNORECASE,
)
_UNIT_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_.])(\d+(?:\.\d+)?)\s*(mm|cm|km|nm|um|μm|mpa|gpa|kpa|pa|kn|mn|kg|mg|"
    r"khz|mhz|ghz|hz|ms|min|hrs?|db|dpi|px|epochs?|layers?|samples?|trials?|volts?|watts?|mw|kw)(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_DECIMAL_NUM_RE = re.compile(r"(?<![A-Za-z0-9_.])\d+\.\d+(?![A-Za-z0-9_])")
_INT_NUM_RE = re.compile(r"(?<![A-Za-z0-9_.])\d+(?![A-Za-z0-9_])")
_BIB_META_NUM_RE = re.compile(
    r"(?:^\s*\[\d+\]\s*"
    r"|https?://\S+"
    r"|10\.\d{4,9}/[^\s,;\]\"'>]+"
    r"|第\s*\d+\s*卷(?:\s*第\s*\d+\s*期)?"
    r"|第\s*\d+\s*期"
    r"|第\s*\d+(?:\s*[-–—]\s*\d+)?\s*页"
    r"|\bvol\.?\s*\d+(?:\s*,?\s*no\.?\s*\d+)?"
    r"|\bno\.?\s*\d+"
    r"|\bpp?\.?\s*\d+(?:\s*[-–—]\s*\d+)?"
    r"|(?<![A-Za-z0-9_.])\d+\s*\(\s*\d+\s*\)\s*(?:[:,]\s*\d+(?:\s*[-–—]\s*\d+)?)?"
    r"|[:,]\s*\d+\s*[-–—]\s*\d+"
    r"|(?<![A-Za-z0-9_.])\d+\s*[-–—]\s*\d+(?![A-Za-z0-9_]))",
    re.IGNORECASE,
)
_BIB_ENTRY_START_RE = re.compile(r"@\w+\s*\{\s*([^,\s]+)\s*,", re.IGNORECASE)
_BIB_ABSTRACT_ASSIGN_RE = re.compile(r"\babstract\s*=\s*", re.IGNORECASE)

_STOPWORDS: frozenset[str] = frozenset({
    "the", "of", "and", "for", "in", "on", "to", "a", "an", "with", "by",
    "from", "at", "as", "is", "are", "was", "were", "be", "been", "being",
    "that", "this", "these", "those", "it", "its", "they", "their", "we",
    "our", "et", "al", "such", "can", "may", "might", "also", "which",
    "has", "have", "had", "not", "but", "or", "if", "than", "more", "most",
    "show", "shows", "showed", "shown", "found", "demonstrate", "demonstrated",
    "report", "reported", "study", "studies", "paper", "work", "method",
    "results", "using", "used", "based", "approach",
})
_RAW_WORD_RE = re.compile(r"[a-zA-Z0-9']+")
_NEGATION_TERMS: frozenset[str] = frozenset({
    "not", "no", "never", "neither", "nor", "without", "none", "failed",
    "fail", "fails", "unable", "cannot", "can't", "doesn't", "didn't",
    "won't", "isn't", "aren't", "wasn't", "weren't", "lack", "lacks",
    "lacking", "absent",
})
_CJK_NEGATION_RE = re.compile(
    r"(?:"
    r"未能|没有|无法|并非|无效|不能|不会|不再|并不|并未|毫不|从未|尚未|绝不|难以|无助于|达不到"
    r"|不(?:显著|明显|支持|成立|适用|具备|存在|准确|可行|可靠|可用|提高|提升|增加|改善|增强|优于|降低|减少)"
    r"|未(?:发现|观察到|观察|证明|验证|提高|提升|增加|改善|增强|达到|满足|显著|降低|减少|见)"
    r")"
)
_POS_DIRECTION_TERMS: frozenset[str] = frozenset({
    "increase", "increases", "increased", "increasing", "improve", "improves",
    "improved", "improving", "enhance", "enhances", "enhanced", "outperform",
    "outperforms", "outperformed", "higher", "greater", "superior", "gain",
    "gains", "boost", "boosts", "boosted", "positive", "effective",
})
_CJK_POS_TERMS: tuple[str, ...] = ("提高", "提升", "增加", "优于", "增强")
_NEG_DIRECTION_TERMS: frozenset[str] = frozenset({
    "decrease", "decreases", "decreased", "decreasing", "reduce", "reduces",
    "reduced", "reducing", "degrade", "degrades", "degraded", "underperform",
    "underperforms", "underperformed", "lower", "worse", "inferior", "drop",
    "drops", "dropped", "decline", "declines", "declined", "negative",
    "ineffective", "insignificant",
})
_CJK_NEG_TERMS: tuple[str, ...] = ("降低", "下降", "减少", "劣于", "低于", "减弱")


def _normalize_heading_text(text: str) -> str:
    cleaned = re.sub(r"^#+\s*", "", (text or "").strip())
    cleaned = re.sub(r"^(?:\d+(?:\.\d+)*\.?|[IVXLCDM]+\.)\s+", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def _normalize_text(text: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff ]|_", " ", (text or "").lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _read_document_sections(doc_path: Path) -> tuple[str, str]:
    """Return ``(body_text, refs_text)`` separated at the References heading when present."""
    suffix = doc_path.suffix.lower()
    if suffix == ".docx":
        from docx import Document

        doc = Document(str(doc_path))
        body_parts: list[str] = []
        refs_parts: list[str] = []
        in_references = False
        for p in doc.paragraphs:
            raw = (p.text or "").strip()
            if not raw:
                continue
            style_name = str(getattr(getattr(p, "style", None), "name", "") or "").lower()
            is_heading_style = (
                style_name.startswith("heading")
                or style_name.startswith("标题")
                or style_name in ("title", "subtitle")
            )
            norm_h = _normalize_heading_text(raw)
            if is_heading_style:
                if norm_h in _REFERENCES_HEADINGS:
                    in_references = True
                    continue
                if in_references and style_name in ("heading 1", "title", "标题 1"):
                    in_references = False
            elif len(raw) <= 120 and "\n" not in raw and norm_h in _REFERENCES_HEADINGS:
                in_references = True
                continue

            if in_references:
                refs_parts.append(p.text)
            else:
                body_parts.append(p.text)

        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    if cell.text and cell.text.strip():
                        body_parts.append(cell.text)
        return "\n".join(body_parts), "\n".join(refs_parts)

    text = doc_path.read_text(encoding="utf-8", errors="replace")
    if suffix == ".tex":
        # Strip LaTeX % comments while preserving escaped \%.
        text = re.sub(r"(?<!\\)%.*$", "", text, flags=re.MULTILINE)

    body_lines: list[str] = []
    refs_lines: list[str] = []
    in_refs = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            norm_h = _normalize_heading_text(stripped)
            if (stripped.startswith("#") or len(stripped) <= 60) and norm_h in _REFERENCES_HEADINGS:
                in_refs = True
                continue
            if in_refs and stripped.startswith("# "):
                in_refs = False
        if in_refs:
            refs_lines.append(line)
        else:
            body_lines.append(line)
    return "\n".join(body_lines), "\n".join(refs_lines)


def _extract_bib_abstracts(bib_path: Path) -> dict[str, str]:
    """Best-effort extraction of ``abstract = {...}`` fields from a .bib file."""
    try:
        raw = bib_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    abstracts: dict[str, str] = {}
    matches = list(_BIB_ENTRY_START_RE.finditer(raw))
    for i, m in enumerate(matches):
        key = m.group(1).strip()
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(raw)
        chunk = raw[start:end]
        abs_assign = _BIB_ABSTRACT_ASSIGN_RE.search(chunk)
        if not abs_assign:
            continue
        pos = abs_assign.end()
        while pos < len(chunk) and chunk[pos].isspace():
            pos += 1
        if pos >= len(chunk):
            continue
        val = ""
        if chunk[pos] == "{":
            scanned = _scan_braced_value(chunk, pos)
            if scanned:
                val = scanned[0]
        elif chunk[pos] == '"':
            scanned = _scan_quoted_value(chunk, pos)
            if scanned:
                val = scanned[0]
        if val:
            cleaned = re.sub(r"\s+", " ", _clean_bibtex_text(val)).strip()
            if cleaned:
                abstracts[key] = cleaned
    return abstracts


def _parse_numbered_references(refs_text: str) -> dict[int, str]:
    """Extract ``{index: reference_line}`` from rendered References section text."""
    out: dict[int, str] = {}
    if not refs_text:
        return out
    for m in _NUMBERED_REF_LINE_RE.finditer(refs_text):
        out[int(m.group(1))] = m.group(2).strip()
    if not out:
        for m in _DOT_NUMBERED_REF_LINE_RE.finditer(refs_text):
            out[int(m.group(1))] = m.group(2).strip()
    return out


def _first_author_surname(ref: Reference) -> str:
    names, _ = _split_author_names(getattr(ref, "authors", "") or "")
    if not names:
        return ""
    family, given = _parse_author_name(names[0])
    return (family or given).strip()


def _match_ref_line_to_bib(ref_line: str, bib_map: dict[str, Reference]) -> str | None:
    """Match a rendered reference string (e.g. ``Smith, A. Title. 2024.``) to a BibTeX key."""
    if not ref_line or not bib_map:
        return None
    line_lower = ref_line.lower()
    doi_m = _DOI_IN_TEXT_RE.search(ref_line)
    if doi_m:
        cand_doi = doi_m.group(0).rstrip(".,;:)").lower()
        for key, ref in bib_map.items():
            ref_doi = (getattr(ref, "doi", "") or "").strip().lower()
            if ref_doi and ref_doi == cand_doi:
                return key

    norm_line = _normalize_text(ref_line)
    line_tokens = _content_tokens(ref_line)
    best_key: str | None = None
    best_score = 0.0
    for key, ref in bib_map.items():
        norm_title = _normalize_text(_clean_bibtex_text(getattr(ref, "title", "") or ""))
        if norm_title and len(norm_title) >= 6 and norm_title in norm_line:
            return key
        score = 0.0
        title_tokens = _content_tokens(getattr(ref, "title", "") or "")
        if title_tokens and line_tokens:
            overlap = len(title_tokens & line_tokens) / len(title_tokens)
            if overlap >= 0.60:
                score += overlap
        surname = _first_author_surname(ref).lower()
        year_str = str(getattr(ref, "year", 0) or "")
        if surname and year_str and surname in line_lower and year_str in line_lower:
            score += 0.55
        if score > best_score and score >= 0.55:
            best_score = score
            best_key = key
    return best_key


def _match_author_year_to_bib(
    author_part: str,
    year_int: int,
    sentence: str,
    bib_map: dict[str, Reference],
) -> str | None:
    """Match rendered ``(Author, Year)`` / ``Author (Year)`` citation to a BibTeX key."""
    if not author_part or not year_int or not bib_map:
        return None
    raw_author = re.sub(r"\s+et\s+al\.?$", "", author_part.strip(), flags=re.IGNORECASE)
    raw_author = re.sub(r"\s*等$", "", raw_author).strip()
    first_chunk = re.split(r"\s+(?:and|&)\s+|[、与和及&]", raw_author, maxsplit=1)[0].strip()
    if not first_chunk:
        return None
    low_first = first_chunk.lower()
    if low_first in _NON_AUTHOR_WORDS:
        return None

    candidates: list[tuple[float, str]] = []
    sent_tokens = _content_tokens(sentence)
    for key, ref in bib_map.items():
        if (getattr(ref, "year", 0) or 0) != year_int:
            continue
        surname = _first_author_surname(ref)
        if not surname:
            continue
        sur_low = surname.lower()
        matched = False
        if _CJK_RE.search(first_chunk) and _CJK_RE.search(surname):
            matched = (first_chunk == surname) or (
                len(first_chunk) >= 2 and len(surname) >= 2
                and first_chunk[0] == surname[0]
                and (first_chunk.startswith(surname) or surname.startswith(first_chunk))
            )
        else:
            matched = sur_low == low_first or re.search(rf"\b{re.escape(sur_low)}\b", low_first) is not None
        if matched:
            title_toks = _content_tokens(getattr(ref, "title", "") or "")
            overlap = len(sent_tokens & title_toks) / max(len(title_toks), 1) if title_toks else 0.0
            candidates.append((overlap, key))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _fold_diacritics(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _match_author_year_in_refs_text(author_part: str, year_int: int, refs_text: str) -> str | None:
    """Find a matching APA/author-year reference line in rendered *refs_text*."""
    if not refs_text or not author_part or not year_int:
        return None
    raw_author = re.sub(r"\s+et\s+al\.?$", "", author_part.strip(), flags=re.IGNORECASE)
    raw_author = re.sub(r"\s*等$", "", raw_author).strip()
    first_chunk = re.split(r"\s+(?:and|&)\s+|[、与和及&,]", raw_author, maxsplit=1)[0].strip()
    if not first_chunk or first_chunk.lower() in _NON_AUTHOR_WORDS:
        return None
    folded_chunk = _fold_diacritics(first_chunk).lower()
    year_str = str(year_int)
    for line in refs_text.splitlines():
        stripped = line.strip()
        if not stripped or year_str not in stripped:
            continue
        if first_chunk.lower() in stripped.lower() or folded_chunk in _fold_diacritics(stripped).lower():
            return stripped
    return None


def _expand_numbered_bracket(inner: str) -> list[int]:
    """Expand ``'1, 3-5'`` into ``[1, 3, 4, 5]``; returns empty if out of citation bounds."""
    nums: list[int] = []
    for part in inner.split(","):
        tok = part.strip()
        if not tok:
            continue
        rng = re.split(r"\s*[-–]\s*", tok)
        if len(rng) == 2 and rng[0].isdigit() and rng[1].isdigit():
            lo, hi = int(rng[0]), int(rng[1])
            if 1 <= lo <= hi <= 500 and (hi - lo) <= 50:
                nums.extend(range(lo, hi + 1))
        elif tok.isdigit():
            val = int(tok)
            if 1 <= val <= 500:
                nums.append(val)
    return nums


def _resolve_author_year_citation(
    author_part: str,
    year_int: int,
    sentence: str,
    bib_map: dict[str, Reference],
    refs_text: str,
    rendered_evidence: dict[str, str] | None,
    add_fn: Callable[[str], None],
    unmatched_author_year: list[str] | None = None,
) -> None:
    """Resolve one author-year citation via BibTeX, rendered References, or warning list."""
    first_tok = re.split(r"\s+", author_part)[0].lower()
    if first_tok in _NON_AUTHOR_WORDS:
        return
    matched_key = _match_author_year_to_bib(author_part, year_int, sentence, bib_map)
    if matched_key:
        add_fn(matched_key)
        return
    apa_ref_line = _match_author_year_in_refs_text(author_part, year_int, refs_text)
    if apa_ref_line:
        bib_matched = _match_ref_line_to_bib(apa_ref_line, bib_map) if bib_map else None
        if bib_matched:
            add_fn(bib_matched)
            return
        syn_key = f"{author_part} ({year_int})"
        if rendered_evidence is not None:
            rendered_evidence[syn_key] = apa_ref_line
        add_fn(syn_key)
        return
    syn_key = f"{author_part} ({year_int})"
    if unmatched_author_year is not None and syn_key not in unmatched_author_year:
        unmatched_author_year.append(syn_key)


def _extract_citation_keys_from_sentence(
    sentence: str,
    known_keys: set[str],
    retracted_keys: set[str],
    *,
    bib_map: dict[str, Reference] | None = None,
    numbered_refs: dict[int, str] | None = None,
    refs_text: str = "",
    rendered_evidence: dict[str, str] | None = None,
    unmatched_author_year: list[str] | None = None,
    unmatched_numbered: list[str] | None = None,
) -> list[str]:
    keys: list[str] = []
    seen: set[str] = set()
    bib_map = bib_map or {}
    numbered_refs = numbered_refs or {}

    def _add(k: str) -> None:
        cleaned = k.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            keys.append(cleaned)

    for m in _LATEX_CITE_RE.finditer(sentence):
        for part in m.group(1).split(","):
            _add(part)

    for m in _BRACKET_CITE_RE.finditer(sentence):
        inner = m.group(1).strip()
        if not inner:
            continue
        if _NUMBERED_CITE_BRACKET_RE.fullmatch(m.group(0)):
            if numbered_refs:
                for num in _expand_numbered_bracket(inner):
                    ref_line = numbered_refs.get(num, "")
                    if ref_line:
                        matched_key = _match_ref_line_to_bib(ref_line, bib_map)
                        if matched_key:
                            _add(matched_key)
                        else:
                            syn_key = f"[{num}]"
                            if rendered_evidence is not None:
                                rendered_evidence[syn_key] = ref_line
                            _add(syn_key)
                    else:
                        _add(f"[{num}]")
            else:
                for num in _expand_numbered_bracket(inner):
                    syn_key = f"[{num}]"
                    if unmatched_numbered is not None and syn_key not in unmatched_numbered:
                        unmatched_numbered.append(syn_key)
            continue

        for part in re.split(r"[,;]", inner):
            token = part.strip()
            if not token:
                continue
            cand = token[1:].strip() if token.startswith("@") else token
            if cand in known_keys or cand in retracted_keys or _LOOKS_LIKE_BIB_KEY_RE.match(cand):
                _add(cand)

    if bib_map or refs_text:
        for pm in _PAREN_GROUP_RE.finditer(sentence):
            group_inner = pm.group(1).strip()
            for item in re.split(r"[;；]", group_inner):
                part = item.strip()
                if not part:
                    continue
                em = _EN_PAREN_AUTHOR_YEAR_RE.match(part)
                zm = _ZH_PAREN_AUTHOR_YEAR_RE.match(part) if em is None else None
                match_obj = em or zm
                if match_obj is None:
                    continue
                _resolve_author_year_citation(
                    match_obj.group(1).strip(),
                    int(match_obj.group(2)),
                    sentence,
                    bib_map,
                    refs_text,
                    rendered_evidence,
                    _add,
                    unmatched_author_year,
                )

        for nm in list(_EN_NARRATIVE_CITE_RE.finditer(sentence)) + list(_ZH_NARRATIVE_CITE_RE.finditer(sentence)):
            _resolve_author_year_citation(
                nm.group(1).strip(),
                int(nm.group(2)),
                sentence,
                bib_map,
                refs_text,
                rendered_evidence,
                _add,
                unmatched_author_year,
            )

    return keys


def _extract_claim_citations(
    text: str,
    known_keys: set[str],
    retracted_keys: set[str],
    *,
    bib_map: dict[str, Reference] | None = None,
    numbered_refs: dict[int, str] | None = None,
    refs_text: str = "",
    rendered_evidence: dict[str, str] | None = None,
    unmatched_events: list[tuple[str, str, str]] | None = None,
) -> list[tuple[str, str]]:
    """Return ``(sentence, bib_key)`` pairs extracted from document text."""
    pairs: list[tuple[str, str]] = []
    for raw_sent in _SENTENCE_SPLIT_RE.split(text):
        sent = re.sub(r"\s+", " ", raw_sent).strip()
        if not sent:
            continue
        sent_unmatched_ay: list[str] = []
        sent_unmatched_num: list[str] = []
        keys = _extract_citation_keys_from_sentence(
            sent,
            known_keys,
            retracted_keys,
            bib_map=bib_map,
            numbered_refs=numbered_refs,
            refs_text=refs_text,
            rendered_evidence=rendered_evidence,
            unmatched_author_year=sent_unmatched_ay,
            unmatched_numbered=sent_unmatched_num,
        )
        for key in keys:
            pairs.append((sent, key))
        if unmatched_events is not None:
            for tok in sent_unmatched_ay:
                unmatched_events.append(("unmatched_author_year", sent, tok))
            for tok in sent_unmatched_num:
                unmatched_events.append(("unmatched_numbered", sent, tok))
    return pairs


def _document_has_citation_markers(
    body_text: str,
    refs_text: str,
    bib_map: dict[str, Reference],
) -> bool:
    """True when the document or workspace clearly contains references/citations."""
    if refs_text.strip() or bib_map:
        return True
    if _LATEX_CITE_RE.search(body_text):
        return True
    if _NUMBERED_CITE_BRACKET_RE.search(body_text):
        return True
    for bm in _BRACKET_CITE_RE.finditer(body_text):
        for raw_tok in re.split(r"[,;]", bm.group(1)):
            tok = raw_tok.strip()
            cand = tok[1:].strip() if tok.startswith("@") else tok
            if _LOOKS_LIKE_BIB_KEY_RE.match(cand):
                return True
    return False


def _content_tokens(text: str) -> set[str]:
    cleaned = _LATEX_CITE_RE.sub(" ", text)
    cleaned = _BRACKET_CITE_RE.sub(" ", cleaned)
    tokens: set[str] = set()
    for tok in _WORD_RE.findall(cleaned.lower()):
        if _CJK_RE.fullmatch(tok):
            if len(tok) == 1:
                tokens.add(tok)
            else:
                for i in range(len(tok) - 1):
                    tokens.add(tok[i : i + 2])
            continue
        if len(tok) <= 2 and tok.isascii():
            continue
        if tok in _STOPWORDS:
            continue
        tokens.add(tok)
    return tokens


def _strip_citations_for_numbers(text: str) -> str:
    cleaned = _LATEX_CITE_RE.sub(" ", text)
    cleaned = _BRACKET_CITE_RE.sub(" ", cleaned)
    cleaned = _EN_NARRATIVE_CITE_RE.sub(" ", cleaned)
    cleaned = _ZH_NARRATIVE_CITE_RE.sub(" ", cleaned)

    def _strip_paren_ay(m: re.Match[str]) -> str:
        items = [it.strip() for it in re.split(r"[;；]", m.group(1)) if it.strip()]
        if items and all(
            (_EN_PAREN_AUTHOR_YEAR_RE.match(it) or _ZH_PAREN_AUTHOR_YEAR_RE.match(it))
            for it in items
        ):
            return " "
        return m.group(0)

    return _PAREN_GROUP_RE.sub(_strip_paren_ay, cleaned)


def _normalize_unit_name(raw_unit: str) -> str:
    u = raw_unit.lower().replace("μ", "u")
    if u in ("epochs", "layers", "samples", "trials", "volts", "watts"):
        return u[:-1]
    if u == "hrs":
        return "hr"
    return u


def _normalize_p_op(op: str) -> str:
    return {"≤": "<=", "≥": ">=", "==": "="}.get(op, op)


def _p_values_compatible(a: tuple[str, float], b: tuple[str, float]) -> bool:
    op1, v1 = a
    op2, v2 = b
    eps = 1e-9
    if op1 == "=" and op2 == "=":
        return abs(v1 - v2) <= eps
    if op1 == "=":
        op1, v1, op2, v2 = op2, v2, op1, v1
    if op2 == "=":
        if op1 == "<":
            return v2 < v1
        if op1 == "<=":
            return v2 <= v1 + eps
        if op1 == ">":
            return v2 > v1
        if op1 == ">=":
            return v2 >= v1 - eps
    is_lt1 = op1 in ("<", "<=")
    is_lt2 = op2 in ("<", "<=")
    if is_lt1 == is_lt2:
        return True
    lo = v2 if is_lt1 else v1
    hi = v1 if is_lt1 else v2
    return lo < hi


def _extract_numeric_categories(
    text: str,
    *,
    exclude_year: int = 0,
) -> tuple[dict[str, set[str]], list[tuple[str, float, str]]]:
    """Group numeric values into unit/metric categories so benign integers don't mask metric conflicts."""
    cleaned = _strip_citations_for_numbers(text)
    cleaned = _STANDARD_CODE_RE.sub(" ", cleaned)
    categories: dict[str, set[str]] = {}
    p_values: list[tuple[str, float, str]] = []

    def _add(cat: str, val: str) -> None:
        categories.setdefault(cat, set()).add(val)

    def _on_p(m: re.Match[str]) -> str:
        op = _normalize_p_op(m.group(1))
        val = float(m.group(2))
        p_values.append((op, val, f"p{op}{val:g}"))
        return " "

    cleaned = _P_VALUE_RE.sub(_on_p, cleaned)

    def _on_pct(m: re.Match[str]) -> str:
        _add("percent", f"{float(m.group(1)):g}%")
        return " "

    cleaned = _PERCENT_NUM_RE.sub(_on_pct, cleaned)

    def _on_unit(m: re.Match[str]) -> str:
        unit = _normalize_unit_name(m.group(2))
        _add(f"unit:{unit}", f"{float(m.group(1)):g}{unit}")
        return " "

    cleaned = _UNIT_NUM_RE.sub(_on_unit, cleaned)

    def _on_dec(m: re.Match[str]) -> str:
        _add("decimal", f"{float(m.group(0)):g}")
        return " "

    cleaned = _DECIMAL_NUM_RE.sub(_on_dec, cleaned)

    for m in _INT_NUM_RE.finditer(cleaned):
        raw_int = m.group(0)
        if exclude_year and raw_int == str(exclude_year):
            continue
        if len(raw_int) == 4 and 1900 <= int(raw_int) <= 2099:
            continue
        _add("integer", str(int(raw_int)))

    return categories, p_values


def _strip_bib_metadata_for_numbers(text: str) -> str:
    """Remove bibliographic volume/issue/page/URL metadata before numeric grounding checks."""
    return _BIB_META_NUM_RE.sub(" ", text or "")


def _assess_numeric_grounding(
    sentence: str,
    evidence_text: str,
    *,
    exclude_year: int = 0,
    allow_int_mismatch: bool = True,
) -> tuple[bool, bool, list[str], list[str]]:
    """Return ``(num_match, num_mismatch, claim_display, ev_display)``."""
    c_cats, c_pvals = _extract_numeric_categories(sentence, exclude_year=exclude_year)
    e_cats, e_pvals = _extract_numeric_categories(evidence_text, exclude_year=exclude_year)

    metric_match = False
    metric_mismatch = False
    c_conflict_vals: list[str] = []
    e_conflict_vals: list[str] = []

    if c_pvals and e_pvals:
        if any(_p_values_compatible((co, cv), (eo, ev)) for co, cv, _ in c_pvals for eo, ev, _ in e_pvals):
            metric_match = True
        else:
            metric_mismatch = True
            c_conflict_vals.extend(s for _, _, s in c_pvals)
            e_conflict_vals.extend(s for _, _, s in e_pvals)

    for cat in sorted(set(c_cats.keys()) & set(e_cats.keys())):
        if cat == "integer":
            continue
        if c_cats[cat] & e_cats[cat]:
            metric_match = True
        else:
            metric_mismatch = True
            c_conflict_vals.extend(sorted(c_cats[cat]))
            e_conflict_vals.extend(sorted(e_cats[cat]))

    c_ints = c_cats.get("integer", set())
    e_ints = e_cats.get("integer", set())
    int_match = bool(c_ints & e_ints)
    int_mismatch = bool(
        allow_int_mismatch
        and c_ints
        and e_ints
        and not int_match
        and not metric_match
        and not metric_mismatch
    )
    if int_mismatch:
        c_conflict_vals.extend(sorted(c_ints))
        e_conflict_vals.extend(sorted(e_ints))

    num_mismatch = metric_mismatch or int_mismatch
    num_match = (metric_match or int_match) and not num_mismatch
    return num_match, num_mismatch, c_conflict_vals, e_conflict_vals


def _extract_polarity_signals(text: str) -> tuple[bool, bool, bool]:
    """Return ``(has_negation, has_positive_dir, has_negative_dir)``."""
    cleaned = _LATEX_CITE_RE.sub(" ", text)
    cleaned = _BRACKET_CITE_RE.sub(" ", cleaned)
    words = set(_RAW_WORD_RE.findall(cleaned.lower()))
    has_neg = bool(words & _NEGATION_TERMS) or bool(_CJK_NEGATION_RE.search(cleaned))
    has_pos = bool(words & _POS_DIRECTION_TERMS) or any(t in cleaned for t in _CJK_POS_TERMS)
    has_neg_dir = bool(words & _NEG_DIRECTION_TERMS) or any(t in cleaned for t in _CJK_NEG_TERMS)
    return has_neg, has_pos, has_neg_dir


def _detect_polarity_conflict(sentence: str, evidence_text: str) -> str:
    """Detect negation asymmetry or directional polarity reversal."""
    c_neg, c_pos, c_neg_dir = _extract_polarity_signals(sentence)
    e_neg, e_pos, e_neg_dir = _extract_polarity_signals(evidence_text)

    if (c_pos and e_neg_dir and not e_pos) or (c_neg_dir and e_pos and not e_neg_dir):
        return "Polarity reversal (opposite direction between claim and evidence)"

    if c_neg and not e_neg:
        return "Negation reversal (claim negates while evidence affirms)"

    if not c_neg and e_neg:
        claim_toks = _content_tokens(sentence)
        for ev_sent in _SENTENCE_SPLIT_RE.split(evidence_text):
            ev_s = ev_sent.strip()
            if not ev_s:
                continue
            ev_s_neg, _, _ = _extract_polarity_signals(ev_s)
            if ev_s_neg and len(claim_toks & _content_tokens(ev_s)) >= 2:
                return "Negation reversal (evidence negates while claim affirms)"
    return ""


_HEURISTIC_SUFFIX = " [heuristic/启发式]"


def _proper_noun_tokens(text: str) -> set[str]:
    """Return lowercase proper-noun-like tokens (acronyms, identifiers, mid-sentence capitals).

    Used only on the claim side: Title-Case bibliography titles would otherwise make every
    capitalized title word look like a named entity.
    """
    cleaned = _LATEX_CITE_RE.sub(" ", text or "")
    cleaned = _BRACKET_CITE_RE.sub(" ", cleaned)
    out: set[str] = set()
    for m in _ALNUM_TOKEN_RE.finditer(cleaned):
        raw = m.group(0)
        if not any(ch.isalpha() for ch in raw):
            continue
        low = raw.lower()
        if low in _STOPWORDS or low in _NON_AUTHOR_WORDS:
            continue
        has_digit = any(ch.isdigit() for ch in raw)
        has_internal_upper = any(ch.isupper() for ch in raw[1:])
        is_acronym = len(raw) >= 2 and raw.isalpha() and raw.isupper()
        prev = cleaned[: m.start()].rstrip()
        at_sentence_start = (not prev) or prev[-1] in ".!?;:。！？；：([{（【\"'“”‘’"
        is_mid_capitalized = raw[0].isupper() and not at_sentence_start
        if is_acronym or has_internal_upper or has_digit or is_mid_capitalized:
            out.add(low)
            for part in re.split(r"[-_]", low):
                if len(part) >= 2 and part not in _STOPWORDS and part not in _NON_AUTHOR_WORDS:
                    out.add(part)
    return out


def _title_abstract_keyword_hit(claim_tokens: set[str], title: str, abstract: str) -> bool:
    """True when the claim covers most (>= 75%) of the reference title/abstract keywords."""
    source = f"{title or ''} {abstract or ''}".strip()
    if not source or not claim_tokens:
        return False
    source_tokens = _content_tokens(source)
    if not source_tokens:
        return False
    overlap = claim_tokens & source_tokens
    if len(overlap) < 2:
        return False
    return (len(overlap) / len(source_tokens)) >= 0.75


def _heuristic_classify(
    sentence: str,
    evidence_text: str,
    *,
    ref_year: int = 0,
    allow_int_mismatch: bool = True,
    title: str = "",
    abstract: str = "",
) -> tuple[str, float, str]:
    """Classify claim-evidence grounding using heuristic lexical, polarity, and numeric checks.

    Pure lexical overlap at low recall (< 0.5) is never ``supported`` unless anchored by a
    numeric match, a claim-side proper noun / acronym, or title/abstract keyword coverage.
    Every returned reason is explicitly marked as heuristic.
    """
    claim_tokens = _content_tokens(sentence)
    ev_tokens = _content_tokens(evidence_text)
    if not claim_tokens or not ev_tokens:
        return "weak", 0.0, "Insufficient lexical content for grounding check" + _HEURISTIC_SUFFIX

    shared = claim_tokens & ev_tokens
    lexical_recall = len(shared) / len(claim_tokens)

    num_match, num_mismatch, claim_nums_disp, ev_nums_disp = _assess_numeric_grounding(
        sentence, evidence_text, exclude_year=ref_year, allow_int_mismatch=allow_int_mismatch,
    )

    score = lexical_recall
    if num_match:
        score = min(1.0, score + 0.15)
    elif num_mismatch:
        score = max(0.0, score - 0.15)

    if shared:
        polarity_conflict = _detect_polarity_conflict(sentence, evidence_text)
        if polarity_conflict:
            return (
                "mismatched",
                round(max(0.0, score - 0.35), 3),
                polarity_conflict + _HEURISTIC_SUFFIX,
            )

    if num_mismatch:
        return (
            "mismatched",
            round(max(0.0, score - 0.10), 3),
            f"Numeric contradiction ({claim_nums_disp} vs {ev_nums_disp})" + _HEURISTIC_SUFFIX,
        )
    if score >= 0.30 or (len(shared) >= 2 and score >= 0.20):
        if score < 0.5:
            proper_hit = bool(_proper_noun_tokens(sentence) & ev_tokens)
            keyword_hit = _title_abstract_keyword_hit(claim_tokens, title, abstract)
            if not (num_match or proper_hit or keyword_hit):
                return (
                    "weak",
                    round(score, 3),
                    f"Low lexical recall ({score:.3f} < 0.5) without numeric, proper-noun, "
                    f"or title/abstract keyword anchor; shared terms: "
                    f"{', '.join(sorted(shared)[:6])}" + _HEURISTIC_SUFFIX,
                )
        return (
            "supported",
            round(score, 3),
            f"Shared terms: {', '.join(sorted(shared)[:6])}" + _HEURISTIC_SUFFIX,
        )
    if score >= 0.10 or len(shared) >= 1:
        return (
            "weak",
            round(score, 3),
            f"Weak overlap ({len(shared)} shared term(s))" + _HEURISTIC_SUFFIX,
        )
    if _is_cross_lingual_cjk_latin(sentence, evidence_text):
        return (
            "weak",
            round(score, 3),
            "Cross-lingual claim/evidence (lexical overlap skipped; no numeric conflict)"
            + _HEURISTIC_SUFFIX,
        )
    return (
        "mismatched",
        round(score, 3),
        "No lexical or numeric overlap between claim and cited source evidence"
        + _HEURISTIC_SUFFIX,
    )


def _source_store_search_safe(source_store: Any, query: str, limit: int = 8) -> list[dict[str, Any]]:
    """Call ``source_store.search`` compatibly with both real and minimal mock stores."""
    if not query or source_store is None or not hasattr(source_store, "search"):
        return []
    try:
        return list(source_store.search(query, limit=limit) or [])
    except Exception:
        return []


def _text_matches_ref_title(text: str, ref_title: str) -> bool:
    norm_title = _normalize_text(_clean_bibtex_text(ref_title or ""))
    norm_text = _normalize_text(text)
    if not norm_title or not norm_text:
        return False
    if len(norm_title) >= 6 and norm_title in norm_text:
        return True
    title_toks = _content_tokens(ref_title)
    text_toks = _content_tokens(text)
    if len(title_toks) >= 2 and text_toks:
        return (len(title_toks & text_toks) / len(title_toks)) >= 0.70
    return False


def _resolve_matching_sources_for_ref(
    ref: Reference,
    source_store: Any,
) -> tuple[set[str], set[str]]:
    """Identify ``(matching_source_ids, matching_filenames)`` belonging to *ref*."""
    matching_sids: set[str] = set()
    matching_files: set[str] = set()
    ref_key_low = (getattr(ref, "key", "") or "").strip().lower()
    ref_doi = (getattr(ref, "doi", "") or "").strip().lower()
    ref_title = str(getattr(ref, "title", "") or "").strip()

    if hasattr(source_store, "list_sources"):
        try:
            sources = source_store.list_sources(limit=500) or []
        except Exception:
            sources = []
        for src in sources:
            if not isinstance(src, dict):
                continue
            sid = str(src.get("id") or "").strip()
            fname = str(src.get("name") or "").strip()
            if not fname:
                continue
            stem = Path(fname).stem.lower()
            matched = False
            if ref_key_low and (stem == ref_key_low or re.search(rf"(?<![a-z0-9]){re.escape(ref_key_low)}(?![a-z0-9])", stem)):
                matched = True
            elif ref_doi and ref_doi in fname.lower():
                matched = True
            elif ref_title and _text_matches_ref_title(Path(fname).stem, ref_title):
                matched = True
            if matched:
                if sid:
                    matching_sids.add(sid)
                matching_files.add(fname.lower())

    probe_queries: list[str] = []
    if ref_doi:
        probe_queries.append(ref_doi)
    if ref_title and len(_normalize_text(ref_title)) >= 4:
        probe_queries.append(ref_title)
    for pq in probe_queries:
        for hit in _source_store_search_safe(source_store, pq, limit=6):
            if not isinstance(hit, dict):
                continue
            snip = str(hit.get("snippet") or "")
            raw_anchor = hit.get("anchor")
            anchor: dict[str, Any] = raw_anchor if isinstance(raw_anchor, dict) else {}
            sid = str(anchor.get("source_id") or "").strip()
            fname = str(anchor.get("file") or "").strip()
            hit_ok = False
            if ref_doi and (ref_doi in snip.lower() or ref_doi in fname.lower()):
                hit_ok = True
            elif ref_title and (_text_matches_ref_title(snip, ref_title) or _text_matches_ref_title(Path(fname).stem if fname else "", ref_title)):
                hit_ok = True
            if hit_ok:
                if sid:
                    matching_sids.add(sid)
                if fname:
                    matching_files.add(fname.lower())

    return matching_sids, matching_files


def _hit_matches_ref(
    hit: dict[str, Any],
    ref: Reference,
    matching_sids: set[str],
    matching_files: set[str],
) -> bool:
    """Return True only when *hit* belongs to *ref* (never another paper)."""
    raw_anchor = hit.get("anchor")
    anchor: dict[str, Any] = raw_anchor if isinstance(raw_anchor, dict) else {}
    sid = str(anchor.get("source_id") or "").strip()
    fname = str(anchor.get("file") or "").strip()
    fname_low = fname.lower()
    snip = str(hit.get("snippet") or "")

    if sid and matching_sids:
        if sid in matching_sids:
            return True
    if fname_low and fname_low in matching_files:
        return True

    ref_key_low = (getattr(ref, "key", "") or "").strip().lower()
    if ref_key_low and fname_low:
        stem = Path(fname_low).stem
        if stem == ref_key_low or re.search(rf"(?<![a-z0-9]){re.escape(ref_key_low)}(?![a-z0-9])", stem):
            return True

    ref_doi = (getattr(ref, "doi", "") or "").strip().lower()
    if ref_doi and (ref_doi in snip.lower() or ref_doi in fname_low):
        return True

    ref_title = str(getattr(ref, "title", "") or "").strip()
    if ref_title and not (sid and matching_sids):
        if _text_matches_ref_title(snip, ref_title) or (
            fname and _text_matches_ref_title(Path(fname).stem, ref_title)
        ):
            return True
    return False


class ClaimGroundingGate(Gate):
    """Verify that in-text citation claims are grounded in their cited references.

    Link classifications:
      - ``supported``: claim aligns with reference metadata/abstract/source chunks
      - ``weak``: partial or indirect overlap
      - ``mismatched``: no overlap or numeric contradiction with evidence
      - ``retracted``: cited key belongs to a retracted paper
      - ``undefined_key``: cited key is missing from ``references.bib``
    """

    name = "claim_grounding"

    def __init__(
        self,
        doc_path: str | Path,
        bib_path: str | Path | None = None,
        *,
        source_store: Any | None = None,
        retracted_keys: set[str] | list[str] | tuple[str, ...] | None = None,
        abstracts: dict[str, str] | None = None,
        judge_fn: Callable[[str, str, str], Any] | None = None,
        severity: str = "blocking",
    ) -> None:
        self.doc_path = Path(doc_path)
        self.bib_path = Path(bib_path) if bib_path else None
        self.source_store = source_store
        self.retracted_keys = set(retracted_keys or ())
        self.abstracts = dict(abstracts or {})
        self._judge_fn = judge_fn
        self.severity = severity

    async def run(self, context: dict[str, Any]) -> GateResult:
        doc_path = Path(context.get("doc_path") or self.doc_path)
        if not doc_path.exists():
            return self._result(False, [f"Document not found: {doc_path}"])

        raw_bib = context.get("bib_path") or self.bib_path
        bib_path = Path(raw_bib) if raw_bib else None
        source_store = context.get("source_store", self.source_store)
        retracted_keys = set(self.retracted_keys) | set(context.get("retracted_keys") or ())
        extra_abstracts = {**self.abstracts, **(context.get("abstracts") or {})}

        bib_map: dict[str, Reference] = {}
        bib_abstracts: dict[str, str] = {}
        if bib_path and bib_path.exists():
            try:
                for ref in parse_bibtex(str(bib_path)):
                    bib_map[ref.key] = ref
            except Exception as exc:
                return self._result(False, [f"Failed to parse {bib_path}: {exc}"])
            bib_abstracts = _extract_bib_abstracts(bib_path)

        body_text, refs_text = _read_document_sections(doc_path)
        numbered_refs = _parse_numbered_references(refs_text)
        rendered_evidence: dict[str, str] = {}
        unmatched_events: list[tuple[str, str, str]] = []
        pairs = _extract_claim_citations(
            body_text,
            set(bib_map),
            retracted_keys,
            bib_map=bib_map,
            numbered_refs=numbered_refs,
            refs_text=refs_text,
            rendered_evidence=rendered_evidence,
            unmatched_events=unmatched_events,
        )

        counts: dict[str, int] = {
            "supported": 0,
            "weak": 0,
            "mismatched": 0,
            "retracted": 0,
            "undefined_key": 0,
        }
        links: list[dict[str, Any]] = []
        failures: list[str] = []
        warnings: list[str] = []
        unmatched_author_year: list[str] = []
        unmatched_numbered: list[str] = []
        for kind, sent, tok in unmatched_events:
            if kind == "unmatched_author_year":
                unmatched_author_year.append(tok)
                warnings.append(f"UNMATCHED_AUTHOR_YEAR [{tok}] in claim: {sent[:100]}")
            elif kind == "unmatched_numbered":
                unmatched_numbered.append(tok)
                warnings.append(
                    f"UNRESOLVED_NUMBERED [{tok}] in claim (no numbered bibliography section): {sent[:100]}"
                )
        ref_source_cache: dict[str, tuple[set[str], set[str]]] = {}

        for sentence, key in pairs:
            source_chunks: list[dict[str, Any]] = []
            if key in retracted_keys:
                status = "retracted"
                score = 0.0
                reason = f"Citation [{key}] is retracted"
                failures.append(f"RETRACTED [{key}] in claim: {sentence[:100]}")
            elif key not in bib_map and key not in rendered_evidence:
                status = "undefined_key"
                score = 0.0
                reason = f"Citation key [{key}] not found in BibTeX"
                failures.append(f"UNDEFINED [{key}] in claim: {sentence[:100]}")
            else:
                if key in bib_map:
                    ref = bib_map[key]
                else:
                    ref_line = rendered_evidence[key]
                    ref = Reference(
                        key=key,
                        authors="",
                        title=ref_line,
                        year=0,
                    )
                source_snippets: list[str] = []
                if source_store is not None and hasattr(source_store, "search"):
                    try:
                        if key not in ref_source_cache:
                            ref_source_cache[key] = _resolve_matching_sources_for_ref(ref, source_store)
                        matching_sids, matching_files = ref_source_cache[key]
                        query = f"{ref.title} {sentence}".strip()
                        hits = _source_store_search_safe(source_store, query, limit=10)
                        for hit in hits:
                            if not isinstance(hit, dict):
                                continue
                            snip = str(hit.get("snippet") or "").strip()
                            if not snip:
                                continue
                            if not _hit_matches_ref(hit, ref, matching_sids, matching_files):
                                continue
                            raw_anchor = hit.get("anchor")
                            anchor: dict[str, Any] = raw_anchor if isinstance(raw_anchor, dict) else {}
                            source_snippets.append(snip)
                            source_chunks.append({
                                "file": anchor.get("file", ""),
                                "page": anchor.get("page"),
                                "snippet": snip,
                            })
                    except Exception:
                        pass
                # Prioritize full-text SourceStore paragraphs (with page anchors)
                # ahead of .bib abstract / title metadata.
                extra_abs = extra_abstracts.get(key, "") or bib_abstracts.get(key, "")
                title_for_ev = (
                    ref.title or ""
                    if key in bib_map
                    else _strip_bib_metadata_for_numbers(ref.title or "")
                )
                ev_parts: list[str] = [
                    *source_snippets,
                    extra_abs,
                    title_for_ev,
                    ref.journal or ref.booktitle or "",
                ]
                evidence_text = " ".join(p for p in ev_parts if p).strip()
                has_full_or_abstract = key in bib_map or bool(source_snippets) or bool(extra_abs)

                if self._judge_fn is not None:
                    outcome = self._judge_fn(sentence, key, evidence_text)
                    if inspect.isawaitable(outcome):
                        outcome = await outcome
                    if isinstance(outcome, dict):
                        status = str(outcome.get("label") or outcome.get("status") or "weak").lower()
                        reason = str(outcome.get("reason") or "Evaluated by judge_fn")
                        score = float(outcome.get("score", 1.0 if status == "supported" else 0.0))
                    else:
                        status = str(outcome).strip().lower()
                        reason = "Evaluated by judge_fn"
                        score = 1.0 if status == "supported" else 0.0
                    if status not in counts:
                        status = "weak"
                else:
                    status, score, reason = _heuristic_classify(
                        sentence,
                        evidence_text,
                        ref_year=getattr(ref, "year", 0) or 0,
                        allow_int_mismatch=has_full_or_abstract,
                        title=title_for_ev,
                        abstract=extra_abs,
                    )

                if status == "mismatched":
                    failures.append(f"MISMATCHED [{key}] ({reason}): {sentence[:100]}")

            counts[status] += 1
            link_entry: dict[str, Any] = {
                "key": key,
                "sentence": sentence,
                "status": status,
                "overlap_score": score,
                "reason": reason,
            }
            if (key in bib_map or key in rendered_evidence) and source_chunks:
                link_entry["evidence_sources"] = source_chunks
            links.append(link_entry)

        unresolved_warning = ""
        has_hard_markers = _document_has_citation_markers(
            body_text, refs_text, {} if unmatched_author_year else bib_map,
        )
        if not links and has_hard_markers:
            unresolved_warning = (
                "UNRESOLVED_CITATIONS: Document contains references or citation markers, "
                "but 0 claim-citation anchors could be resolved."
            )
            failures.append(unresolved_warning)

        passed = (
            counts["retracted"] == 0
            and counts["undefined_key"] == 0
            and counts["mismatched"] == 0
            and not unresolved_warning
        )
        details: dict[str, Any] = {
            "doc_path": str(doc_path),
            "total_links": len(links),
            "counts": counts,
            "links": links,
        }
        if warnings:
            details["warnings"] = warnings
        if unmatched_author_year:
            details["unmatched_author_year"] = unmatched_author_year
        if unmatched_numbered:
            details["unmatched_numbered"] = unmatched_numbered
        if unresolved_warning:
            details["unresolved_citations_warning"] = unresolved_warning
        return self._result(passed, failures or None, details)
