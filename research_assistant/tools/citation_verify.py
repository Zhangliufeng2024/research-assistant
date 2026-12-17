"""BibTeX citation verification via Crossref, OpenAlex, Semantic Scholar, and Elsevier.

Provides ``verify_citations()`` -- an async tool registered in ToolRegistry
that checks each BibTeX entry against real publication databases and produces
a structured Markdown verification report.

Verification strategy (multi-tier fallback):
  1. DOI direct lookup on Crossref     -- deterministic, most reliable
  2. Title+author search on Crossref   -- fuzzy, word-level Jaccard similarity
  3. Title search on OpenAlex / Semantic Scholar (when ``SEMANTIC_SCHOLAR_API_KEY``
     is unset, OpenAlex runs before anonymous Semantic Scholar to avoid 429s)
  4. Remaining title tier (Semantic Scholar or OpenAlex)
  5. Title search on Elsevier Scopus   -- optional fallback when ``ELSEVIER_API_KEY`` is set

Status labels
-------------
  verified   : confidence >= 0.80
  uncertain  : confidence 0.55-0.79  (partial match, needs manual check)
  unverified : confidence < 0.55     (not found on any source)
"""

from __future__ import annotations

import asyncio
import difflib
import json
import logging
import os
import re
import tempfile
import threading
import time
import unicodedata
import urllib.parse
import weakref
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import httpx

from ..core import safe_resolve
from ..docgen import Reference, _clean_bibtex_text, _split_author_names, parse_bibtex
from .file_ops import _resolve_anchored_path

# ---------------------------------------------------------------------------
# Thresholds and constants
# ---------------------------------------------------------------------------

_VERIFIED_THRESHOLD: float = 0.80
_UNCERTAIN_THRESHOLD: float = 0.55
_MAX_CONCURRENT: int = 4
_REQUEST_DELAY: float = 0.35   # polite inter-request gap (seconds per slot)
_HTTP_TIMEOUT: float = 12.0
_CACHE_TTL_SECONDS: float = 30 * 24 * 60 * 60
_UNCERTAIN_CACHE_TTL_SECONDS: float = 24 * 60 * 60
_CACHE_SCHEMA_VERSION: int = 2
_CACHE_LOCK = threading.Lock()
_429_COOLDOWN_SECONDS: float = 30.0
_429_DEFAULT_RETRY_SLEEP: float = 1.2
_429_MAX_RETRY_SLEEP: float = 3.0

# Per-provider monotonic timestamp until which HTTP 429 cooldown skips requests.
_COOLDOWN_UNTIL: dict[str, float] = {}
_WARNED_PROVIDERS: set[str] = set()
_403_COOLDOWN_SECONDS: float = 600.0
_LOGGER = logging.getLogger(__name__)

# Keep one connection pool per running event loop.  A module-global client
# cannot safely be shared across ``asyncio.run`` loops (as used by the desktop
# host and tests), while creating a client for every BibTeX batch defeats HTTP
# keep-alive.  Weak keys let closed loops release their pool automatically;
# the web lifespan calls ``close_shared_clients`` for an explicit shutdown.
_SHARED_CLIENTS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient] = (
    weakref.WeakKeyDictionary()
)
_SHARED_SEMAPHORES: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
    weakref.WeakKeyDictionary()
)


def reset_provider_cooldowns() -> None:
    """Clear per-provider HTTP 429/403 cooldown timestamps."""
    _COOLDOWN_UNTIL.clear()
    _WARNED_PROVIDERS.clear()


def _polite_user_agent(email: str = "") -> str:
    resolved = (email or os.getenv("OPENALEX_EMAIL", "")).strip()
    if resolved:
        return f"ResearchAssistant/3.8 (citation-verifier; mailto:{resolved})"
    return "ResearchAssistant/3.8 (citation-verifier)"


def _shared_client() -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    client = _SHARED_CLIENTS.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            headers={"User-Agent": _polite_user_agent()},
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
        )
        _SHARED_CLIENTS[loop] = client
    return client


def _shared_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _SHARED_SEMAPHORES.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(_MAX_CONCURRENT)
        _SHARED_SEMAPHORES[loop] = sem
    return sem


def _parse_retry_after(resp: httpx.Response) -> float | None:
    raw = resp.headers.get("Retry-After")
    if not raw:
        return None
    try:
        val = float(raw.strip())
    except ValueError:
        return None
    return val if val > 0 else None


async def _get_with_429_retry(
    client: httpx.AsyncClient,
    url: str,
    *,
    provider: str,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = _HTTP_TIMEOUT,
) -> httpx.Response | None:
    """Perform GET with per-provider HTTP 429 cooldown and one-shot retry."""
    now = time.monotonic()
    until = _COOLDOWN_UNTIL.get(provider, 0.0)
    if until > now:
        return None
    if until:
        _COOLDOWN_UNTIL.pop(provider, None)

    resp = await client.get(url, params=params, headers=headers, timeout=timeout)
    if resp.status_code != 429:
        return resp

    retry_after = _parse_retry_after(resp)
    if isinstance(getattr(client, "_transport", None), httpx.AsyncHTTPTransport):
        sleep_s = min(retry_after or _429_DEFAULT_RETRY_SLEEP, _429_MAX_RETRY_SLEEP)
        await asyncio.sleep(sleep_s)
        resp = await client.get(url, params=params, headers=headers, timeout=timeout)
        if resp.status_code != 429:
            return resp

    _COOLDOWN_UNTIL[provider] = time.monotonic() + _429_COOLDOWN_SECONDS
    return None


async def close_shared_clients() -> None:
    """Close citation HTTP pools owned by the current loop and prune closed loops."""
    current_loop = asyncio.get_running_loop()
    for loop, client in list(_SHARED_CLIENTS.items()):
        if loop is current_loop:
            _SHARED_CLIENTS.pop(loop, None)
            if not client.is_closed:
                await client.aclose()
        elif loop.is_closed():
            _SHARED_CLIENTS.pop(loop, None)
    for loop in list(_SHARED_SEMAPHORES.keys()):
        if loop is current_loop or loop.is_closed():
            _SHARED_SEMAPHORES.pop(loop, None)


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------

@dataclass
class CitationResult:
    """Verification result for a single BibTeX entry."""
    key: str
    title: str
    doi: str
    year: int
    authors: str
    status: str = "unverified"      # "verified" | "verified_standard" | "verified_local_source" | "uncertain" | "unverified" | "network_error"
    confidence: float = 0.0         # 0.0 - 1.0
    matched_title: str | None = None
    matched_doi: str | None = None
    source: str = ""                 # which API resolved it
    note: str = ""
    retracted: bool = False
    network_error: bool = False
    published_version_doi: str | None = None
    preprint_upgrade_note: str = ""
    matched_journal: str = ""
    matched_volume: str = ""
    matched_issue: str = ""
    matched_pages: str = ""
    matched_year: int = 0


_VERIFIED_STATUSES: frozenset[str] = frozenset({
    "verified",
    "verified_standard",
    "verified_local_source",
})


@dataclass
class VerificationReport:
    """Aggregated results for one .bib file."""
    bib_path: str = ""
    total: int = 0
    verified: int = 0
    uncertain: int = 0
    unverified: int = 0
    network_errors: int = 0
    retracted: int = 0
    results: list = field(default_factory=list)

    @property
    def verification_rate(self) -> float:
        return self.verified / self.total if self.total else 0.0

    @property
    def pass_rate_including_uncertain(self) -> float:
        """(verified + uncertain) / total — NOT a verification rate."""
        return (self.verified + self.uncertain) / self.total if self.total else 0.0

    @property
    def pass_rate(self) -> float:
        """Deprecated alias for :attr:`pass_rate_including_uncertain`."""
        return self.pass_rate_including_uncertain

    @property
    def retracted_keys(self) -> list[str]:
        return [r.key for r in self.results if getattr(r, "retracted", False)]

    @property
    def preprint_upgrades(self) -> list[dict[str, str]]:
        upgrades: list[dict[str, str]] = []
        for r in self.results:
            pub_doi = getattr(r, "published_version_doi", None)
            if pub_doi:
                upgrades.append({
                    "key": r.key,
                    "preprint_doi": r.doi or "",
                    "published_version_doi": pub_doi,
                    "note": getattr(r, "preprint_upgrade_note", "") or "",
                })
        return upgrades

    def to_dict(self) -> dict[str, Any]:
        return {
            "bib_path": self.bib_path,
            "total": self.total,
            "verified": self.verified,
            "uncertain": self.uncertain,
            "unverified": self.unverified,
            "network_errors": self.network_errors,
            "retracted": self.retracted,
            "verification_rate": round(self.verification_rate, 4),
            "pass_rate_including_uncertain": round(self.pass_rate_including_uncertain, 4),
            "retracted_keys": self.retracted_keys,
            "preprint_upgrades": self.preprint_upgrades,
            "results": [asdict(r) for r in self.results],
        }


# ---------------------------------------------------------------------------
# Similarity helpers
# ---------------------------------------------------------------------------

_STOPWORDS: frozenset[str] = frozenset({
    "the", "of", "and", "for", "in", "on", "to", "a", "an",
    "with", "by", "from", "at", "as", "is", "are",
})
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_NON_CJK_WORD_RE = re.compile(r"[^\W\u4e00-\u9fff_]+")
_DOI_TITLE_MISMATCH_THRESHOLD: float = 0.45
_DOI_TITLE_VERIFIED_THRESHOLD: float = 0.65


def _normalize(text: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff ]|_", " ", (text or "").lower())
    return re.sub(r"\s+", " ", cleaned).strip()


# BibTeX exported from publishers / Google Scholar frequently carries a DOI in
# URL or LaTeX form (``https://doi.org/10.1016/j...``, ``doi:10...``,
# ``\url{https://doi.org/...}``).  Quoting that verbatim for Crossref turns
# ``https:`` into ``https%3A`` and yields a 404 for a perfectly real paper.
_DOI_URL_PREFIX_RE = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.IGNORECASE)
_DOI_URL_WRAPPER_RE = re.compile(r"^\\(?:url|href)\s*\{(.*)\}$", re.IGNORECASE)


def normalize_doi(raw: str) -> str:
    """Return the bare DOI (``10.<registrant>/<suffix>``) from common forms.

    Strips ``https://doi.org/`` / ``http://dx.doi.org/`` / ``doi:`` prefixes,
    ``\\url{...}`` wrappers, surrounding braces, and trailing sentence
    punctuation.  An empty string is returned for empty input.
    """
    doi = (raw or "").strip()
    if not doi:
        return ""
    # Peel wrappers one layer at a time: ``\url{...}``, then ``{...}``, then a
    # URL prefix -- and a trailing period may sit outside the closing brace
    # (``{10.1016/...}.``), so repeat until the string stops changing.
    for _ in range(3):
        before = doi
        wrapper = _DOI_URL_WRAPPER_RE.match(doi)
        if wrapper:
            doi = wrapper.group(1).strip()
        doi = _DOI_URL_PREFIX_RE.sub("", doi).strip()
        doi = doi.strip("{}").strip()
        doi = doi.rstrip(".,;:")
        if doi == before:
            break
    # Only strip a closing paren when it has no opener: DOIs may legitimately
    # contain balanced parentheses, but a trailing ")" from prose never does.
    if doi.endswith(")") and "(" not in doi:
        doi = doi[:-1].rstrip(".,;:")
    return doi


_ISBN_PREFIX_RE = re.compile(r"^(?:isbn(?:-?(?:10|13))?\s*[:：]?\s*)+", re.IGNORECASE)


def normalize_isbn(raw: str) -> str:
    """Validate and return canonical ISBN-10 or ISBN-13 (digits/X), or ``""``."""
    s = (raw or "").strip().strip("{}").strip()
    if not s:
        return ""
    s = _ISBN_PREFIX_RE.sub("", s)
    s = re.sub(r"[\s\-–—]+", "", s).upper()
    if re.fullmatch(r"\d{9}[\dX]", s, re.ASCII):
        total = sum((10 - i) * (10 if ch == "X" else int(ch)) for i, ch in enumerate(s))
        return s if total % 11 == 0 else ""
    if re.fullmatch(r"(?:978|979)\d{10}", s, re.ASCII):
        total = sum((1 if i % 2 == 0 else 3) * int(ch) for i, ch in enumerate(s))
        return s if total % 10 == 0 else ""
    return ""


def _tokenize_for_jaccard(text: str) -> set[str]:
    norm = _normalize(text)
    if not norm:
        return set()

    cjk_tokens: set[str] = set()
    for run in _CJK_RUN_RE.findall(norm):
        if len(run) == 1:
            cjk_tokens.add(run)
        else:
            for i in range(len(run) - 1):
                cjk_tokens.add(run[i : i + 2])

    non_cjk_words = set(_NON_CJK_WORD_RE.findall(norm))
    filtered_words = non_cjk_words - _STOPWORDS

    tokens = cjk_tokens | filtered_words
    if not tokens:
        return non_cjk_words
    return tokens


def _jaccard(a: str, b: str) -> float:
    """Token-level Jaccard similarity with stopword filtering and CJK bigrams."""
    wa = _tokenize_for_jaccard(a)
    wb = _tokenize_for_jaccard(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


_DIGIT_TOKEN_RE = re.compile(r"[a-z0-9]*\d[a-z0-9]*", re.IGNORECASE)
_TECH_ACRONYM_RE = re.compile(r"\b[A-Z]{2,}[A-Za-z0-9]*\b")
_HYPHEN_MODEL_RE = re.compile(r"\b[A-Za-z0-9]+-[A-Za-z0-9]+\b")
_METHOD_TERMS: frozenset[str] = frozenset({
    "bert", "roberta", "gpt", "vit", "resnet", "vgg", "yolo", "unet",
    "lstm", "gru", "rnn", "cnn", "gnn", "gcn", "gat", "gan", "vae",
    "svm", "mlp", "xgboost", "lightgbm", "catboost", "transformer",
    "mamba", "diffusion", "pinn", "fem", "cfd", "llm", "rag", "lora", "nerf",
})
_ROMAN_NUMERALS: frozenset[str] = frozenset({"ii", "iii", "iv", "vi", "vii", "viii", "ix"})
_RETRACTED_TITLE_RE = re.compile(
    r"^\s*(?:\[?\s*retracted\s*\]?(?:\s*[:\-]|$)|retraction\s*:)",
    re.IGNORECASE,
)


def _extract_key_entities(text: str) -> tuple[set[str], set[str]]:
    """Extract digit-bearing tokens and technical/method entities from a title."""
    norm = _normalize(text)
    digits = {tok for tok in _DIGIT_TOKEN_RE.findall(norm) if len(tok) >= 1}
    methods: set[str] = set()
    for tok in norm.split():
        if tok in _METHOD_TERMS:
            methods.add(tok)
    for m in _TECH_ACRONYM_RE.findall(text or ""):
        low = m.lower()
        if low not in _ROMAN_NUMERALS and low not in _STOPWORDS:
            methods.add(low)
    for m in _HYPHEN_MODEL_RE.findall(text or ""):
        low = _normalize(m).replace(" ", "")
        if any(ch.isdigit() for ch in low):
            digits.add(low)
    return digits, methods


def _title_entity_conflict(expected: str, found: str) -> str:
    """Return a conflict description when key numbers or method entities differ."""
    exp_digits, exp_methods = _extract_key_entities(expected)
    fnd_digits, fnd_methods = _extract_key_entities(found)
    if exp_digits and fnd_digits and exp_digits != fnd_digits:
        return "key numeric/version mismatch"
    if (exp_digits - fnd_digits) and any(
        re.fullmatch(r"\d+d|v\d+", tok) for tok in (exp_digits ^ fnd_digits)
    ):
        return "key numeric/version mismatch"
    if exp_methods and fnd_methods and exp_methods != fnd_methods:
        return "key method/model mismatch"
    return ""


def _title_similarity(expected: str, found: str) -> tuple[float, float, str]:
    """Return ``(combined_sim, raw_jaccard, entity_conflict_note)`` for two titles."""
    j_sim = _jaccard(expected, found)
    if j_sim < _DOI_TITLE_MISMATCH_THRESHOLD:
        return j_sim, j_sim, _title_entity_conflict(expected, found)
    norm_exp = _normalize(expected)
    norm_fnd = _normalize(found)
    seq_sim = SequenceMatcher(None, norm_exp, norm_fnd).ratio() if norm_exp and norm_fnd else 0.0
    combined = 0.65 * j_sim + 0.35 * seq_sim
    conflict = _title_entity_conflict(expected, found)
    if not conflict and seq_sim < 0.60:
        conflict = "title sequence mismatch"
    return combined, j_sim, conflict


def _classify(confidence: float) -> str:
    if confidence >= _VERIFIED_THRESHOLD:
        return "verified"
    if confidence >= _UNCERTAIN_THRESHOLD:
        return "uncertain"
    return "unverified"


# ---------------------------------------------------------------------------
# Tier 1: Crossref DOI direct lookup
# ---------------------------------------------------------------------------

def _extract_crossref_year(msg: dict) -> int:
    for key in ("issued", "published-print", "published-online", "created"):
        part = msg.get(key)
        if isinstance(part, dict):
            date_parts = part.get("date-parts")
            if (
                isinstance(date_parts, list)
                and date_parts
                and isinstance(date_parts[0], list)
                and date_parts[0]
            ):
                try:
                    return int(date_parts[0][0])
                except (TypeError, ValueError):
                    continue
    return 0


def _year_conflict(expected_year: int, found_year: int) -> bool:
    """Return True when both years are present and differ by more than 1 year."""
    return bool(expected_year and found_year and abs(expected_year - found_year) > 1)


def _safe_int_year(val: object) -> int:
    """Best-effort integer year extraction from API JSON payloads."""
    if val is None or isinstance(val, bool):
        return 0
    try:
        return int(str(val).strip())
    except ValueError:
        return 0


def _extract_candidate_author_name(author: dict) -> tuple[str, bool]:
    """Return ``(raw_name, is_family_only)`` from a Crossref/S2/OpenAlex author dict."""
    family = str(author.get("family") or "").strip()
    given = str(author.get("given") or "").strip()
    if family:
        if given and _CJK_RUN_RE.search(family) and _CJK_RUN_RE.search(given):
            return f"{family}{given}", False
        return family, True
    nested = author.get("author")
    if isinstance(nested, dict):
        display = str(nested.get("display_name") or nested.get("name") or "").strip()
        if display:
            return display, False
    raw = str(author.get("display_name") or author.get("name") or "").strip()
    return raw, False


_AUTHOR_SUFFIXES: frozenset[str] = frozenset({
    "jr", "sr", "ii", "iii", "iv", "phd", "md",
})
_PHD_RE = re.compile(r"\bph\s*\.\s*d\.?", re.IGNORECASE)
_MD_RE = re.compile(r"\bm\s*\.\s*d\.?", re.IGNORECASE)


def _fold_diacritics(text: str) -> str:
    """Fold Unicode combining diacritics (e.g. ``'Müller'`` -> ``'Muller'``)."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _normalize_author_text(text: str) -> str:
    """Clean BibTeX LaTeX accents, fold diacritics, and normalize author text."""
    cleaned = _clean_bibtex_text(text or "", is_authors=True)
    cleaned = _PHD_RE.sub("phd", cleaned)
    cleaned = _MD_RE.sub("md", cleaned)
    return _normalize(_fold_diacritics(cleaned))


def _candidate_surname_token(raw: str) -> str:
    """Extract normalized surname token from ``'Alice Smith'`` or ``'Smith, Alice'``."""
    cleaned = _clean_bibtex_text(raw or "", is_authors=True)
    target = cleaned.split(",", 1)[0] if "," in cleaned else cleaned
    tokens = _normalize_author_text(target).split()
    while tokens and tokens[-1] in _AUTHOR_SUFFIXES:
        tokens.pop()
    return tokens[-1] if tokens else ""


_SKIP_AUTHOR_MARKERS: frozenset[str] = frozenset({
    "others", "et al", "et al.", "等", "anon", "anon.", "unknown", "n/a", "佚名",
})


def _parse_expected_author_tokens(expected_authors: str) -> list[tuple[str, str]]:
    """Return ordered ``[(surname, cjk_run)]`` from a BibTeX author string."""
    expected_chunks, _ = _split_author_names(expected_authors)
    out: list[tuple[str, str]] = []
    for chunk in expected_chunks:
        norm_chunk = _normalize_author_text(chunk)
        if not norm_chunk or norm_chunk in _SKIP_AUTHOR_MARKERS:
            continue
        if _CJK_RUN_RE.search(norm_chunk):
            cjk = "".join(_CJK_RUN_RE.findall(norm_chunk))
            out.append(("", cjk))
        else:
            surname = _candidate_surname_token(chunk)
            if surname:
                out.append((surname, ""))
    return out


def _parse_candidate_author_tokens(candidate_authors: list) -> list[tuple[str, str]]:
    """Return ordered ``[(surname, cjk_run)]`` from API candidate author dicts."""
    out: list[tuple[str, str]] = []
    for author in candidate_authors:
        if not isinstance(author, dict):
            continue
        raw, _is_family_only = _extract_candidate_author_name(author)
        norm_name = _normalize_author_text(raw)
        if not norm_name:
            continue
        if _CJK_RUN_RE.search(norm_name):
            cjk = "".join(_CJK_RUN_RE.findall(norm_name))
            out.append(("", cjk))
        else:
            surname = _candidate_surname_token(raw)
            if surname:
                out.append((surname, ""))
    return out


def _author_token_matches(a: tuple[str, str], b: tuple[str, str]) -> bool:
    """True when two ``(surname, cjk_run)`` author tokens represent the same author."""
    sur_a, cjk_a = a
    sur_b, cjk_b = b
    if cjk_a and cjk_b:
        if cjk_a == cjk_b:
            return True
        if len(cjk_a) >= 2 and len(cjk_b) >= 2:
            # Chinese names must share the surname (first character) and one must
            # prefix-match the other (e.g. "张三丰" vs "张三"), preventing
            # "张伟明" vs "李伟明" or "张小平" vs "张小军" from matching on shared given bigrams.
            return cjk_a[0] == cjk_b[0] and (
                cjk_a.startswith(cjk_b) or cjk_b.startswith(cjk_a)
            )
        return False
    if sur_a and sur_b:
        return sur_a == sur_b
    return False


def _authors_conflict(
    expected_authors: str,
    candidate_authors: list,
    *,
    allow_cross_script: bool = False,
) -> bool:
    """Return True when authors are missing/et-al-only or first author/overlap fails."""
    exp_list = _parse_expected_author_tokens(expected_authors or "")
    if not exp_list:
        return True
    if not isinstance(candidate_authors, list) or not candidate_authors:
        return True

    cand_list = _parse_candidate_author_tokens(candidate_authors)
    if not cand_list:
        return True

    if allow_cross_script:
        exp_has_cjk = any(cjk for _, cjk in exp_list)
        exp_has_lat = any(sur for sur, _ in exp_list)
        cand_has_cjk = any(cjk for _, cjk in cand_list)
        cand_has_lat = any(sur for sur, _ in cand_list)
        if (exp_has_cjk and not exp_has_lat and cand_has_lat and not cand_has_cjk) or (
            cand_has_cjk and not cand_has_lat and exp_has_lat and not exp_has_cjk
        ):
            return False

    # First author must match when both sides provide authors.
    if not _author_token_matches(exp_list[0], cand_list[0]):
        return True

    # Multi-author overlap ratio check.
    min_len = min(len(exp_list), len(cand_list))
    if min_len >= 2:
        matched = sum(
            1 for ea in exp_list if any(_author_token_matches(ea, ca) for ca in cand_list)
        )
        if min_len == 2 and matched < 2:
            return True
        if min_len >= 3 and (matched / min_len) < 0.5:
            return True
    return False


_VENUE_STOPWORDS: frozenset[str] = frozenset({
    "the", "of", "and", "in", "on", "for", "a", "an", "proc", "proceedings",
    "international", "conference", "symposium", "workshop", "journal", "trans",
    "transactions", "ieee", "acm", "letters", "review", "annals",
})


def _venue_conflict(expected_venue: str, found_venue: str) -> bool:
    """Return True when both venues are provided and clearly refer to different venues."""
    exp_norm = _normalize(_clean_bibtex_text(expected_venue or ""))
    fnd_norm = _normalize(_clean_bibtex_text(found_venue or ""))
    if not exp_norm or not fnd_norm:
        return False
    exp_cjk = len("".join(_CJK_RUN_RE.findall(exp_norm)))
    fnd_cjk = len("".join(_CJK_RUN_RE.findall(fnd_norm)))
    if (exp_cjk >= 2 and fnd_cjk == 0) or (fnd_cjk >= 2 and exp_cjk == 0):
        return False
    if exp_norm == fnd_norm or exp_norm in fnd_norm or fnd_norm in exp_norm:
        return False

    exp_tokens = [t for t in exp_norm.split() if t not in _VENUE_STOPWORDS] or exp_norm.split()
    fnd_tokens = [t for t in fnd_norm.split() if t not in _VENUE_STOPWORDS] or fnd_norm.split()
    exp_set, fnd_set = set(exp_tokens), set(fnd_tokens)
    if exp_set & fnd_set:
        containment = len(exp_set & fnd_set) / min(len(exp_set), len(fnd_set))
        if containment >= 0.4:
            return False

    # Handle abbreviated journal names (e.g. "J. Struct. Eng." vs "Journal of Structural Engineering")
    # or conference acronyms (e.g. "CVPR" vs "Conference on Computer Vision and Pattern Recognition").
    exp_raw_tokens = exp_norm.split()
    fnd_raw_tokens = fnd_norm.split()
    if all(any(ft.startswith(et) for ft in fnd_raw_tokens) for et in exp_raw_tokens if len(et) >= 2):
        return False
    if all(any(et.startswith(ft) for et in exp_raw_tokens) for ft in fnd_raw_tokens if len(ft) >= 2):
        return False
    if len(exp_raw_tokens) == 1 and len(exp_raw_tokens[0]) >= 2:
        initials = "".join(t[0] for t in fnd_tokens if t)
        if exp_raw_tokens[0] in initials or all(ch in initials for ch in exp_raw_tokens[0]):
            return False
    if len(fnd_raw_tokens) == 1 and len(fnd_raw_tokens[0]) >= 2:
        initials = "".join(t[0] for t in exp_tokens if t)
        if fnd_raw_tokens[0] in initials or all(ch in initials for ch in fnd_raw_tokens[0]):
            return False
    return True


def _norm_biblio_num(val: str) -> str:
    cleaned = _clean_bibtex_text(val or "").strip().lower()
    cleaned = re.sub(r"^(?:vol\.?|volume|no\.?|issue|pp\.?|pages?)\s*", "", cleaned)
    return re.sub(r"\s+", "", cleaned)


def _norm_pages_pair(val: str) -> tuple[str, str]:
    cleaned = _norm_biblio_num(val)
    if not cleaned:
        return "", ""
    cleaned = cleaned.replace("--", "-").replace("\u2013", "-").replace("\u2014", "-")
    parts = [p.strip() for p in cleaned.split("-") if p.strip()]
    if len(parts) == 1:
        return parts[0], parts[0]
    return parts[0], parts[-1]


def _biblio_conflict(
    expected_volume: str = "",
    expected_issue: str = "",
    expected_pages: str = "",
    found_volume: str = "",
    found_issue: str = "",
    found_pages: str = "",
) -> list[str]:
    """Return list of conflict descriptions for volume, issue, or pages when both provided."""
    conflicts: list[str] = []
    ev, fv = _norm_biblio_num(expected_volume), _norm_biblio_num(found_volume)
    if ev and fv and ev != fv:
        conflicts.append(f"volume mismatch: expected {expected_volume}, found {found_volume}")
    ei, fi = _norm_biblio_num(expected_issue), _norm_biblio_num(found_issue)
    if ei and fi and ei != fi:
        conflicts.append(f"issue mismatch: expected {expected_issue}, found {found_issue}")
    ep_start, ep_end = _norm_pages_pair(expected_pages)
    fp_start, fp_end = _norm_pages_pair(found_pages)
    if ep_start and fp_start:
        if ep_start != fp_start or (ep_end != ep_start and fp_end != fp_start and ep_end != fp_end):
            conflicts.append(f"pages mismatch: expected {expected_pages}, found {found_pages}")
    return conflicts


def _metadata_discrepancies(
    expected_authors: str | None,
    candidate_authors: list,
    expected_year: int,
    found_year: int,
    *,
    expected_venue: str = "",
    found_venue: str = "",
    expected_volume: str = "",
    found_volume: str = "",
    expected_issue: str = "",
    found_issue: str = "",
    expected_pages: str = "",
    found_pages: str = "",
    allow_cross_script_authors: bool = False,
) -> tuple[bool, bool, bool, str]:
    """Return ``(year_conflict, author_conflict, venue_or_biblio_conflict, discrepancy_suffix)``."""
    year_conflict = _year_conflict(expected_year, found_year)
    if expected_authors is None:
        author_conflict = False
        author_missing_only = False
    else:
        author_conflict = _authors_conflict(
            expected_authors, candidate_authors, allow_cross_script=allow_cross_script_authors,
        )
        author_missing_only = author_conflict and not _parse_expected_author_tokens(expected_authors)
    venue_conflict = _venue_conflict(expected_venue, found_venue)
    biblio_conflicts = _biblio_conflict(
        expected_volume, expected_issue, expected_pages,
        found_volume, found_issue, found_pages,
    )
    discrepancies: list[str] = []
    if year_conflict:
        discrepancies.append(f"year mismatch: expected {expected_year}, found {found_year}")
    if author_conflict:
        if author_missing_only:
            discrepancies.append("author mismatch (missing or et al. only)")
        else:
            discrepancies.append("author mismatch")
    if venue_conflict:
        discrepancies.append(f"venue mismatch: expected '{expected_venue}', found '{found_venue}'")
    discrepancies.extend(biblio_conflicts)
    suffix = f"; {', '.join(discrepancies)}" if discrepancies else ""
    return year_conflict, author_conflict, bool(venue_conflict or biblio_conflicts), suffix


def _apply_title_match_conflicts(
    base_confidence: float,
    base_note: str,
    expected_authors: str | None,
    candidate_authors: list,
    expected_year: int,
    found_year: int,
    *,
    expected_venue: str = "",
    found_venue: str = "",
    expected_volume: str = "",
    found_volume: str = "",
    expected_issue: str = "",
    found_issue: str = "",
    expected_pages: str = "",
    found_pages: str = "",
    title_conflict: str = "",
) -> tuple[str, float, str]:
    """Downgrade status/confidence and append discrepancy details on metadata conflicts."""
    status = _classify(base_confidence)
    confidence = base_confidence
    year_conflict, author_conflict, bib_conflict, suffix = _metadata_discrepancies(
        expected_authors,
        candidate_authors,
        expected_year,
        found_year,
        expected_venue=expected_venue,
        found_venue=found_venue,
        expected_volume=expected_volume,
        found_volume=found_volume,
        expected_issue=expected_issue,
        found_issue=found_issue,
        expected_pages=expected_pages,
        found_pages=found_pages,
        allow_cross_script_authors=(base_confidence >= 0.90),
    )
    if title_conflict:
        suffix = f"; {title_conflict}{suffix}"
    if year_conflict or author_conflict or bib_conflict or title_conflict:
        if author_conflict and year_conflict:
            # Dual author+year conflict indicates stitched hallucination — reject outright.
            status = "unverified"
            confidence = min(confidence, 0.40)
        else:
            if status == "verified":
                status = "uncertain"
            if author_conflict or title_conflict:
                confidence = min(confidence, 0.72)
            elif bib_conflict:
                confidence = min(confidence, 0.74)
            elif year_conflict:
                confidence = min(confidence, 0.75)
    return status, round(confidence, 3), f"{base_note}{suffix}"


def _is_crossref_retracted(msg: dict) -> bool:
    """Return True when Crossref ``update-to`` metadata indicates a retraction."""
    updates = msg.get("update-to")
    if isinstance(updates, list):
        for u in updates:
            if isinstance(u, dict):
                utype = str(u.get("type") or "").strip().lower()
                if "retract" in utype:
                    return True
    return False


_PREPRINT_DOI_PREFIXES = (
    "10.48550/arxiv.",
    "10.1101/",
    "10.21203/",
    "10.31234/",
    "10.26434/",
)
_PREPRINT_VENUE_RE = re.compile(
    r"\b(?:arxiv|biorxiv|medrxiv|chemrxiv|psyarxiv|preprint|ssrn|research\s*square)\b",
    re.IGNORECASE,
)


def _is_preprint_doi(doi: str) -> bool:
    norm = normalize_doi(doi).lower()
    return bool(norm) and any(norm.startswith(prefix) for prefix in _PREPRINT_DOI_PREFIXES)


def _is_preprint_ref(doi: str, venue: str = "", url: str = "") -> bool:
    if _is_preprint_doi(doi):
        return True
    if venue and _PREPRINT_VENUE_RE.search(venue):
        return True
    if url and "arxiv.org/" in url.lower():
        return True
    return False


def _extract_crossref_published_doi(msg: dict) -> str | None:
    relation = msg.get("relation")
    if not isinstance(relation, dict):
        return None
    for rel_item in relation.get("is-preprint-of") or []:
        if not isinstance(rel_item, dict):
            continue
        if str(rel_item.get("id-type") or "").lower() == "doi":
            cand = normalize_doi(str(rel_item.get("id") or ""))
            if cand and not _is_preprint_doi(cand):
                return cand
    return None


async def _check_preprint_upgrade_openalex(
    title: str,
    preprint_doi: str,
    email: str,
    client: httpx.AsyncClient,
) -> tuple[str | None, str]:
    """Check OpenAlex for a published journal/conference version of a preprint."""
    if not title:
        return None, ""
    params: dict[str, str] = {
        "search": title,
        "per_page": "5",
        "select": "title,doi,type,publication_year,primary_location",
    }
    if email:
        params["mailto"] = email
    try:
        resp = await _get_with_429_retry(
            client,
            "https://api.openalex.org/works",
            provider="openalex",
            params=params,
            timeout=_HTTP_TIMEOUT,
        )
        if resp is None or resp.status_code != 200:
            return None, ""
        payload = resp.json()
    except (httpx.TimeoutException, httpx.RequestError, ValueError):
        return None, ""

    items = payload.get("results", []) if isinstance(payload, dict) else []
    norm_preprint = normalize_doi(preprint_doi).lower()
    for item in items:
        if not isinstance(item, dict):
            continue
        cand_title = str(item.get("title") or "")
        sim, _, conflict = _title_similarity(title, cand_title)
        if sim < 0.80 or conflict:
            continue
        cand_doi = normalize_doi(str(item.get("doi") or ""))
        if not cand_doi or cand_doi.lower() == norm_preprint or _is_preprint_doi(cand_doi):
            continue
        work_type = str(item.get("type") or "").lower()
        loc = item.get("primary_location") or {}
        src = loc.get("source") if isinstance(loc, dict) else {}
        src_type = str((src or {}).get("type") or "").lower() if isinstance(src, dict) else ""
        venue = str((src or {}).get("display_name") or "").strip() if isinstance(src, dict) else ""
        if work_type in ("article", "proceedings-article", "book-chapter") or src_type in ("journal", "conference"):
            year = item.get("publication_year") or ""
            meta = ", ".join(p for p in (venue, str(year) if year else "") if p)
            note = f"Published version available: {cand_doi}" + (f" ({meta})" if meta else "")
            return cand_doi, note
    return None, ""


def _log_attempt(
    attempt_log: list[tuple[str, str]] | None,
    provider: str,
    outcome: str,
) -> None:
    if attempt_log is not None:
        attempt_log.append((provider, outcome))


async def _crossref_doi(
    doi: str,
    expected_title: str,
    client: httpx.AsyncClient,
    expected_authors: str | None = None,
    expected_year: int = 0,
    expected_venue: str = "",
    expected_volume: str = "",
    expected_issue: str = "",
    expected_pages: str = "",
    *,
    attempt_log: list[tuple[str, str]] | None = None,
) -> CitationResult | None:
    """Verify a DOI via Crossref /works/{doi}."""
    doi = normalize_doi(doi)
    if not doi:
        return None
    encoded_doi = urllib.parse.quote(doi, safe="/")
    url = f"https://api.crossref.org/works/{encoded_doi}"
    email = os.getenv("OPENALEX_EMAIL", "").strip()
    headers = (
        {"User-Agent": f"ResearchAssistant/3.8 (citation-verifier; mailto:{email})"}
        if email
        else None
    )
    try:
        resp = await _get_with_429_retry(
            client, url, provider="crossref", headers=headers, timeout=_HTTP_TIMEOUT,
        )
        if resp is None:
            _log_attempt(attempt_log, "crossref_doi", "error")
            return None
        if resp.status_code == 200:
            try:
                payload = resp.json()
            except ValueError:
                # 200 + 非 JSON（代理错误页）：本层降级为无结果，继续标题层验证
                _log_attempt(attempt_log, "crossref_doi", "error")
                return None
            msg = payload.get("message") if isinstance(payload, dict) else None
            if not isinstance(msg, dict):
                _log_attempt(attempt_log, "crossref_doi", "error")
                return None
            _log_attempt(attempt_log, "crossref_doi", "ok")
            found_title = (msg.get("title") or [""])[0]
            found_year = _extract_crossref_year(msg)
            found_venue = (msg.get("container-title") or [""])[0]
            found_volume = str(msg.get("volume") or "").strip()
            found_issue = str(msg.get("issue") or "").strip()
            found_pages = str(msg.get("page") or "").strip()
            retracted = _is_crossref_retracted(msg) or bool(
                found_title and _RETRACTED_TITLE_RE.match(found_title)
            )
            published_version_doi = _extract_crossref_published_doi(msg)
            preprint_upgrade_note = (
                f"Published version available: {published_version_doi}"
                if published_version_doi
                else ""
            )
            retracted_suffix = "; RETRACTED" if retracted else ""
            year_conflict, author_conflict, bib_conflict, discrepancy_suffix = _metadata_discrepancies(
                expected_authors,
                msg.get("author") or [],
                expected_year,
                found_year,
                expected_venue=expected_venue,
                found_venue=found_venue,
                expected_volume=expected_volume,
                found_volume=found_volume,
                expected_issue=expected_issue,
                found_issue=found_issue,
                expected_pages=expected_pages,
                found_pages=found_pages,
            )

            expected_title_clean = (expected_title or "").strip()
            if expected_title_clean:
                if not found_title:
                    return CitationResult(
                        key="", title=expected_title, doi=doi, year=expected_year,
                        authors=expected_authors or "", status="uncertain", confidence=0.60,
                        matched_title=found_title, matched_doi=doi,
                        source="crossref_doi",
                        note=f"DOI resolved on Crossref (no title returned){discrepancy_suffix}{retracted_suffix}",
                        retracted=retracted,
                    )
                sim, raw_j, title_conflict = _title_similarity(expected_title_clean, found_title)
                if raw_j < _DOI_TITLE_MISMATCH_THRESHOLD:
                    return CitationResult(
                        key="", title=expected_title, doi=doi, year=expected_year,
                        authors=expected_authors or "", status="unverified",
                        confidence=round(raw_j, 3),
                        matched_title=found_title, matched_doi=doi,
                        source="crossref_doi",
                        note=f"DOI_MISMATCH: DOI resolves to '{found_title}' (sim={raw_j:.2f}){retracted_suffix}",
                        retracted=retracted,
                    )
                title_conflict_suffix = f"; {title_conflict}" if title_conflict else ""
                if (
                    sim >= _DOI_TITLE_VERIFIED_THRESHOLD
                    and not year_conflict
                    and not author_conflict
                    and not bib_conflict
                    and not title_conflict
                ):
                    confidence = round(min(1.0, 0.80 + (sim - 0.65) * (0.20 / 0.35)), 3)
                    status = "verified"
                else:
                    if sim >= _DOI_TITLE_VERIFIED_THRESHOLD:
                        confidence = round(min(0.75, 0.55 + sim * 0.20), 3)
                    else:
                        confidence = round(0.55 + (sim - 0.45), 3)
                    if author_conflict and year_conflict:
                        confidence = round(min(confidence, 0.40), 3)
                        status = "unverified"
                    else:
                        if author_conflict or title_conflict:
                            confidence = round(min(confidence, 0.72), 3)
                        elif bib_conflict:
                            confidence = round(min(confidence, 0.74), 3)
                        status = "uncertain"
                return CitationResult(
                    key="", title=expected_title, doi=doi, year=expected_year,
                    authors=expected_authors or "", status=status, confidence=confidence,
                    matched_title=found_title, matched_doi=doi,
                    source="crossref_doi",
                    note=f"DOI resolved on Crossref (title similarity {sim:.2f}){title_conflict_suffix}{discrepancy_suffix}{retracted_suffix}",
                    retracted=retracted,
                    published_version_doi=published_version_doi,
                    preprint_upgrade_note=preprint_upgrade_note,
                    matched_journal=found_venue,
                    matched_volume=found_volume,
                    matched_issue=found_issue,
                    matched_pages=found_pages,
                    matched_year=found_year,
                )

            # Empty expected_title: DOI resolved, but without a title to compare
            # we cannot rule out a mismatched citation — never return "verified".
            if author_conflict and year_conflict:
                confidence = 0.40
                status = "unverified"
            elif author_conflict or year_conflict:
                confidence = 0.60
                status = "uncertain"
            else:
                confidence = 0.65
                status = "uncertain"
            return CitationResult(
                key="", title=expected_title, doi=doi, year=expected_year,
                authors=expected_authors or "", status=status, confidence=confidence,
                matched_title=found_title, matched_doi=doi,
                source="crossref_doi",
                note=f"DOI resolved on Crossref (no expected title){discrepancy_suffix}{retracted_suffix}",
                retracted=retracted,
            )
        if resp.status_code == 404:
            _log_attempt(attempt_log, "crossref_doi", "ok")
            return CitationResult(
                key="", title=expected_title, doi=doi, year=expected_year,
                authors=expected_authors or "", status="unverified", confidence=0.0,
                source="crossref_doi",
                note="DOI not found on Crossref (HTTP 404) -- likely fabricated",
            )
        _log_attempt(attempt_log, "crossref_doi", "error")
    except (httpx.TimeoutException, httpx.RequestError):
        _log_attempt(attempt_log, "crossref_doi", "error")
    return None


def _extract_datacite_authors(creators: Any) -> list[dict[str, str]]:
    """Normalize DataCite ``creators`` list into Crossref-style author dicts."""
    if not isinstance(creators, list):
        return []
    out: list[dict[str, str]] = []
    for creator in creators:
        if not isinstance(creator, dict):
            continue
        family = str(creator.get("familyName") or "").strip()
        given = str(creator.get("givenName") or "").strip()
        if family:
            entry: dict[str, str] = {"family": family}
            if given:
                entry["given"] = given
            out.append(entry)
        else:
            name = str(creator.get("name") or "").strip()
            if name:
                out.append({"name": name})
    return out


async def _datacite_doi(
    doi: str,
    expected_title: str,
    client: httpx.AsyncClient,
    expected_authors: str | None = None,
    expected_year: int = 0,
    expected_venue: str = "",
    expected_volume: str = "",
    expected_issue: str = "",
    expected_pages: str = "",
    *,
    attempt_log: list[tuple[str, str]] | None = None,
) -> CitationResult | None:
    """Fallback DOI lookup via DataCite REST API (handles arXiv, Zenodo, Figshare DOIs)."""
    doi = normalize_doi(doi)
    if not doi:
        return None
    encoded_doi = urllib.parse.quote(doi, safe="/")
    url = f"https://api.datacite.org/dois/{encoded_doi}"
    headers = {
        "User-Agent": _polite_user_agent(),
        "Accept": "application/json",
    }
    try:
        resp = await _get_with_429_retry(
            client, url, provider="datacite", headers=headers, timeout=_HTTP_TIMEOUT,
        )
        if resp is None:
            _log_attempt(attempt_log, "datacite_doi", "error")
            return None
        if resp.status_code == 200:
            try:
                payload = resp.json()
            except ValueError:
                _log_attempt(attempt_log, "datacite_doi", "error")
                return None
            data = payload.get("data") if isinstance(payload, dict) else None
            attrs = data.get("attributes") if isinstance(data, dict) else None
            if not isinstance(attrs, dict):
                _log_attempt(attempt_log, "datacite_doi", "error")
                return None
            _log_attempt(attempt_log, "datacite_doi", "ok")

            found_title = ""
            raw_titles = attrs.get("titles") or []
            if isinstance(raw_titles, list):
                for item in raw_titles:
                    if isinstance(item, dict) and str(item.get("title") or "").strip():
                        found_title = str(item.get("title") or "").strip()
                        break
                    if isinstance(item, str) and item.strip():
                        found_title = item.strip()
                        break

            found_year = _safe_int_year(attrs.get("publicationYear"))
            raw_container = attrs.get("container")
            container: dict[str, Any] = raw_container if isinstance(raw_container, dict) else {}
            found_venue = str(container.get("title") or attrs.get("publisher") or "").strip()
            found_volume = str(container.get("volume") or "").strip()
            found_issue = str(container.get("issue") or "").strip()
            fp = str(container.get("firstPage") or "").strip()
            lp = str(container.get("lastPage") or "").strip()
            found_pages = f"{fp}-{lp}" if fp and lp and fp != lp else fp

            retracted = bool(found_title and _RETRACTED_TITLE_RE.match(found_title))
            published_version_doi: str | None = None
            for rel in attrs.get("relatedIdentifiers") or []:
                if not isinstance(rel, dict):
                    continue
                rel_type = str(rel.get("relationType") or "").strip()
                id_type = str(rel.get("relatedIdentifierType") or "").strip().upper()
                if rel_type == "IsRetractedBy":
                    retracted = True
                if (
                    not published_version_doi
                    and rel_type in ("IsPreprintOf", "IsPublishedIn")
                    and id_type == "DOI"
                ):
                    cand = normalize_doi(str(rel.get("relatedIdentifier") or ""))
                    if cand and not _is_preprint_doi(cand):
                        published_version_doi = cand

            preprint_upgrade_note = (
                f"Published version available: {published_version_doi}"
                if published_version_doi
                else ""
            )
            retracted_suffix = "; RETRACTED" if retracted else ""
            candidate_authors = _extract_datacite_authors(attrs.get("creators"))
            year_conflict, author_conflict, bib_conflict, discrepancy_suffix = _metadata_discrepancies(
                expected_authors,
                candidate_authors,
                expected_year,
                found_year,
                expected_venue=expected_venue,
                found_venue=found_venue,
                expected_volume=expected_volume,
                found_volume=found_volume,
                expected_issue=expected_issue,
                found_issue=found_issue,
                expected_pages=expected_pages,
                found_pages=found_pages,
            )

            expected_title_clean = (expected_title or "").strip()
            if expected_title_clean:
                if not found_title:
                    return CitationResult(
                        key="", title=expected_title, doi=doi, year=expected_year,
                        authors=expected_authors or "", status="uncertain", confidence=0.60,
                        matched_title=found_title, matched_doi=doi,
                        source="datacite_doi",
                        note=f"DOI resolved on DataCite (no title returned){discrepancy_suffix}{retracted_suffix}",
                        retracted=retracted,
                    )
                sim, raw_j, title_conflict = _title_similarity(expected_title_clean, found_title)
                if raw_j < _DOI_TITLE_MISMATCH_THRESHOLD:
                    return CitationResult(
                        key="", title=expected_title, doi=doi, year=expected_year,
                        authors=expected_authors or "", status="unverified",
                        confidence=round(raw_j, 3),
                        matched_title=found_title, matched_doi=doi,
                        source="datacite_doi",
                        note=f"DOI_MISMATCH: DOI resolves on DataCite to '{found_title}' (sim={raw_j:.2f}){retracted_suffix}",
                        retracted=retracted,
                    )
                title_conflict_suffix = f"; {title_conflict}" if title_conflict else ""
                if (
                    sim >= _DOI_TITLE_VERIFIED_THRESHOLD
                    and not year_conflict
                    and not author_conflict
                    and not bib_conflict
                    and not title_conflict
                ):
                    confidence = round(min(1.0, 0.80 + (sim - 0.65) * (0.20 / 0.35)), 3)
                    status = "verified"
                else:
                    if sim >= _DOI_TITLE_VERIFIED_THRESHOLD:
                        confidence = round(min(0.75, 0.55 + sim * 0.20), 3)
                    else:
                        confidence = round(0.55 + (sim - 0.45), 3)
                    if author_conflict and year_conflict:
                        confidence = round(min(confidence, 0.40), 3)
                        status = "unverified"
                    else:
                        if author_conflict or title_conflict:
                            confidence = round(min(confidence, 0.72), 3)
                        elif bib_conflict:
                            confidence = round(min(confidence, 0.74), 3)
                        status = "uncertain"
                return CitationResult(
                    key="", title=expected_title, doi=doi, year=expected_year,
                    authors=expected_authors or "", status=status, confidence=confidence,
                    matched_title=found_title, matched_doi=doi,
                    source="datacite_doi",
                    note=f"DOI resolved on DataCite (title similarity {sim:.2f}){title_conflict_suffix}{discrepancy_suffix}{retracted_suffix}",
                    retracted=retracted,
                    published_version_doi=published_version_doi,
                    preprint_upgrade_note=preprint_upgrade_note,
                    matched_journal=found_venue,
                    matched_volume=found_volume,
                    matched_issue=found_issue,
                    matched_pages=found_pages,
                    matched_year=found_year,
                )

            if author_conflict and year_conflict:
                confidence = 0.40
                status = "unverified"
            elif author_conflict or year_conflict:
                confidence = 0.60
                status = "uncertain"
            else:
                confidence = 0.65
                status = "uncertain"
            return CitationResult(
                key="", title=expected_title, doi=doi, year=expected_year,
                authors=expected_authors or "", status=status, confidence=confidence,
                matched_title=found_title, matched_doi=doi,
                source="datacite_doi",
                note=f"DOI resolved on DataCite (no expected title){discrepancy_suffix}{retracted_suffix}",
                retracted=retracted,
            )
        if resp.status_code == 404:
            _log_attempt(attempt_log, "datacite_doi", "ok")
            return CitationResult(
                key="", title=expected_title, doi=doi, year=expected_year,
                authors=expected_authors or "", status="unverified", confidence=0.0,
                source="datacite_doi",
                note="DOI not found on DataCite (HTTP 404)",
            )
        _log_attempt(attempt_log, "datacite_doi", "error")
    except (httpx.TimeoutException, httpx.RequestError):
        _log_attempt(attempt_log, "datacite_doi", "error")
    return None


_ARXIV_URL_RE = re.compile(
    r"arxiv\.org/(?:abs|pdf)/([a-z-]+(?:\.[a-z-]+)?/\d{7}|\d{4}\.\d{4,5})(?:v\d+)?(?:\.pdf)?",
    re.IGNORECASE,
)
_ARXIV_PREFIX_RE = re.compile(
    r"\barxiv\s*:\s*([a-z-]+(?:\.[a-z-]+)?/\d{7}|\d{4}\.\d{4,5})(?:v\d+)?",
    re.IGNORECASE,
)
_ARXIV_BARE_EPRINT_RE = re.compile(r"^(\d{4}\.\d{4,5})(?:v\d+)?$")


def _extract_arxiv_id(ref) -> str:
    """Extract canonical arXiv identifier (without ``vN`` or ``.pdf``) from *ref*."""
    eprint = str(getattr(ref, "eprint", "") or "").strip()
    url = str(getattr(ref, "url", "") or "").strip()
    howpublished = str(getattr(ref, "howpublished", "") or "").strip()
    journal = str(getattr(ref, "journal", "") or "").strip()
    for field_val in (eprint, url, howpublished, journal):
        if not field_val:
            continue
        m = _ARXIV_URL_RE.search(field_val)
        if m:
            return m.group(1)
        m = _ARXIV_PREFIX_RE.search(field_val)
        if m:
            return m.group(1)
    if eprint:
        m = _ARXIV_BARE_EPRINT_RE.match(eprint)
        if m:
            return m.group(1)
    return ""


_YEAR_4_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")


async def _openlibrary_isbn(
    isbn: str,
    expected_title: str,
    client: httpx.AsyncClient,
    expected_authors: str | None = None,
    expected_year: int = 0,
    expected_venue: str = "",
    *,
    attempt_log: list[tuple[str, str]] | None = None,
) -> CitationResult | None:
    """Verify book metadata via Open Library Books API by ISBN."""
    norm_isbn = normalize_isbn(isbn)
    if not norm_isbn:
        return None
    bibkey = f"ISBN:{norm_isbn}"
    url = f"https://openlibrary.org/api/books?bibkeys={bibkey}&format=json&jscmd=data"
    headers = {
        "User-Agent": _polite_user_agent(),
        "Accept": "application/json",
    }
    try:
        resp = await _get_with_429_retry(
            client, url, provider="openlibrary", headers=headers, timeout=_HTTP_TIMEOUT,
        )
        if resp is None:
            _log_attempt(attempt_log, "openlibrary_isbn", "error")
            return None
        if resp.status_code != 200:
            _log_attempt(
                attempt_log,
                "openlibrary_isbn",
                "error" if resp.status_code >= 500 else "ok",
            )
            return None
        try:
            payload = resp.json()
        except ValueError:
            _log_attempt(attempt_log, "openlibrary_isbn", "error")
            return None
        entry = payload.get(bibkey) if isinstance(payload, dict) else None
        if not isinstance(entry, dict) or not entry:
            _log_attempt(attempt_log, "openlibrary_isbn", "ok")
            return None
        _log_attempt(attempt_log, "openlibrary_isbn", "ok")

        found_title = str(entry.get("title") or "").strip()
        raw_authors = entry.get("authors")
        candidate_authors = [
            {"name": str(a.get("name") or "").strip()}
            for a in (raw_authors if isinstance(raw_authors, list) else [])
            if isinstance(a, dict) and str(a.get("name") or "").strip()
        ]
        found_year = 0
        pub_date = str(entry.get("publish_date") or "")
        ym = _YEAR_4_RE.search(pub_date)
        if ym:
            found_year = _safe_int_year(ym.group(1))
        found_venue = ""
        raw_publishers = entry.get("publishers")
        for pub in (raw_publishers if isinstance(raw_publishers, list) else []):
            if isinstance(pub, dict) and str(pub.get("name") or "").strip():
                found_venue = str(pub.get("name") or "").strip()
                break

        year_conflict, author_conflict, _bib_conflict, discrepancy_suffix = _metadata_discrepancies(
            expected_authors,
            candidate_authors,
            expected_year,
            found_year,
            expected_venue=expected_venue,
            found_venue=found_venue,
        )
        expected_title_clean = (expected_title or "").strip()
        if expected_title_clean:
            if not found_title:
                if author_conflict and year_conflict:
                    status = "unverified"
                    confidence = 0.40
                else:
                    status = "uncertain"
                    confidence = 0.60
                return CitationResult(
                    key="",
                    title=expected_title,
                    doi="",
                    year=expected_year,
                    authors=expected_authors or "",
                    status=status,
                    confidence=confidence,
                    matched_title=found_title,
                    source="openlibrary_isbn",
                    note=f"{bibkey} resolved on Open Library (no title returned){discrepancy_suffix}",
                    matched_journal=found_venue,
                    matched_year=found_year,
                )
            sim, raw_j, title_conflict = _title_similarity(expected_title_clean, found_title)
            if raw_j < _DOI_TITLE_MISMATCH_THRESHOLD:
                return CitationResult(
                    key="",
                    title=expected_title,
                    doi="",
                    year=expected_year,
                    authors=expected_authors or "",
                    status="unverified",
                    confidence=round(raw_j, 3),
                    matched_title=found_title,
                    source="openlibrary_isbn",
                    note=f"ISBN_MISMATCH: {bibkey} resolves on Open Library to '{found_title}' (sim={raw_j:.2f})",
                )
            if sim >= _DOI_TITLE_VERIFIED_THRESHOLD:
                base_conf = round(min(1.0, 0.80 + (sim - 0.65) * (0.20 / 0.35)), 3)
            else:
                base_conf = round(0.55 + (sim - 0.45), 3)
            status, confidence, note = _apply_title_match_conflicts(
                base_conf,
                f"Verified via Open Library {bibkey} (sim={sim:.2f})",
                expected_authors,
                candidate_authors,
                expected_year,
                found_year,
                expected_venue=expected_venue,
                found_venue=found_venue,
                title_conflict=title_conflict,
            )
            return CitationResult(
                key="",
                title=expected_title,
                doi="",
                year=expected_year,
                authors=expected_authors or "",
                status=status,
                confidence=confidence,
                matched_title=found_title,
                source="openlibrary_isbn",
                note=note,
                matched_journal=found_venue,
                matched_year=found_year,
            )

        # Empty expected_title: ISBN resolved, but without a title to compare
        # we cannot rule out a mismatched citation — never return "verified".
        if author_conflict and year_conflict:
            confidence = 0.40
            status = "unverified"
        elif author_conflict or year_conflict:
            confidence = 0.60
            status = "uncertain"
        else:
            confidence = 0.65
            status = "uncertain"
        return CitationResult(
            key="",
            title=found_title,
            doi="",
            year=expected_year or found_year,
            authors=expected_authors or "",
            status=status,
            confidence=confidence,
            matched_title=found_title,
            source="openlibrary_isbn",
            note=f"{bibkey} resolved on Open Library (no expected title){discrepancy_suffix}",
            matched_journal=found_venue,
            matched_year=found_year,
        )
    except (httpx.TimeoutException, httpx.RequestError):
        _log_attempt(attempt_log, "openlibrary_isbn", "error")
    return None


# ---------------------------------------------------------------------------
# Tier 2: Crossref title+author search
# ---------------------------------------------------------------------------

async def _crossref_title(
    title: str,
    authors: str | None,
    client: httpx.AsyncClient,
    expected_year: int = 0,
    expected_venue: str = "",
    expected_volume: str = "",
    expected_issue: str = "",
    expected_pages: str = "",
    *,
    attempt_log: list[tuple[str, str]] | None = None,
) -> CitationResult | None:
    """Search Crossref by bibliographic query."""
    if not title:
        return None
    first_surname = ""
    if authors:
        part = re.split(r"[,;、，；]|\s+and\s+", authors)[0].strip()
        words = part.split()
        first_surname = words[-1] if words else ""
    query = f"{title} {first_surname}".strip()
    email = os.getenv("OPENALEX_EMAIL", "").strip()
    params = {
        "query.bibliographic": query,
        "rows": "5",
        "select": "DOI,title,author,issued,published-print,published-online,update-to,container-title,volume,issue,page",
        "mailto": email or "citation-verify@research-assistant.local",
    }
    headers = (
        {"User-Agent": f"ResearchAssistant/3.8 (citation-verifier; mailto:{email})"}
        if email
        else None
    )
    try:
        resp = await _get_with_429_retry(
            client,
            "https://api.crossref.org/works",
            provider="crossref",
            params=params,
            headers=headers,
            timeout=_HTTP_TIMEOUT,
        )
        if resp is None or resp.status_code != 200:
            _log_attempt(attempt_log, "crossref_title", "error")
            return None
        try:
            payload = resp.json()
        except ValueError:
            _log_attempt(attempt_log, "crossref_title", "error")
            return None
        _log_attempt(attempt_log, "crossref_title", "ok")
        message = payload.get("message") if isinstance(payload, dict) else None
        items = message.get("items", []) if isinstance(message, dict) else []
        best_sim, best_item, best_conflict = 0.0, None, ""
        for item in items:
            candidate = (item.get("title") or [""])[0]
            sim, _, conflict = _title_similarity(title, candidate)
            if sim > best_sim:
                best_sim, best_item, best_conflict = sim, item, conflict
        if best_item and best_sim >= _UNCERTAIN_THRESHOLD:
            found_title = (best_item.get("title") or [""])[0]
            found_doi = best_item.get("DOI", "")
            found_year = _extract_crossref_year(best_item)
            found_venue = (best_item.get("container-title") or [""])[0]
            found_volume = str(best_item.get("volume") or "").strip()
            found_issue = str(best_item.get("issue") or "").strip()
            found_pages = str(best_item.get("page") or "").strip()
            retracted = _is_crossref_retracted(best_item) or bool(
                found_title and _RETRACTED_TITLE_RE.match(found_title)
            )
            status, confidence, note = _apply_title_match_conflicts(
                round(best_sim, 3),
                f"Title match on Crossref (similarity {best_sim:.2f})",
                authors,
                best_item.get("author") or [],
                expected_year,
                found_year,
                expected_venue=expected_venue,
                found_venue=found_venue,
                expected_volume=expected_volume,
                found_volume=found_volume,
                expected_issue=expected_issue,
                found_issue=found_issue,
                expected_pages=expected_pages,
                found_pages=found_pages,
                title_conflict=best_conflict,
            )
            if retracted:
                note = f"{note}; RETRACTED"
            return CitationResult(
                key="", title=title, doi="", year=expected_year, authors=authors or "",
                status=status, confidence=confidence,
                matched_title=found_title, matched_doi=found_doi,
                source="crossref_title", note=note, retracted=retracted,
                matched_journal=found_venue,
                matched_volume=found_volume,
                matched_issue=found_issue,
                matched_pages=found_pages,
                matched_year=found_year,
            )
    except (httpx.TimeoutException, httpx.RequestError):
        _log_attempt(attempt_log, "crossref_title", "error")
    return None


# ---------------------------------------------------------------------------
# Tier 3: Semantic Scholar title search
# ---------------------------------------------------------------------------

async def _semantic_scholar_title(
    title: str,
    ss_api_key: str,
    client: httpx.AsyncClient,
    expected_authors: str | None = None,
    expected_year: int = 0,
    expected_venue: str = "",
    expected_volume: str = "",
    expected_issue: str = "",
    expected_pages: str = "",
    *,
    attempt_log: list[tuple[str, str]] | None = None,
) -> CitationResult | None:
    """Search Semantic Scholar by title."""
    if not title:
        return None
    params = {
        "query": title,
        "fields": "title,externalIds,authors,year,venue,journal,publicationTypes",
        "limit": "5",
    }
    headers: dict[str, str] = {"Accept": "application/json"}
    if ss_api_key:
        headers["x-api-key"] = ss_api_key
    client_ua = client.headers.get("user-agent", "")
    if not client_ua or client_ua.startswith("python-httpx/"):
        headers["User-Agent"] = _polite_user_agent()
    try:
        resp = await _get_with_429_retry(
            client,
            "https://api.semanticscholar.org/graph/v1/paper/search",
            provider="semantic_scholar",
            params=params,
            headers=headers,
            timeout=_HTTP_TIMEOUT,
        )
        if resp is None:
            _log_attempt(attempt_log, "semantic_scholar", "error")
            return None
        if resp.status_code == 403:
            _COOLDOWN_UNTIL["semantic_scholar"] = time.monotonic() + _403_COOLDOWN_SECONDS
            if "semantic_scholar_403" not in _WARNED_PROVIDERS:
                _WARNED_PROVIDERS.add("semantic_scholar_403")
                _LOGGER.warning(
                    "Semantic Scholar returned 403 Forbidden (%s); skipping Semantic Scholar for %.0fs.",
                    "with API key" if ss_api_key else "anonymous",
                    _403_COOLDOWN_SECONDS,
                )
            _log_attempt(attempt_log, "semantic_scholar", "error")
            return None
        if resp.status_code != 200:
            _log_attempt(attempt_log, "semantic_scholar", "error")
            return None
        try:
            payload = resp.json()
        except ValueError:
            _log_attempt(attempt_log, "semantic_scholar", "error")
            return None
        _log_attempt(attempt_log, "semantic_scholar", "ok")
        items = payload.get("data", []) if isinstance(payload, dict) else []
        best_sim, best_item, best_conflict = 0.0, None, ""
        for item in items:
            sim, _, conflict = _title_similarity(title, item.get("title", ""))
            if sim > best_sim:
                best_sim, best_item, best_conflict = sim, item, conflict
        if best_item and best_sim >= _UNCERTAIN_THRESHOLD:
            found_title = best_item.get("title", "")
            found_doi = (best_item.get("externalIds") or {}).get("DOI", "")
            found_year = _safe_int_year(best_item.get("year"))
            journal_obj = best_item.get("journal") if isinstance(best_item.get("journal"), dict) else {}
            found_venue = str(best_item.get("venue") or journal_obj.get("name") or "").strip()
            found_volume = str(journal_obj.get("volume") or "").strip()
            found_pages = str(journal_obj.get("pages") or "").strip()
            pub_types = best_item.get("publicationTypes") or []
            retracted = bool(best_item.get("isRetracted", False)) or any(
                "retract" in str(pt).lower() for pt in pub_types
            ) or bool(found_title and _RETRACTED_TITLE_RE.match(found_title))
            status, confidence, note = _apply_title_match_conflicts(
                round(best_sim, 3),
                f"Title match on Semantic Scholar (similarity {best_sim:.2f})",
                expected_authors,
                best_item.get("authors") or [],
                expected_year,
                found_year,
                expected_venue=expected_venue,
                found_venue=found_venue,
                expected_volume=expected_volume,
                found_volume=found_volume,
                expected_issue=expected_issue,
                expected_pages=expected_pages,
                found_pages=found_pages,
                title_conflict=best_conflict,
            )
            if retracted:
                note = f"{note}; RETRACTED"
            return CitationResult(
                key="", title=title, doi="", year=expected_year, authors=expected_authors or "",
                status=status, confidence=confidence,
                matched_title=found_title, matched_doi=found_doi,
                matched_journal=found_venue,
                matched_volume=found_volume,
                matched_issue=str(journal_obj.get("issue") or "").strip(),
                matched_pages=found_pages,
                matched_year=found_year,
                source="semantic_scholar", note=note, retracted=retracted,
            )
    except (httpx.TimeoutException, httpx.RequestError):
        _log_attempt(attempt_log, "semantic_scholar", "error")
    return None


# ---------------------------------------------------------------------------
# Tier 4: OpenAlex title search
# ---------------------------------------------------------------------------

async def _openalex_title(
    title: str,
    email: str,
    client: httpx.AsyncClient,
    expected_authors: str | None = None,
    expected_year: int = 0,
    expected_venue: str = "",
    expected_volume: str = "",
    expected_issue: str = "",
    expected_pages: str = "",
    *,
    attempt_log: list[tuple[str, str]] | None = None,
) -> CitationResult | None:
    """Search OpenAlex by title."""
    if not title:
        return None
    params: dict[str, str] = {
        "search": title,
        "per_page": "5",
        "select": "title,doi,authorships,publication_year,is_retracted,primary_location,biblio",
    }
    if email:
        params["mailto"] = email
    try:
        resp = await _get_with_429_retry(
            client,
            "https://api.openalex.org/works",
            provider="openalex",
            params=params,
            timeout=_HTTP_TIMEOUT,
        )
        if resp is None or resp.status_code != 200:
            _log_attempt(attempt_log, "openalex", "error")
            return None
        try:
            payload = resp.json()
        except ValueError:
            _log_attempt(attempt_log, "openalex", "error")
            return None
        _log_attempt(attempt_log, "openalex", "ok")
        items = payload.get("results", []) if isinstance(payload, dict) else []
        best_sim, best_item, best_conflict = 0.0, None, ""
        for item in items:
            sim, _, conflict = _title_similarity(title, item.get("title", "") or "")
            if sim > best_sim:
                best_sim, best_item, best_conflict = sim, item, conflict
        if best_item and best_sim >= _UNCERTAIN_THRESHOLD:
            found_title = best_item.get("title", "")
            found_doi = normalize_doi(best_item.get("doi", "") or "")
            found_year = _safe_int_year(best_item.get("publication_year"))
            loc = best_item.get("primary_location") or {}
            src = loc.get("source") if isinstance(loc, dict) else {}
            found_venue = str((src or {}).get("display_name") or "").strip() if isinstance(src, dict) else ""
            biblio = best_item.get("biblio") if isinstance(best_item.get("biblio"), dict) else {}
            found_volume = str(biblio.get("volume") or "").strip()
            found_issue = str(biblio.get("issue") or "").strip()
            fp = str(biblio.get("first_page") or "").strip()
            lp = str(biblio.get("last_page") or "").strip()
            found_pages = f"{fp}-{lp}" if fp and lp and fp != lp else fp
            retracted = bool(best_item.get("is_retracted", False)) or bool(
                found_title and _RETRACTED_TITLE_RE.match(found_title)
            )
            status, confidence, note = _apply_title_match_conflicts(
                round(best_sim, 3),
                f"Title match on OpenAlex (similarity {best_sim:.2f})",
                expected_authors,
                best_item.get("authorships") or [],
                expected_year,
                found_year,
                expected_venue=expected_venue,
                found_venue=found_venue,
                expected_volume=expected_volume,
                found_volume=found_volume,
                expected_issue=expected_issue,
                found_issue=found_issue,
                expected_pages=expected_pages,
                found_pages=found_pages,
                title_conflict=best_conflict,
            )
            if retracted:
                note = f"{note}; RETRACTED"
            return CitationResult(
                key="", title=title, doi="", year=expected_year, authors=expected_authors or "",
                status=status, confidence=confidence,
                matched_title=found_title, matched_doi=found_doi,
                source="openalex", note=note, retracted=retracted,
                matched_journal=found_venue,
                matched_volume=found_volume,
                matched_issue=found_issue,
                matched_pages=found_pages,
                matched_year=found_year,
            )
    except (httpx.TimeoutException, httpx.RequestError):
        _log_attempt(attempt_log, "openalex", "error")
    return None


# ---------------------------------------------------------------------------
# Tier 5: Elsevier Scopus title search (optional)
# ---------------------------------------------------------------------------

def _extract_elsevier_authors(entry: dict) -> list[dict[str, str]]:
    """Normalize Scopus author list or ``dc:creator`` into conflict-check dicts."""
    raw_authors = entry.get("author")
    normalized: list[dict[str, str]] = []
    if isinstance(raw_authors, list):
        for a in raw_authors:
            if not isinstance(a, dict):
                continue
            surname = str(a.get("surname") or a.get("family") or "").strip()
            authname = str(
                a.get("authname") or a.get("display_name") or a.get("name") or ""
            ).strip()
            if surname:
                normalized.append({"family": surname})
            elif authname:
                normalized.append({"name": authname})
    if normalized:
        return normalized

    creator = str(entry.get("dc:creator") or "").strip()
    if not creator:
        return []
    if "," in creator:
        return [{"name": creator}]
    parts = creator.split()
    if len(parts) >= 2 and (parts[-1].endswith(".") or len(parts[-1]) == 1):
        return [{"family": parts[0]}]
    return [{"name": creator}]


async def _elsevier_title(
    title: str,
    elsevier_key: str,
    client: httpx.AsyncClient,
    expected_authors: str | None = None,
    expected_year: int = 0,
    expected_venue: str = "",
    expected_volume: str = "",
    expected_issue: str = "",
    expected_pages: str = "",
    *,
    attempt_log: list[tuple[str, str]] | None = None,
) -> CitationResult | None:
    """Search Elsevier Scopus by title."""
    if not title or not elsevier_key:
        return None
    clean_title = re.sub(
        r"\s+", " ", _clean_bibtex_text(title).replace('"', " ")
    ).strip()
    if not clean_title:
        return None

    headers: dict[str, str] = {
        "X-ELS-APIKey": elsevier_key,
        "Accept": "application/json",
    }
    insttoken = os.getenv("ELSEVIER_INSTTOKEN", "").strip()
    if insttoken:
        headers["X-ELS-Insttoken"] = insttoken

    params = {
        "query": f'TITLE("{clean_title}")',
        "count": "5",
        "view": "STANDARD",
    }
    try:
        resp = await _get_with_429_retry(
            client,
            "https://api.elsevier.com/content/search/scopus",
            provider="elsevier",
            params=params,
            headers=headers,
            timeout=_HTTP_TIMEOUT,
        )
        if resp is None or resp.status_code != 200:
            _log_attempt(attempt_log, "elsevier", "error")
            return None
        try:
            payload = resp.json()
        except ValueError:
            _log_attempt(attempt_log, "elsevier", "error")
            return None
        _log_attempt(attempt_log, "elsevier", "ok")
        search_results = payload.get("search-results") if isinstance(payload, dict) else None
        entries = search_results.get("entry", []) if isinstance(search_results, dict) else []
        if not isinstance(entries, list):
            return None
        best_sim, best_item, best_conflict = 0.0, None, ""
        for item in entries:
            if not isinstance(item, dict) or item.get("error"):
                continue
            sim, _, conflict = _title_similarity(title, item.get("dc:title", "") or "")
            if sim > best_sim:
                best_sim, best_item, best_conflict = sim, item, conflict
        if best_item and best_sim >= _UNCERTAIN_THRESHOLD:
            found_title = best_item.get("dc:title", "") or ""
            found_doi = normalize_doi(best_item.get("prism:doi", "") or "")
            cover_date = str(best_item.get("prism:coverDate") or "").strip()
            found_year = _safe_int_year(cover_date[:4]) if len(cover_date) >= 4 else 0
            found_venue = str(best_item.get("prism:publicationName") or "").strip()
            found_volume = str(best_item.get("prism:volume") or "").strip()
            found_issue = str(best_item.get("prism:issueIdentifier") or "").strip()
            found_pages = str(best_item.get("prism:pageRange") or "").strip()
            subtype_desc = str(
                best_item.get("subtypeDescription") or best_item.get("subtype") or ""
            ).lower()
            retracted = (
                bool(best_item.get("is_retracted", False))
                or "retract" in subtype_desc
                or bool(found_title and _RETRACTED_TITLE_RE.match(found_title))
            )
            status, confidence, note = _apply_title_match_conflicts(
                round(best_sim, 3),
                f"Title match on Elsevier Scopus (similarity {best_sim:.2f})",
                expected_authors,
                _extract_elsevier_authors(best_item),
                expected_year,
                found_year,
                expected_venue=expected_venue,
                found_venue=found_venue,
                expected_volume=expected_volume,
                found_volume=found_volume,
                expected_issue=expected_issue,
                found_issue=found_issue,
                expected_pages=expected_pages,
                found_pages=found_pages,
                title_conflict=best_conflict,
            )
            if retracted:
                note = f"{note}; RETRACTED"
            return CitationResult(
                key="", title=title, doi="", year=expected_year, authors=expected_authors or "",
                status=status, confidence=confidence,
                matched_title=found_title, matched_doi=found_doi,
                matched_journal=found_venue,
                matched_volume=found_volume,
                matched_issue=found_issue,
                matched_pages=found_pages,
                matched_year=found_year,
                source="elsevier", note=note, retracted=retracted,
            )
    except (httpx.TimeoutException, httpx.RequestError):
        _log_attempt(attempt_log, "elsevier", "error")
    return None


# ---------------------------------------------------------------------------
# Per-citation orchestration
# ---------------------------------------------------------------------------

def _is_doi_404(result: CitationResult | None) -> bool:
    """True when Crossref or DataCite answered 404 for the DOI itself."""
    return bool(
        result
        and result.source in ("crossref_doi", "datacite_doi")
        and result.status == "unverified"
        and "404" in (result.note or "")
    )


_STANDARD_CODE_RE = re.compile(
    r"(?:"
    r"(?:GB/[TZJ]|GBJ|GB|GJB)\s*[-]?\s*\d{2,6}"
    r"|(?:DB\d{2}(?:/T)?|JGJ(?:/T)?|CJJ(?:/T)?|JG(?:/T)?|DL(?:/T)?|JTG(?:/T)?|JTJ|JT(?:/T)?|SL(?:/T)?|TB(?:/T)?|CECS|YB/T|SY/T|HG/T|SH/T|HJ|DBJ(?:/T)?|JJF|JJG|NB(?:/T)?|YD(?:/T)?|GA(?:/T)?|AQ(?:/T)?|MT(?:/T)?|WS(?:/T)?|YY(?:/T)?|NY(?:/T)?|LY(?:/T)?|JC(?:/T)?|QC(?:/T)?|SJ(?:/T)?|QB(?:/T)?|FZ(?:/T)?|HB(?:/Z)?|QJ)\s*[A-Z]?\s*\d{1,6}"
    r"|T/[A-Z]{2,10}\s*\d{1,5}"
    r"|Q/[A-Za-z0-9]+\s*\d{1,6}"
    r"|AASHTO\s+(?:LRFD(?:\s+Bridge)?|[A-Z]{1,4}\s*[-]?\s*\d+|\d+)"
    r"|ACI\s+\d{3,4}(?:\.\d+)?(?:R|M)?"
    r"|ASCE(?:/SEI)?\s+\d{1,4}"
    r"|ASTM\s+[A-Z]\s*\d{1,5}"
    r"|ISO(?:/IEC)?\s+\d{3,6}"
    r"|(?:BS\s+|DIN\s+|NF\s+)?EN\s+\d{3,5}(?:-\d+)*"
    r"|Eurocode\s*\d+(?:\s*[-–]\s*\d+)*"
    r"|fib\s+(?:Model\s+Code(?:\s+\d{4})?|Bulletin(?:\s+\d+)?)"
    r"|IEEE\s+Std\s*[A-Za-z0-9.-]+"
    r"|(?:IEC|JIS|CSA|AS/NZS|ANSI)\s+[A-Za-z0-9.-]+"
    r"|NIST\s+SP\s*\d+(?:-\d+)*"
    r"|RFC\s+\d{3,5}"
    r")",
    re.IGNORECASE,
)
_STANDARD_INDICATOR_RE = re.compile(
    r"(?:规范|规程|标准|指南|导则|地方标准|行业标准|国家军用标准|企业标准|检定规程|校准规范|技术规范|技术规程|"
    r"code|standard|specifications?|guidelines?|manual|eurocode|bulletin|出版社|标准出版社|中国标准出版社|"
    r"aashto|aci|asce|astm|iso|cen|fib|ieee|iec|jis|csa|ansi|nist|rfc|"
    r"住房和城乡建设部|交通运输部|水利部|铁道部|国家市场监督管理总局|国家标准化管理委员会|国家能源局|工业和信息化部|公安部|应急管理部|国家卫生健康委员会|农业农村部)",
    re.IGNORECASE,
)


def _is_standard_reference(ref) -> tuple[bool, str]:
    """Return ``(is_standard, matched_code_or_label)`` for engineering standards ``[S]``."""
    ref_type = str(getattr(ref, "ref_type", "") or "").strip().lower()
    std_num = str(getattr(ref, "standard_number", "") or "").strip()
    title = str(getattr(ref, "title", "") or "").strip()
    journal = str(getattr(ref, "journal", "") or "").strip()
    booktitle = str(getattr(ref, "booktitle", "") or "").strip()
    publisher = str(getattr(ref, "publisher", "") or "").strip()
    key = str(getattr(ref, "key", "") or "").strip()

    if ref_type == "standard" and (title or std_num):
        m = _STANDARD_CODE_RE.search(f"{std_num} {title}")
        return True, std_num or (m.group(0) if m else "@standard")
    if std_num:
        return True, std_num

    combined = " ".join(p for p in (title, journal, booktitle, publisher, key) if p)
    m = _STANDARD_CODE_RE.search(combined)
    if not m:
        return False, ""

    if ref_type in ("book", "misc", "manual", "techreport"):
        return True, m.group(0)
    if _STANDARD_INDICATOR_RE.search(f"{title} {journal} {booktitle} {publisher}"):
        return True, m.group(0)
    return False, ""


def _discover_source_store(
    bib_path: Path,
    sandbox: str | Path | None = None,
) -> Any | None:
    """Open an existing workspace ``.ra/sources.sqlite3`` without creating new files."""
    candidates: list[Path] = []
    if sandbox:
        candidates.append(Path(sandbox) / ".ra" / "sources.sqlite3")
    cur = bib_path.parent
    for _ in range(5):
        candidates.append(cur / ".ra" / "sources.sqlite3")
        if cur.parent == cur:
            break
        cur = cur.parent

    seen: set[Path] = set()
    for db_path in candidates:
        resolved = db_path.resolve()
        if resolved in seen:
            continue
        seen.add(resolved)
        if resolved.is_file():
            try:
                from ..context.sources import SourceStore
                return SourceStore(resolved)
            except Exception:
                return None
    return None


def _source_store_search_compat(source_store: Any, query: str, limit: int = 5) -> list[dict[str, Any]]:
    """Invoke ``source_store.search`` cleanly across real and mock stores."""
    if not query or source_store is None or not hasattr(source_store, "search"):
        return []
    try:
        return list(source_store.search(query, limit=limit, mode="keyword") or [])
    except TypeError:
        try:
            return list(source_store.search(query, limit=limit) or [])
        except Exception:
            return []
    except Exception:
        return []


def _standard_code_variants(ref) -> list[str]:
    """Return normalized spaced and compact standard code variants for *ref*."""
    raw_candidates: list[str] = []
    std_num = str(getattr(ref, "standard_number", "") or "").strip()
    if std_num:
        raw_candidates.append(std_num)
    _, std_label = _is_standard_reference(ref)
    if std_label and std_label != "@standard":
        raw_candidates.append(std_label)
    variants: list[str] = []
    seen: set[str] = set()
    for raw in raw_candidates:
        spaced = re.sub(r"\s+", " ", raw).strip().lower()
        compact = re.sub(r"[\s/_-]+", "", raw).lower()
        for v in (spaced, compact):
            if len(v) >= 4 and v not in seen:
                seen.add(v)
                variants.append(v)
    return variants


def _match_local_source_store(ref, source_store: Any) -> CitationResult | None:
    """Check whether *ref* matches an ingested paper/standard in *source_store*."""
    if source_store is None:
        return None
    title = str(getattr(ref, "title", "") or "").strip()
    doi = normalize_doi(getattr(ref, "doi", "") or "")
    authors = str(getattr(ref, "authors", "") or "").strip()
    year = _safe_int_year(getattr(ref, "year", 0))
    norm_title = _normalize(title)
    cjk_len = len("".join(_CJK_RUN_RE.findall(title)))
    min_substr_len = 4 if cjk_len >= 4 else 6
    std_variants = _standard_code_variants(ref)
    isbn_norm = normalize_isbn(getattr(ref, "isbn", "") or "")
    arxiv_id = _extract_arxiv_id(ref)

    matched_name = ""
    if hasattr(source_store, "list_sources"):
        try:
            sources = source_store.list_sources(limit=500) or []
        except Exception:
            sources = []
        for src in sources:
            if not isinstance(src, dict):
                continue
            name = str(src.get("name") or "").strip()
            if not name:
                continue
            if doi and doi.lower() in name.lower():
                matched_name = name
                break
            if isbn_norm and isbn_norm.lower() in re.sub(r"[\s_-]+", "", name).lower():
                matched_name = name
                break
            if arxiv_id and arxiv_id.lower() in name.lower():
                matched_name = name
                break
            if std_variants:
                name_spaced = re.sub(r"\s+", " ", name).lower()
                name_compact = re.sub(r"[\s/_-]+", "", name).lower()
                if any(v in name_spaced or v in name_compact for v in std_variants):
                    matched_name = name
                    break
            stem = Path(name).stem if Path(name).suffix.lower() in {".pdf", ".docx", ".doc", ".md", ".txt", ".bib"} else name
            norm_stem = _normalize(stem)
            if norm_title and norm_stem:
                if (len(norm_title) >= min_substr_len and (norm_title in norm_stem or (len(norm_stem) >= min_substr_len and norm_stem in norm_title))):
                    matched_name = name
                    break
                sim, _, conflict = _title_similarity(title, stem)
                if sim >= 0.80 and not conflict:
                    matched_name = name
                    break

    if not matched_name and doi:
        for hit in _source_store_search_compat(source_store, doi, limit=5):
            if not isinstance(hit, dict):
                continue
            snip = str(hit.get("snippet") or "")
            raw_anchor = hit.get("anchor")
            anchor: dict[str, Any] = raw_anchor if isinstance(raw_anchor, dict) else {}
            fname = str(anchor.get("file") or "")
            if doi.lower() in snip.lower() or doi.lower() in fname.lower():
                matched_name = fname or "workspace_source"
                break

    if not matched_name and isbn_norm:
        for hit in _source_store_search_compat(source_store, isbn_norm, limit=5):
            if not isinstance(hit, dict):
                continue
            snip = str(hit.get("snippet") or "")
            raw_anchor = hit.get("anchor")
            anchor = raw_anchor if isinstance(raw_anchor, dict) else {}
            fname = str(anchor.get("file") or "")
            hay_compact = re.sub(r"[\s_-]+", "", f"{snip} {fname}").lower()
            if isbn_norm.lower() in hay_compact:
                matched_name = fname or "workspace_source"
                break

    if not matched_name and arxiv_id:
        for hit in _source_store_search_compat(source_store, arxiv_id, limit=5):
            if not isinstance(hit, dict):
                continue
            snip = str(hit.get("snippet") or "")
            raw_anchor = hit.get("anchor")
            anchor = raw_anchor if isinstance(raw_anchor, dict) else {}
            fname = str(anchor.get("file") or "")
            if arxiv_id.lower() in snip.lower() or arxiv_id.lower() in fname.lower():
                matched_name = fname or "workspace_source"
                break

    if not matched_name and std_variants:
        for hit in _source_store_search_compat(source_store, std_variants[0], limit=5):
            if not isinstance(hit, dict):
                continue
            snip = str(hit.get("snippet") or "")
            raw_anchor = hit.get("anchor")
            anchor = raw_anchor if isinstance(raw_anchor, dict) else {}
            fname = str(anchor.get("file") or "")
            hay_spaced = re.sub(r"\s+", " ", f"{snip} {fname}").lower()
            hay_compact = re.sub(r"[\s/_-]+", "", f"{snip} {fname}").lower()
            if any(v in hay_spaced or v in hay_compact for v in std_variants):
                matched_name = fname or "workspace_source"
                break

    if not matched_name and title and len(norm_title) >= min_substr_len:
        title_tokens = _tokenize_for_jaccard(title)
        for hit in _source_store_search_compat(source_store, title, limit=8):
            if not isinstance(hit, dict):
                continue
            snip = str(hit.get("snippet") or "")
            raw_anchor = hit.get("anchor")
            anchor = raw_anchor if isinstance(raw_anchor, dict) else {}
            fname = str(anchor.get("file") or "")
            norm_snip = _normalize(snip)
            stem = Path(fname).stem if fname else ""
            norm_stem = _normalize(stem)
            if norm_title in norm_snip or (
                norm_stem and len(norm_stem) >= min_substr_len and (norm_title in norm_stem or norm_stem in norm_title)
            ):
                matched_name = fname or "workspace_source"
                break
            if len(title_tokens) >= 2:
                snip_tokens = _tokenize_for_jaccard(f"{snip} {stem}")
                if len(title_tokens & snip_tokens) / len(title_tokens) >= 0.80:
                    matched_name = fname or "workspace_source"
                    break

    if not matched_name:
        return None

    return CitationResult(
        key=getattr(ref, "key", ""),
        title=title,
        doi=doi,
        year=year,
        authors=authors,
        status="verified_local_source",
        confidence=0.92,
        matched_title=title or matched_name,
        matched_doi=doi or None,
        source="local_source_store",
        note=f"Verified against workspace SourceStore: {matched_name}",
    )


def _merge_doi_404(
    result: CitationResult, doi_404: CitationResult | None
) -> CitationResult:
    """Keep a title-level match but downgrade it when the BibTeX DOI is dead.

    A 404 on the DOI is strong evidence the DOI field is wrong, but not that
    the paper is fabricated: publishers and Google Scholar export DOI URLs
    that older code paths quoted verbatim.  The title layers can still prove
    the paper exists, so surface both facts instead of discarding the match.
    """
    if doi_404 is None:
        return result
    note = f"BibTeX DOI {doi_404.doi or '(empty)'} not found on Crossref (HTTP 404)"
    result.note = f"{result.note or ''}; {note} -- title match found, fix the DOI"
    if result.status == "verified":
        result.status = "uncertain"
        result.confidence = min(result.confidence, 0.79)
    return result


def _is_cjk_no_doi_reference(ref) -> tuple[bool, str]:
    """Return ``(is_cjk_no_doi, reason)`` for valid-looking Chinese references without a DOI."""
    doi = normalize_doi(getattr(ref, "doi", "") or "")
    if doi:
        return False, ""
    title = str(getattr(ref, "title", "") or "").strip()
    cjk_chars = "".join(_CJK_RUN_RE.findall(title))
    if len(cjk_chars) < 4:
        return False, ""
    year = _safe_int_year(getattr(ref, "year", 0))
    if not (1900 <= year <= 2100):
        return False, ""
    venue = str(
        getattr(ref, "journal", "")
        or getattr(ref, "booktitle", "")
        or getattr(ref, "publisher", "")
        or getattr(ref, "school", "")
        or getattr(ref, "institution", "")
        or getattr(ref, "url", "")
        or ""
    ).strip()
    if not venue:
        return False, ""
    ref_type = str(getattr(ref, "ref_type", "") or "").strip().lower()
    authors = str(getattr(ref, "authors", "") or "").strip()
    author_tokens = _parse_expected_author_tokens(authors) if authors else []
    if not author_tokens and ref_type not in {"book", "techreport", "report", "standard"}:
        return False, ""
    return True, "cjk_no_doi"


_NON_DOI_EXCLUDED_TYPES: frozenset[str] = frozenset({
    "article", "inproceedings", "conference", "proceedings",
})
_PLACEHOLDER_TITLES: frozenset[str] = frozenset({
    "untitled", "tbd", "todo", "n/a", "none", "placeholder",
    "test", "sample", "unknown", "draft", "title", "paper",
})
_TECHREPORT_NUM_RE = re.compile(r"[A-Za-z]{2,}[- /.]?\d+|\d{2,}[-/]\d+")
_PATENT_CODE_RE = re.compile(
    r"\b(?:US|EP|WO|CN|JP|KR|DE|GB|FR|CA|AU)\s*[-]?\s*\d{4,12}\s*[A-Z]\d?\b"
)
_HTTP_URL_EXTRACT_RE = re.compile(r"""https?://[^\s\}\]"'<>]+""", re.IGNORECASE)
_PLACEHOLDER_HOSTS: frozenset[str] = frozenset({
    "localhost", "127.0.0.1", "0.0.0.0",
    "example.com", "example.org", "example.net",
    "doi.org", "dx.doi.org",
})
_TRUSTED_CARRIER_HOSTS: frozenset[str] = frozenset({
    "github.com", "gitlab.com", "bitbucket.org",
    "zenodo.org", "figshare.com", "osf.io",
    "huggingface.co", "pypi.org", "npmjs.com",
    "cran.r-project.org", "arxiv.org",
})


def _extract_valid_carrier_host(url_raw: str, howpublished_raw: str) -> str:
    """Return normalized host when *url_raw* or *howpublished_raw* holds a real ``https?://`` URL."""
    for candidate in (url_raw, howpublished_raw):
        if not candidate:
            continue
        m = _HTTP_URL_EXTRACT_RE.search(candidate)
        if not m:
            continue
        try:
            parsed = urllib.parse.urlparse(m.group(0))
            if parsed.scheme.lower() not in {"http", "https"}:
                continue
            host = (parsed.hostname or "").lower()
        except ValueError:
            continue
        if (
            not host
            or "." not in host
            or host in _PLACEHOLDER_HOSTS
            or host.endswith((".local", ".internal", ".example", ".localhost"))
        ):
            continue
        return host
    return ""


def _is_known_carrier_host(host: str) -> bool:
    return (
        host in _TRUSTED_CARRIER_HOSTS
        or host.endswith((".gov", ".edu", ".org", ".ac.uk", ".edu.cn", ".gov.cn", ".org.cn"))
        or ".gov." in host
        or ".edu." in host
        or ".ac." in host
    )


def _is_non_doi_carrier_reference(ref) -> tuple[bool, str]:
    """Return ``(True, carrier_kind)`` for strict non-DOI English/international carriers."""
    if normalize_doi(getattr(ref, "doi", "") or ""):
        return False, ""
    title = str(getattr(ref, "title", "") or "").strip()
    if len(re.sub(r"\s+", "", title)) < 6 or title.lower() in _PLACEHOLDER_TITLES:
        return False, ""
    year = _safe_int_year(getattr(ref, "year", 0))
    if not (1900 <= year <= 2100):
        return False, ""
    ref_type = str(getattr(ref, "ref_type", "") or "").strip().lower()
    if ref_type in _NON_DOI_EXCLUDED_TYPES:
        return False, ""

    publisher = str(getattr(ref, "publisher", "") or "").strip()
    school = str(getattr(ref, "school", "") or getattr(ref, "institution", "") or "").strip()
    authors = str(getattr(ref, "authors", "") or "").strip()
    issue = str(getattr(ref, "issue", "") or "").strip()
    std_num = str(getattr(ref, "standard_number", "") or "").strip()
    url = str(getattr(ref, "url", "") or "").strip()
    howpublished = str(getattr(ref, "howpublished", "") or "").strip()
    isbn = str(getattr(ref, "isbn", "") or "").strip()

    # 1. Book with valid ISBN checksum and publisher
    if ref_type in {"book", "inbook", "incollection"}:
        if normalize_isbn(isbn) and publisher:
            return True, "book"
        return False, ""

    # 2. Thesis with school and parsed authors
    if ref_type in {"phdthesis", "mastersthesis", "thesis"}:
        if school and _parse_expected_author_tokens(authors):
            return True, "thesis"
        return False, ""

    # 3. Tech report / manual with institution/publisher and report number or valid URL
    if ref_type in {"techreport", "report", "manual"}:
        if (school or publisher) and (
            _TECHREPORT_NUM_RE.search(issue)
            or _TECHREPORT_NUM_RE.search(std_num)
            or bool(_extract_valid_carrier_host(url, howpublished))
        ):
            return True, "techreport"
        return False, ""

    # 4. Patent (or misc with strict patent code)
    if ref_type == "patent" or ref_type == "misc":
        if any(_PATENT_CODE_RE.search(field_val) for field_val in (issue, std_num, title) if field_val):
            return True, "patent"
        if ref_type == "patent":
            return False, ""

    # 5. Software / online / webpage / misc with valid non-placeholder URL + attribution
    if ref_type in {"software", "online", "webpage", "misc"}:
        host = _extract_valid_carrier_host(url, howpublished)
        if host and (authors or publisher or _is_known_carrier_host(host)):
            return True, "software_or_online"

    return False, ""


async def _verify_one(
    ref,
    client: httpx.AsyncClient,
    ss_api_key: str,
    openalex_email: str,
    elsevier_api_key: str = "",
    *,
    source_store: Any | None = None,
) -> CitationResult:
    """Multi-tier verification for a single BibTeX reference."""
    base = CitationResult(
        key=ref.key,
        title=ref.title or "",
        doi=normalize_doi(getattr(ref, "doi", "") or ""),
        year=ref.year or 0,
        authors=ref.authors or "",
    )
    resolved_elsevier_key = (
        elsevier_api_key or os.getenv("ELSEVIER_API_KEY", "")
    ).strip()
    expected_authors_arg: str | None = base.authors.strip() or None

    venue_str = str(getattr(ref, "journal", "") or getattr(ref, "booktitle", "") or "")
    vol_str = str(getattr(ref, "volume", "") or "")
    issue_str = str(getattr(ref, "issue", "") or "")
    pages_str = str(getattr(ref, "pages", "") or "")
    url_str = str(getattr(ref, "url", "") or "")

    is_standard, std_label = _is_standard_reference(ref)
    if is_standard and not base.doi:
        if source_store is not None:
            local_res = _match_local_source_store(ref, source_store)
            if local_res is not None:
                return local_res
        return CitationResult(
            key=base.key,
            title=base.title,
            doi=base.doi,
            year=base.year,
            authors=base.authors,
            status="uncertain",
            confidence=0.60,
            matched_title=base.title or std_label,
            source="standard_pattern_unverified",
            note=(
                f"Matches engineering standard naming pattern ({std_label}); "
                "no local whitelist or online registry confirmed"
            ),
        )

    async def _attach_preprint_upgrade(res: CitationResult) -> CitationResult:
        if (
            res.status in ("verified", "uncertain")
            and not res.published_version_doi
            and _is_preprint_ref(base.doi or res.matched_doi or "", venue_str, url_str)
        ):
            pub_doi, upgrade_note = await _check_preprint_upgrade_openalex(
                res.title or res.matched_title or "",
                base.doi or res.matched_doi or "",
                openalex_email,
                client,
            )
            if pub_doi:
                res.published_version_doi = pub_doi
                res.preprint_upgrade_note = upgrade_note
        return res

    attempt_log: list[tuple[str, str]] = []

    # A 404 on the DOI must not short-circuit DataCite or the title tiers:
    # preprints/Zenodo DOIs live in DataCite, and stale DOIs may still resolve by title.
    doi_404: CitationResult | None = None
    if base.doi:
        result = await _crossref_doi(
            base.doi,
            base.title,
            client,
            expected_authors=expected_authors_arg,
            expected_year=base.year,
            expected_venue=venue_str,
            expected_volume=vol_str,
            expected_issue=issue_str,
            expected_pages=pages_str,
            attempt_log=attempt_log,
        )
        if result and not _is_doi_404(result):
            result.key, result.year, result.authors = base.key, base.year, base.authors
            return await _attach_preprint_upgrade(result)

        dc_result = await _datacite_doi(
            base.doi,
            base.title,
            client,
            expected_authors=expected_authors_arg,
            expected_year=base.year,
            expected_venue=venue_str,
            expected_volume=vol_str,
            expected_issue=issue_str,
            expected_pages=pages_str,
            attempt_log=attempt_log,
        )
        if dc_result and not _is_doi_404(dc_result):
            dc_result.key, dc_result.year, dc_result.authors = base.key, base.year, base.authors
            return await _attach_preprint_upgrade(dc_result)

        if _is_doi_404(result):
            assert result is not None
            if _is_doi_404(dc_result):
                result.note = "DOI not found on Crossref or DataCite (HTTP 404) -- likely fabricated"
            result.key, result.year, result.authors = base.key, base.year, base.authors
            doi_404 = result
        elif _is_doi_404(dc_result):
            assert dc_result is not None
            dc_result.key, dc_result.year, dc_result.authors = base.key, base.year, base.authors
            doi_404 = dc_result

    if is_standard:
        if doi_404 is not None:
            return doi_404
        if source_store is not None:
            local_res = _match_local_source_store(ref, source_store)
            if local_res is not None:
                return local_res
        return CitationResult(
            key=base.key,
            title=base.title,
            doi=base.doi,
            year=base.year,
            authors=base.authors,
            status="uncertain",
            confidence=0.60,
            matched_title=base.title or std_label,
            source="standard_pattern_unverified",
            note=(
                f"Matches engineering standard naming pattern ({std_label}); "
                "no local whitelist or online registry confirmed"
            ),
        )

    if not base.doi and source_store is not None:
        local_res = _match_local_source_store(ref, source_store)
        if local_res is not None:
            return local_res

    if not base.doi:
        arxiv_id = _extract_arxiv_id(ref)
        if arxiv_id:
            dc_arxiv = await _datacite_doi(
                f"10.48550/arXiv.{arxiv_id}",
                base.title,
                client,
                expected_authors=expected_authors_arg,
                expected_year=base.year,
                expected_venue=venue_str,
                expected_volume=vol_str,
                expected_issue=issue_str,
                expected_pages=pages_str,
                attempt_log=attempt_log,
            )
            if dc_arxiv and not _is_doi_404(dc_arxiv):
                dc_arxiv.key, dc_arxiv.year, dc_arxiv.authors = (
                    base.key, base.year, base.authors,
                )
                dc_arxiv.doi = base.doi
                return await _attach_preprint_upgrade(dc_arxiv)

        isbn_norm = normalize_isbn(getattr(ref, "isbn", "") or "")
        if isbn_norm:
            ol_res = await _openlibrary_isbn(
                isbn_norm,
                base.title,
                client,
                expected_authors=expected_authors_arg,
                expected_year=base.year,
                expected_venue=str(getattr(ref, "publisher", "") or venue_str),
                attempt_log=attempt_log,
            )
            if ol_res is not None:
                ol_res.key, ol_res.year, ol_res.authors = (
                    base.key, base.year, base.authors,
                )
                return ol_res

    best_conflict_result: CitationResult | None = None
    if base.title:
        tiers = [
            lambda: _crossref_title(
                base.title,
                expected_authors_arg,
                client,
                expected_year=base.year,
                expected_venue=venue_str,
                expected_volume=vol_str,
                expected_issue=issue_str,
                expected_pages=pages_str,
                attempt_log=attempt_log,
            ),
        ]
        # Without a Semantic Scholar API key, prefer OpenAlex (10 req/s Polite
        # Pool) before touching the congested anonymous Semantic Scholar pool.
        if ss_api_key.strip():
            tiers.extend([
                lambda: _semantic_scholar_title(
                    base.title,
                    ss_api_key,
                    client,
                    expected_authors=expected_authors_arg,
                    expected_year=base.year,
                    expected_venue=venue_str,
                    expected_volume=vol_str,
                    expected_issue=issue_str,
                    expected_pages=pages_str,
                    attempt_log=attempt_log,
                ),
                lambda: _openalex_title(
                    base.title,
                    openalex_email,
                    client,
                    expected_authors=expected_authors_arg,
                    expected_year=base.year,
                    expected_venue=venue_str,
                    expected_volume=vol_str,
                    expected_issue=issue_str,
                    expected_pages=pages_str,
                    attempt_log=attempt_log,
                ),
            ])
        else:
            tiers.extend([
                lambda: _openalex_title(
                    base.title,
                    openalex_email,
                    client,
                    expected_authors=expected_authors_arg,
                    expected_year=base.year,
                    expected_venue=venue_str,
                    expected_volume=vol_str,
                    expected_issue=issue_str,
                    expected_pages=pages_str,
                    attempt_log=attempt_log,
                ),
                lambda: _semantic_scholar_title(
                    base.title,
                    ss_api_key,
                    client,
                    expected_authors=expected_authors_arg,
                    expected_year=base.year,
                    expected_venue=venue_str,
                    expected_volume=vol_str,
                    expected_issue=issue_str,
                    expected_pages=pages_str,
                    attempt_log=attempt_log,
                ),
            ])
        if resolved_elsevier_key:
            tiers.append(
                lambda: _elsevier_title(
                    base.title,
                    resolved_elsevier_key,
                    client,
                    expected_authors=expected_authors_arg,
                    expected_year=base.year,
                    expected_venue=venue_str,
                    expected_volume=vol_str,
                    expected_issue=issue_str,
                    expected_pages=pages_str,
                    attempt_log=attempt_log,
                )
            )
        for run_tier in tiers:
            result = await run_tier()
            if not result:
                continue
            if result.confidence >= _UNCERTAIN_THRESHOLD:
                result.key, result.year, result.authors = base.key, base.year, base.authors
                return await _attach_preprint_upgrade(_merge_doi_404(result, doi_404))
            if (
                result.status == "unverified"
                and "author mismatch" in (result.note or "")
                and "year mismatch" in (result.note or "")
            ):
                if best_conflict_result is None or result.confidence > best_conflict_result.confidence:
                    best_conflict_result = result

    if best_conflict_result is not None:
        best_conflict_result.key, best_conflict_result.year, best_conflict_result.authors = (
            base.key, base.year, base.authors
        )
        return _merge_doi_404(best_conflict_result, doi_404)

    if source_store is not None:
        local_res = _match_local_source_store(ref, source_store)
        if local_res is not None:
            return local_res

    if doi_404 is not None:
        return doi_404

    if attempt_log and all(outcome == "error" for _, outcome in attempt_log):
        failed_sources = ", ".join(dict.fromkeys(src for src, _ in attempt_log))
        base.status = "network_error"
        base.network_error = True
        base.confidence = 0.0
        base.note = (
            "Verification temporarily unavailable: all external sources failed "
            f"or timed out ({failed_sources})"
        )
        return base

    is_cjk_no_doi, _ = _is_cjk_no_doi_reference(ref)
    if is_cjk_no_doi:
        return CitationResult(
            key=base.key,
            title=base.title,
            doi=base.doi,
            year=base.year,
            authors=base.authors,
            status="uncertain",
            confidence=0.58,
            source="cjk_no_doi_unindexed",
            note=(
                "Chinese reference without DOI not indexed in Crossref/OpenAlex/S2 "
                "(common for CNKI/Wanfang/domestic journals & theses); "
                "verify via workspace SourceStore or manual check"
            ),
        )

    is_non_doi_carrier, carrier_kind = _is_non_doi_carrier_reference(ref)
    if is_non_doi_carrier:
        return CitationResult(
            key=base.key,
            title=base.title,
            doi=base.doi,
            year=base.year,
            authors=base.authors,
            status="uncertain",
            confidence=0.58,
            source="non_doi_carrier_unindexed",
            note=(
                f"Non-DOI publication carrier ({carrier_kind}) not indexed in "
                "Crossref/OpenAlex/S2; verify via workspace SourceStore or manual check"
            ),
        )

    base.status = "unverified"
    base.note = (
        "Not found on Crossref, OpenAlex, Semantic Scholar, or Elsevier Scopus"
        if resolved_elsevier_key
        else "Not found on Crossref, Semantic Scholar, or OpenAlex"
    )
    return base


async def _verify_batch(
    refs: list,
    ss_api_key: str,
    openalex_email: str,
    elsevier_api_key: str = "",
    *,
    source_store: Any | None = None,
) -> list:
    """Verify all refs with bounded concurrency and polite rate limiting."""
    semaphore = _shared_semaphore()

    async def _limited(ref, idx: int) -> CitationResult:
        async with semaphore:
            # The old idx*delay slept for progressively longer while holding a
            # semaphore slot (citation 30 waited >10s).  A fixed polite gap
            # bounds load without turning the batch into a staircase.
            if idx:
                await asyncio.sleep(_REQUEST_DELAY)
            if source_store is not None:
                return await _verify_one(
                    ref,
                    client,
                    ss_api_key,
                    openalex_email,
                    elsevier_api_key=elsevier_api_key,
                    source_store=source_store,
                )
            return await _verify_one(
                ref,
                client,
                ss_api_key,
                openalex_email,
                elsevier_api_key=elsevier_api_key,
            )

    # Reuse the per-event-loop pool so a multi-agent paper run does not create
    # a fresh TCP/TLS connection for every citation batch.
    client = _shared_client()
    tasks = [_limited(ref, i) for i, ref in enumerate(refs)]
    raw = await asyncio.gather(*tasks, return_exceptions=True)

    results: list = []
    for ref, outcome in zip(refs, raw, strict=False):
        if isinstance(outcome, asyncio.CancelledError):
            raise outcome
        if isinstance(outcome, Exception):
            results.append(CitationResult(
                key=ref.key, title=ref.title or "",
                doi=normalize_doi(getattr(ref, "doi", "") or ""),
                year=ref.year or 0, authors=ref.authors or "",
                status="unverified", confidence=0.0,
                note=f"Verification error: {outcome}",
            ))
        elif isinstance(outcome, BaseException):
            raise outcome
        else:
            results.append(outcome)
    return results


# ---------------------------------------------------------------------------
# Report formatting
# ---------------------------------------------------------------------------

def _md_table_cell(value: Any) -> str:
    """Render *value* safely inside a Markdown table cell."""
    text = str(value if value is not None else "")
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def _format_report(
    report: VerificationReport,
    gate_summary: dict[str, Any] | None = None,
) -> str:
    """Render a Markdown verification report.

    ``gate_summary`` is the optional ``CitationGate`` details dict; when given,
    the raw verification rate, the exemption-adjusted pass rate and the list of
    exempted entries are included as well.
    """
    summary = gate_summary or {}
    raw_rate = summary.get("verification_rate")
    if not isinstance(raw_rate, (int, float)):
        raw_rate = report.verification_rate
    adjusted_rate = summary.get("exemption_adjusted_rate")
    exempted_entries = summary.get("exempted_entries") or []

    lines = [
        "# Citation Verification Report", "",
        f"**BibTeX file:** `{report.bib_path}`", "",
        "## Summary", "",
        "| Metric | Value |",
        "|--------|-------|",
        f"| Total citations | **{report.total}** |",
        f"| Verified (high confidence) | **{report.verified}** |",
        f"| Uncertain (partial match) | **{report.uncertain}** |",
        f"| Unverified (not found) | **{report.unverified}** |",
        f"| Network error (unavailable) | **{getattr(report, 'network_errors', 0)}** |",
        f"| Retracted | **{report.retracted}** |",
        f"| Preprint upgrades available | **{len(report.preprint_upgrades)}** |",
        f"| Verification rate (verified / total) | **{float(raw_rate):.0%}** |",
        f"| Pass rate (verified + uncertain; not a verification rate) | **{report.pass_rate_including_uncertain:.0%}** |",
    ]
    if isinstance(adjusted_rate, (int, float)):
        lines.append(
            f"| Exemption-adjusted pass rate | **{float(adjusted_rate):.0%}** |"
        )
    if summary:
        lines.append(
            f"| Exempted entries (not independently verified) | **{len(exempted_entries)}** |"
        )
    lines.append("")
    if report.retracted > 0:
        keys_str = ", ".join(f"`{k}`" for k in report.retracted_keys)
        lines += [
            "> [!CAUTION]",
            f"> **{report.retracted} citation(s) have been RETRACTED** ({keys_str}).",
            "> Retracted papers must be removed or replaced before submission.",
            "",
        ]
    if report.preprint_upgrades:
        lines += [
            "> [!TIP]",
            f"> **{len(report.preprint_upgrades)} preprint citation(s) have published versions available.**",
            "> Consider updating them to the peer-reviewed DOI.",
            "",
        ]
    if report.unverified > 0:
        lines += [
            "> [!CAUTION]",
            f"> **{report.unverified} citation(s) could not be verified.**",
            "> These must be manually checked -- they may be fabricated.",
            "",
        ]
    if getattr(report, "network_errors", 0) > 0:
        lines += [
            "> [!WARNING]",
            f"> **{report.network_errors} citation(s) could not be checked due to network/API unavailability.**",
            "> Retry verification when external academic APIs are reachable.",
            "",
        ]
    if report.unverified == 0 and getattr(report, "network_errors", 0) == 0:
        if report.uncertain > 0:
            lines += [
                "> [!WARNING]",
                f"> **{report.uncertain} citation(s) are uncertain** (partial title match).",
                "> Please review and confirm they are correct.",
                "",
            ]
        else:
            lines += ["> [!NOTE]", "> All citations verified successfully.", ""]

    if exempted_entries:
        lines += [
            "## Exempted Entries (Not Independently Verified)", "",
            "> The following entries were exempted from the verification-rate "
            "denominator (Chinese / standard-pattern / non-DOI carrier entries). "
            "They are NOT independently verified.",
            "",
            "| Bib Key | Year | Authors | Source | Title |",
            "|---------|------|---------|--------|-------|",
        ]
        for entry in exempted_entries:
            key = str(entry.get("key", "") or "")
            lines.append(
                "| `{}` | {} | {} | {} | {} |".format(
                    _md_table_cell(key),
                    _md_table_cell(entry.get("year", "")),
                    _md_table_cell(entry.get("authors", "")),
                    _md_table_cell(entry.get("source", "")),
                    _md_table_cell(entry.get("title", "")),
                )
            )
        lines.append("")

    lines += ["## Detailed Results", ""]
    status_tag_map = {
        "verified": "VERIFIED",
        "verified_standard": "VERIFIED (STANDARD)",
        "verified_local_source": "VERIFIED (LOCAL)",
        "uncertain": "UNCERTAIN",
        "unverified": "UNVERIFIED",
        "network_error": "NETWORK_ERROR",
    }
    for r in report.results:
        tag = status_tag_map.get(r.status, "UNKNOWN")
        retracted_tag = " [RETRACTED]" if getattr(r, "retracted", False) else ""
        lines.append(f"### [{tag}]{retracted_tag} `{r.key}`")
        lines.append(f"- **Title**: {r.title or '(missing)'}")
        if r.doi:
            lines.append(f"- **DOI**: `{r.doi}`")
        if r.year:
            lines.append(f"- **Year**: {r.year}")
        if r.authors:
            lines.append(f"- **Authors**: {r.authors[:120]}")
        if r.matched_title and r.matched_title != r.title:
            lines.append(f"- **Matched as**: {r.matched_title}")
        if r.matched_doi and not r.doi:
            lines.append(f"- **Found DOI**: `{r.matched_doi}`")
        if getattr(r, "published_version_doi", None):
            lines.append(f"- **Published version DOI**: `{r.published_version_doi}`")
        if getattr(r, "preprint_upgrade_note", ""):
            lines.append(f"- **Preprint upgrade**: {r.preprint_upgrade_note}")
        lines.append(f"- **Confidence**: {r.confidence:.0%}")
        lines.append(f"- **Source**: {r.source or 'none'}")
        lines.append(f"- **Note**: {r.note}")
        lines.append("")

    if report.unverified > 0:
        lines += [
            "## Unverified Citations -- Action Required", "",
            "The following citations must be resolved before paper submission:", "",
        ]
        for r in report.results:
            if r.status == "unverified":
                t = r.title[:80] + "..." if len(r.title) > 80 else r.title
                lines.append(f"- `{r.key}` -- {t}")
        lines += [
            "",
            "**Suggested actions:**",
            "1. Search the title on Google Scholar / Semantic Scholar",
            "2. If the paper exists, add its correct DOI to references.bib",
            "3. If the paper does not exist, replace with a real verified citation",
            "4. Re-run verify_citations after corrections",
        ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Public tool function
# ---------------------------------------------------------------------------

def _cache_key(ref) -> str:
    doi = normalize_doi(getattr(ref, "doi", "") or "").lower()
    title = _normalize(ref.title or "")
    year = _safe_int_year(getattr(ref, "year", 0))
    authors = _normalize(str(getattr(ref, "authors", "") or ""))
    isbn = normalize_isbn(getattr(ref, "isbn", "") or "")
    eprint = _extract_arxiv_id(ref) or _normalize(str(getattr(ref, "eprint", "") or ""))
    base = f"doi:{doi}|title:{title}" if doi else f"title:{title}"
    return f"{base}|year:{year}|authors:{authors}|isbn:{isbn}|eprint:{eprint}"


def _default_cache_path(bib_path: Path) -> Path:
    # Standard pipeline layout is <run>/references/references.bib.
    run_root = bib_path.parent.parent if bib_path.parent.name == "references" else bib_path.parent
    return run_root / ".ra" / "citation_cache.json"


def _cache_entry_fresh(cached: object, now: float) -> bool:
    """True when *cached* is a dict with a parseable, unexpired ``cached_at``.

    Corrupted cache entries (hand-edited JSON, older schema) must never
    raise: ``float(None)`` / ``float("x")`` used to escape the surrounding
    ``try`` and abort the whole verification run (P2).
    """
    if not isinstance(cached, dict):
        return False
    if cached.get("schema_version") != _CACHE_SCHEMA_VERSION:
        return False
    try:
        cached_at = float(cached.get("cached_at", 0))
    except (TypeError, ValueError):
        return False
    result = cached.get("result")
    ttl = (
        _UNCERTAIN_CACHE_TTL_SECONDS
        if isinstance(result, dict) and result.get("status") == "uncertain"
        else _CACHE_TTL_SECONDS
    )
    return now - cached_at <= ttl


def _load_cache(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_cache(path: Path, cache: dict) -> None:
    from ..core import atomic_write_text
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(cache, ensure_ascii=False, indent=2))


def _update_cache_entries(path: Path, updates: dict[str, dict]) -> None:
    """Thread-safe atomic read-modify-write for citation verification cache."""
    if not updates:
        return
    with _CACHE_LOCK:
        cache = _load_cache(path)
        cache.update(updates)
        _save_cache(path, cache)


_UNCACHED_SOURCES: frozenset[str] = frozenset({
    "standard_pattern_unverified",
    "cjk_no_doi_unindexed",
    "non_doi_carrier_unindexed",
})


async def verify_bibtex_file(
    bib_file,
    *,
    cache_path: str | Path | None = None,
    source_store: Any | None = None,
    sandbox: str | Path | None = None,
) -> VerificationReport:
    """Programmatic citation verification for one .bib file.

    Parses *bib_file*, checks every entry against Crossref / DataCite /
    Semantic Scholar / OpenAlex / standard & local SourceStore whitelists,
    and returns a populated :class:`VerificationReport`.
    This is the entry point used by quality gates; ``verify_citations`` is
    the tool-facing wrapper around it.

    Raises:
        FileNotFoundError: bib file missing.
        ValueError: wrong suffix, unparsable content, or no entries.
    """
    bib_path = Path(bib_file)
    if not bib_path.exists():
        raise FileNotFoundError(f"BibTeX file not found: {bib_file}")
    if bib_path.suffix.lower() != ".bib":
        raise ValueError(f"Expected a .bib file, got: {bib_file}")

    try:
        refs = parse_bibtex(str(bib_path))
    except Exception as e:
        raise ValueError(f"Error parsing {bib_file}: {e}") from e
    if not refs:
        raise ValueError(f"No citations found in {bib_file}.")

    resolved_store = source_store if source_store is not None else _discover_source_store(bib_path, sandbox=sandbox)
    ss_api_key = os.getenv("SEMANTIC_SCHOLAR_API_KEY", "").strip()
    openalex_email = os.getenv("OPENALEX_EMAIL", "").strip()
    elsevier_api_key = os.getenv("ELSEVIER_API_KEY", "").strip()
    resolved_cache_path = Path(cache_path) if cache_path else _default_cache_path(bib_path)
    with _CACHE_LOCK:
        cache = _load_cache(resolved_cache_path)
    now = time.time()
    # Index-keyed (not key-keyed): two BibTeX entries may legitimately share a
    # citation key after a merge/copy-paste; a dict keyed by ref.key silently
    # collapsed them and dropped one from the report (P2).
    results: list[CitationResult | None] = [None] * len(refs)
    missing: list[tuple[int, Reference]] = []
    for idx, ref in enumerate(refs):
        cached = cache.get(_cache_key(ref))
        if isinstance(cached, dict) and _cache_entry_fresh(cached, now):
            try:
                result_data = dict(cached.get("result") or {})
                if (
                    result_data.get("status") in ("unverified", "network_error")
                    or result_data.get("source") in _UNCACHED_SOURCES
                    or (
                        result_data.get("status") == "verified_standard"
                        and result_data.get("source") == "standard_whitelist"
                    )
                ):
                    missing.append((idx, ref))
                    continue
                result_data.update({
                    "key": ref.key, "title": ref.title or "",
                    "doi": normalize_doi(getattr(ref, "doi", "") or ""),
                    "year": ref.year or 0, "authors": ref.authors or "",
                })
                results[idx] = CitationResult(**result_data)
                continue
            except (TypeError, ValueError):
                pass  # 合理降级：缓存条目损坏则放弃命中，走下方重新在线验证
        missing.append((idx, ref))

    fresh = (
        await _verify_batch(
            [ref for _, ref in missing],
            ss_api_key,
            openalex_email,
            elsevier_api_key=elsevier_api_key,
            source_store=resolved_store,
        )
        if missing else []
    )
    cache_updates: dict[str, dict] = {}
    for (idx, ref), result in zip(missing, fresh, strict=False):
        results[idx] = result
        # Do not persist negative (unverified), network_error, or unverified
        # standard-pattern hits so transient failures or newly ingested standards
        # are never stale-cached.
        if (
            result.status not in ("unverified", "network_error")
            and result.source not in _UNCACHED_SOURCES
        ):
            cache_updates[_cache_key(ref)] = {
                "schema_version": _CACHE_SCHEMA_VERSION,
                "cached_at": now,
                "result": asdict(result),
            }
    if cache_updates:
        try:
            _update_cache_entries(resolved_cache_path, cache_updates)
        except OSError:
            pass  # 尽力而为：验证缓存写失败只影响下次命中，不影响本次结果
    ordered = [
        r if r is not None else CitationResult(
            key=ref.key, title=ref.title or "",
            doi=normalize_doi(getattr(ref, "doi", "") or ""),
            year=ref.year or 0, authors=ref.authors or "",
            note="verification result missing",
        )
        for ref, r in zip(refs, results, strict=True)
    ]

    report = VerificationReport(bib_path=str(bib_path), total=len(refs))
    for r in ordered:
        report.results.append(r)
        if getattr(r, "retracted", False):
            report.retracted += 1
        if r.status in _VERIFIED_STATUSES:
            report.verified += 1
        elif r.status == "uncertain":
            report.uncertain += 1
        elif r.status == "network_error" or getattr(r, "network_error", False):
            report.network_errors += 1
        else:
            report.unverified += 1
    return report


async def verify_citations(
    bib_file: str,
    output_file: str | None = None,
    sandbox: str | None = None,
) -> str:
    """Verify all BibTeX citations against Crossref, Semantic Scholar, and OpenAlex.

    Args:
        bib_file:    Absolute path to the .bib file to verify.
        output_file: Optional path to save the Markdown report.
        sandbox:     Working-directory sandbox path (injected by ToolRegistry).

    Returns:
        A concise summary string, with the full Markdown report appended
        when *output_file* is not specified.
    """
    from .permissions import reject_sensitive_credential_path

    if output_file:
        if denied := reject_sensitive_credential_path(output_file):
            return denied

    bib_path = Path(bib_file)
    out_path = Path(output_file) if output_file else None
    if sandbox:
        sandbox_path = Path(sandbox)
        try:
            bib_path = safe_resolve(
                bib_path if bib_path.is_absolute() else sandbox_path / bib_path,
                sandbox_path,
            )
        except ValueError as e:
            return f"Error: {e}"
        if out_path is not None:
            try:
                out_path = safe_resolve(
                    out_path if out_path.is_absolute() else sandbox_path / out_path,
                    sandbox_path,
                )
            except ValueError as e:
                return f"Error: output_file path escapes sandbox: {e}"
    if out_path is not None:
        if denied := reject_sensitive_credential_path(out_path):
            return denied

    try:
        report = await verify_bibtex_file(bib_path)
    except FileNotFoundError as e:
        return f"Error: {e}"
    except ValueError as e:
        return f"Error: {e}"

    report_md = _format_report(report)

    saved_to = ""
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report_md, encoding="utf-8")
        saved_to = str(out_path)

    net_err_count = getattr(report, "network_errors", 0)
    summary_lines = [
        f"Citation Verification Complete: {bib_path.name}",
        f"  Total: {report.total} | Verified: {report.verified} | "
        f"Uncertain: {report.uncertain} | Unverified: {report.unverified}"
        + (f" | Network errors: {net_err_count}" if net_err_count else ""),
        f"  Verification rate (verified / total): {report.verification_rate:.0%} | "
        f"Pass rate including uncertain (not a verification rate): "
        f"{report.pass_rate_including_uncertain:.0%}",
    ]
    if report.unverified > 0:
        summary_lines.append(
            f"\nACTION REQUIRED: {report.unverified} unverified citation(s):"
        )
        for r in report.results:
            if r.status == "unverified":
                summary_lines.append(f"  FAIL [{r.key}] {r.title[:70]}")
        summary_lines.append(
            "\nThese citations MUST be replaced with real, verifiable papers."
        )
    if net_err_count > 0:
        summary_lines.append(
            f"\nNETWORK ERROR: {net_err_count} citation(s) could not be checked due to external API timeouts/failures:"
        )
        for r in report.results:
            if r.status == "network_error":
                summary_lines.append(f"  RETRY [{r.key}] {r.title[:70]}")
    if report.unverified == 0 and net_err_count == 0:
        if report.uncertain > 0:
            summary_lines.append(
                f"\n{report.uncertain} uncertain citation(s) need manual review:"
            )
            for r in report.results:
                if r.status == "uncertain":
                    summary_lines.append(
                        f"  WARN [{r.key}] {r.title[:60]} (confidence: {r.confidence:.0%})"
                    )
        else:
            summary_lines.append("\nAll citations verified successfully.")

    if saved_to:
        summary_lines.append(f"\nFull report saved to: {saved_to}")
    else:
        summary_lines.append("\n--- Full Report ---\n")
        summary_lines.append(report_md)

    return "\n".join(summary_lines)


# ---------------------------------------------------------------------------
# BibTeX auto-cleaning & preprint upgrade
# ---------------------------------------------------------------------------

_BIB_ENTRY_START_RE = re.compile(r"@([A-Za-z]+)\s*([{(])")
_BIB_SKIP_TYPES = frozenset({"string", "preamble", "comment"})


def _find_bib_entry_spans(text: str) -> list[tuple[int, int, str, str]]:
    """Return ``(start, end, entry_type, key)`` for each BibTeX entry in *text*."""
    spans: list[tuple[int, int, str, str]] = []
    pos = 0
    n = len(text)
    while pos < n:
        match = _BIB_ENTRY_START_RE.search(text, pos)
        if not match:
            break
        entry_type = match.group(1)
        open_ch = match.group(2)
        close_ch = "}" if open_ch == "{" else ")"
        start = match.start()
        idx = match.end()
        depth = 1
        in_quotes = False
        while idx < n and depth > 0:
            ch = text[idx]
            if ch == '"' and (idx == 0 or text[idx - 1] != "\\"):
                in_quotes = not in_quotes
            elif not in_quotes:
                if ch == open_ch:
                    depth += 1
                elif ch == close_ch:
                    depth -= 1
            idx += 1
        if depth != 0:
            break
        end = idx
        pos = end
        if entry_type.lower() in _BIB_SKIP_TYPES:
            continue
        header_tail = text[match.end():end - 1]
        comma_idx = header_tail.find(",")
        if comma_idx == -1:
            continue
        key = header_tail[:comma_idx].strip()
        if key:
            spans.append((start, end, entry_type, key))
    return spans


def _replace_or_add_bib_field(entry_text: str, field_name: str, value: str) -> str:
    """Set *field_name* = ``{value}`` inside a single BibTeX entry block."""
    body_start = entry_text.find(",")
    if body_start == -1:
        return entry_text
    close_pos = len(entry_text) - 1
    header = entry_text[: body_start + 1]
    body = entry_text[body_start + 1: close_pos]
    closing = entry_text[close_pos:]

    field_re = re.compile(
        rf"(?i)(?:^|(?<=,))([ \t]*{re.escape(field_name)}\s*=\s*)",
        re.MULTILINE,
    )
    m = field_re.search(body)
    if m:
        val_start = m.end()
        n = len(body)
        idx = val_start
        if idx < n and body[idx] == "{":
            depth = 0
            while idx < n:
                if body[idx] == "{":
                    depth += 1
                elif body[idx] == "}":
                    depth -= 1
                    if depth == 0:
                        idx += 1
                        break
                idx += 1
        elif idx < n and body[idx] == '"':
            idx += 1
            while idx < n:
                if body[idx] == '"' and body[idx - 1] != "\\":
                    idx += 1
                    break
                idx += 1
        else:
            while idx < n and body[idx] not in ",\r\n":
                idx += 1
        new_body = body[:val_start] + f"{{{value}}}" + body[idx:]
        return header + new_body + closing

    # Append new field cleanly before closing brace.
    indent_match = re.search(r"\n([ \t]+)[A-Za-z_]+\s*=", body)
    indent = indent_match.group(1) if indent_match else "  "
    stripped = body.rstrip()
    trailing_ws = body[len(stripped):]
    if stripped and not stripped.endswith(","):
        stripped += ","
    newline = "\r\n" if "\r\n" in entry_text else "\n"
    if not trailing_ws or "\n" not in trailing_ws:
        trailing_ws = newline
    addition = f"{newline}{indent}{field_name} = {{{value}}},"
    return header + stripped + addition + trailing_ws + closing


_BIBTEX_FIELD_ESCAPE_RE = re.compile(r"(?<!\\)([%&#_])")
_VERBATIM_BIB_FIELDS: frozenset[str] = frozenset({"doi", "url", "isbn", "issn", "eprint"})


def _escape_bibtex_field_value(value: str) -> str:
    """Safely escape unescaped ``%``, ``&``, ``#``, ``_`` before writing BibTeX fields."""
    cleaned = re.sub(r"\s+", " ", str(value or "")).strip()
    return _BIBTEX_FIELD_ESCAPE_RE.sub(r"\\\1", cleaned)


def _apply_bib_updates_to_text(
    raw_text: str,
    updates_by_key: dict[str, tuple[str | None, dict[str, str]]] | None = None,
    *,
    updates_by_index: dict[int, tuple[str | None, dict[str, str]]] | None = None,
) -> str:
    """Apply per-index or per-key ``(new_entry_type, field_updates)`` to raw BibTeX text."""
    spans = _find_bib_entry_spans(raw_text)
    if not spans:
        return raw_text
    out_parts: list[str] = []
    cursor = 0
    for span_idx, (start, end, entry_type, key) in enumerate(spans):
        out_parts.append(raw_text[cursor:start])
        entry_text = raw_text[start:end]
        update = (
            updates_by_index.get(span_idx)
            if updates_by_index is not None
            else (updates_by_key or {}).get(key)
        )
        if update is not None:
            new_type, fields = update
            if new_type and entry_type.lower() != new_type.lower():
                entry_text = re.sub(
                    rf"^@{re.escape(entry_type)}",
                    f"@{new_type}",
                    entry_text,
                    count=1,
                )
            for fname, fval in fields.items():
                if fval:
                    if fname.lower() in _VERBATIM_BIB_FIELDS:
                        formatted_val = re.sub(r"\s+", " ", str(fval)).strip()
                    else:
                        formatted_val = _escape_bibtex_field_value(fval)
                    if formatted_val:
                        entry_text = _replace_or_add_bib_field(
                            entry_text, fname, formatted_val,
                        )
        out_parts.append(entry_text)
        cursor = end
    out_parts.append(raw_text[cursor:])
    return "".join(out_parts)


def _atomic_write_text(path: Path, content: str) -> None:
    """Atomically write UTF-8 text to *path* via temp file + ``os.replace``."""
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.stem}_",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _read_bib_text_fallback(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


async def fix_bibtex(
    bib_path: str,
    *,
    dry_run: bool = True,
    upgrade_preprints: bool = True,
    sandbox: str | None = None,
    write_anchor: str | None = None,
) -> str:
    """Auto-clean BibTeX entries and upgrade preprints using verified metadata.

    Uses ``verify_bibtex_file`` (Crossref / OpenAlex / Semantic Scholar) to
    fill missing ``doi``, ``journal``, ``volume``, ``issue``, and ``pages``
    fields on verified entries, and upgrades arXiv/preprint entries that have a
    published journal version when ``upgrade_preprints=True``.

    Args:
        bib_path: Path to the ``.bib`` file (resolved against ``sandbox`` / ``write_anchor``).
        dry_run: When True (default), only preview the unified diff without writing.
        upgrade_preprints: When True, upgrade preprints to published journal metadata.
        sandbox: Working-directory sandbox path (injected by ToolRegistry).
        write_anchor: Relative-path anchor directory (injected by ToolRegistry).

    Raises:
        ValueError: If *bib_path* escapes *sandbox*.
    """
    resolved_path = _resolve_anchored_path(
        bib_path, sandbox, write_anchor, prefer_anchor=False,
    )
    if not resolved_path.exists():
        return f"Error: BibTeX file not found: {bib_path}"
    if resolved_path.is_dir():
        return f"Error: Path is a directory, not a .bib file: {bib_path}"
    if resolved_path.suffix.lower() != ".bib":
        return f"Error: Expected a .bib file, got: {bib_path}"

    try:
        report = await verify_bibtex_file(resolved_path, sandbox=sandbox)
        refs = parse_bibtex(str(resolved_path))
    except (FileNotFoundError, ValueError) as e:
        return f"Error: {e}"

    original_text = _read_bib_text_fallback(resolved_path)
    spans = _find_bib_entry_spans(original_text)
    span_indices: list[int | None] = []
    if len(spans) == len(refs) and all(sp[3] == rf.key for sp, rf in zip(spans, refs, strict=True)):
        span_indices = list(range(len(refs)))
    else:
        sp_cursor = 0
        for ref in refs:
            matched_idx: int | None = None
            for idx in range(sp_cursor, len(spans)):
                if spans[idx][3] == ref.key:
                    matched_idx = idx
                    sp_cursor = idx + 1
                    break
            span_indices.append(matched_idx)

    updates_by_index: dict[int, tuple[str | None, dict[str, str]]] = {}
    change_notes: list[str] = []

    client = _shared_client()
    for ref_idx, res in enumerate(report.results):
        if ref_idx >= len(refs):
            break
        ref = refs[ref_idx]
        span_idx = span_indices[ref_idx]
        if span_idx is None:
            continue

        # 1. Preprint upgrade to published journal version
        if (
            upgrade_preprints
            and res.published_version_doi
            and res.status in ("verified", "uncertain")
        ):
            pub_doi = normalize_doi(res.published_version_doi)
            pub_res = await _crossref_doi(
                pub_doi,
                res.title,
                client,
                expected_authors=(res.authors or "").strip() or None,
            )
            if pub_res is None or _is_doi_404(pub_res) or pub_res.status == "unverified":
                # Do not overwrite a valid preprint DOI when remote lookup 404s or fails.
                continue
            field_updates: dict[str, str] = {"doi": pub_doi}
            if pub_res.matched_journal:
                field_updates["journal"] = pub_res.matched_journal
            if pub_res.matched_volume:
                field_updates["volume"] = pub_res.matched_volume
            if pub_res.matched_issue:
                field_updates["issue"] = pub_res.matched_issue
            if pub_res.matched_pages:
                field_updates["pages"] = pub_res.matched_pages
            if pub_res.matched_year:
                field_updates["year"] = str(pub_res.matched_year)
            new_type = (
                "article"
                if ref.ref_type.lower() in ("misc", "unpublished") and "journal" in field_updates
                else None
            )
            updates_by_index[span_idx] = (new_type, field_updates)
            change_notes.append(
                f"- [{res.key}] Upgraded preprint -> published DOI {pub_doi}"
                + (f" ({field_updates['journal']})" if "journal" in field_updates else "")
            )
            continue

        # 2. Fill missing bibliographic fields on verified entries
        if res.status != "verified":
            continue

        missing_updates: dict[str, str] = {}
        if not (ref.doi or "").strip() and res.matched_doi:
            missing_updates["doi"] = normalize_doi(res.matched_doi)
        if not (ref.journal or "").strip() and not (ref.booktitle or "").strip() and res.matched_journal:
            missing_updates["journal"] = res.matched_journal
        if not (ref.volume or "").strip() and res.matched_volume:
            missing_updates["volume"] = res.matched_volume
        if not (ref.issue or "").strip() and res.matched_issue:
            missing_updates["issue"] = res.matched_issue
        if not (ref.pages or "").strip() and res.matched_pages:
            missing_updates["pages"] = res.matched_pages

        if missing_updates:
            updates_by_index[span_idx] = (None, missing_updates)
            added_keys = ", ".join(sorted(missing_updates.keys()))
            change_notes.append(f"- [{res.key}] Filled missing field(s): {added_keys}")

    if not updates_by_index:
        return f"No BibTeX updates needed for {resolved_path.name}."

    updated_text = _apply_bib_updates_to_text(
        original_text,
        updates_by_index=updates_by_index,
    )
    if updated_text == original_text:
        return f"No BibTeX updates needed for {resolved_path.name}."

    diff_text = "".join(
        difflib.unified_diff(
            original_text.splitlines(keepends=True),
            updated_text.splitlines(keepends=True),
            fromfile=f"a/{resolved_path.name}",
            tofile=f"b/{resolved_path.name}",
        )
    )

    if dry_run:
        return (
            f"BibTeX Dry-Run Preview ({len(updates_by_index)} entry/entries): {resolved_path.name}\n"
            + "\n".join(change_notes)
            + f"\n\n```diff\n{diff_text.rstrip()}\n```"
        )

    backup_path = resolved_path.with_suffix(".bib.bak")
    _atomic_write_text(backup_path, original_text)
    _atomic_write_text(resolved_path, updated_text)

    return (
        f"BibTeX Updated ({len(updates_by_index)} entry/entries): {resolved_path.name}\n"
        f"Backup saved to: {backup_path}\n"
        + "\n".join(change_notes)
        + f"\n\n```diff\n{diff_text.rstrip()}\n```"
    )
