"""Academic search provider fetchers and response parsers.

从 ``academic_search.py`` 拆分（Phase 5 模块化）：
包含 Crossref / OpenAlex / Elsevier / Springer / Semantic Scholar / arXiv /
PubMed / DBLP 的异步查询与解析器，以及 OpenAlex 摘要回填逻辑。
所有 HTTP 限流与客户端状态通过主模块 ``academic_search`` 动态解析，
保证既有测试对 ``academic_search`` 的 monkeypatch 100% 生效。
"""

from __future__ import annotations

import html
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from types import ModuleType
from typing import Any

import httpx

_AUTHOR_LIST_LIMIT: int = 25
_ATOM_NS = "{http://www.w3.org/2005/Atom}"
_ARXIV_NS = "{http://arxiv.org/schemas/atom}"


def _core() -> ModuleType:
    mod = sys.modules.get("research_assistant.tools.academic_search")
    if mod is None:
        from . import academic_search as imported
        return imported
    return mod


def _strip_tags(text: str) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", text or "")
    cleaned = html.unescape(cleaned)
    cleaned = re.sub(r"</?[A-Za-z][A-Za-z0-9:_-]*(?:\s[^>]*)?>", " ", cleaned)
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


def _cap_author_items(items: list[Any], limit: int = _AUTHOR_LIST_LIMIT) -> list[Any]:
    """Keep up to *limit* author items, preserving the first *limit-1* and the last."""
    if len(items) <= limit:
        return items
    return [*items[: limit - 1], items[-1]]


def _format_crossref_authors(raw_authors: Any) -> list[str]:
    if not isinstance(raw_authors, list):
        return []
    out: list[str] = []
    for author in _cap_author_items(raw_authors):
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
    *,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], str | None]:
    core = _core()
    mailto = os.getenv("CROSSREF_MAILTO") or os.getenv("OPENALEX_EMAIL") or "research-assistant@local"
    params: dict[str, str] = {
        "query.bibliographic": query,
        "rows": str(rows),
        "select": "DOI,title,author,container-title,published-print,published-online,issued,is-referenced-by-count,abstract,link",
        "mailto": mailto,
    }
    if offset > 0:
        params["offset"] = str(offset)
    filters: list[str] = []
    if year_from is not None:
        filters.append(f"from-pub-date:{year_from}")
    if year_to is not None:
        filters.append(f"until-pub-date:{year_to}")
    if filters:
        params["filter"] = ",".join(filters)

    resp, err = await core._guarded_get(
        "crossref", client, core._CROSSREF_URL, params=params, timeout=core._HTTP_TIMEOUT,
    )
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
    *,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], str | None]:
    core = _core()
    params: dict[str, str] = {
        "search": query,
        "per_page": str(rows),
        "select": "id,doi,title,authorships,publication_year,primary_location,cited_by_count,abstract_inverted_index,best_oa_location,open_access",
    }
    if offset > 0:
        params["page"] = str((offset // max(rows, 1)) + 1)
    email = (os.getenv("OPENALEX_EMAIL") or "").strip()
    if email:
        params["mailto"] = email
    if year_from is not None and year_to is not None:
        params["filter"] = f"publication_year:{year_from}-{year_to}"
    elif year_from is not None:
        params["filter"] = f"publication_year:>{year_from - 1}"
    elif year_to is not None:
        params["filter"] = f"publication_year:<{year_to + 1}"

    resp, err = await core._guarded_get(
        "openalex", client, core._OPENALEX_URL, params=params, timeout=core._HTTP_TIMEOUT,
    )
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
            for a in _cap_author_items(item.get("authorships") or [])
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
    *,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], str | None]:
    core = _core()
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
    if offset > 0:
        params["start"] = str(offset)
    resp, err = await core._guarded_get(
        "elsevier", client, core._ELSEVIER_URL, params=params, headers=headers, timeout=core._HTTP_TIMEOUT,
    )
    if resp is None:
        return [], err
    if resp.status_code in (401, 403) and view == "COMPLETE":
        params["view"] = "STANDARD"
        resp, err = await core._guarded_get(
            "elsevier", client, core._ELSEVIER_URL, params=params, headers=headers, timeout=core._HTTP_TIMEOUT,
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
            for a in _cap_author_items(raw_authors):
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
    *,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], str | None]:
    core = _core()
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
    if offset > 0:
        params["s"] = str(offset + 1)
    resp, err = await core._guarded_get(
        "springer", client, core._SPRINGER_URL, params=params, timeout=core._HTTP_TIMEOUT,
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
        for c in _cap_author_items(item.get("creators") or []):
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
    *,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], str | None]:
    core = _core()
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
    if offset > 0:
        params["offset"] = str(offset)
    if year_from is not None or year_to is not None:
        params["year"] = f"{year_from or ''}-{year_to or ''}"

    resp, err = await core._guarded_get(
        provider, client, core._SEMANTIC_SCHOLAR_URL, params=params, headers=headers, timeout=core._HTTP_TIMEOUT,
    )
    if resp is None:
        return [], err
    if resp.status_code == 403:
        cooldown_s = float(core._S2_FORBIDDEN_COOLDOWN_SECONDS)
        core._PROVIDER_COOLDOWN_UNTIL[provider] = time.time() + cooldown_s
        core._warn_once_for_provider(
            provider,
            "Semantic Scholar returned 403 Forbidden (%s); skipping Semantic Scholar for %.0fs. "
            "Configure SEMANTIC_SCHOLAR_API_KEY or verify key/network access.",
            "with API key" if key else "anonymous",
            cooldown_s,
        )
        return [], (
            f"Semantic Scholar HTTP 403 (forbidden; skipped for {int(cooldown_s)}s)"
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
            for a in _cap_author_items(item.get("authors") or [])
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


async def _search_arxiv(
    query: str,
    rows: int,
    year_from: int | None,
    year_to: int | None,
    client: httpx.AsyncClient,
    *,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], str | None]:
    core = _core()
    words = [w for w in query.split() if w]
    arxiv_q = " AND ".join(f"all:{w}" for w in words) if words else f"all:{query}"
    if year_from is not None or year_to is not None:
        start_date = f"{year_from}01010000" if year_from is not None else "190001010000"
        end_date = f"{year_to}12312359" if year_to is not None else "209912312359"
        arxiv_q += f" AND submittedDate:[{start_date} TO {end_date}]"
    params: dict[str, str] = {
        "search_query": arxiv_q,
        "start": str(max(0, offset)),
        "max_results": str(min(rows, 20)),
    }
    resp, err = await core._guarded_get(
        "arxiv", client, core._ARXIV_URL, params=params, timeout=core._HTTP_TIMEOUT,
    )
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
        title = _strip_tags(title_el.text or "") if title_el is not None else ""
        if not title:
            continue

        authors: list[str] = []
        for author_el in _cap_author_items(entry.findall(f"{_ATOM_NS}author")):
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
        summary = _strip_tags(sum_el.text or "")[:2000] if sum_el is not None else ""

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


async def _search_pubmed(
    query: str,
    rows: int,
    year_from: int | None,
    year_to: int | None,
    client: httpx.AsyncClient,
    *,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], str | None]:
    """Search PubMed via NCBI E-utilities (esearch + esummary)."""
    core = _core()
    api_key = (os.getenv("NCBI_API_KEY") or "").strip()
    esearch_params: dict[str, str] = {
        "db": "pubmed",
        "term": query,
        "retmax": str(min(rows, 30)),
        "retstart": str(max(0, offset)),
        "retmode": "json",
    }
    if year_from is not None or year_to is not None:
        esearch_params["datetype"] = "pdat"
        if year_from is not None:
            esearch_params["mindate"] = str(year_from)
        if year_to is not None:
            esearch_params["maxdate"] = str(year_to)
    if api_key:
        esearch_params["api_key"] = api_key

    resp, err = await core._guarded_get(
        "pubmed", client, core._PUBMED_ESEARCH_URL, params=esearch_params, timeout=core._HTTP_TIMEOUT,
    )
    if resp is None:
        return [], err
    if resp.status_code != 200:
        return [], f"PubMed esearch HTTP {resp.status_code}"

    try:
        search_payload = resp.json()
    except ValueError:
        return [], "PubMed esearch returned a non-JSON body"

    esearch_res = search_payload.get("esearchresult") if isinstance(search_payload, dict) else None
    idlist = esearch_res.get("idlist", []) if isinstance(esearch_res, dict) else []
    pmids = [str(pid).strip() for pid in idlist if str(pid).strip()]
    if not pmids:
        return [], None

    esummary_params: dict[str, str] = {
        "db": "pubmed",
        "id": ",".join(pmids),
        "retmode": "json",
    }
    if api_key:
        esummary_params["api_key"] = api_key

    sum_resp, sum_err = await core._guarded_get(
        "pubmed", client, core._PUBMED_ESUMMARY_URL, params=esummary_params, timeout=core._HTTP_TIMEOUT,
    )
    if sum_resp is None:
        return [], sum_err
    if sum_resp.status_code != 200:
        return [], f"PubMed esummary HTTP {sum_resp.status_code}"

    try:
        sum_payload = sum_resp.json()
    except ValueError:
        return [], "PubMed esummary returned a non-JSON body"

    result_map = sum_payload.get("result") if isinstance(sum_payload, dict) else None
    if not isinstance(result_map, dict):
        return [], None

    records: list[dict[str, Any]] = []
    for rank, pmid in enumerate(pmids):
        item = result_map.get(pmid)
        if not isinstance(item, dict):
            continue
        title = _strip_tags(str(item.get("title") or "")).rstrip(".")
        if not title:
            continue
        authors = [
            str(a.get("name") or "").strip()
            for a in _cap_author_items(item.get("authors") or [])
            if isinstance(a, dict) and str(a.get("name") or "").strip()
        ]
        pubdate = str(item.get("pubdate") or "")
        year_match = re.search(r"\b(19|20)\d{2}\b", pubdate)
        year = int(year_match.group(0)) if year_match else 0
        venue = _strip_tags(str(item.get("fulljournalname") or item.get("source") or ""))
        doi = ""
        for aid in item.get("articleids") or []:
            if isinstance(aid, dict) and str(aid.get("idtype") or "").lower() == "doi":
                raw_doi = str(aid.get("value") or "").strip()
                doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", raw_doi, flags=re.IGNORECASE).strip()
                break
        if not doi:
            eloc = str(item.get("elocationid") or "").strip()
            if eloc.lower().startswith("doi:"):
                doi = eloc[4:].strip()
        records.append({
            "title": title,
            "authors": authors,
            "year": year,
            "venue": venue,
            "doi": doi,
            "citations": 0,
            "abstract": "",
            "oa_pdf_url": "",
            "pmid": pmid,
            "sources": ["pubmed"],
            "score": 1.0 / (60 + rank),
        })
    return records, None


async def _search_dblp(
    query: str,
    rows: int,
    year_from: int | None,
    year_to: int | None,
    client: httpx.AsyncClient,
    *,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], str | None]:
    """Search DBLP computer science bibliography API."""
    core = _core()
    params: dict[str, str] = {
        "q": query,
        "format": "json",
        "h": str(min(rows, 30)),
        "f": str(max(0, offset)),
    }
    resp, err = await core._guarded_get(
        "dblp", client, core._DBLP_URL, params=params, timeout=core._HTTP_TIMEOUT,
    )
    if resp is None:
        return [], err
    if resp.status_code != 200:
        return [], f"DBLP HTTP {resp.status_code}"

    try:
        payload = resp.json()
    except ValueError:
        return [], "DBLP returned a non-JSON body"

    result_obj = payload.get("result") if isinstance(payload, dict) else None
    hits_obj = result_obj.get("hits") if isinstance(result_obj, dict) else None
    raw_hits = hits_obj.get("hit", []) if isinstance(hits_obj, dict) else []
    if isinstance(raw_hits, dict):
        raw_hits = [raw_hits]
    if not isinstance(raw_hits, list):
        raw_hits = []

    records: list[dict[str, Any]] = []
    for rank, hit in enumerate(raw_hits):
        if not isinstance(hit, dict):
            continue
        info = hit.get("info")
        if not isinstance(info, dict):
            continue
        title = _strip_tags(str(info.get("title") or "")).rstrip(".")
        if not title:
            continue

        raw_authors = info.get("authors", {}).get("author", []) if isinstance(info.get("authors"), dict) else []
        if isinstance(raw_authors, (dict, str)):
            raw_authors = [raw_authors]
        authors: list[str] = []
        for a in _cap_author_items(raw_authors):
            if isinstance(a, dict):
                name = str(a.get("text") or "").strip()
            else:
                name = str(a or "").strip()
            if name:
                authors.append(name)

        try:
            year = int(info.get("year") or 0)
        except (TypeError, ValueError):
            year = 0
        if year > 0:
            if year_from is not None and year < year_from:
                continue
            if year_to is not None and year > year_to:
                continue

        venue = _strip_tags(str(info.get("venue") or ""))
        raw_doi = str(info.get("doi") or "").strip()
        doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", raw_doi, flags=re.IGNORECASE).strip()

        records.append({
            "title": title,
            "authors": authors,
            "year": year,
            "venue": venue,
            "doi": doi,
            "citations": 0,
            "abstract": "",
            "oa_pdf_url": "",
            "sources": ["dblp"],
            "score": 1.0 / (60 + rank),
        })
    return records, None


async def _enrich_missing_abstracts_via_openalex(
    records: list[dict[str, Any]],
    client: httpx.AsyncClient,
) -> None:
    """Backfill missing abstracts and OA PDF URLs via one batched OpenAlex DOI lookup."""
    core = _core()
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

    resp, _ = await core._guarded_get(
        "openalex", client, core._OPENALEX_URL, params=params, timeout=core._HTTP_TIMEOUT,
    )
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
