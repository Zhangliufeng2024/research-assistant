#!/usr/bin/env python3
"""
Research Information Lookup Tool

Routes research queries to the best backend:
  - Parallel Chat API (core model): Default for all general research queries
  - Perplexity sonar-pro-search (via LLM API): Academic-specific paper searches
  - Elsevier Scopus, Springer Nature Meta v2, Semantic Scholar, OpenAlex,
    Crossref, arXiv, and Tavily Search as academic/web backends and fallbacks.

Environment variables:
  PARALLEL_API_KEY         - Required for Parallel Chat API (primary general backend)
  OPENROUTER_API_KEY       - Required for Perplexity academic searches
  LLM_API_KEY              - Alternative key for Perplexity via OpenRouter
  LLM_BASE_URL             - Base URL for LLM API (optional)
  ELSEVIER_API_KEY         - Optional Elsevier Scopus Search API key
  ELSEVIER_INSTTOKEN       - Optional Elsevier institutional token (enables COMPLETE view)
  SPRINGER_API_KEY         - Optional Springer Nature Meta API v2 key
  OPENALEX_EMAIL           - Optional polite-pool email for OpenAlex & Crossref
  SEMANTIC_SCHOLAR_API_KEY - Optional Semantic Scholar Graph API key
  TAVILY_API_KEY           - Optional Tavily Search API key
"""

import os
import sys
# Fix Windows console encoding for emoji/non-ASCII characters
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import json
import re
import time
import xml.etree.ElementTree as ET
import requests
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional


_COOLDOWN_UNTIL: Dict[str, float] = {}
_LAST_CALL_TS: Dict[str, float] = {}
_MIN_INTERVAL_SEC: Dict[str, float] = {
    "semantic_scholar": 1.1,
    "openalex": 0.15,
    "crossref": 0.15,
    "arxiv": 3.0,
    "elsevier": 0.35,
    "springer": 0.35,
}


_SHARED_DIR = Path(__file__).resolve().parents[2] / "_shared"
if str(_SHARED_DIR) not in sys.path:
    sys.path.insert(0, str(_SHARED_DIR))
from skill_runtime import load_skill_env as _load_skill_env  # noqa: E402

_load_skill_env(__file__)


def _find_project_root():
    """Walk up from this script to find model_config.py in the project root."""
    current = Path(__file__).resolve().parent
    for _ in range(8):
        if (current / "model_config.py").exists():
            return str(current)
        if current == current.parent:
            break
        current = current.parent
    return None


_root = _find_project_root()
if _root:
    sys.path.insert(0, _root)

try:
    import model_config
except ImportError:
    model_config = None


class ResearchLookup:
    """Research information lookup with intelligent backend routing.

    Routes queries to the Parallel Chat API (default) or Perplexity
    sonar-pro-search (academic paper searches only).
    """

    ACADEMIC_KEYWORDS = [
        "find papers", "find paper", "find articles", "find article",
        "cite ", "citation", "citations for",
        "doi ", "doi:", "pubmed", "pmid",
        "journal article", "peer-reviewed",
        "systematic review", "meta-analysis",
        "literature search", "literature on",
        "academic papers", "academic paper",
        "research papers on", "research paper on",
        "published studies", "published study",
        "scholarly", "scholar",
        "arxiv", "preprint",
        "foundational papers", "seminal papers", "landmark papers",
        "highly cited", "most cited",
    ]

    PARALLEL_SYSTEM_PROMPT = (
        "You are a deep research analyst. Provide a comprehensive, well-cited "
        "research report on the user's topic. Include:\n"
        "- Key findings with specific data, statistics, and quantitative evidence\n"
        "- Detailed analysis organized by themes\n"
        "- Multiple authoritative sources cited inline\n"
        "- Methodologies and implications where relevant\n"
        "- Future outlook and research gaps\n"
        "Use markdown formatting with clear section headers. "
        "Prioritize authoritative and recent sources."
    )

    CHAT_BASE_URL = "https://api.parallel.ai"

    def __init__(self, force_backend: Optional[str] = None):
        """Initialize the research lookup tool.

        Args:
            force_backend: Force a specific backend ('parallel', 'perplexity',
                          'elsevier', 'springer', 'semantic_scholar', 'openalex',
                          'crossref', 'arxiv', or 'tavily').
                          If None, backend is auto-selected based on query content.
        """
        _load_skill_env(__file__)
        if os.getenv("PYTEST_CURRENT_TEST"):
            _COOLDOWN_UNTIL.clear()
            _LAST_CALL_TS.clear()

        self.force_backend = force_backend
        self.parallel_available = bool(os.getenv("PARALLEL_API_KEY", "").strip())
        openrouter_key = os.getenv("OPENROUTER_API_KEY", "").strip()
        llm_base = os.getenv("LLM_BASE_URL", "").strip().lower()
        llm_key = os.getenv("LLM_API_KEY", "").strip()
        self.perplexity_available = bool(openrouter_key or (llm_key and "openrouter.ai" in llm_base))
        self.tavily_available = bool(os.getenv("TAVILY_API_KEY", "").strip())

        self.elsevier_key = os.getenv("ELSEVIER_API_KEY", "").strip()
        self.elsevier_insttoken = os.getenv("ELSEVIER_INSTTOKEN", "").strip()
        self.springer_key = os.getenv("SPRINGER_API_KEY", "").strip()
        self.openalex_email = os.getenv("OPENALEX_EMAIL", "").strip()
        self.s2_key = os.getenv("SEMANTIC_SCHOLAR_API_KEY", "").strip()

        self.elsevier_available = bool(self.elsevier_key)
        self.springer_available = bool(self.springer_key)
        self.semantic_scholar_available = True
        self.openalex_available = True
        self.crossref_available = True
        self.arxiv_available = True

    def _select_backend(self, query: str) -> str:
        """Select the best backend for a query."""
        if self.force_backend:
            return self.force_backend

        query_lower = query.lower()
        is_academic = any(kw in query_lower for kw in self.ACADEMIC_KEYWORDS)

        if is_academic and self.perplexity_available:
            return "perplexity"

        if is_academic and not self.perplexity_available:
            if self.elsevier_available:
                return "elsevier"
            if self.springer_available:
                return "springer"

        if self.parallel_available:
            return "parallel"

        if self.perplexity_available:
            return "perplexity"

        if self.tavily_available and not is_academic:
            return "tavily"

        return "semantic_scholar"

    # ------------------------------------------------------------------
    # Parallel Chat API backend
    # ------------------------------------------------------------------

    def _get_chat_client(self):
        """Lazy-load and cache the OpenAI client for Parallel Chat API."""
        if not hasattr(self, "_chat_client"):
            try:
                from openai import OpenAI
            except ImportError:
                raise ImportError(
                    "The 'openai' package is required for Parallel Chat API.\n"
                    "Install it with: pip install openai"
                )
            self._chat_client = OpenAI(
                api_key=os.getenv("PARALLEL_API_KEY"),
                base_url=self.CHAT_BASE_URL,
            )
        return self._chat_client

    def _parallel_lookup(self, query: str) -> Dict[str, Any]:
        """Run research via the Parallel Chat API (core model)."""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        model = "core"
        api_key = os.getenv("PARALLEL_API_KEY") or ""

        try:
            print(f"[Research] Parallel Chat API (model={model})...", file=sys.stderr)

            resp = requests.post(
                f"{self.CHAT_BASE_URL}/chat/completions",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": self.PARALLEL_SYSTEM_PROMPT},
                        {"role": "user", "content": query},
                    ],
                    "stream": False,
                },
                timeout=300,
            )
            resp.raise_for_status()
            response = resp.json()

            content = ""
            choices = response.get("choices") or []
            if choices:
                content = (choices[0].get("message") or {}).get("content") or ""

            api_citations = self._extract_basis_citations(response)
            text_citations = self._extract_citations_from_text(content)

            return {
                "success": True,
                "query": query,
                "response": content,
                "citations": api_citations + text_citations,
                "sources": api_citations,
                "timestamp": timestamp,
                "backend": "parallel",
                "model": f"parallel-chat/{model}",
            }

        except Exception as e:
            return {
                "success": False,
                "query": query,
                "error": str(e),
                "timestamp": timestamp,
                "backend": "parallel",
                "model": f"parallel-chat/{model}",
            }

    def _extract_basis_citations(self, response) -> List[Dict[str, str]]:
        """Extract citation sources from the Chat API research basis."""
        citations = []
        basis = response.get("basis") if isinstance(response, dict) else getattr(response, "basis", None)
        if not basis:
            return citations

        seen_urls = set()
        if isinstance(basis, list):
            for item in basis:
                cits = (
                    item.get("citations", []) if isinstance(item, dict)
                    else getattr(item, "citations", None) or []
                )
                for cit in cits:
                    url = cit.get("url", "") if isinstance(cit, dict) else getattr(cit, "url", "")
                    if url and url not in seen_urls:
                        seen_urls.add(url)
                        title = cit.get("title", "") if isinstance(cit, dict) else getattr(cit, "title", "")
                        excerpts = cit.get("excerpts", []) if isinstance(cit, dict) else getattr(cit, "excerpts", [])
                        citations.append({
                            "type": "source",
                            "url": url,
                            "title": title,
                            "excerpts": excerpts,
                        })

        return citations

    # ------------------------------------------------------------------
    # Perplexity academic search backend
    # ------------------------------------------------------------------

    def _perplexity_lookup(self, query: str) -> Dict[str, Any]:
        """Run academic search via Perplexity sonar-pro-search through LLM API."""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        api_key = os.getenv("OPENROUTER_API_KEY", "").strip() or (
            model_config.get_api_key() if model_config else None
        ) or os.getenv("LLM_API_KEY")
        model = model_config.get_search_model() if model_config else "perplexity/sonar-pro-search"

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://research-assistant.local",
            "X-Title": "Research Assistant",
        }

        research_prompt = self._format_academic_prompt(query)

        messages = [
            {
                "role": "system",
                "content": (
                    "You are an academic research assistant specializing in finding "
                    "HIGH-IMPACT, INFLUENTIAL research.\n\n"
                    "QUALITY PRIORITIZATION (CRITICAL):\n"
                    "- ALWAYS prefer highly-cited papers over obscure publications\n"
                    "- ALWAYS prioritize Tier-1 venues: Nature, Science, Cell, NEJM, Lancet, JAMA, PNAS\n"
                    "- ALWAYS prefer papers from established researchers\n"
                    "- Include citation counts when known (e.g., 'cited 500+ times')\n"
                    "- Quality matters more than quantity\n\n"
                    "VENUE HIERARCHY:\n"
                    "1. Nature/Science/Cell family, NEJM, Lancet, JAMA (highest)\n"
                    "2. High-impact specialized journals (IF>10), top conferences (NeurIPS, ICML, ICLR)\n"
                    "3. Respected field-specific journals (IF 5-10)\n"
                    "4. Other peer-reviewed sources (only if no better option)\n\n"
                    "Focus exclusively on scholarly sources. Prioritize recent literature (2020-2026) "
                    "and provide complete citations with DOIs."
                ),
            },
            {"role": "user", "content": research_prompt},
        ]

        data = {
            "model": model,
            "messages": messages,
            "max_tokens": 8000,
            "temperature": 0.1,
            "search_mode": "academic",
            "search_context_size": "high",
        }

        try:
            response = requests.post(
                (model_config.get_base_url() if model_config else "https://openrouter.ai/api/v1") + "/chat/completions",
                headers=headers,
                json=data,
                timeout=90,
            )
            response.raise_for_status()
            resp_json = response.json()

            if "choices" in resp_json and len(resp_json["choices"]) > 0:
                choice = resp_json["choices"][0]
                if "message" in choice and "content" in choice["message"]:
                    content = choice["message"]["content"]

                    api_citations = self._extract_api_citations(resp_json, choice)
                    text_citations = self._extract_citations_from_text(content)
                    citations = api_citations + text_citations

                    return {
                        "success": True,
                        "query": query,
                        "response": content,
                        "citations": citations,
                        "sources": api_citations,
                        "timestamp": timestamp,
                        "backend": "perplexity",
                        "model": model,
                        "usage": resp_json.get("usage", {}),
                    }
                else:
                    raise Exception("Invalid response format from API")
            else:
                raise Exception("No response choices received from API")

        except Exception as e:
            return {
                "success": False,
                "query": query,
                "error": str(e),
                "timestamp": timestamp,
                "backend": "perplexity",
                "model": model,
            }

    # ------------------------------------------------------------------
    # Shared utilities
    # ------------------------------------------------------------------

    def _format_academic_prompt(self, query: str) -> str:
        """Format a query for academic research results via Perplexity."""
        return f"""You are an expert research assistant. Please provide comprehensive, accurate research information for the following query: "{query}"

IMPORTANT INSTRUCTIONS:
1. Focus on ACADEMIC and SCIENTIFIC sources (peer-reviewed papers, reputable journals, institutional research)
2. Include RECENT information (prioritize 2020-2026 publications)
3. Provide COMPLETE citations with authors, title, journal/conference, year, and DOI when available
4. Structure your response with clear sections and proper attribution
5. Be comprehensive but concise - aim for 800-1200 words
6. Include key findings, methodologies, and implications when relevant
7. Note any controversies, limitations, or conflicting evidence

PAPER QUALITY PRIORITIZATION (CRITICAL):
8. ALWAYS prioritize HIGHLY-CITED papers over obscure publications
9. ALWAYS prioritize papers from TOP-TIER VENUES (Nature, Science, Cell, NEJM, Lancet, JAMA, PNAS)
10. PREFER papers from ESTABLISHED, REPUTABLE AUTHORS
11. For EACH citation include when available: citation count, venue tier, author credentials
12. PRIORITIZE papers that DIRECTLY address the research question

RESPONSE FORMAT:
- Start with a brief summary (2-3 sentences)
- Present key findings and studies in organized sections
- Rank papers by impact: most influential/cited first
- End with future directions or research gaps if applicable
- Include 5-8 high-quality citations

Remember: Quality over quantity. Prioritize influential, highly-cited papers from prestigious venues."""

    def _extract_api_citations(self, response: Dict[str, Any], choice: Dict[str, Any]) -> List[Dict[str, str]]:
        """Extract citations from Perplexity API response fields."""
        citations = []

        search_results = (
            response.get("search_results")
            or choice.get("search_results")
            or choice.get("message", {}).get("search_results")
            or []
        )

        for result in search_results:
            citation = {
                "type": "source",
                "title": result.get("title", ""),
                "url": result.get("url", ""),
                "date": result.get("date", ""),
            }
            if result.get("snippet"):
                citation["snippet"] = result["snippet"]
            citations.append(citation)

        legacy_citations = (
            response.get("citations")
            or choice.get("citations")
            or choice.get("message", {}).get("citations")
            or []
        )

        for url in legacy_citations:
            if isinstance(url, str):
                citations.append({"type": "source", "url": url, "title": "", "date": ""})
            elif isinstance(url, dict):
                citations.append({
                    "type": "source",
                    "url": url.get("url", ""),
                    "title": url.get("title", ""),
                    "date": url.get("date", ""),
                })

        return citations

    def _extract_citations_from_text(self, text: str) -> List[Dict[str, str]]:
        """Extract DOIs and academic URLs from response text as fallback."""
        citations = []

        doi_pattern = r'(?:doi[:\s]*|https?://(?:dx\.)?doi\.org/)(10\.[0-9]{4,}/[^\s\)\]\,\[\<\>]+)'
        doi_matches = re.findall(doi_pattern, text, re.IGNORECASE)
        seen_dois = set()

        for doi in doi_matches:
            doi_clean = doi.strip().rstrip(".,;:)]")
            if doi_clean and doi_clean not in seen_dois:
                seen_dois.add(doi_clean)
                citations.append({
                    "type": "doi",
                    "doi": doi_clean,
                    "url": f"https://doi.org/{doi_clean}",
                })

        url_pattern = (
            r'https?://[^\s\)\]\,\<\>\"\']+(?:arxiv\.org|pubmed|ncbi\.nlm\.nih\.gov|'
            r'nature\.com|science\.org|wiley\.com|springer\.com|ieee\.org|acm\.org)'
            r'[^\s\)\]\,\<\>\"\']*'
        )
        url_matches = re.findall(url_pattern, text, re.IGNORECASE)
        seen_urls = set()

        for url in url_matches:
            url_clean = url.rstrip(".")
            if url_clean not in seen_urls:
                seen_urls.add(url_clean)
                citations.append({"type": "url", "url": url_clean})

        return citations

    # ------------------------------------------------------------------
    # Polite HTTP pacing, 429 cooldown & academic formatting helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_retry_after(resp: Any) -> Optional[float]:
        """Parse numeric Retry-After header seconds if present."""
        resp_headers = getattr(resp, "headers", None) or {}
        if not isinstance(resp_headers, dict):
            try:
                resp_headers = dict(resp_headers)
            except Exception:
                return None
        for key, value in resp_headers.items():
            if str(key).lower() == "retry-after":
                raw = str(value).strip()
                if not raw:
                    return None
                try:
                    return max(0.0, float(raw))
                except ValueError:
                    return None
        return None

    def _polite_get(
        self,
        provider: str,
        url: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        timeout: int = 45,
    ):
        """Perform a GET request with per-provider pacing and 429 cooldown protection."""
        now = time.time()
        if now < _COOLDOWN_UNTIL.get(provider, 0.0):
            raise RuntimeError(f"{provider} rate-limit cooldown")

        is_pytest = bool(os.getenv("PYTEST_CURRENT_TEST"))
        min_interval = _MIN_INTERVAL_SEC.get(provider, 0.0)
        if not is_pytest and min_interval > 0:
            last_ts = _LAST_CALL_TS.get(provider, 0.0)
            elapsed = now - last_ts
            if elapsed < min_interval:
                time.sleep(min_interval - elapsed)

        _LAST_CALL_TS[provider] = time.time()
        resp = requests.get(url, params=params, headers=headers, timeout=timeout)

        if getattr(resp, "status_code", 200) == 429:
            retry_after = self._parse_retry_after(resp)
            wait_sec = 1.5 if retry_after is None else retry_after
            if not is_pytest and 0 < wait_sec <= 6.0:
                time.sleep(wait_sec)
            _LAST_CALL_TS[provider] = time.time()
            resp = requests.get(url, params=params, headers=headers, timeout=timeout)
            if getattr(resp, "status_code", 200) == 429:
                _COOLDOWN_UNTIL[provider] = time.time() + 45.0

        return resp

    @staticmethod
    def _normalize_doi(doi_raw: str) -> str:
        """Strip common URL prefixes from a DOI string."""
        doi = str(doi_raw or "").strip()
        for prefix in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "http://dx.doi.org/"):
            if doi.lower().startswith(prefix):
                return doi[len(prefix):].strip()
        return doi

    @staticmethod
    def _reconstruct_openalex_abstract(inv: Any) -> str:
        """Reconstruct plain-text abstract from an OpenAlex abstract_inverted_index."""
        if not isinstance(inv, dict) or not inv:
            return ""
        pairs = [(pos, token) for token, positions in inv.items() for pos in positions]
        pairs.sort(key=lambda item: item[0])
        return " ".join(token for _, token in pairs[:120])

    @staticmethod
    def _error_result(
        query: str,
        backend: str,
        model: str,
        error: str,
        timestamp: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Build a standardized failure result dictionary."""
        return {
            "success": False,
            "query": query,
            "error": error,
            "timestamp": timestamp or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "backend": backend,
            "model": model,
        }

    def _format_papers_result(
        self,
        query: str,
        backend: str,
        model: str,
        header_label: str,
        papers: List[Dict[str, Any]],
        timestamp: str,
    ) -> Dict[str, Any]:
        """Format normalized academic paper entries into a standard lookup result."""
        lines = [f"Found {len(papers)} {header_label}:\n"]
        sources: List[Dict[str, Any]] = []
        citations: List[Dict[str, str]] = []
        for idx, paper in enumerate(papers, 1):
            title = str(paper.get("title") or "Untitled").strip()
            year = paper.get("year") or "n/a"
            venue = str(paper.get("venue") or "").strip()
            cites = paper.get("citations")
            doi = str(paper.get("doi") or "").strip()
            url = str(paper.get("url") or (f"https://doi.org/{doi}" if doi else "")).strip()
            authors = str(paper.get("authors") or "").strip()
            abstract = str(paper.get("abstract") or "").strip()

            meta_parts = [f"Year: {year}"]
            if venue:
                meta_parts.append(f"Venue: {venue}")
            if cites is not None and str(cites) != "":
                meta_parts.append(f"Citations: {cites}")
            if doi:
                meta_parts.append(f"DOI: {doi}")
                citations.append({"type": "doi", "doi": doi, "url": f"https://doi.org/{doi}"})

            lines.append(f"### [{idx}] {title}")
            if authors:
                lines.append(f"- Authors: {authors}")
            lines.append(f"- {' | '.join(meta_parts)}")
            if url:
                lines.append(f"- URL: {url}")
                sources.append({"type": "source", "title": title, "url": url, "date": str(year)})
            if abstract:
                lines.append(f"- Abstract: {abstract[:600]}")
            lines.append("")

        return {
            "success": True,
            "query": query,
            "response": "\n".join(lines).strip(),
            "citations": citations,
            "sources": sources,
            "timestamp": timestamp,
            "backend": backend,
            "model": model,
        }

    # ------------------------------------------------------------------
    # Academic & web search backends
    # ------------------------------------------------------------------

    def _elsevier_lookup(self, query: str) -> Dict[str, Any]:
        """Academic paper search via Elsevier Scopus Search API with OpenAlex DOI abstract backfill."""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if not self.elsevier_key:
            return self._error_result(query, "elsevier", "elsevier-scopus", "ELSEVIER_API_KEY not set", timestamp)

        url = "https://api.elsevier.com/content/search/scopus"
        headers: Dict[str, str] = {
            "Accept": "application/json",
            "X-ELS-APIKey": self.elsevier_key,
        }
        if self.elsevier_insttoken:
            headers["X-ELS-Insttoken"] = self.elsevier_insttoken

        view = "COMPLETE" if self.elsevier_insttoken else "STANDARD"
        params: Dict[str, Any] = {
            "query": query,
            "count": 10,
            "view": view,
        }

        try:
            resp = self._polite_get("elsevier", url, params=params, headers=headers, timeout=45)
            if getattr(resp, "status_code", 200) in (401, 403) and view == "COMPLETE":
                params["view"] = "STANDARD"
                resp = self._polite_get("elsevier", url, params=params, headers=headers, timeout=45)
            resp.raise_for_status()

            raw_entries = (resp.json().get("search-results") or {}).get("entry") or []
            entries = [
                e for e in raw_entries
                if isinstance(e, dict) and not (e.get("error") and not e.get("dc:title"))
            ]
            if not entries:
                raise RuntimeError("Elsevier Scopus returned no papers")

            parsed_papers: List[Dict[str, Any]] = []
            missing_dois: List[str] = []
            for entry in entries:
                title = str(entry.get("dc:title") or "Untitled").strip()
                doi = self._normalize_doi(entry.get("prism:doi") or "")
                cover_date = str(entry.get("prism:coverDate") or "").strip()
                year = cover_date[:4] if len(cover_date) >= 4 else "n/a"
                venue = str(entry.get("prism:publicationName") or "").strip()
                cites = entry.get("citedby-count")

                author_list = entry.get("author") or []
                if isinstance(author_list, list) and author_list:
                    authors = ", ".join(
                        str(
                            a.get("authname")
                            or f"{a.get('given-name', '')} {a.get('surname', '')}".strip()
                        )
                        for a in author_list[:5]
                        if isinstance(a, dict) and (a.get("authname") or a.get("surname"))
                    )
                else:
                    authors = str(entry.get("dc:creator") or "").strip()

                scopus_url = ""
                for link in (entry.get("link") or []):
                    if isinstance(link, dict) and link.get("@ref") == "scopus" and link.get("@href"):
                        scopus_url = str(link["@href"]).strip()
                        break
                paper_url = scopus_url or (f"https://doi.org/{doi}" if doi else str(entry.get("prism:url") or "").strip())
                abstract = str(entry.get("dc:description") or "").strip()

                if doi and not abstract:
                    doi_lower = doi.lower()
                    if doi_lower not in missing_dois:
                        missing_dois.append(doi_lower)

                parsed_papers.append({
                    "title": title,
                    "year": year,
                    "venue": venue,
                    "citations": cites,
                    "doi": doi,
                    "url": paper_url,
                    "authors": authors,
                    "abstract": abstract,
                })

            if missing_dois:
                try:
                    batch_dois = missing_dois[:10]
                    oa_params: Dict[str, Any] = {
                        "filter": "doi:" + "|".join(batch_dois),
                        "per-page": len(batch_dois),
                    }
                    oa_headers = {
                        "Accept": "application/json",
                        "User-Agent": (
                            f"ResearchAssistant/3.8 (mailto:{self.openalex_email})"
                            if self.openalex_email
                            else "ResearchAssistant/3.8"
                        ),
                    }
                    if self.openalex_email:
                        oa_params["mailto"] = self.openalex_email
                    oa_resp = self._polite_get(
                        "openalex",
                        "https://api.openalex.org/works",
                        params=oa_params,
                        headers=oa_headers,
                        timeout=30,
                    )
                    oa_resp.raise_for_status()
                    abstract_by_doi: Dict[str, str] = {}
                    for work in (oa_resp.json().get("results") or []):
                        w_doi = self._normalize_doi(work.get("doi") or "").lower()
                        w_abs = self._reconstruct_openalex_abstract(work.get("abstract_inverted_index"))
                        if w_doi and w_abs:
                            abstract_by_doi[w_doi] = w_abs
                    for paper in parsed_papers:
                        if not paper["abstract"] and paper["doi"]:
                            backfill = abstract_by_doi.get(paper["doi"].lower(), "")
                            if backfill:
                                paper["abstract"] = backfill
                except Exception:
                    pass

            return self._format_papers_result(
                query, "elsevier", "elsevier-scopus", "papers from Elsevier Scopus", parsed_papers, timestamp
            )
        except Exception as e:
            return self._error_result(query, "elsevier", "elsevier-scopus", str(e), timestamp)

    def _springer_lookup(self, query: str) -> Dict[str, Any]:
        """Academic paper search via Springer Nature Meta API v2."""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if not self.springer_key:
            return self._error_result(query, "springer", "springer-meta-v2", "SPRINGER_API_KEY not set", timestamp)

        try:
            resp = self._polite_get(
                "springer",
                "https://api.springernature.com/meta/v2/json",
                params={"q": query, "p": 10, "api_key": self.springer_key},
                headers={"Accept": "application/json"},
                timeout=45,
            )
            resp.raise_for_status()
            records = resp.json().get("records") or []
            if not records:
                raise RuntimeError("Springer Nature returned no records")

            parsed_papers: List[Dict[str, Any]] = []
            for rec in records:
                title = str(rec.get("title") or "Untitled").strip()
                pub_date = str(rec.get("publicationDate") or "").strip()
                year = pub_date[:4] if len(pub_date) >= 4 else "n/a"
                venue = str(rec.get("publicationName") or "").strip()
                doi = self._normalize_doi(rec.get("doi") or "")
                authors = ", ".join(
                    str(c.get("creator") or "").strip()
                    for c in (rec.get("creators") or [])[:5]
                    if isinstance(c, dict) and c.get("creator")
                )
                url_val = ""
                raw_urls = rec.get("url")
                if isinstance(raw_urls, list):
                    for item in raw_urls:
                        if isinstance(item, dict) and item.get("value"):
                            url_val = str(item["value"]).strip()
                            break
                elif isinstance(raw_urls, str):
                    url_val = raw_urls.strip()
                if not url_val and doi:
                    url_val = f"https://doi.org/{doi}"

                abstract_raw = rec.get("abstract")
                if isinstance(abstract_raw, dict):
                    abstract = str(abstract_raw.get("p") or "").strip()
                else:
                    abstract = str(abstract_raw or "").strip()

                parsed_papers.append({
                    "title": title,
                    "year": year,
                    "venue": venue,
                    "citations": None,
                    "doi": doi,
                    "url": url_val,
                    "authors": authors,
                    "abstract": abstract,
                })

            return self._format_papers_result(
                query, "springer", "springer-meta-v2", "papers from Springer Nature", parsed_papers, timestamp
            )
        except Exception as e:
            return self._error_result(query, "springer", "springer-meta-v2", str(e), timestamp)

    def _crossref_lookup(self, query: str) -> Dict[str, Any]:
        """Free academic paper search via Crossref Works API."""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        mailto = self.openalex_email or "research-assistant@local"
        try:
            resp = self._polite_get(
                "crossref",
                "https://api.crossref.org/works",
                params={
                    "query.bibliographic": query,
                    "rows": 10,
                    "mailto": mailto,
                },
                headers={
                    "Accept": "application/json",
                    "User-Agent": f"ResearchAssistant/3.8 (mailto:{mailto})",
                },
                timeout=45,
            )
            resp.raise_for_status()
            items = (resp.json().get("message") or {}).get("items") or []
            if not items:
                raise RuntimeError("Crossref returned no works")

            parsed_papers: List[Dict[str, Any]] = []
            for item in items:
                titles = item.get("title") or []
                title = str(titles[0] if titles else "Untitled").strip()

                year: Any = "n/a"
                for date_field in ("published-print", "published-online", "issued", "created"):
                    parts = (item.get(date_field) or {}).get("date-parts") or []
                    if parts and isinstance(parts[0], list) and parts[0]:
                        year = parts[0][0]
                        break

                containers = item.get("container-title") or []
                venue = str(containers[0] if containers else "").strip()
                cites = item.get("is-referenced-by-count")
                doi = self._normalize_doi(item.get("DOI") or "")
                url = str(item.get("URL") or (f"https://doi.org/{doi}" if doi else "")).strip()

                author_names = []
                for a in (item.get("author") or [])[:5]:
                    if not isinstance(a, dict):
                        continue
                    full = f"{a.get('given', '')} {a.get('family', '')}".strip() or str(a.get("name") or "").strip()
                    if full:
                        author_names.append(full)
                authors = ", ".join(author_names)

                raw_abs = str(item.get("abstract") or "").strip()
                abstract = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw_abs)).strip()

                parsed_papers.append({
                    "title": title,
                    "year": year,
                    "venue": venue,
                    "citations": cites,
                    "doi": doi,
                    "url": url,
                    "authors": authors,
                    "abstract": abstract,
                })

            return self._format_papers_result(
                query, "crossref", "crossref-works", "works from Crossref", parsed_papers, timestamp
            )
        except Exception as e:
            return self._error_result(query, "crossref", "crossref-works", str(e), timestamp)

    def _arxiv_lookup(self, query: str) -> Dict[str, Any]:
        """Free preprint search via arXiv Atom API."""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        search_query = query.strip()
        if not re.match(r"^(?:all|ti|au|abs|co|jr|cat|rn|id):", search_query):
            search_query = f"all:{search_query}"

        try:
            resp = self._polite_get(
                "arxiv",
                "https://export.arxiv.org/api/query",
                params={"search_query": search_query, "start": 0, "max_results": 10},
                headers={"Accept": "application/atom+xml, application/xml"},
                timeout=45,
            )
            resp.raise_for_status()

            atom_ns = "{http://www.w3.org/2005/Atom}"
            arxiv_ns = "{http://arxiv.org/schemas/atom}"
            root = ET.fromstring(resp.text)
            entries = root.findall(f"{atom_ns}entry")
            if not entries:
                raise RuntimeError("arXiv returned no entries")

            parsed_papers: List[Dict[str, Any]] = []
            for entry in entries:
                title = re.sub(r"\s+", " ", entry.findtext(f"{atom_ns}title") or "Untitled").strip()
                id_url = (entry.findtext(f"{atom_ns}id") or "").strip()
                published = (entry.findtext(f"{atom_ns}published") or "").strip()
                year = published[:4] if len(published) >= 4 else "n/a"
                abstract = re.sub(r"\s+", " ", entry.findtext(f"{atom_ns}summary") or "").strip()

                authors = ", ".join(
                    name.strip()
                    for a in entry.findall(f"{atom_ns}author")[:5]
                    if (name := (a.findtext(f"{atom_ns}name") or "")) and name.strip()
                )

                doi = self._normalize_doi(entry.findtext(f"{arxiv_ns}doi") or "")
                journal_ref = (entry.findtext(f"{arxiv_ns}journal_ref") or "").strip()
                cat_el = entry.find(f"{arxiv_ns}primary_category")
                primary_cat = cat_el.attrib.get("term", "") if cat_el is not None else ""
                venue = journal_ref or (f"arXiv:{primary_cat}" if primary_cat else "arXiv")

                url = ""
                for link_el in entry.findall(f"{atom_ns}link"):
                    if link_el.attrib.get("rel") == "alternate" and link_el.attrib.get("href"):
                        url = link_el.attrib["href"].strip()
                        break
                if not url:
                    url = id_url

                parsed_papers.append({
                    "title": title,
                    "year": year,
                    "venue": venue,
                    "citations": None,
                    "doi": doi,
                    "url": url,
                    "authors": authors,
                    "abstract": abstract,
                })

            return self._format_papers_result(
                query, "arxiv", "arxiv-atom-v1", "preprints from arXiv", parsed_papers, timestamp
            )
        except Exception as e:
            return self._error_result(query, "arxiv", "arxiv-atom-v1", str(e), timestamp)

    def _semantic_scholar_lookup(self, query: str) -> Dict[str, Any]:
        """Academic paper search via Semantic Scholar Graph API."""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        headers = {"Accept": "application/json"}
        s2_key = self.s2_key or os.getenv("SEMANTIC_SCHOLAR_API_KEY", "").strip()
        if s2_key:
            headers["x-api-key"] = s2_key
        try:
            url = "https://api.semanticscholar.org/graph/v1/paper/search"
            req_params = {
                "query": query,
                "limit": 10,
                "fields": "title,authors,year,venue,citationCount,externalIds,url,abstract",
            }
            resp = self._polite_get("semantic_scholar", url, params=req_params, headers=headers, timeout=45)
            resp.raise_for_status()
            papers = resp.json().get("data") or []
            if not papers:
                raise RuntimeError("Semantic Scholar returned no papers")

            parsed_papers: List[Dict[str, Any]] = []
            for paper in papers:
                ext_ids = paper.get("externalIds") or {}
                doi = self._normalize_doi(ext_ids.get("DOI") or "")
                parsed_papers.append({
                    "title": str(paper.get("title") or "Untitled"),
                    "year": paper.get("year") or "n/a",
                    "venue": str(paper.get("venue") or "").strip(),
                    "citations": paper.get("citationCount"),
                    "doi": doi,
                    "url": str(paper.get("url") or (f"https://doi.org/{doi}" if doi else "")),
                    "authors": ", ".join(
                        a.get("name", "") for a in (paper.get("authors") or [])[:5] if a.get("name")
                    ),
                    "abstract": str(paper.get("abstract") or "").strip(),
                })

            return self._format_papers_result(
                query, "semantic_scholar", "semanticscholar-graph-v1", "papers from Semantic Scholar", parsed_papers, timestamp
            )
        except Exception as e:
            return self._error_result(query, "semantic_scholar", "semanticscholar-graph-v1", str(e), timestamp)

    def _openalex_lookup(self, query: str) -> Dict[str, Any]:
        """Free academic search via OpenAlex Works API."""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        params: Dict[str, Any] = {"search": query, "per-page": 10}
        if self.openalex_email:
            params["mailto"] = self.openalex_email
            user_agent = f"ResearchAssistant/3.8 (mailto:{self.openalex_email})"
        else:
            user_agent = "ResearchAssistant/3.8"

        try:
            resp = self._polite_get(
                "openalex",
                "https://api.openalex.org/works",
                params=params,
                headers={"Accept": "application/json", "User-Agent": user_agent},
                timeout=45,
            )
            resp.raise_for_status()
            works = resp.json().get("results") or []
            if not works:
                raise RuntimeError("OpenAlex returned no works")

            parsed_papers: List[Dict[str, Any]] = []
            for work in works:
                doi_raw = str(work.get("doi") or "").strip()
                doi = self._normalize_doi(doi_raw)
                loc = work.get("primary_location") or {}
                parsed_papers.append({
                    "title": str(work.get("title") or "Untitled"),
                    "year": work.get("publication_year") or "n/a",
                    "venue": str(((loc.get("source") or {}).get("display_name")) or "").strip(),
                    "citations": work.get("cited_by_count"),
                    "doi": doi,
                    "url": str(work.get("id") or doi_raw or ""),
                    "authors": ", ".join(
                        (a.get("author") or {}).get("display_name", "")
                        for a in (work.get("authorships") or [])[:5]
                        if (a.get("author") or {}).get("display_name")
                    ),
                    "abstract": self._reconstruct_openalex_abstract(work.get("abstract_inverted_index")),
                })

            return self._format_papers_result(
                query, "openalex", "openalex-works", "works from OpenAlex", parsed_papers, timestamp
            )
        except Exception as e:
            return self._error_result(query, "openalex", "openalex-works", str(e), timestamp)

    def _tavily_lookup(self, query: str) -> Dict[str, Any]:
        """Web/literature search via Tavily Search API."""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        tavily_key = os.getenv("TAVILY_API_KEY", "").strip()
        if not tavily_key:
            return {
                "success": False,
                "query": query,
                "error": "TAVILY_API_KEY not set",
                "timestamp": timestamp,
                "backend": "tavily",
                "model": "tavily-advanced",
            }
        try:
            resp = requests.post(
                "https://api.tavily.com/search",
                json={
                    "api_key": tavily_key,
                    "query": query,
                    "search_depth": "advanced",
                    "include_answer": True,
                    "max_results": 10,
                },
                timeout=60,
            )
            resp.raise_for_status()
            payload = resp.json()
            lines: List[str] = []
            answer = (payload.get("answer") or "").strip()
            if answer:
                lines.append(answer)
            sources: List[Dict[str, Any]] = []
            for idx, item in enumerate(payload.get("results") or [], 1):
                url = str(item.get("url") or "")
                title = str(item.get("title") or "Untitled")
                snippet = str(item.get("content") or "").strip()
                lines.append(f"### [{idx}] {title}\n- URL: {url}\n{snippet}")
                if url:
                    sources.append({"type": "source", "title": title, "url": url})
            content = "\n\n".join(lines).strip()
            if not content:
                raise RuntimeError("Tavily returned empty results")
            return {
                "success": True,
                "query": query,
                "response": content,
                "citations": self._extract_citations_from_text(content),
                "sources": sources,
                "timestamp": timestamp,
                "backend": "tavily",
                "model": "tavily-advanced",
            }
        except Exception as e:
            return {
                "success": False,
                "query": query,
                "error": str(e),
                "timestamp": timestamp,
                "backend": "tavily",
                "model": "tavily-advanced",
            }

    def _run_backend(self, backend: str, query: str) -> Dict[str, Any]:
        if backend == "parallel":
            return self._parallel_lookup(query)
        if backend == "perplexity":
            return self._perplexity_lookup(query)
        if backend == "elsevier":
            return self._elsevier_lookup(query)
        if backend == "springer":
            return self._springer_lookup(query)
        if backend == "semantic_scholar":
            return self._semantic_scholar_lookup(query)
        if backend == "openalex":
            return self._openalex_lookup(query)
        if backend == "crossref":
            return self._crossref_lookup(query)
        if backend == "arxiv":
            return self._arxiv_lookup(query)
        if backend == "tavily":
            return self._tavily_lookup(query)
        return self._error_result(query, backend, backend, f"Unknown backend: {backend}")

    def lookup(self, query: str) -> Dict[str, Any]:
        """Perform a research lookup, routing to the best backend with automatic fallbacks."""
        primary = self._select_backend(query)
        print(f"[Research] Backend: {primary} | Query: {query[:80]}...", file=sys.stderr)
        result = self._run_backend(primary, query)
        if result.get("success") or self.force_backend:
            return result

        errors = [f"{primary}: {result.get('error', 'failed')}"]
        prev_backend = primary
        prev_error = result.get("error", "failed")
        if self.elsevier_available or self.springer_available:
            fallbacks: List[str] = []
            if self.elsevier_available:
                fallbacks.append("elsevier")
            if self.springer_available:
                fallbacks.append("springer")
            fallbacks.extend(["openalex", "crossref", "semantic_scholar", "arxiv"])
        else:
            fallbacks = ["semantic_scholar", "openalex", "crossref", "arxiv"]
        if self.tavily_available:
            fallbacks.append("tavily")
        for fb in fallbacks:
            if fb == primary:
                continue
            print(f"[Research] {prev_backend} failed ({prev_error}); falling back to {fb}...", file=sys.stderr)
            fb_result = self._run_backend(fb, query)
            if fb_result.get("success"):
                return fb_result
            prev_backend = fb
            prev_error = fb_result.get("error", "failed")
            errors.append(f"{fb}: {prev_error}")

        result["error"] = "; ".join(errors)
        return result

    def batch_lookup(self, queries: List[str], delay: float = 1.0) -> List[Dict[str, Any]]:
        """Perform multiple research lookups with delay between requests."""
        results = []
        for i, query in enumerate(queries):
            if i > 0 and delay > 0:
                time.sleep(delay)
            result = self.lookup(query)
            results.append(result)
            print(f"[Research] Completed query {i+1}/{len(queries)}: {query[:50]}...", file=sys.stderr)
        return results


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    """Command-line interface for the research lookup tool."""
    import argparse

    parser = argparse.ArgumentParser(
        description="Research Information Lookup Tool (Parallel Chat API + Perplexity)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # General research (uses Parallel Chat API, core model)
  python research_lookup.py "latest advances in quantum computing 2025"

  # Academic paper search (auto-routes to Perplexity)
  python research_lookup.py "find papers on CRISPR gene editing clinical trials"

  # Force a specific backend
  python research_lookup.py "topic" --force-backend parallel
  python research_lookup.py "topic" --force-backend perplexity

  # Save output to file
  python research_lookup.py "topic" -o results.txt

  # JSON output
  python research_lookup.py "topic" --json -o results.json
        """,
    )
    parser.add_argument("query", nargs="?", help="Research query to look up")
    parser.add_argument("--batch", nargs="+", help="Run multiple queries")
    parser.add_argument(
        "--force-backend", "--backend",
        dest="force_backend",
        choices=[
            "parallel",
            "perplexity",
            "elsevier",
            "springer",
            "semantic_scholar",
            "openalex",
            "crossref",
            "arxiv",
            "tavily",
        ],
        help="Force a specific backend (default: auto-select with fallbacks)",
    )
    parser.add_argument("-o", "--output", help="Write output to file")
    parser.add_argument("--json", action="store_true", help="Output as JSON")
    parser.add_argument("--model-info", action="store_true", help="Print configured lookup backends and exit")

    args = parser.parse_args()

    if args.model_info:
        rl = ResearchLookup(force_backend=args.force_backend)
        info = {
            "parallel": rl.parallel_available,
            "perplexity": rl.perplexity_available,
            "elsevier": rl.elsevier_available,
            "springer": rl.springer_available,
            "semantic_scholar": rl.semantic_scholar_available,
            "openalex": rl.openalex_available,
            "crossref": rl.crossref_available,
            "arxiv": rl.arxiv_available,
            "tavily": rl.tavily_available,
        }
        print(json.dumps(info, indent=2, ensure_ascii=False))
        return 0

    output_file = None

    def write_output(text):
        if output_file:
            output_file.write(text + "\n")
        else:
            print(text)

    if not args.query and not args.batch:
        parser.print_help()
        return 1

    try:
        research = ResearchLookup(force_backend=args.force_backend)

        if args.batch:
            print(f"Running batch research for {len(args.batch)} queries...", file=sys.stderr)
            results = research.batch_lookup(args.batch)
        else:
            print(f"Researching: {args.query}", file=sys.stderr)
            results = [research.lookup(args.query)]

        if not any(r.get("success") for r in results):
            for i, result in enumerate(results):
                print(f"Error in query {i+1}: {result.get('error', 'Unknown error')}", file=sys.stderr)
            return 1

        if args.output:
            Path(args.output).parent.mkdir(parents=True, exist_ok=True)
            output_file = open(args.output, "w", encoding="utf-8")

        if args.json:
            write_output(json.dumps(results, indent=2, ensure_ascii=False, default=str))
            return 0 if all(r.get("success") for r in results) else 1

        for i, result in enumerate(results):
            if result["success"]:
                write_output(f"\n{'='*80}")
                write_output(f"Query {i+1}: {result['query']}")
                write_output(f"Timestamp: {result['timestamp']}")
                write_output(f"Backend: {result.get('backend', 'unknown')} | Model: {result.get('model', 'unknown')}")
                write_output(f"{'='*80}")
                write_output(result["response"])

                sources = result.get("sources", [])
                if sources:
                    write_output(f"\nSources ({len(sources)}):")
                    for j, source in enumerate(sources):
                        title = source.get("title", "Untitled")
                        url = source.get("url", "")
                        date = source.get("date", "")
                        date_str = f" ({date})" if date else ""
                        write_output(f"  [{j+1}] {title}{date_str}")
                        if url:
                            write_output(f"      {url}")

                citations = result.get("citations", [])
                text_citations = [c for c in citations if c.get("type") in ("doi", "url")]
                if text_citations:
                    write_output(f"\nAdditional References ({len(text_citations)}):")
                    for j, citation in enumerate(text_citations):
                        if citation.get("type") == "doi":
                            write_output(f"  [{j+1}] DOI: {citation.get('doi', '')} - {citation.get('url', '')}")
                        elif citation.get("type") == "url":
                            write_output(f"  [{j+1}] {citation.get('url', '')}")

                if result.get("usage"):
                    write_output(f"\nUsage: {result['usage']}")
            else:
                print(f"Error in query {i+1}: {result.get('error', 'Unknown error')}", file=sys.stderr)

        return 0 if all(r.get("success") for r in results) else 1

    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    finally:
        if output_file:
            output_file.close()


if __name__ == "__main__":
    sys.exit(main())
