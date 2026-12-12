"""Claim-grounding gate — verifies that cited claims match their cited sources."""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..docgen.bibtex import Reference, parse_bibtex
from .base import Gate, GateResult

_LATEX_CITE_RE = re.compile(r"\\cite[a-zA-Z*]*\s*(?:\[[^\]]*\]\s*)*\{([^}]+)\}")
_BRACKET_CITE_RE = re.compile(r"\[([^\[\]\n]{1,200})\]")
_LOOKS_LIKE_BIB_KEY_RE = re.compile(
    r"^(?:[A-Za-z][A-Za-z0-9_:-]*\d{2,4}[A-Za-z0-9_:-]*|[A-Za-z]+_[A-Za-z0-9_]+)$"
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?。！？])\s+|\n+")
_WORD_RE = re.compile(r"[a-zA-Z0-9]+|[\u4e00-\u9fff]{2,}")
_NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?%?\b")
_BIB_ENTRY_START_RE = re.compile(r"@\w+\s*\{\s*([^,\s]+)\s*,", re.IGNORECASE)
_BIB_ABSTRACT_RE = re.compile(
    r"\babstract\s*=\s*(?:\{((?:[^{}]|\{[^{}]*\})*)\}|\"([^\"]*)\")",
    re.IGNORECASE | re.DOTALL,
)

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


def _read_document_text(doc_path: Path) -> str:
    suffix = doc_path.suffix.lower()
    if suffix == ".docx":
        from docx import Document

        doc = Document(str(doc_path))
        parts: list[str] = []
        for p in doc.paragraphs:
            if p.text and p.text.strip():
                parts.append(p.text)
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    if cell.text and cell.text.strip():
                        parts.append(cell.text)
        return "\n".join(parts)

    text = doc_path.read_text(encoding="utf-8", errors="replace")
    if suffix == ".tex":
        # Strip LaTeX % comments while preserving escaped \%.
        text = re.sub(r"(?<!\\)%.*$", "", text, flags=re.MULTILINE)
    return text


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
        abs_m = _BIB_ABSTRACT_RE.search(chunk)
        if abs_m:
            val = (abs_m.group(1) or abs_m.group(2) or "").strip()
            val = re.sub(r"\s+", " ", val)
            if val:
                abstracts[key] = val
    return abstracts


def _extract_citation_keys_from_sentence(
    sentence: str,
    known_keys: set[str],
    retracted_keys: set[str],
) -> list[str]:
    keys: list[str] = []
    seen: set[str] = set()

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
        for part in re.split(r"[,;]", inner):
            token = part.strip()
            if not token:
                continue
            if token in known_keys or token in retracted_keys or _LOOKS_LIKE_BIB_KEY_RE.match(token):
                _add(token)

    return keys


def _extract_claim_citations(
    text: str,
    known_keys: set[str],
    retracted_keys: set[str],
) -> list[tuple[str, str]]:
    """Return ``(sentence, bib_key)`` pairs extracted from document text."""
    pairs: list[tuple[str, str]] = []
    for raw_sent in _SENTENCE_SPLIT_RE.split(text):
        sent = re.sub(r"\s+", " ", raw_sent).strip()
        if not sent:
            continue
        keys = _extract_citation_keys_from_sentence(sent, known_keys, retracted_keys)
        for key in keys:
            pairs.append((sent, key))
    return pairs


def _content_tokens(text: str) -> set[str]:
    cleaned = _LATEX_CITE_RE.sub(" ", text)
    cleaned = _BRACKET_CITE_RE.sub(" ", cleaned)
    tokens: set[str] = set()
    for tok in _WORD_RE.findall(cleaned.lower()):
        if len(tok) <= 2 and tok.isascii():
            continue
        if tok in _STOPWORDS:
            continue
        tokens.add(tok)
    return tokens


def _numeric_tokens(text: str, *, exclude_year: int = 0) -> set[str]:
    cleaned = _LATEX_CITE_RE.sub(" ", text)
    cleaned = _BRACKET_CITE_RE.sub(" ", cleaned)
    nums: set[str] = set()
    for n in _NUMBER_RE.findall(cleaned):
        if exclude_year and n == str(exclude_year):
            continue
        nums.add(n)
    return nums


def _heuristic_classify(
    sentence: str,
    evidence_text: str,
    *,
    ref_year: int = 0,
) -> tuple[str, float, str]:
    """Classify claim-evidence grounding using lexical and numeric overlap."""
    claim_tokens = _content_tokens(sentence)
    ev_tokens = _content_tokens(evidence_text)
    if not claim_tokens or not ev_tokens:
        return "weak", 0.0, "Insufficient lexical content for grounding check"

    shared = claim_tokens & ev_tokens
    lexical_recall = len(shared) / len(claim_tokens)

    claim_nums = _numeric_tokens(sentence, exclude_year=ref_year)
    ev_nums = _numeric_tokens(evidence_text, exclude_year=ref_year)
    num_mismatch = bool(claim_nums and ev_nums and not (claim_nums & ev_nums))
    num_match = bool(claim_nums and ev_nums and (claim_nums & ev_nums))

    score = lexical_recall
    if num_match:
        score = min(1.0, score + 0.15)
    elif num_mismatch:
        score = max(0.0, score - 0.15)

    if num_mismatch and len(shared) <= 1:
        return (
            "mismatched",
            round(score, 3),
            f"Numeric mismatch ({sorted(claim_nums)} vs {sorted(ev_nums)}) with low lexical overlap",
        )
    if score >= 0.30 or (len(shared) >= 2 and score >= 0.20):
        return (
            "supported",
            round(score, 3),
            f"Shared terms: {', '.join(sorted(shared)[:6])}",
        )
    if score >= 0.10 or len(shared) >= 1:
        return (
            "weak",
            round(score, 3),
            f"Weak overlap ({len(shared)} shared term(s))",
        )
    return (
        "mismatched",
        round(score, 3),
        "No lexical or numeric overlap between claim and cited source evidence",
    )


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

        text = _read_document_text(doc_path)
        pairs = _extract_claim_citations(text, set(bib_map), retracted_keys)

        counts: dict[str, int] = {
            "supported": 0,
            "weak": 0,
            "mismatched": 0,
            "retracted": 0,
            "undefined_key": 0,
        }
        links: list[dict[str, Any]] = []
        failures: list[str] = []

        for sentence, key in pairs:
            if key in retracted_keys:
                status = "retracted"
                score = 0.0
                reason = f"Citation [{key}] is retracted"
                failures.append(f"RETRACTED [{key}] in claim: {sentence[:100]}")
            elif key not in bib_map:
                status = "undefined_key"
                score = 0.0
                reason = f"Citation key [{key}] not found in BibTeX"
                failures.append(f"UNDEFINED [{key}] in claim: {sentence[:100]}")
            else:
                ref = bib_map[key]
                ev_parts: list[str] = [
                    ref.title or "",
                    ref.journal or ref.booktitle or "",
                    extra_abstracts.get(key, "") or bib_abstracts.get(key, ""),
                ]
                if source_store is not None and hasattr(source_store, "search"):
                    try:
                        query = f"{ref.title} {sentence}".strip()
                        hits = source_store.search(query, limit=3)
                        for hit in hits or []:
                            snip = str(hit.get("snippet") or "").strip() if isinstance(hit, dict) else ""
                            if snip:
                                ev_parts.append(snip)
                    except Exception:
                        pass
                evidence_text = " ".join(p for p in ev_parts if p).strip()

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
                    )

                if status == "mismatched":
                    failures.append(f"MISMATCHED [{key}] ({reason}): {sentence[:100]}")

            counts[status] += 1
            links.append({
                "key": key,
                "sentence": sentence,
                "status": status,
                "overlap_score": score,
                "reason": reason,
            })

        passed = (
            counts["retracted"] == 0
            and counts["undefined_key"] == 0
            and counts["mismatched"] == 0
        )
        details = {
            "doc_path": str(doc_path),
            "total_links": len(links),
            "counts": counts,
            "links": links,
        }
        return self._result(passed, failures or None, details)
