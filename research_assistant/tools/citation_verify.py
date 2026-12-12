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
import json
import logging
import os
import re
import threading
import time
import unicodedata
import urllib.parse
import weakref
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx

from ..core import safe_resolve
from ..docgen import Reference, _clean_bibtex_text, _split_author_names, parse_bibtex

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
    status: str = "unverified"      # "verified" | "uncertain" | "unverified"
    confidence: float = 0.0         # 0.0 - 1.0
    matched_title: str | None = None
    matched_doi: str | None = None
    source: str = ""                 # which API resolved it
    note: str = ""
    retracted: bool = False
    published_version_doi: str | None = None
    preprint_upgrade_note: str = ""


@dataclass
class VerificationReport:
    """Aggregated results for one .bib file."""
    bib_path: str = ""
    total: int = 0
    verified: int = 0
    uncertain: int = 0
    unverified: int = 0
    retracted: int = 0
    results: list = field(default_factory=list)

    @property
    def verification_rate(self) -> float:
        return self.verified / self.total if self.total else 0.0

    @property
    def pass_rate(self) -> float:
        return (self.verified + self.uncertain) / self.total if self.total else 0.0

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
            "retracted": self.retracted,
            "verification_rate": round(self.verification_rate, 4),
            "pass_rate": round(self.pass_rate, 4),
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
    if family:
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


def _authors_conflict(expected_authors: str, candidate_authors: list) -> bool:
    """Return True when both sides have authors and no surname/name overlaps."""
    norm_expected = _normalize_author_text(expected_authors)
    if not norm_expected or not isinstance(candidate_authors, list) or not candidate_authors:
        return False

    expected_chunks, _ = _split_author_names(expected_authors)
    expected_surnames: set[str] = set()
    expected_cjk: list[str] = []
    for chunk in expected_chunks:
        norm_chunk = _normalize_author_text(chunk)
        if not norm_chunk:
            continue
        if _CJK_RUN_RE.search(norm_chunk):
            expected_cjk.append(norm_chunk)
        surname = _candidate_surname_token(chunk)
        if surname:
            expected_surnames.add(surname)

    if not expected_surnames and not expected_cjk:
        return False

    saw_candidate = False
    for author in candidate_authors:
        if not isinstance(author, dict):
            continue
        raw, _is_family_only = _extract_candidate_author_name(author)
        norm_name = _normalize_author_text(raw)
        if not norm_name:
            continue
        saw_candidate = True
        if _CJK_RUN_RE.search(norm_name):
            cjk_cand = "".join(_CJK_RUN_RE.findall(norm_name))
            matched_cjk = False
            for cjk in expected_cjk:
                cjk_exp = "".join(_CJK_RUN_RE.findall(cjk))
                if not cjk_exp:
                    continue
                if cjk_cand == cjk_exp:
                    matched_cjk = True
                    break
                if (
                    len(cjk_cand) >= 2
                    and len(cjk_exp) >= 2
                    and any(cjk_cand[i : i + 2] in cjk_exp for i in range(len(cjk_cand) - 1))
                ):
                    matched_cjk = True
                    break
            if matched_cjk:
                return False
        else:
            surname = _candidate_surname_token(raw)
            if surname and surname in expected_surnames:
                return False
    return saw_candidate


def _metadata_discrepancies(
    expected_authors: str,
    candidate_authors: list,
    expected_year: int,
    found_year: int,
) -> tuple[bool, bool, str]:
    """Return ``(year_conflict, author_conflict, discrepancy_suffix)``."""
    year_conflict = _year_conflict(expected_year, found_year)
    author_conflict = _authors_conflict(expected_authors, candidate_authors)
    discrepancies: list[str] = []
    if year_conflict:
        discrepancies.append(f"year mismatch: expected {expected_year}, found {found_year}")
    if author_conflict:
        discrepancies.append("author mismatch")
    suffix = f"; {', '.join(discrepancies)}" if discrepancies else ""
    return year_conflict, author_conflict, suffix


def _apply_title_match_conflicts(
    base_confidence: float,
    base_note: str,
    expected_authors: str,
    candidate_authors: list,
    expected_year: int,
    found_year: int,
) -> tuple[str, float, str]:
    """Downgrade status/confidence and append discrepancy details on metadata conflicts."""
    status = _classify(base_confidence)
    confidence = base_confidence
    year_conflict, author_conflict, suffix = _metadata_discrepancies(
        expected_authors, candidate_authors, expected_year, found_year,
    )
    if year_conflict or author_conflict:
        if status == "verified":
            status = "uncertain"
        if author_conflict and year_conflict:
            confidence = min(confidence, 0.60)
        elif author_conflict:
            confidence = min(confidence, 0.72)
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
        if _jaccard(title, cand_title) < 0.80:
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


async def _crossref_doi(
    doi: str,
    expected_title: str,
    client: httpx.AsyncClient,
    expected_authors: str = "",
    expected_year: int = 0,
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
            return None
        if resp.status_code == 200:
            try:
                payload = resp.json()
            except ValueError:
                # 200 + 非 JSON（代理错误页）：本层降级为无结果，继续标题层验证
                return None
            msg = payload.get("message") if isinstance(payload, dict) else None
            if not isinstance(msg, dict):
                return None
            found_title = (msg.get("title") or [""])[0]
            found_year = _extract_crossref_year(msg)
            retracted = _is_crossref_retracted(msg)
            published_version_doi = _extract_crossref_published_doi(msg)
            preprint_upgrade_note = (
                f"Published version available: {published_version_doi}"
                if published_version_doi
                else ""
            )
            retracted_suffix = "; RETRACTED" if retracted else ""
            year_conflict, author_conflict, discrepancy_suffix = _metadata_discrepancies(
                expected_authors, msg.get("author") or [], expected_year, found_year,
            )

            expected_title_clean = (expected_title or "").strip()
            if expected_title_clean:
                if not found_title:
                    return CitationResult(
                        key="", title=expected_title, doi=doi, year=expected_year,
                        authors=expected_authors, status="uncertain", confidence=0.60,
                        matched_title=found_title, matched_doi=doi,
                        source="crossref_doi",
                        note=f"DOI resolved on Crossref (no title returned){discrepancy_suffix}{retracted_suffix}",
                        retracted=retracted,
                    )
                sim = _jaccard(expected_title_clean, found_title)
                if sim < _DOI_TITLE_MISMATCH_THRESHOLD:
                    return CitationResult(
                        key="", title=expected_title, doi=doi, year=expected_year,
                        authors=expected_authors, status="unverified",
                        confidence=round(sim, 3),
                        matched_title=found_title, matched_doi=doi,
                        source="crossref_doi",
                        note=f"DOI_MISMATCH: DOI resolves to '{found_title}' (sim={sim:.2f}){retracted_suffix}",
                        retracted=retracted,
                    )
                if (
                    sim >= _DOI_TITLE_VERIFIED_THRESHOLD
                    and not year_conflict
                    and not author_conflict
                ):
                    confidence = round(min(1.0, 0.80 + (sim - 0.65) * (0.20 / 0.35)), 3)
                    status = "verified"
                else:
                    if sim >= _DOI_TITLE_VERIFIED_THRESHOLD:
                        confidence = round(min(0.75, 0.55 + sim * 0.20), 3)
                    else:
                        confidence = round(0.55 + (sim - 0.45), 3)
                    if author_conflict and year_conflict:
                        confidence = min(confidence, 0.60)
                    elif author_conflict:
                        confidence = min(confidence, 0.72)
                    status = "uncertain"
                return CitationResult(
                    key="", title=expected_title, doi=doi, year=expected_year,
                    authors=expected_authors, status=status, confidence=confidence,
                    matched_title=found_title, matched_doi=doi,
                    source="crossref_doi",
                    note=f"DOI resolved on Crossref (title similarity {sim:.2f}){discrepancy_suffix}{retracted_suffix}",
                    retracted=retracted,
                    published_version_doi=published_version_doi,
                    preprint_upgrade_note=preprint_upgrade_note,
                )

            # Empty expected_title: DOI resolved, but without a title to compare
            # we cannot rule out a mismatched citation — never return "verified".
            if author_conflict and year_conflict:
                confidence = 0.55
            elif author_conflict or year_conflict:
                confidence = 0.60
            else:
                confidence = 0.65
            return CitationResult(
                key="", title=expected_title, doi=doi, year=expected_year,
                authors=expected_authors, status="uncertain", confidence=confidence,
                matched_title=found_title, matched_doi=doi,
                source="crossref_doi",
                note=f"DOI resolved on Crossref (no expected title){discrepancy_suffix}{retracted_suffix}",
                retracted=retracted,
            )
        if resp.status_code == 404:
            return CitationResult(
                key="", title=expected_title, doi=doi, year=expected_year,
                authors=expected_authors, status="unverified", confidence=0.0,
                source="crossref_doi",
                note="DOI not found on Crossref (HTTP 404) -- likely fabricated",
            )
    except (httpx.TimeoutException, httpx.RequestError):
        pass  # 合理降级：本层网络失败返回 None，由上层验证链继续下一来源
    return None


# ---------------------------------------------------------------------------
# Tier 2: Crossref title+author search
# ---------------------------------------------------------------------------

async def _crossref_title(
    title: str,
    authors: str,
    client: httpx.AsyncClient,
    expected_year: int = 0,
) -> CitationResult | None:
    """Search Crossref by bibliographic query."""
    if not title:
        return None
    first_surname = ""
    if authors:
        part = re.split(r"[,;]| and ", authors)[0].strip()
        words = part.split()
        first_surname = words[-1] if words else ""
    query = f"{title} {first_surname}".strip()
    email = os.getenv("OPENALEX_EMAIL", "").strip()
    params = {
        "query.bibliographic": query,
        "rows": "5",
        "select": "DOI,title,author,issued,published-print,published-online,update-to",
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
            return None
        try:
            payload = resp.json()
        except ValueError:
            return None
        message = payload.get("message") if isinstance(payload, dict) else None
        items = message.get("items", []) if isinstance(message, dict) else []
        best_sim, best_item = 0.0, None
        for item in items:
            candidate = (item.get("title") or [""])[0]
            sim = _jaccard(title, candidate)
            if sim > best_sim:
                best_sim, best_item = sim, item
        if best_item and best_sim >= _UNCERTAIN_THRESHOLD:
            found_title = (best_item.get("title") or [""])[0]
            found_doi = best_item.get("DOI", "")
            found_year = _extract_crossref_year(best_item)
            retracted = _is_crossref_retracted(best_item)
            status, confidence, note = _apply_title_match_conflicts(
                round(best_sim, 3),
                f"Title match on Crossref (similarity {best_sim:.2f})",
                authors,
                best_item.get("author") or [],
                expected_year,
                found_year,
            )
            if retracted:
                note = f"{note}; RETRACTED"
            return CitationResult(
                key="", title=title, doi="", year=expected_year, authors=authors,
                status=status, confidence=confidence,
                matched_title=found_title, matched_doi=found_doi,
                source="crossref_title", note=note, retracted=retracted,
            )
    except (httpx.TimeoutException, httpx.RequestError):
        pass  # 合理降级：本层网络失败返回 None，由上层验证链继续下一来源
    return None


# ---------------------------------------------------------------------------
# Tier 3: Semantic Scholar title search
# ---------------------------------------------------------------------------

async def _semantic_scholar_title(
    title: str,
    ss_api_key: str,
    client: httpx.AsyncClient,
    expected_authors: str = "",
    expected_year: int = 0,
) -> CitationResult | None:
    """Search Semantic Scholar by title."""
    if not title:
        return None
    params = {"query": title, "fields": "title,externalIds,authors,year", "limit": "5"}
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
            return None
        if resp.status_code != 200:
            return None
        try:
            payload = resp.json()
        except ValueError:
            return None
        items = payload.get("data", []) if isinstance(payload, dict) else []
        best_sim, best_item = 0.0, None
        for item in items:
            sim = _jaccard(title, item.get("title", ""))
            if sim > best_sim:
                best_sim, best_item = sim, item
        if best_item and best_sim >= _UNCERTAIN_THRESHOLD:
            found_title = best_item.get("title", "")
            found_doi = (best_item.get("externalIds") or {}).get("DOI", "")
            found_year = _safe_int_year(best_item.get("year"))
            status, confidence, note = _apply_title_match_conflicts(
                round(best_sim, 3),
                f"Title match on Semantic Scholar (similarity {best_sim:.2f})",
                expected_authors,
                best_item.get("authors") or [],
                expected_year,
                found_year,
            )
            return CitationResult(
                key="", title=title, doi="", year=expected_year, authors=expected_authors,
                status=status, confidence=confidence,
                matched_title=found_title, matched_doi=found_doi,
                source="semantic_scholar", note=note,
            )
    except (httpx.TimeoutException, httpx.RequestError):
        pass  # 合理降级：本层网络失败返回 None，由上层验证链继续下一来源
    return None


# ---------------------------------------------------------------------------
# Tier 4: OpenAlex title search
# ---------------------------------------------------------------------------

async def _openalex_title(
    title: str,
    email: str,
    client: httpx.AsyncClient,
    expected_authors: str = "",
    expected_year: int = 0,
) -> CitationResult | None:
    """Search OpenAlex by title."""
    if not title:
        return None
    params: dict[str, str] = {
        "search": title,
        "per_page": "5",
        "select": "title,doi,authorships,publication_year,is_retracted",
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
            return None
        try:
            payload = resp.json()
        except ValueError:
            return None
        items = payload.get("results", []) if isinstance(payload, dict) else []
        best_sim, best_item = 0.0, None
        for item in items:
            sim = _jaccard(title, item.get("title", "") or "")
            if sim > best_sim:
                best_sim, best_item = sim, item
        if best_item and best_sim >= _UNCERTAIN_THRESHOLD:
            found_title = best_item.get("title", "")
            found_doi = normalize_doi(best_item.get("doi", "") or "")
            found_year = _safe_int_year(best_item.get("publication_year"))
            retracted = bool(best_item.get("is_retracted", False))
            status, confidence, note = _apply_title_match_conflicts(
                round(best_sim, 3),
                f"Title match on OpenAlex (similarity {best_sim:.2f})",
                expected_authors,
                best_item.get("authorships") or [],
                expected_year,
                found_year,
            )
            if retracted:
                note = f"{note}; RETRACTED"
            return CitationResult(
                key="", title=title, doi="", year=expected_year, authors=expected_authors,
                status=status, confidence=confidence,
                matched_title=found_title, matched_doi=found_doi,
                source="openalex", note=note, retracted=retracted,
            )
    except (httpx.TimeoutException, httpx.RequestError):
        pass  # 合理降级：本层网络失败返回 None，由上层验证链继续下一来源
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
    expected_authors: str = "",
    expected_year: int = 0,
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
            return None
        try:
            payload = resp.json()
        except ValueError:
            return None
        search_results = payload.get("search-results") if isinstance(payload, dict) else None
        entries = search_results.get("entry", []) if isinstance(search_results, dict) else []
        if not isinstance(entries, list):
            return None
        best_sim, best_item = 0.0, None
        for item in entries:
            if not isinstance(item, dict) or item.get("error"):
                continue
            sim = _jaccard(title, item.get("dc:title", "") or "")
            if sim > best_sim:
                best_sim, best_item = sim, item
        if best_item and best_sim >= _UNCERTAIN_THRESHOLD:
            found_title = best_item.get("dc:title", "") or ""
            found_doi = normalize_doi(best_item.get("prism:doi", "") or "")
            cover_date = str(best_item.get("prism:coverDate") or "").strip()
            found_year = _safe_int_year(cover_date[:4]) if len(cover_date) >= 4 else 0
            status, confidence, note = _apply_title_match_conflicts(
                round(best_sim, 3),
                f"Title match on Elsevier Scopus (similarity {best_sim:.2f})",
                expected_authors,
                _extract_elsevier_authors(best_item),
                expected_year,
                found_year,
            )
            return CitationResult(
                key="", title=title, doi="", year=expected_year, authors=expected_authors,
                status=status, confidence=confidence,
                matched_title=found_title, matched_doi=found_doi,
                source="elsevier", note=note,
            )
    except (httpx.TimeoutException, httpx.RequestError):
        pass  # 合理降级：来源链最后一层，失败即按 unverified 处理
    return None


# ---------------------------------------------------------------------------
# Per-citation orchestration
# ---------------------------------------------------------------------------

def _is_doi_404(result: CitationResult | None) -> bool:
    """True when Crossref answered 404 for the DOI itself."""
    return bool(
        result
        and result.source == "crossref_doi"
        and result.status == "unverified"
        and "404" in (result.note or "")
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


async def _verify_one(
    ref,
    client: httpx.AsyncClient,
    ss_api_key: str,
    openalex_email: str,
    elsevier_api_key: str = "",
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

    async def _attach_preprint_upgrade(res: CitationResult) -> CitationResult:
        venue_str = str(getattr(ref, "journal", "") or getattr(ref, "booktitle", "") or "")
        url_str = str(getattr(ref, "url", "") or "")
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

    # A 404 on the DOI must not short-circuit the title tiers: the paper may
    # be real while the DOI field is malformed or stale (see _merge_doi_404).
    doi_404: CitationResult | None = None
    if base.doi:
        result = await _crossref_doi(
            base.doi,
            base.title,
            client,
            expected_authors=base.authors,
            expected_year=base.year,
        )
        if result:
            result.key, result.year, result.authors = base.key, base.year, base.authors
            if not _is_doi_404(result):
                return await _attach_preprint_upgrade(result)
            doi_404 = result

    if base.title:
        tiers = [
            lambda: _crossref_title(
                base.title, base.authors, client, expected_year=base.year,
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
                    expected_authors=base.authors,
                    expected_year=base.year,
                ),
                lambda: _openalex_title(
                    base.title,
                    openalex_email,
                    client,
                    expected_authors=base.authors,
                    expected_year=base.year,
                ),
            ])
        else:
            tiers.extend([
                lambda: _openalex_title(
                    base.title,
                    openalex_email,
                    client,
                    expected_authors=base.authors,
                    expected_year=base.year,
                ),
                lambda: _semantic_scholar_title(
                    base.title,
                    ss_api_key,
                    client,
                    expected_authors=base.authors,
                    expected_year=base.year,
                ),
            ])
        if resolved_elsevier_key:
            tiers.append(
                lambda: _elsevier_title(
                    base.title,
                    resolved_elsevier_key,
                    client,
                    expected_authors=base.authors,
                    expected_year=base.year,
                )
            )
        for run_tier in tiers:
            result = await run_tier()
            if result and result.confidence >= _UNCERTAIN_THRESHOLD:
                result.key, result.year, result.authors = base.key, base.year, base.authors
                return await _attach_preprint_upgrade(_merge_doi_404(result, doi_404))

    if doi_404 is not None:
        return doi_404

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

def _format_report(report: VerificationReport) -> str:
    """Render a Markdown verification report."""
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
        f"| Retracted | **{report.retracted}** |",
        f"| Preprint upgrades available | **{len(report.preprint_upgrades)}** |",
        f"| Verification rate | **{report.verification_rate:.0%}** |",
        f"| Pass rate (verified + uncertain) | **{report.pass_rate:.0%}** |",
        "",
    ]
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
    elif report.uncertain > 0:
        lines += [
            "> [!WARNING]",
            f"> **{report.uncertain} citation(s) are uncertain** (partial title match).",
            "> Please review and confirm they are correct.",
            "",
        ]
    else:
        lines += ["> [!NOTE]", "> All citations verified successfully.", ""]

    lines += ["## Detailed Results", ""]
    status_tag_map = {"verified": "VERIFIED", "uncertain": "UNCERTAIN", "unverified": "UNVERIFIED"}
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
    base = f"doi:{doi}|title:{title}" if doi else f"title:{title}"
    return f"{base}|year:{year}|authors:{authors}"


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


async def verify_bibtex_file(
    bib_file, *, cache_path: str | Path | None = None,
) -> VerificationReport:
    """Programmatic citation verification for one .bib file.

    Parses *bib_file*, checks every entry against Crossref / Semantic
    Scholar / OpenAlex, and returns a populated :class:`VerificationReport`.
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
                if result_data.get("status") == "unverified":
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
        )
        if missing else []
    )
    cache_updates: dict[str, dict] = {}
    for (idx, ref), result in zip(missing, fresh, strict=False):
        results[idx] = result
        # Do not persist negative (unverified) results so transient network
        # failures or timeouts cannot poison the cache.
        if result.status != "unverified":
            cache_updates[_cache_key(ref)] = {"cached_at": now, "result": asdict(result)}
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
        if r.status == "verified":
            report.verified += 1
        elif r.status == "uncertain":
            report.uncertain += 1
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

    summary_lines = [
        f"Citation Verification Complete: {bib_path.name}",
        f"  Total: {report.total} | Verified: {report.verified} | "
        f"Uncertain: {report.uncertain} | Unverified: {report.unverified}",
        f"  Verification rate: {report.verification_rate:.0%} | "
        f"Pass rate: {report.pass_rate:.0%}",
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
    elif report.uncertain > 0:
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
