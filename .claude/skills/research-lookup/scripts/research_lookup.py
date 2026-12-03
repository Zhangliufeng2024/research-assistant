#!/usr/bin/env python3
"""
Research Information Lookup Tool

Routes research queries to the best backend:
  - Parallel Chat API (core model): Default for all general research queries
  - Perplexity sonar-pro-search (via LLM API): Academic-specific paper searches

Environment variables:
  PARALLEL_API_KEY    - Required for Parallel Chat API (primary backend)
  LLM_API_KEY         - Required for Perplexity academic searches (fallback)
  LLM_BASE_URL        - Base URL for LLM API (optional)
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
import requests
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional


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
                          'semantic_scholar', 'openalex', or 'tavily').
                          If None, backend is auto-selected based on query content.
        """
        _load_skill_env(__file__)
        self.force_backend = force_backend
        self.parallel_available = bool(os.getenv("PARALLEL_API_KEY", "").strip())
        openrouter_key = os.getenv("OPENROUTER_API_KEY", "").strip()
        llm_base = os.getenv("LLM_BASE_URL", "").strip().lower()
        llm_key = os.getenv("LLM_API_KEY", "").strip()
        self.perplexity_available = bool(openrouter_key or (llm_key and "openrouter.ai" in llm_base))
        self.tavily_available = bool(os.getenv("TAVILY_API_KEY", "").strip())
        self.semantic_scholar_available = True
        self.openalex_available = True

    def _select_backend(self, query: str) -> str:
        """Select the best backend for a query."""
        if self.force_backend:
            return self.force_backend

        query_lower = query.lower()
        is_academic = any(kw in query_lower for kw in self.ACADEMIC_KEYWORDS)

        if is_academic and self.perplexity_available:
            return "perplexity"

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
    # Public API
    # ------------------------------------------------------------------

    def _semantic_scholar_lookup(self, query: str) -> Dict[str, Any]:
        """Academic paper search via Semantic Scholar Graph API."""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        headers = {"Accept": "application/json"}
        s2_key = os.getenv("SEMANTIC_SCHOLAR_API_KEY", "").strip()
        if s2_key:
            headers["x-api-key"] = s2_key
        try:
            url = "https://api.semanticscholar.org/graph/v1/paper/search"
            req_params = {
                "query": query,
                "limit": 10,
                "fields": "title,authors,year,venue,citationCount,externalIds,url,abstract",
            }
            resp = requests.get(url, params=req_params, headers=headers, timeout=45)
            if resp.status_code == 429:
                time.sleep(1.5)
                resp = requests.get(url, params=req_params, headers=headers, timeout=45)
            resp.raise_for_status()
            papers = resp.json().get("data") or []
            if not papers:
                raise RuntimeError("Semantic Scholar returned no papers")
            lines = [f"Found {len(papers)} papers from Semantic Scholar:\n"]
            sources: List[Dict[str, Any]] = []
            citations: List[Dict[str, str]] = []
            for idx, paper in enumerate(papers, 1):
                title = str(paper.get("title") or "Untitled")
                year = paper.get("year") or "n/a"
                venue = str(paper.get("venue") or "").strip()
                cites = paper.get("citationCount")
                ext_ids = paper.get("externalIds") or {}
                doi = str(ext_ids.get("DOI") or "").strip()
                url = str(paper.get("url") or (f"https://doi.org/{doi}" if doi else ""))
                authors = ", ".join(a.get("name", "") for a in (paper.get("authors") or [])[:5] if a.get("name"))
                abstract = str(paper.get("abstract") or "").strip()
                meta_parts = [f"Year: {year}"]
                if venue:
                    meta_parts.append(f"Venue: {venue}")
                if cites is not None:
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
                "backend": "semantic_scholar",
                "model": "semanticscholar-graph-v1",
            }
        except Exception as e:
            return {
                "success": False,
                "query": query,
                "error": str(e),
                "timestamp": timestamp,
                "backend": "semantic_scholar",
                "model": "semanticscholar-graph-v1",
            }

    def _openalex_lookup(self, query: str) -> Dict[str, Any]:
        """Free academic search via OpenAlex Works API."""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            resp = requests.get(
                "https://api.openalex.org/works",
                params={"search": query, "per-page": 10},
                headers={"Accept": "application/json", "User-Agent": "ResearchAssistant/3.7"},
                timeout=45,
            )
            resp.raise_for_status()
            works = resp.json().get("results") or []
            if not works:
                raise RuntimeError("OpenAlex returned no works")
            lines = [f"Found {len(works)} works from OpenAlex:\n"]
            sources: List[Dict[str, Any]] = []
            citations: List[Dict[str, str]] = []
            for idx, work in enumerate(works, 1):
                title = str(work.get("title") or "Untitled")
                year = work.get("publication_year") or "n/a"
                cited = work.get("cited_by_count")
                doi_raw = str(work.get("doi") or "").strip()
                doi = doi_raw.removeprefix("https://doi.org/").removeprefix("http://doi.org/")
                loc = work.get("primary_location") or {}
                venue = str(((loc.get("source") or {}).get("display_name")) or "").strip()
                url = str(work.get("id") or doi_raw or "")
                authors = ", ".join(
                    (a.get("author") or {}).get("display_name", "")
                    for a in (work.get("authorships") or [])[:5]
                    if (a.get("author") or {}).get("display_name")
                )
                inv = work.get("abstract_inverted_index") or {}
                abstract = ""
                if isinstance(inv, dict) and inv:
                    pairs = [(pos, token) for token, positions in inv.items() for pos in positions]
                    pairs.sort(key=lambda item: item[0])
                    abstract = " ".join(token for _, token in pairs[:120])
                meta_parts = [f"Year: {year}"]
                if venue:
                    meta_parts.append(f"Venue: {venue}")
                if cited is not None:
                    meta_parts.append(f"Citations: {cited}")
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
                "backend": "openalex",
                "model": "openalex-works",
            }
        except Exception as e:
            return {
                "success": False,
                "query": query,
                "error": str(e),
                "timestamp": timestamp,
                "backend": "openalex",
                "model": "openalex-works",
            }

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
        if backend == "semantic_scholar":
            return self._semantic_scholar_lookup(query)
        if backend == "openalex":
            return self._openalex_lookup(query)
        if backend == "tavily":
            return self._tavily_lookup(query)
        return {
            "success": False,
            "query": query,
            "error": f"Unknown backend: {backend}",
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "backend": backend,
            "model": backend,
        }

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
        fallbacks = ["semantic_scholar", "openalex"]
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
        choices=["parallel", "perplexity", "semantic_scholar", "openalex", "tavily"],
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
            "semantic_scholar": rl.semantic_scholar_available,
            "openalex": rl.openalex_available,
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
