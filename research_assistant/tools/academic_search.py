"""Native async federated academic literature search with anti-429 protection.

Provides ``academic_search()`` -- an async tool registered in ToolRegistry
that queries Crossref, OpenAlex, and optional/explicit providers (Elsevier
Scopus, Springer Nature, Semantic Scholar, arXiv) concurrently, deduplicates
results by DOI and normalized title, and caches responses in memory and disk.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import threading
import time
import weakref
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from ..core import atomic_write_text

_HTTP_TIMEOUT: float = 15.0
_CACHE_TTL_SECONDS: float = 7 * 24 * 60 * 60
_MEMORY_CACHE_MAX_ENTRIES: int = 256
_MAX_RESULTS_CAP: int = 30
_CROSSREF_URL = "https://api.crossref.org/works"
_OPENALEX_URL = "https://api.openalex.org/works"
_ELSEVIER_URL = "https://api.elsevier.com/content/search/scopus"
_SPRINGER_URL = "https://api.springernature.com/meta/v2/json"
_SEMANTIC_SCHOLAR_URL = "https://api.semanticscholar.org/graph/v1/paper/search"
_ARXIV_URL = "https://export.arxiv.org/api/query"
_VALID_SOURCES = frozenset({
    "both",
    "auto",
    "crossref",
    "openalex",
    "elsevier",
    "springer",
    "semantic_scholar",
    "arxiv",
})

_PROVIDER_LIMITS: dict[str, tuple[int, float]] = {
    "openalex": (4, 0.12),
    "crossref": (4, 0.15),
    "elsevier": (2, 0.35),
    "springer": (2, 0.50),
    "semantic_scholar_keyed": (2, 1.05),
    "semantic_scholar_anon": (1, 3.0),
    "arxiv": (1, 3.0),
}

_PROVIDER_COOLDOWN_UNTIL: dict[str, float] = {}
_LAST_REQUEST_AT: dict[str, float] = {}
_WARNED_COOLDOWN_PROVIDERS: set[str] = set()
_S2_FORBIDDEN_COOLDOWN_SECONDS: float = 600.0
_LOGGER = logging.getLogger(__name__)
_PROVIDER_SEMAPHORES: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Semaphore]] = (
    weakref.WeakKeyDictionary()
)
_PROVIDER_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)
@dataclass
class _InflightSearch:
    """Shared in-flight academic search task with reference-counted waiters."""

    task: asyncio.Task[str]
    waiters: int = 0


_INFLIGHT: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, _InflightSearch]] = (
    weakref.WeakKeyDictionary()
)

_SHARED_CLIENTS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient] = (
    weakref.WeakKeyDictionary()
)
_CACHE_LOCK = threading.Lock()
_MEMORY_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def _shared_client() -> httpx.AsyncClient:
    """Return a per-event-loop pooled ``httpx.AsyncClient``."""
    loop = asyncio.get_running_loop()
    client = _SHARED_CLIENTS.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            headers={"User-Agent": "ResearchAssistant/3.0 (academic-search)"},
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
        )
        _SHARED_CLIENTS[loop] = client
    return client


async def close_shared_clients() -> None:
    """Close academic-search HTTP pools owned by the current loop and prune closed loops."""
    current_loop = asyncio.get_running_loop()
    for loop, client in list(_SHARED_CLIENTS.items()):
        if loop is current_loop:
            _SHARED_CLIENTS.pop(loop, None)
            if not client.is_closed:
                await client.aclose()
        elif loop.is_closed():
            _SHARED_CLIENTS.pop(loop, None)


def clear_cache() -> None:
    """Clear in-memory cache and rate-limit state (useful in tests)."""
    with _CACHE_LOCK:
        _MEMORY_CACHE.clear()
    _PROVIDER_COOLDOWN_UNTIL.clear()
    _LAST_REQUEST_AT.clear()
    _WARNED_COOLDOWN_PROVIDERS.clear()
    _INFLIGHT.clear()


def _warn_once_for_provider(provider: str, message: str, *args: object) -> None:
    """Emit a warning once per provider cooldown cycle to avoid log spam."""
    if provider not in _WARNED_COOLDOWN_PROVIDERS:
        _WARNED_COOLDOWN_PROVIDERS.add(provider)
        _LOGGER.warning(message, *args)


def _get_provider_semaphore(provider: str) -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    per_loop = _PROVIDER_SEMAPHORES.setdefault(loop, {})
    sem = per_loop.get(provider)
    if sem is None:
        max_conc, _ = _PROVIDER_LIMITS.get(provider, (2, 0.2))
        sem = asyncio.Semaphore(max_conc)
        per_loop[provider] = sem
    return sem


def _get_provider_lock(provider: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    per_loop = _PROVIDER_LOCKS.setdefault(loop, {})
    lock = per_loop.get(provider)
    if lock is None:
        lock = asyncio.Lock()
        per_loop[provider] = lock
    return lock


async def _guarded_get(
    provider: str,
    client: httpx.AsyncClient,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = _HTTP_TIMEOUT,
) -> tuple[httpx.Response | None, str | None]:
    """Perform a rate-limited, circuit-broken GET request for ``provider``."""
    if time.time() < _PROVIDER_COOLDOWN_UNTIL.get(provider, 0):
        return None, f"{provider} skipped (rate-limit cooldown)"

    is_real_transport = isinstance(getattr(client, "_transport", None), httpx.AsyncHTTPTransport)
    req_headers = dict(headers) if headers else {}
    email = (os.getenv("OPENALEX_EMAIL") or "").strip()
    client_ua = client.headers.get("user-agent", "")
    if not any(k.lower() == "user-agent" for k in req_headers):
        if email:
            req_headers["User-Agent"] = f"ResearchAssistant/3.8 (mailto:{email})"
        elif not client_ua or client_ua.startswith("python-httpx/"):
            req_headers["User-Agent"] = "ResearchAssistant/3.8 (academic-search)"

    _, min_interval = _PROVIDER_LIMITS.get(provider, (2, 0.2))
    sem = _get_provider_semaphore(provider)
    lock = _get_provider_lock(provider)

    async def _paced_once() -> tuple[httpx.Response | None, str | None]:
        async with lock:
            if time.time() < _PROVIDER_COOLDOWN_UNTIL.get(provider, 0):
                return None, f"{provider} skipped (rate-limit cooldown)"
            now = time.time()
            last = _LAST_REQUEST_AT.get(provider, 0.0)
            wait_s = min_interval - (now - last)
            if is_real_transport and wait_s > 0:
                await asyncio.sleep(wait_s)
            _LAST_REQUEST_AT[provider] = time.time()
        try:
            resp = await client.get(
                url,
                params=params,
                headers=req_headers or None,
                timeout=timeout,
            )
        except (httpx.TimeoutException, httpx.RequestError) as exc:
            return None, f"{provider} request failed: {exc}"
        return resp, None

    async with sem:
        resp, err = await _paced_once()
        if resp is None:
            return None, err

        if resp.status_code != 429:
            return resp, None

        retry_after: float | None = None
        raw_ra = resp.headers.get("Retry-After")
        if raw_ra:
            try:
                retry_after = max(0.0, float(raw_ra.strip()))
            except ValueError:
                retry_after = None

        if retry_after is not None and retry_after > 6.0:
            _PROVIDER_COOLDOWN_UNTIL[provider] = time.time() + min(retry_after, 90.0)
            return None, f"{provider} HTTP 429 (cooldown {retry_after:.0f}s)"

        if is_real_transport:
            delay = retry_after if retry_after is not None else (1.1 + random.uniform(0, 0.4))
            if delay > 0:
                await asyncio.sleep(delay)

        resp, err = await _paced_once()
        if resp is None:
            return None, err
        if resp.status_code == 429:
            _PROVIDER_COOLDOWN_UNTIL[provider] = time.time() + 45.0
            return None, f"{provider} HTTP 429 (rate limited)"
        return resp, None


def _strip_tags(text: str) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", cleaned).strip()


def _normalize_title(title: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff ]|_", " ", (title or "").lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _reconstruct_openalex_abstract(inverted_index: Any) -> str:
    if not isinstance(inverted_index, dict) or not inverted_index:
        return ""
    pairs: list[tuple[int, str]] = []
    for word, positions in inverted_index.items():
        if not isinstance(positions, list):
            continue
        for pos in positions:
            if isinstance(pos, int):
                pairs.append((pos, str(word)))
    if not pairs:
        return ""
    pairs.sort(key=lambda item: item[0])
    return " ".join(word for _, word in pairs)


def _extract_crossref_year(item: dict[str, Any]) -> int:
    for key in ("issued", "published-print", "published-online"):
        part = item.get(key)
        if isinstance(part, dict):
            date_parts = part.get("date-parts")
            if isinstance(date_parts, list) and date_parts and isinstance(date_parts[0], list) and date_parts[0]:
                try:
                    return int(date_parts[0][0])
                except (TypeError, ValueError):
                    continue
    return 0


def _extract_crossref_oa_pdf_url(item: dict[str, Any]) -> str:
    """Return the best application/pdf link URL from a Crossref work item."""
    links = item.get("link")
    if not isinstance(links, list):
        return ""
    fallback_tdm = ""
    for link in links:
        if not isinstance(link, dict):
            continue
        ctype = str(link.get("content-type") or "").strip().lower()
        if ctype != "application/pdf":
            continue
        url = str(link.get("URL") or link.get("url") or "").strip()
        if not url:
            continue
        intended = str(link.get("intended-application") or "").strip().lower()
        if intended == "similarity-checking":
            continue
        if intended == "text-mining":
            if not fallback_tdm:
                fallback_tdm = url
            continue
        return url
    return fallback_tdm


def _extract_openalex_oa_pdf_url(item: dict[str, Any]) -> str:
    """Return OA PDF/landing URL from OpenAlex best_oa_location or open_access."""
    best_oa = item.get("best_oa_location")
    if isinstance(best_oa, dict):
        pdf_url = str(best_oa.get("pdf_url") or "").strip()
        if pdf_url:
            return pdf_url
    oa = item.get("open_access")
    if isinstance(oa, dict):
        oa_url = str(oa.get("oa_url") or "").strip()
        if oa_url:
            return oa_url
    return ""


def _format_crossref_authors(raw_authors: Any) -> list[str]:
    if not isinstance(raw_authors, list):
        return []
    out: list[str] = []
    for author in raw_authors[:8]:
        if not isinstance(author, dict):
            continue
        given = str(author.get("given") or "").strip()
        family = str(author.get("family") or "").strip()
        name = f"{given} {family}".strip() if given or family else str(author.get("name") or "").strip()
        if name:
            out.append(name)
    return out


async def _search_crossref(
    query: str,
    rows: int,
    year_from: int | None,
    year_to: int | None,
    client: httpx.AsyncClient,
) -> tuple[list[dict[str, Any]], str | None]:
    mailto = os.getenv("CROSSREF_MAILTO") or os.getenv("OPENALEX_EMAIL") or "research-assistant@local"
    params: dict[str, str] = {
        "query.bibliographic": query,
        "rows": str(rows),
        "select": "DOI,title,author,container-title,published-print,published-online,issued,is-referenced-by-count,abstract,link",
        "mailto": mailto,
    }
    filters: list[str] = []
    if year_from is not None:
        filters.append(f"from-pub-date:{year_from}")
    if year_to is not None:
        filters.append(f"until-pub-date:{year_to}")
    if filters:
        params["filter"] = ",".join(filters)

    resp, err = await _guarded_get("crossref", client, _CROSSREF_URL, params=params, timeout=_HTTP_TIMEOUT)
    if resp is None:
        return [], err
    if resp.status_code != 200:
        return [], f"Crossref HTTP {resp.status_code}"

    try:
        payload = resp.json()
    except ValueError:
        # 网关/代理常回 200 + HTML 错误页；未守卫的 .json() 会把整次检索打成异常
        return [], "Crossref returned a non-JSON body"
    message = payload.get("message") if isinstance(payload, dict) else None
    items = message.get("items", []) if isinstance(message, dict) else []
    records: list[dict[str, Any]] = []
    for rank, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        titles = item.get("title") or []
        title = _strip_tags(str(titles[0] if titles else ""))
        if not title:
            continue
        venues = item.get("container-title") or []
        records.append({
            "title": title,
            "authors": _format_crossref_authors(item.get("author")),
            "year": _extract_crossref_year(item),
            "venue": _strip_tags(str(venues[0] if venues else "")),
            "doi": str(item.get("DOI") or "").strip(),
            "citations": int(item.get("is-referenced-by-count") or 0),
            "abstract": _strip_tags(str(item.get("abstract") or ""))[:2000],
            "oa_pdf_url": _extract_crossref_oa_pdf_url(item),
            "sources": ["crossref"],
            "score": 1.0 / (60 + rank),
        })
    return records, None


async def _search_openalex(
    query: str,
    rows: int,
    year_from: int | None,
    year_to: int | None,
    client: httpx.AsyncClient,
) -> tuple[list[dict[str, Any]], str | None]:
    params: dict[str, str] = {
        "search": query,
        "per_page": str(rows),
        "select": "id,doi,title,authorships,publication_year,primary_location,cited_by_count,abstract_inverted_index,best_oa_location,open_access",
    }
    email = (os.getenv("OPENALEX_EMAIL") or "").strip()
    if email:
        params["mailto"] = email
    if year_from is not None and year_to is not None:
        params["filter"] = f"publication_year:{year_from}-{year_to}"
    elif year_from is not None:
        params["filter"] = f"publication_year:>{year_from - 1}"
    elif year_to is not None:
        params["filter"] = f"publication_year:<{year_to + 1}"

    resp, err = await _guarded_get("openalex", client, _OPENALEX_URL, params=params, timeout=_HTTP_TIMEOUT)
    if resp is None:
        return [], err
    if resp.status_code != 200:
        return [], f"OpenAlex HTTP {resp.status_code}"

    try:
        payload = resp.json()
    except ValueError:
        return [], "OpenAlex returned a non-JSON body"
    items = payload.get("results", []) if isinstance(payload, dict) else []
    records: list[dict[str, Any]] = []
    for rank, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        title = _strip_tags(str(item.get("title") or ""))
        if not title:
            continue
        raw_doi = str(item.get("doi") or "").strip()
        doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", raw_doi, flags=re.IGNORECASE).strip()
        authors = [
            str(a.get("author", {}).get("display_name") or "").strip()
            for a in (item.get("authorships") or [])[:8]
            if isinstance(a, dict) and isinstance(a.get("author"), dict)
        ]
        authors = [a for a in authors if a]
        loc = item.get("primary_location") or {}
        src = loc.get("source") if isinstance(loc, dict) else {}
        venue = str((src or {}).get("display_name") or "").strip() if isinstance(src, dict) else ""
        abstract = _reconstruct_openalex_abstract(item.get("abstract_inverted_index"))[:2000]
        records.append({
            "title": title,
            "authors": authors,
            "year": int(item.get("publication_year") or 0),
            "venue": venue,
            "doi": doi,
            "citations": int(item.get("cited_by_count") or 0),
            "abstract": abstract,
            "oa_pdf_url": _extract_openalex_oa_pdf_url(item),
            "sources": ["openalex"],
            "score": 1.0 / (60 + rank),
        })
    return records, None


async def _search_elsevier(
    query: str,
    rows: int,
    year_from: int | None,
    year_to: int | None,
    client: httpx.AsyncClient,
) -> tuple[list[dict[str, Any]], str | None]:
    key = (os.getenv("ELSEVIER_API_KEY") or "").strip()
    if not key:
        return [], "ELSEVIER_API_KEY not configured"
    insttoken = (os.getenv("ELSEVIER_INSTTOKEN") or "").strip()
    headers: dict[str, str] = {
        "X-ELS-APIKey": key,
        "Accept": "application/json",
    }
    if insttoken:
        headers["X-ELS-Insttoken"] = insttoken

    if re.search(r"(?:TITLE-ABS-KEY|DOI|AUTH)\(", query, flags=re.IGNORECASE):
        scopus_query = query
    else:
        scopus_query = f"TITLE-ABS-KEY({query})"
    if year_from is not None:
        scopus_query += f" AND PUBYEAR > {year_from - 1}"
    if year_to is not None:
        scopus_query += f" AND PUBYEAR < {year_to + 1}"

    view = "COMPLETE" if insttoken else "STANDARD"
    params: dict[str, str] = {
        "query": scopus_query,
        "count": str(min(rows, 25)),
        "view": view,
    }
    resp, err = await _guarded_get(
        "elsevier", client, _ELSEVIER_URL, params=params, headers=headers, timeout=_HTTP_TIMEOUT,
    )
    if resp is None:
        return [], err
    if resp.status_code in (401, 403) and view == "COMPLETE":
        params["view"] = "STANDARD"
        resp, err = await _guarded_get(
            "elsevier", client, _ELSEVIER_URL, params=params, headers=headers, timeout=_HTTP_TIMEOUT,
        )
        if resp is None:
            return [], err
    if resp.status_code != 200:
        return [], f"Elsevier HTTP {resp.status_code}"

    try:
        payload = resp.json()
    except ValueError:
        return [], "Elsevier returned a non-JSON body"
    sr = payload.get("search-results") if isinstance(payload, dict) else None
    entries = sr.get("entry", []) if isinstance(sr, dict) else []
    if not isinstance(entries, list):
        entries = []

    records: list[dict[str, Any]] = []
    for rank, entry in enumerate(entries):
        if not isinstance(entry, dict) or "error" in entry:
            continue
        title = _strip_tags(str(entry.get("dc:title") or ""))
        if not title:
            continue

        authors: list[str] = []
        raw_authors = entry.get("author")
        if isinstance(raw_authors, list):
            for a in raw_authors[:8]:
                if isinstance(a, dict):
                    name = str(a.get("authname") or "").strip()
                    if not name:
                        given = str(a.get("given-name") or "").strip()
                        surname = str(a.get("surname") or "").strip()
                        name = f"{given} {surname}".strip()
                    if name:
                        authors.append(name)
                elif isinstance(a, str) and a.strip():
                    authors.append(a.strip())
        if not authors:
            dc_creator = str(entry.get("dc:creator") or "").strip()
            if dc_creator:
                authors = [dc_creator]

        cover_date = str(entry.get("prism:coverDate") or "").strip()
        year = int(cover_date[:4]) if len(cover_date) >= 4 and cover_date[:4].isdigit() else 0
        try:
            citations = int(entry.get("citedby-count") or 0)
        except (TypeError, ValueError):
            citations = 0

        records.append({
            "title": title,
            "authors": authors,
            "year": year,
            "venue": _strip_tags(str(entry.get("prism:publicationName") or "")),
            "doi": str(entry.get("prism:doi") or "").strip(),
            "citations": citations,
            "abstract": _strip_tags(str(entry.get("dc:description") or ""))[:2000],
            "oa_pdf_url": "",
            "sources": ["elsevier"],
            "score": 1.0 / (60 + rank),
        })
    return records, None


async def _search_springer(
    query: str,
    rows: int,
    year_from: int | None,
    year_to: int | None,
    client: httpx.AsyncClient,
) -> tuple[list[dict[str, Any]], str | None]:
    key = (os.getenv("SPRINGER_API_KEY") or "").strip()
    if not key:
        return [], "SPRINGER_API_KEY not configured"
    q_parts = [query]
    if year_from is not None:
        q_parts.append(f"datefrom:{year_from}-01-01")
    if year_to is not None:
        q_parts.append(f"dateto:{year_to}-12-31")
    params: dict[str, str] = {
        "q": " ".join(q_parts),
        "p": str(min(rows, 25)),
        "api_key": key,
    }
    resp, err = await _guarded_get(
        "springer", client, _SPRINGER_URL, params=params, timeout=_HTTP_TIMEOUT,
    )
    if resp is None:
        return [], err
    if resp.status_code != 200:
        return [], f"Springer HTTP {resp.status_code}"

    try:
        payload = resp.json()
    except ValueError:
        return [], "Springer returned a non-JSON body"
    items = payload.get("records", []) if isinstance(payload, dict) else []
    if not isinstance(items, list):
        items = []

    records: list[dict[str, Any]] = []
    for rank, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        title = _strip_tags(str(item.get("title") or ""))
        if not title:
            continue

        authors: list[str] = []
        for c in (item.get("creators") or [])[:8]:
            if isinstance(c, dict):
                name = str(c.get("creator") or "").strip()
                if name:
                    authors.append(name)
            elif isinstance(c, str) and c.strip():
                authors.append(c.strip())

        pub_date = str(item.get("publicationDate") or "").strip()
        year = int(pub_date[:4]) if len(pub_date) >= 4 and pub_date[:4].isdigit() else 0
        if year > 0:
            if year_from is not None and year < year_from:
                continue
            if year_to is not None and year > year_to:
                continue

        oa_pdf_url = ""
        if str(item.get("openaccess") or "").strip().lower() == "true":
            urls = item.get("url")
            if isinstance(urls, list):
                fallback_url = ""
                for u in urls:
                    if isinstance(u, dict):
                        val = str(u.get("value") or "").strip()
                        fmt = str(u.get("format") or "").strip().lower()
                        if val and fmt == "pdf":
                            oa_pdf_url = val
                            break
                        if val and not fallback_url:
                            fallback_url = val
                if not oa_pdf_url:
                    oa_pdf_url = fallback_url
            elif isinstance(urls, str):
                oa_pdf_url = urls.strip()

        records.append({
            "title": title,
            "authors": authors,
            "year": year,
            "venue": _strip_tags(str(item.get("publicationName") or "")),
            "doi": str(item.get("doi") or "").strip(),
            "citations": 0,
            "abstract": _strip_tags(str(item.get("abstract") or ""))[:2000],
            "oa_pdf_url": oa_pdf_url,
            "sources": ["springer"],
            "score": 1.0 / (60 + rank),
        })
    return records, None


async def _search_semantic_scholar(
    query: str,
    rows: int,
    year_from: int | None,
    year_to: int | None,
    client: httpx.AsyncClient,
) -> tuple[list[dict[str, Any]], str | None]:
    key = (os.getenv("SEMANTIC_SCHOLAR_API_KEY") or "").strip()
    provider = "semantic_scholar_keyed" if key else "semantic_scholar_anon"
    headers: dict[str, str] = {"Accept": "application/json"}
    if key:
        headers["x-api-key"] = key
    params: dict[str, str] = {
        "query": query,
        "limit": str(min(rows, 20)),
        "fields": "title,authors,year,venue,citationCount,externalIds,abstract,tldr,openAccessPdf",
    }
    if year_from is not None or year_to is not None:
        params["year"] = f"{year_from or ''}-{year_to or ''}"

    resp, err = await _guarded_get(
        provider, client, _SEMANTIC_SCHOLAR_URL, params=params, headers=headers, timeout=_HTTP_TIMEOUT,
    )
    if resp is None:
        return [], err
    if resp.status_code == 403:
        _PROVIDER_COOLDOWN_UNTIL[provider] = time.time() + _S2_FORBIDDEN_COOLDOWN_SECONDS
        _warn_once_for_provider(
            provider,
            "Semantic Scholar returned 403 Forbidden (%s); skipping Semantic Scholar for %.0fs. "
            "Configure SEMANTIC_SCHOLAR_API_KEY or verify key/network access.",
            "with API key" if key else "anonymous",
            _S2_FORBIDDEN_COOLDOWN_SECONDS,
        )
        return [], (
            f"Semantic Scholar HTTP 403 (forbidden; skipped for {int(_S2_FORBIDDEN_COOLDOWN_SECONDS)}s)"
        )
    if resp.status_code != 200:
        return [], f"Semantic Scholar HTTP {resp.status_code}"

    try:
        payload = resp.json()
    except ValueError:
        return [], "Semantic Scholar returned a non-JSON body"
    items = payload.get("data", []) if isinstance(payload, dict) else []
    if not isinstance(items, list):
        items = []

    records: list[dict[str, Any]] = []
    for rank, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        title = _strip_tags(str(item.get("title") or ""))
        if not title:
            continue

        authors = [
            str(a.get("name") or "").strip()
            for a in (item.get("authors") or [])[:8]
            if isinstance(a, dict)
        ]
        authors = [a for a in authors if a]

        raw_ext = item.get("externalIds")
        ext_ids = raw_ext if isinstance(raw_ext, dict) else {}
        doi = str(ext_ids.get("DOI") or "").strip()

        abstract = _strip_tags(str(item.get("abstract") or ""))[:2000]
        raw_tldr = item.get("tldr")
        tldr_obj = raw_tldr if isinstance(raw_tldr, dict) else {}
        tldr = _strip_tags(str(tldr_obj.get("text") or ""))
        if not abstract and tldr:
            abstract = f"[TLDR] {tldr}"

        raw_oa = item.get("openAccessPdf")
        oa_obj = raw_oa if isinstance(raw_oa, dict) else {}
        oa_pdf_url = str(oa_obj.get("url") or "").strip()

        rec: dict[str, Any] = {
            "title": title,
            "authors": authors,
            "year": int(item.get("year") or 0),
            "venue": _strip_tags(str(item.get("venue") or "")),
            "doi": doi,
            "citations": int(item.get("citationCount") or 0),
            "abstract": abstract,
            "oa_pdf_url": oa_pdf_url,
            "sources": ["semantic_scholar"],
            "score": 1.0 / (60 + rank),
        }
        if tldr:
            rec["tldr"] = tldr
        records.append(rec)
    return records, None


_ATOM_NS = "{http://www.w3.org/2005/Atom}"
_ARXIV_NS = "{http://arxiv.org/schemas/atom}"


async def _search_arxiv(
    query: str,
    rows: int,
    year_from: int | None,
    year_to: int | None,
    client: httpx.AsyncClient,
) -> tuple[list[dict[str, Any]], str | None]:
    words = [w for w in query.split() if w]
    arxiv_q = "+AND+".join(f"all:{w}" for w in words) if words else f"all:{query}"
    if year_from is not None or year_to is not None:
        start_date = f"{year_from}01010000" if year_from is not None else "190001010000"
        end_date = f"{year_to}12312359" if year_to is not None else "209912312359"
        arxiv_q += f"+AND+submittedDate:[{start_date}+TO+{end_date}]"
    params: dict[str, str] = {
        "search_query": arxiv_q,
        "start": "0",
        "max_results": str(min(rows, 20)),
    }
    resp, err = await _guarded_get("arxiv", client, _ARXIV_URL, params=params, timeout=_HTTP_TIMEOUT)
    if resp is None:
        return [], err
    if resp.status_code != 200:
        return [], f"arXiv HTTP {resp.status_code}"

    try:
        root = ET.fromstring(resp.text)
    except ET.ParseError:
        return [], "arXiv returned malformed XML"

    records: list[dict[str, Any]] = []
    for rank, entry in enumerate(root.findall(f"{_ATOM_NS}entry")):
        title_el = entry.find(f"{_ATOM_NS}title")
        title = re.sub(r"\s+", " ", (title_el.text or "")).strip() if title_el is not None else ""
        if not title:
            continue

        authors: list[str] = []
        for author_el in entry.findall(f"{_ATOM_NS}author")[:8]:
            name_el = author_el.find(f"{_ATOM_NS}name")
            name = (name_el.text or "").strip() if name_el is not None else ""
            if name:
                authors.append(name)

        pub_el = entry.find(f"{_ATOM_NS}published")
        pub_text = (pub_el.text or "").strip() if pub_el is not None else ""
        year = int(pub_text[:4]) if len(pub_text) >= 4 and pub_text[:4].isdigit() else 0
        if year > 0:
            if year_from is not None and year < year_from:
                continue
            if year_to is not None and year > year_to:
                continue

        sum_el = entry.find(f"{_ATOM_NS}summary")
        summary = re.sub(r"\s+", " ", (sum_el.text or "")).strip()[:2000] if sum_el is not None else ""

        doi_el = entry.find(f"{_ARXIV_NS}doi")
        if doi_el is None:
            doi_el = entry.find("doi")
        doi = (doi_el.text or "").strip() if doi_el is not None else ""

        oa_pdf_url = ""
        for link_el in entry.findall(f"{_ATOM_NS}link"):
            if link_el.attrib.get("title") == "pdf" or link_el.attrib.get("type") == "application/pdf":
                href = (link_el.attrib.get("href") or "").strip()
                if href:
                    oa_pdf_url = href
                    break

        records.append({
            "title": title,
            "authors": authors,
            "year": year,
            "venue": "arXiv",
            "doi": doi,
            "citations": 0,
            "abstract": summary,
            "oa_pdf_url": oa_pdf_url,
            "sources": ["arxiv"],
            "score": 1.0 / (60 + rank),
        })
    return records, None


async def _enrich_missing_abstracts_via_openalex(
    records: list[dict[str, Any]],
    client: httpx.AsyncClient,
) -> None:
    """Backfill missing abstracts and OA PDF URLs via one batched OpenAlex DOI lookup."""
    dois: list[str] = []
    seen: set[str] = set()
    for rec in records:
        if rec.get("abstract"):
            continue
        doi = str(rec.get("doi") or "").strip()
        if not doi:
            continue
        norm = doi.lower()
        if norm not in seen:
            seen.add(norm)
            dois.append(doi)
            if len(dois) >= 20:
                break
    if not dois:
        return

    params: dict[str, str] = {
        "filter": f"doi:{'|'.join(dois)}",
        "per_page": "25",
        "select": "doi,abstract_inverted_index,best_oa_location,open_access",
    }
    email = (os.getenv("OPENALEX_EMAIL") or "").strip()
    if email:
        params["mailto"] = email

    resp, _ = await _guarded_get("openalex", client, _OPENALEX_URL, params=params, timeout=_HTTP_TIMEOUT)
    if resp is None or resp.status_code != 200:
        return
    try:
        payload = resp.json()
    except ValueError:
        return
    items = payload.get("results", []) if isinstance(payload, dict) else []
    if not isinstance(items, list):
        return

    by_doi: dict[str, tuple[str, str]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_doi = str(item.get("doi") or "").strip()
        clean_doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", raw_doi, flags=re.IGNORECASE).strip().lower()
        if not clean_doi:
            continue
        abs_text = _reconstruct_openalex_abstract(item.get("abstract_inverted_index"))[:2000]
        oa_url = _extract_openalex_oa_pdf_url(item)
        by_doi[clean_doi] = (abs_text, oa_url)

    for rec in records:
        doi_key = str(rec.get("doi") or "").strip().lower()
        if not doi_key or doi_key not in by_doi:
            continue
        abs_text, oa_url = by_doi[doi_key]
        if not rec.get("abstract") and abs_text:
            rec["abstract"] = abs_text
        if not rec.get("oa_pdf_url") and oa_url:
            rec["oa_pdf_url"] = oa_url


def _merge_and_rank(
    batches: list[list[dict[str, Any]]],
    max_results: int,
    year_from: int | None,
    year_to: int | None,
) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    by_doi: dict[str, int] = {}
    by_title: dict[str, int] = {}

    for batch in batches:
        for rank, rec in enumerate(batch):
            year = int(rec.get("year") or 0)
            if year > 0:
                if year_from is not None and year < year_from:
                    continue
                if year_to is not None and year > year_to:
                    continue

            rrf_score = 1.0 / (60 + rank)
            doi_key = (rec.get("doi") or "").strip().lower()
            title_key = _normalize_title(rec.get("title") or "")
            existing_idx: int | None = None
            if doi_key and doi_key in by_doi:
                existing_idx = by_doi[doi_key]
            elif title_key and title_key in by_title:
                existing_idx = by_title[title_key]

            if existing_idx is None:
                idx = len(merged)
                item = dict(rec)
                item["score"] = rrf_score
                item["sources"] = list(rec.get("sources") or [])
                merged.append(item)
                if doi_key:
                    by_doi[doi_key] = idx
                if title_key:
                    by_title[title_key] = idx
            else:
                cur = merged[existing_idx]
                cur["score"] = float(cur.get("score", 0.0)) + rrf_score
                cur["citations"] = max(int(cur.get("citations") or 0), int(rec.get("citations") or 0))
                if not cur.get("doi") and rec.get("doi"):
                    cur["doi"] = rec["doi"]
                    by_doi[rec["doi"].strip().lower()] = existing_idx
                cur_abs = str(cur.get("abstract") or "")
                rec_abs = str(rec.get("abstract") or "")
                if len(rec_abs) > len(cur_abs):
                    cur["abstract"] = rec_abs
                if not cur.get("tldr") and rec.get("tldr"):
                    cur["tldr"] = rec["tldr"]
                if not cur.get("venue") and rec.get("venue"):
                    cur["venue"] = rec["venue"]
                if not cur.get("authors") and rec.get("authors"):
                    cur["authors"] = list(rec["authors"])
                if not cur.get("year") and rec.get("year"):
                    cur["year"] = rec["year"]
                rec_oa = rec.get("oa_pdf_url")
                if rec_oa and (
                    not cur.get("oa_pdf_url")
                    or ("openalex" in (rec.get("sources") or []) and "openalex" not in cur["sources"])
                ):
                    cur["oa_pdf_url"] = rec_oa
                for s in rec.get("sources") or []:
                    if s not in cur["sources"]:
                        cur["sources"].append(s)

    merged.sort(key=lambda r: (float(r.get("score", 0.0)), int(r.get("citations") or 0)), reverse=True)
    return merged[:max_results]


def _disk_cache_path(sandbox: str | Path) -> Path:
    return Path(sandbox) / ".ra" / "academic_search_cache.json"


def _load_disk_cache(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_disk_cache(path: Path, cache: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(cache, ensure_ascii=False, indent=2))


def _update_disk_cache(path: Path, q_key: str, entry: dict[str, Any]) -> None:
    """Thread-safe read-modify-write update for the on-disk search cache."""
    with _CACHE_LOCK:
        cache = _load_disk_cache(path)
        cache[q_key] = entry
        _save_disk_cache(path, cache)


def _query_cache_key(
    query: str,
    max_results: int,
    year_from: int | None,
    year_to: int | None,
    sources: str,
    extra_sources: tuple[str, ...] | list[str] | None = None,
) -> str:
    norm_q = re.sub(r"\s+", " ", query.strip().lower())
    parts: list[Any] = [norm_q, max_results, year_from, year_to, sources]
    if extra_sources:
        parts.append(sorted(extra_sources))
    return json.dumps(parts, ensure_ascii=False)


def _store_memory_cache(mem_key: str, records: list[dict[str, Any]], now: float) -> None:
    with _CACHE_LOCK:
        if len(_MEMORY_CACHE) >= _MEMORY_CACHE_MAX_ENTRIES:
            oldest_key = min(_MEMORY_CACHE, key=lambda k: _MEMORY_CACHE[k][0])
            _MEMORY_CACHE.pop(oldest_key, None)
        _MEMORY_CACHE[mem_key] = (now, records)


def _coerce_authors(raw_authors: Any) -> list[str]:
    if isinstance(raw_authors, list):
        return [str(a).strip() for a in raw_authors if str(a or "").strip()]
    if isinstance(raw_authors, str):
        text = raw_authors.strip()
        if not text:
            return []
        if " and " in text:
            return [part.strip() for part in text.split(" and ") if part.strip()]
        if ";" in text:
            return [part.strip() for part in text.split(";") if part.strip()]
        if "," in text and all(" " in part.strip() for part in text.split(",")):
            return [part.strip() for part in text.split(",") if part.strip()]
        return [text]
    return []


def _extract_first_surname(author: str) -> str:
    text = (author or "").strip()
    if not text:
        return "anon"
    # "Last, First" BibTeX form puts surname before the comma.
    target = text.split(",", 1)[0] if "," in text else text
    parts = re.findall(r"[a-zA-Z]+", target)
    if parts:
        return parts[-1].lower()
    return "anon"


def _suggest_bib_key(item: dict[str, Any]) -> str:
    authors = _coerce_authors(item.get("authors"))
    surname = _extract_first_surname(authors[0]) if authors else "anon"
    raw_year = item.get("year")
    year_digits = re.sub(r"[^0-9]", "", str(raw_year or ""))
    year = year_digits if year_digits and year_digits != "0" else "nd"
    title_text = (item.get("title") or "").lower()
    words = [w for w in re.findall(r"[a-zA-Z]+", title_text) if len(w) > 3]
    if not words:
        words = re.findall(r"[a-zA-Z0-9]+", title_text)
    kw = words[0] if words else "paper"
    return f"{surname}{year}{kw}"


_BIBTEX_ESCAPE_RE = re.compile(r"(?<!\\)([%&#_])")


def _escape_bibtex_value(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    text = text.replace("\\", "\\\\")
    text = _BIBTEX_ESCAPE_RE.sub(r"\\\1", text)
    # Preserve balanced {...} pairs (for BibTeX case protection) and escape only unmatched braces.
    chars = list(text)
    stack: list[int] = []
    unmatched: set[int] = set()
    for idx, ch in enumerate(chars):
        if ch == "{":
            stack.append(idx)
        elif ch == "}":
            if stack:
                stack.pop()
            else:
                unmatched.add(idx)
    unmatched.update(stack)
    if not unmatched:
        return text
    return "".join(f"\\{ch}" if i in unmatched else ch for i, ch in enumerate(chars))


def format_result_as_bibtex(item: dict[str, Any]) -> str:
    """Format an academic search/paper metadata dict as a valid ``@article`` BibTeX entry."""
    key = _suggest_bib_key(item)
    authors = _coerce_authors(item.get("authors"))
    title = _escape_bibtex_value(item.get("title") or "Untitled") or "Untitled"
    raw_year = item.get("year")
    year_str = str(raw_year).strip() if raw_year not in (None, "", 0, "0") else ""
    journal = _escape_bibtex_value(item.get("venue") or item.get("journal") or "")
    raw_doi = str(item.get("doi") or "").strip()
    doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", raw_doi, flags=re.IGNORECASE).strip()

    fields: list[tuple[str, str]] = []
    if authors:
        fields.append(("author", " and ".join(_escape_bibtex_value(a) for a in authors)))
    fields.append(("title", title))
    if year_str:
        fields.append(("year", _escape_bibtex_value(year_str)))
    if journal:
        fields.append(("journal", journal))
    for field_name in ("volume", "number", "pages", "publisher", "url"):
        raw_val = str(item.get(field_name) or "").strip()
        if raw_val:
            fields.append((field_name, _escape_bibtex_value(raw_val)))
    if doi:
        fields.append(("doi", _escape_bibtex_value(doi)))

    body = ",\n".join(f"  {name} = {{{val}}}" for name, val in fields)
    return f"@article{{{key},\n{body}\n}}"


def _format_results(query: str, items: list[dict[str, Any]], *, cached: bool = False) -> str:
    if not items:
        return f"No academic papers found for query: {query}"
    header = f"Academic Search Results for: `{query}` ({len(items)} paper(s)"
    header += ", cached)" if cached else ")"
    lines = [header, ""]
    for idx, item in enumerate(items, 1):
        authors = ", ".join(item.get("authors") or []) or "Unknown authors"
        year = item.get("year") or "n.d."
        venue = item.get("venue") or "Unknown venue"
        doi = item.get("doi") or ""
        citations = int(item.get("citations") or 0)
        sources_label = "+".join(item.get("sources") or []) or "api"
        lines.append(f"### {idx}. {item['title']}")
        lines.append(f"- Authors: {authors}")
        lines.append(f"- Year: {year} | Venue: {venue} | Citations: {citations} | Source: {sources_label}")
        if doi:
            lines.append(f"- DOI: `{doi}` (https://doi.org/{doi})")
        if item.get("oa_pdf_url"):
            lines.append(f"- OA PDF: {item['oa_pdf_url']}")
        lines.append(f"- Suggested BibTeX key: `{_suggest_bib_key(item)}`")
        if item.get("tldr"):
            lines.append(f"- TLDR: {item['tldr']}")
        if item.get("abstract"):
            lines.append(f"- Abstract: {item['abstract']}")
        lines.append("")
    return "\n".join(lines).rstrip()


async def academic_search(
    query: str,
    max_results: int = 10,
    year_from: int | None = None,
    year_to: int | None = None,
    sources: str = "both",
    sandbox: str | None = None,
) -> str:
    """Search configured academic APIs concurrently with caching and anti-429 guards.

    Args:
        query: Search query (keywords, title, author, or topic).
        max_results: Maximum deduplicated papers to return (clamped to 1..30).
        year_from: Optional earliest publication year (inclusive).
        year_to: Optional latest publication year (inclusive).
        sources: ``"both"``/``"auto"`` (default ``"both"``), or a single source
            (``"crossref"``, ``"openalex"``, ``"elsevier"``, ``"springer"``,
            ``"semantic_scholar"``, ``"arxiv"``).
        sandbox: Workspace root injected by ``ToolRegistry`` for disk caching.
    """
    cleaned_query = (query or "").strip()
    if not cleaned_query:
        return "Error: query must be a non-empty string."

    src = (sources or "both").strip().lower()
    if src not in _VALID_SOURCES:
        expected = ", ".join(sorted(_VALID_SOURCES))
        return f"Error: invalid sources {sources!r}; expected one of: {expected}."

    try:
        limit = max(1, min(_MAX_RESULTS_CAP, int(max_results)))
    except (TypeError, ValueError):
        limit = 10

    optional_sources: list[str] = []
    if src in ("both", "auto"):
        if (os.getenv("ELSEVIER_API_KEY") or "").strip():
            optional_sources.append("elsevier")
        if (os.getenv("SPRINGER_API_KEY") or "").strip():
            optional_sources.append("springer")
        if (os.getenv("SEMANTIC_SCHOLAR_API_KEY") or "").strip():
            optional_sources.append("semantic_scholar")
        active_sources = ["crossref", "openalex", *optional_sources]
    else:
        active_sources = [src]

    now = time.time()
    q_key = _query_cache_key(
        cleaned_query,
        limit,
        year_from,
        year_to,
        src,
        extra_sources=optional_sources or None,
    )
    mem_scope = str(Path(sandbox).resolve()) if sandbox else ""
    mem_key = f"{mem_scope}::{q_key}"

    with _CACHE_LOCK:
        cached_mem = _MEMORY_CACHE.get(mem_key)
    if cached_mem is not None and now - cached_mem[0] <= _CACHE_TTL_SECONDS:
        return _format_results(cleaned_query, cached_mem[1], cached=True)

    disk_path = _disk_cache_path(sandbox) if sandbox else None
    if disk_path is not None:
        with _CACHE_LOCK:
            disk_cache = _load_disk_cache(disk_path)
        entry = disk_cache.get(q_key)
        if isinstance(entry, dict):
            try:
                fresh = now - float(entry.get("cached_at", 0)) <= _CACHE_TTL_SECONDS
            except (TypeError, ValueError):
                fresh = False  # 缓存条目损坏（手改/旧 schema）不得中断检索
            records = entry.get("results")
            if fresh and isinstance(records, list):
                _store_memory_cache(mem_key, records, now)
                return _format_results(cleaned_query, records, cached=True)

    loop = asyncio.get_running_loop()
    inflight = _INFLIGHT.setdefault(loop, {})
    current_entry = inflight.get(mem_key)
    if current_entry is None or current_entry.task.done():
        async def _run_search() -> str:
            try:
                rows = min(limit * 2, 40)
                client = _shared_client()
                dispatch = {
                    "crossref": _search_crossref,
                    "openalex": _search_openalex,
                    "elsevier": _search_elsevier,
                    "springer": _search_springer,
                    "semantic_scholar": _search_semantic_scholar,
                    "arxiv": _search_arxiv,
                }
                coros = [dispatch[name](cleaned_query, rows, year_from, year_to, client) for name in active_sources]

                raw_batches = await asyncio.gather(*coros)
                batches: list[list[dict[str, Any]]] = []
                errors: list[str] = []
                for items, err in raw_batches:
                    if err:
                        errors.append(err)
                    if items:
                        batches.append(items)

                if not batches and len(errors) == len(coros):
                    return f"Error: academic_search failed ({'; '.join(errors)})"

                merged = _merge_and_rank(batches, limit, year_from, year_to)
                if (
                    merged
                    and any(rec.get("doi") and not rec.get("abstract") for rec in merged)
                ):
                    await _enrich_missing_abstracts_via_openalex(merged, client)

                if merged:
                    _store_memory_cache(mem_key, merged, now)
                    if disk_path is not None:
                        try:
                            _update_disk_cache(disk_path, q_key, {"cached_at": now, "results": merged})
                        except OSError:
                            pass  # best-effort disk cache persistence

                return _format_results(cleaned_query, merged, cached=False)
            finally:
                if inflight.get(mem_key) is current_entry:
                    inflight.pop(mem_key, None)

        task = loop.create_task(_run_search())
        task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        current_entry = _InflightSearch(task=task, waiters=0)
        inflight[mem_key] = current_entry

    current_entry.waiters += 1
    try:
        return await asyncio.shield(current_entry.task)
    finally:
        current_entry.waiters -= 1
        if current_entry.waiters <= 0:
            if inflight.get(mem_key) is current_entry:
                inflight.pop(mem_key, None)
            if not current_entry.task.done():
                current_entry.task.cancel()
