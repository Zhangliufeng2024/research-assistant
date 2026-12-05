"""Native async academic literature search via Crossref and OpenAlex.

Provides ``academic_search()`` -- an async tool registered in ToolRegistry
that queries Crossref and OpenAlex concurrently, deduplicates results by DOI
and normalized title, and caches responses in both memory and disk.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
import weakref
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
_VALID_SOURCES = frozenset({"both", "crossref", "openalex"})

_SHARED_CLIENTS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient] = (
    weakref.WeakKeyDictionary()
)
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
    """Clear the in-memory search cache (useful in tests)."""
    _MEMORY_CACHE.clear()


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

    try:
        resp = await client.get(_CROSSREF_URL, params=params, timeout=_HTTP_TIMEOUT)
    except (httpx.TimeoutException, httpx.RequestError) as exc:
        return [], f"Crossref request failed: {exc}"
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
            "abstract": _strip_tags(str(item.get("abstract") or ""))[:400],
            "oa_pdf_url": _extract_crossref_oa_pdf_url(item),
            "sources": ["crossref"],
            "score": 1.0 / (rank + 1),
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

    try:
        resp = await client.get(_OPENALEX_URL, params=params, timeout=_HTTP_TIMEOUT)
    except (httpx.TimeoutException, httpx.RequestError) as exc:
        return [], f"OpenAlex request failed: {exc}"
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
        abstract = _reconstruct_openalex_abstract(item.get("abstract_inverted_index"))[:400]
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
            "score": 1.0 / (rank + 1),
        })
    return records, None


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
        for rec in batch:
            year = int(rec.get("year") or 0)
            if year > 0:
                if year_from is not None and year < year_from:
                    continue
                if year_to is not None and year > year_to:
                    continue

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
                item["sources"] = list(rec.get("sources") or [])
                merged.append(item)
                if doi_key:
                    by_doi[doi_key] = idx
                if title_key:
                    by_title[title_key] = idx
            else:
                cur = merged[existing_idx]
                cur["score"] = float(cur.get("score", 0.0)) + float(rec.get("score", 0.0))
                cur["citations"] = max(int(cur.get("citations") or 0), int(rec.get("citations") or 0))
                if not cur.get("doi") and rec.get("doi"):
                    cur["doi"] = rec["doi"]
                    by_doi[rec["doi"].strip().lower()] = existing_idx
                if not cur.get("abstract") and rec.get("abstract"):
                    cur["abstract"] = rec["abstract"]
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


def _query_cache_key(
    query: str,
    max_results: int,
    year_from: int | None,
    year_to: int | None,
    sources: str,
) -> str:
    norm_q = re.sub(r"\s+", " ", query.strip().lower())
    return json.dumps(
        [norm_q, max_results, year_from, year_to, sources],
        ensure_ascii=False,
    )


def _store_memory_cache(mem_key: str, records: list[dict[str, Any]], now: float) -> None:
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


def _escape_bibtex_value(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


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
    """Search Crossref and OpenAlex concurrently with in-memory and disk caching.

    Args:
        query: Search query (keywords, title, author, or topic).
        max_results: Maximum deduplicated papers to return (clamped to 1..30).
        year_from: Optional earliest publication year (inclusive).
        year_to: Optional latest publication year (inclusive).
        sources: ``"both"`` (default), ``"crossref"``, or ``"openalex"``.
        sandbox: Workspace root injected by ``ToolRegistry`` for disk caching.
    """
    cleaned_query = (query or "").strip()
    if not cleaned_query:
        return "Error: query must be a non-empty string."

    src = (sources or "both").strip().lower()
    if src not in _VALID_SOURCES:
        return f"Error: invalid sources {sources!r}; expected one of: both, crossref, openalex."

    try:
        limit = max(1, min(_MAX_RESULTS_CAP, int(max_results)))
    except (TypeError, ValueError):
        limit = 10

    now = time.time()
    q_key = _query_cache_key(cleaned_query, limit, year_from, year_to, src)
    mem_scope = str(Path(sandbox).resolve()) if sandbox else ""
    mem_key = f"{mem_scope}::{q_key}"

    cached_mem = _MEMORY_CACHE.get(mem_key)
    if cached_mem is not None and now - cached_mem[0] <= _CACHE_TTL_SECONDS:
        return _format_results(cleaned_query, cached_mem[1], cached=True)

    disk_path = _disk_cache_path(sandbox) if sandbox else None
    disk_cache: dict[str, Any] = {}
    if disk_path is not None:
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

    rows = min(limit * 2, 40)
    client = _shared_client()
    coros: list[Any] = []
    if src in ("both", "crossref"):
        coros.append(_search_crossref(cleaned_query, rows, year_from, year_to, client))
    if src in ("both", "openalex"):
        coros.append(_search_openalex(cleaned_query, rows, year_from, year_to, client))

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
    if merged:
        _store_memory_cache(mem_key, merged, now)
        if disk_path is not None:
            disk_cache[q_key] = {"cached_at": now, "results": merged}
            try:
                _save_disk_cache(disk_path, disk_cache)
            except OSError:
                pass  # best-effort disk cache persistence

    return _format_results(cleaned_query, merged, cached=False)
