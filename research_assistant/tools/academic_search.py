"""Native async federated academic literature search with anti-429 protection.

Provides ``academic_search()`` -- an async tool registered in ToolRegistry
that queries Crossref, OpenAlex, and optional/explicit providers (Elsevier
Scopus, Springer Nature, Semantic Scholar, arXiv, PubMed, DBLP) concurrently,
deduplicates results by DOI and normalized title, and caches responses in
memory and disk.

Phase 5 模块化拆分：各学术源拉取/解析器位于 ``academic_search_providers.py``，
引文滚雪球位于 ``academic_search_snowball.py``，本模块完整 re-export 所有公开与内部符号。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import random
import re
import threading
import time
import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from ..core import atomic_write_text
from .academic_search_providers import (
    _ARXIV_NS,
    _ATOM_NS,
    _AUTHOR_LIST_LIMIT,
    _cap_author_items,
    _enrich_missing_abstracts_via_openalex,
    _extract_crossref_oa_pdf_url,
    _extract_crossref_year,
    _extract_openalex_oa_pdf_url,
    _format_crossref_authors,
    _normalize_title,
    _reconstruct_openalex_abstract,
    _search_arxiv,
    _search_crossref,
    _search_dblp,
    _search_elsevier,
    _search_openalex,
    _search_pubmed,
    _search_semantic_scholar,
    _search_springer,
    _strip_tags,
)
from .academic_search_snowball import (
    _openalex_item_to_record,
    _parse_snowball_identifier,
    _s2_item_to_record,
    _snowball_openalex,
    _snowball_semantic_scholar,
    snowball_citations,
)

__all__ = [
    "_ARXIV_NS",
    "_ATOM_NS",
    "_AUTHOR_LIST_LIMIT",
    "_cap_author_items",
    "_enrich_missing_abstracts_via_openalex",
    "_extract_crossref_oa_pdf_url",
    "_extract_crossref_year",
    "_extract_openalex_oa_pdf_url",
    "_format_crossref_authors",
    "_normalize_title",
    "_openalex_item_to_record",
    "_parse_snowball_identifier",
    "_reconstruct_openalex_abstract",
    "_s2_item_to_record",
    "_search_arxiv",
    "_search_crossref",
    "_search_dblp",
    "_search_elsevier",
    "_search_openalex",
    "_search_pubmed",
    "_search_semantic_scholar",
    "_search_springer",
    "_snowball_openalex",
    "_snowball_semantic_scholar",
    "_strip_tags",
    "academic_search",
    "clear_cache",
    "close_shared_clients",
    "format_result_as_bibtex",
    "snowball_citations",
]

_HTTP_TIMEOUT: float = 15.0
_CACHE_TTL_SECONDS: float = 7 * 24 * 60 * 60
_MEMORY_CACHE_MAX_ENTRIES: int = 256
_MAX_RESULTS_CAP: int = 30
_CROSSREF_URL = "https://api.crossref.org/works"
_OPENALEX_URL = "https://api.openalex.org/works"
_ELSEVIER_URL = "https://api.elsevier.com/content/search/scopus"
_SPRINGER_URL = "https://api.springernature.com/meta/v2/json"
_SEMANTIC_SCHOLAR_URL = "https://api.semanticscholar.org/graph/v1/paper/search"
_SEMANTIC_SCHOLAR_PAPER_URL = "https://api.semanticscholar.org/graph/v1/paper"
_ARXIV_URL = "https://export.arxiv.org/api/query"
_PUBMED_ESEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
_PUBMED_ESUMMARY_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
_DBLP_URL = "https://dblp.org/search/publ/api"
_VALID_SOURCES = frozenset({
    "both",
    "auto",
    "all",
    "crossref",
    "openalex",
    "elsevier",
    "springer",
    "semantic_scholar",
    "arxiv",
    "pubmed",
    "dblp",
})

_PROVIDER_LIMITS: dict[str, tuple[int, float]] = {
    "openalex": (4, 0.12),
    "crossref": (4, 0.15),
    "elsevier": (2, 0.35),
    "springer": (2, 0.50),
    "semantic_scholar_keyed": (2, 1.05),
    "semantic_scholar_anon": (1, 3.0),
    "arxiv": (1, 3.0),
    "pubmed": (2, 0.35),
    "dblp": (2, 0.35),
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
            if (year_from is not None or year_to is not None) and year <= 0:
                continue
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
    offset: int = 0,
) -> str:
    norm_q = re.sub(r"\s+", " ", query.strip().lower())
    parts: list[Any] = [norm_q, max_results, year_from, year_to, sources]
    if extra_sources:
        parts.append(sorted(extra_sources))
    if offset > 0:
        parts.append(f"offset={offset}")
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


_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]+")
_CJK_COMPOUND_SURNAMES: dict[str, str] = {
    "欧阳": "ouyang", "司马": "sima", "上官": "shangguan", "诸葛": "zhuge",
    "东方": "dongfang", "令狐": "linghu", "皇甫": "huangfu", "司徒": "situ",
    "慕容": "murong", "夏侯": "xiahou", "公孙": "gongsun", "宇文": "yuwen",
    "长孙": "zhangsun", "尉迟": "yuchi", "端木": "duanmu", "钟离": "zhongli",
    "闻人": "wenren", "太史": "taishi", "赫连": "helian", "申屠": "shentu",
}
_CJK_SURNAMES: dict[str, str] = {
    "王": "wang", "李": "li", "张": "zhang", "刘": "liu", "陈": "chen",
    "杨": "yang", "黄": "huang", "赵": "zhao", "周": "zhou", "吴": "wu",
    "徐": "xu", "孙": "sun", "马": "ma", "朱": "zhu", "胡": "hu",
    "郭": "guo", "何": "he", "林": "lin", "高": "gao", "罗": "luo",
    "郑": "zheng", "梁": "liang", "谢": "xie", "宋": "song", "唐": "tang",
    "许": "xu", "邓": "deng", "冯": "feng", "韩": "han", "曹": "cao",
    "曾": "zeng", "彭": "peng", "萧": "xiao", "肖": "xiao", "蔡": "cai",
    "潘": "pan", "田": "tian", "董": "dong", "袁": "yuan", "于": "yu",
    "余": "yu", "叶": "ye", "蒋": "jiang", "杜": "du", "苏": "su",
    "魏": "wei", "程": "cheng", "吕": "lv", "丁": "ding", "沈": "shen",
    "任": "ren", "姚": "yao", "卢": "lu", "傅": "fu", "钟": "zhong",
    "姜": "jiang", "崔": "cui", "谭": "tan", "廖": "liao", "范": "fan",
    "汪": "wang", "陆": "lu", "金": "jin", "石": "shi", "戴": "dai",
    "贾": "jia", "韦": "wei", "夏": "xia", "邱": "qiu", "方": "fang",
    "侯": "hou", "邹": "zou", "熊": "xiong", "孟": "meng", "秦": "qin",
    "白": "bai", "江": "jiang", "阎": "yan", "闫": "yan", "薛": "xue",
    "尹": "yin", "段": "duan", "雷": "lei", "黎": "li", "史": "shi",
    "龙": "long", "陶": "tao", "贺": "he", "顾": "gu", "毛": "mao",
    "郝": "hao", "龚": "gong", "邵": "shao", "万": "wan", "钱": "qian",
    "严": "yan", "赖": "lai", "覃": "qin", "洪": "hong", "武": "wu",
    "莫": "mo", "孔": "kong", "向": "xiang", "汤": "tang", "康": "kang",
    "易": "yi", "乔": "qiao", "常": "chang", "文": "wen",
    "施": "shi", "兰": "lan", "温": "wen", "牛": "niu", "齐": "qi",
    "倪": "ni", "祝": "zhu", "毕": "bi", "俞": "yu", "安": "an",
    "庞": "pang", "樊": "fan", "殷": "yin", "耿": "geng", "穆": "mu",
    "季": "ji", "童": "tong", "鲁": "lu", "辛": "xin", "申": "shen",
    "聂": "nie", "葛": "ge", "岳": "yue", "霍": "huo", "焦": "jiao",
    "柳": "liu", "章": "zhang", "裴": "pei", "鲍": "bao", "盛": "sheng",
}
_ABSTRACT_BIBTEX_MAX_CHARS: int = 2000


def _extract_first_surname(author: str) -> str:
    text = (author or "").strip()
    if not text:
        return "anon"
    # "Last, First" BibTeX form puts surname before the comma.
    target = text.split(",", 1)[0] if "," in text else text
    parts = re.findall(r"[a-zA-Z]+", target)
    if parts:
        return parts[-1].lower()
    cjk_runs = _CJK_CHAR_RE.findall(target)
    if cjk_runs:
        cjk = "".join(cjk_runs)
        if len(cjk) >= 2 and cjk[:2] in _CJK_COMPOUND_SURNAMES:
            return _CJK_COMPOUND_SURNAMES[cjk[:2]]
        if len(cjk) <= 4 and cjk[0] in _CJK_SURNAMES:
            return _CJK_SURNAMES[cjk[0]]
        digest = hashlib.sha1(cjk.encode("utf-8")).hexdigest()[:4]
        return f"zh{digest}"
    return "anon"


def _suggest_bib_key(item: dict[str, Any]) -> str:
    authors = _coerce_authors(item.get("authors"))
    surname = _extract_first_surname(authors[0]) if authors else "anon"
    raw_year = item.get("year")
    year_digits = re.sub(r"[^0-9]", "", str(raw_year or ""))
    year = year_digits if year_digits and year_digits != "0" else "nd"
    raw_title = str(item.get("title") or "")
    title_text = raw_title.lower()
    words = [w for w in re.findall(r"[a-zA-Z]+", title_text) if len(w) > 3]
    if not words:
        words = re.findall(r"[a-zA-Z0-9]+", title_text)
    if _CJK_CHAR_RE.search(raw_title):
        norm_title = _normalize_title(raw_title) or raw_title.strip()
        digest = hashlib.sha1(norm_title.encode("utf-8")).hexdigest()
        kw = f"{words[0]}{digest[:4]}" if words else f"zh{digest[:6]}"
    else:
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
    raw_abstract = str(item.get("abstract") or item.get("tldr") or "").strip()
    if raw_abstract:
        clean_abs = re.sub(r"\s+", " ", raw_abstract).strip()
        clean_abs = clean_abs.replace("{", "").replace("}", "")
        if len(clean_abs) > _ABSTRACT_BIBTEX_MAX_CHARS:
            clean_abs = clean_abs[:_ABSTRACT_BIBTEX_MAX_CHARS].rstrip()
        clean_abs = _escape_bibtex_value(clean_abs)
        if clean_abs:
            fields.append(("abstract", clean_abs))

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
    offset: int = 0,
) -> str:
    """Search configured academic APIs concurrently with caching and anti-429 guards.

    Args:
        query: Search query (keywords, title, author, or topic).
        max_results: Maximum deduplicated papers to return (clamped to 1..30).
        year_from: Optional earliest publication year (inclusive).
        year_to: Optional latest publication year (inclusive).
        sources: ``"both"``/``"auto"`` (default ``"both"``), ``"all"``, or a single source
            (``"crossref"``, ``"openalex"``, ``"elsevier"``, ``"springer"``,
            ``"semantic_scholar"``, ``"arxiv"``, ``"pubmed"``, ``"dblp"``).
        sandbox: Workspace root injected by ``ToolRegistry`` for disk caching.
        offset: Zero-based pagination offset forwarded to providers.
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

    try:
        start_offset = max(0, int(offset))
    except (TypeError, ValueError):
        start_offset = 0

    optional_sources: list[str] = []
    if src in ("both", "auto"):
        if (os.getenv("ELSEVIER_API_KEY") or "").strip():
            optional_sources.append("elsevier")
        if (os.getenv("SPRINGER_API_KEY") or "").strip():
            optional_sources.append("springer")
        if (os.getenv("SEMANTIC_SCHOLAR_API_KEY") or "").strip():
            optional_sources.append("semantic_scholar")
        active_sources = ["crossref", "openalex", *optional_sources]
    elif src == "all":
        if (os.getenv("ELSEVIER_API_KEY") or "").strip():
            optional_sources.append("elsevier")
        if (os.getenv("SPRINGER_API_KEY") or "").strip():
            optional_sources.append("springer")
        active_sources = [
            "crossref",
            "openalex",
            "semantic_scholar",
            "arxiv",
            "pubmed",
            "dblp",
            *optional_sources,
        ]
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
        offset=start_offset,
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
                    "pubmed": _search_pubmed,
                    "dblp": _search_dblp,
                }
                coros = [
                    dispatch[name](cleaned_query, rows, year_from, year_to, client, offset=start_offset)
                    for name in active_sources
                ]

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

                if merged and not errors:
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
