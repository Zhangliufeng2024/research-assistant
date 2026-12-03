#!/usr/bin/env python3
"""
Parallel Web Systems API Client

Provides web search, URL content extraction, and deep research capabilities
using the Parallel Web Systems APIs (https://docs.parallel.ai).

Primary interface: Parallel Chat API (OpenAI-compatible) for search and research.
Secondary interface: Extract API for URL verification and special cases.

Main classes:
  - ParallelChat:         Core Chat API client (base/core models)
  - ParallelSearch:       Web search via Chat API (base model)
  - ParallelDeepResearch: Deep research via Chat API (core model)
  - ParallelExtract:      URL content extraction (Extract API, verification only)

Environment variable required:
  PARALLEL_API_KEY - Your Parallel API key from https://platform.parallel.ai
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
import argparse
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

# Load .env from workspace, script ancestors, or global ResearchAssistant config
_SHARED_DIR = Path(__file__).resolve().parents[2] / "_shared"
if str(_SHARED_DIR) not in sys.path:
    sys.path.insert(0, str(_SHARED_DIR))
from skill_runtime import load_skill_env as _load_env  # noqa: E402

_load_env(__file__)


def _get_api_key():
    """Validate and return the Parallel API key (or empty when Tavily fallback is configured)."""
    _load_env(__file__)
    api_key = os.getenv("PARALLEL_API_KEY", "").strip()
    if not api_key and not os.getenv("TAVILY_API_KEY", "").strip():
        raise ValueError(
            "PARALLEL_API_KEY environment variable not set.\n"
            "Get your key at https://platform.parallel.ai and set it:\n"
            "  export PARALLEL_API_KEY='your_key_here'"
        )
    return api_key


def _get_extract_client():
    """Create and return a Parallel SDK client for the Extract API, or None if SDK absent."""
    try:
        from parallel import Parallel
        return Parallel(api_key=_get_api_key())
    except ImportError:
        return None


class ParallelChat:
    """Core client for the Parallel Chat API.

    OpenAI-compatible chat completions endpoint that performs web research
    and returns synthesized responses with citations.

    Models:
      - base  : Standard research, factual queries (15-100s latency)
      - core  : Complex research, multi-source synthesis (60s-5min latency)
    """

    CHAT_BASE_URL = "https://api.parallel.ai"

    def __init__(self):
        self.api_key = _get_api_key()

    def _tavily_fallback(self, user_message: str, timestamp: str) -> Optional[Dict[str, Any]]:
        import requests

        tavily_key = os.getenv("TAVILY_API_KEY", "").strip()
        if not tavily_key:
            return None
        try:
            print("[Parallel Chat] Falling back to Tavily Search API...", file=sys.stderr)
            resp = requests.post(
                "https://api.tavily.com/search",
                json={
                    "api_key": tavily_key,
                    "query": user_message,
                    "search_depth": "advanced",
                    "include_answer": True,
                    "max_results": 8,
                },
                timeout=60,
            )
            resp.raise_for_status()
            payload = resp.json()
            parts: List[str] = []
            answer = (payload.get("answer") or "").strip()
            if answer:
                parts.append(answer)
            sources: List[Dict[str, str]] = []
            for idx, item in enumerate(payload.get("results") or [], 1):
                url = str(item.get("url") or "")
                title = str(item.get("title") or "Untitled")
                snippet = str(item.get("content") or "").strip()
                if url:
                    sources.append({"type": "source", "url": url, "title": title, "excerpts": [snippet] if snippet else []})
                parts.append(f"[{idx}] {title}\nURL: {url}\n{snippet}")
            content = "\n\n".join(parts).strip()
            if not content:
                return None
            return {
                "success": True,
                "content": content,
                "sources": sources,
                "citation_count": len(sources),
                "model": "tavily-fallback",
                "timestamp": timestamp,
            }
        except Exception as tav_exc:
            print(f"[Parallel Chat] Tavily fallback failed: {tav_exc}", file=sys.stderr)
            return None

    def query(
        self,
        user_message: str,
        system_message: Optional[str] = None,
        model: str = "base",
    ) -> Dict[str, Any]:
        """Send a query to the Parallel Chat API.

        Args:
            user_message: The research query or question.
            system_message: Optional system prompt to guide response style.
            model: Chat model to use ('base' or 'core').

        Returns:
            Dict with 'content' (response text), 'sources' (citations), and metadata.
        """
        import requests

        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        messages = []
        if system_message:
            messages.append({"role": "system", "content": system_message})
        messages.append({"role": "user", "content": user_message})

        if not self.api_key:
            fb = self._tavily_fallback(user_message, timestamp)
            if fb is not None:
                return fb
            return {"success": False, "error": "PARALLEL_API_KEY not set", "model": model, "timestamp": timestamp}

        try:
            print(f"[Parallel Chat] Querying model={model}...", file=sys.stderr)

            resp = requests.post(
                f"{self.CHAT_BASE_URL}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "messages": messages,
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

            sources = self._extract_basis(response)

            return {
                "success": True,
                "content": content,
                "sources": sources,
                "citation_count": len(sources),
                "model": model,
                "timestamp": timestamp,
            }

        except Exception as e:
            fb = self._tavily_fallback(user_message, timestamp)
            if fb is not None:
                return fb
            return {
                "success": False,
                "error": str(e),
                "model": model,
                "timestamp": timestamp,
            }

    def _extract_basis(self, response) -> List[Dict[str, str]]:
        """Extract citation sources from the Chat API research basis."""
        sources = []
        basis = response.get("basis") if isinstance(response, dict) else getattr(response, "basis", None)
        if not basis:
            return sources

        seen_urls = set()
        if isinstance(basis, list):
            for item in basis:
                citations = (
                    item.get("citations", []) if isinstance(item, dict)
                    else getattr(item, "citations", None) or []
                )
                for cit in citations:
                    url = cit.get("url", "") if isinstance(cit, dict) else getattr(cit, "url", "")
                    if url and url not in seen_urls:
                        seen_urls.add(url)
                        title = cit.get("title", "") if isinstance(cit, dict) else getattr(cit, "title", "")
                        excerpts = cit.get("excerpts", []) if isinstance(cit, dict) else getattr(cit, "excerpts", [])
                        sources.append({
                            "type": "source",
                            "url": url,
                            "title": title,
                            "excerpts": excerpts,
                        })

        return sources


class ParallelSearch:
    """Web search using the Parallel Chat API (base model).

    Sends a search query to the Chat API which performs web research and
    returns a synthesized summary with cited sources.
    """

    SYSTEM_PROMPT = (
        "You are a web research assistant. Search the web and synthesize information "
        "about the user's query. Provide a clear, well-organized summary with:\n"
        "- Key facts, data points, and statistics\n"
        "- Specific names, dates, and numbers when available\n"
        "- Multiple perspectives if the topic is debated\n"
        "Cite your sources inline. Be comprehensive but concise."
    )

    def __init__(self):
        self.chat = ParallelChat()

    def search(
        self,
        objective: str,
        model: str = "base",
    ) -> Dict[str, Any]:
        """Execute a web search via the Chat API.

        Args:
            objective: Natural language description of the search goal.
            model: Chat model to use ('base' or 'core', default 'base').

        Returns:
            Dict with 'response' (synthesized text), 'sources', and metadata.
        """
        result = self.chat.query(
            user_message=objective,
            system_message=self.SYSTEM_PROMPT,
            model=model,
        )

        if not result["success"]:
            return {
                "success": False,
                "objective": objective,
                "error": result.get("error", "Unknown error"),
                "timestamp": result["timestamp"],
            }

        return {
            "success": True,
            "objective": objective,
            "response": result["content"],
            "sources": result["sources"],
            "citation_count": result["citation_count"],
            "model": result["model"],
            "backend": "parallel-chat",
            "timestamp": result["timestamp"],
        }


class ParallelExtract:
    """Extract clean content from URLs using Parallel's Extract API.

    Converts any public URL into clean, LLM-optimized markdown.
    Use for citation verification and special cases only.
    For general research, use ParallelSearch or ParallelDeepResearch instead.
    """

    def __init__(self):
        self.client = _get_extract_client()

    def extract(
        self,
        urls: List[str],
        objective: Optional[str] = None,
        excerpts: bool = True,
        full_content: bool = False,
    ) -> Dict[str, Any]:
        """Extract content from one or more URLs.

        Args:
            urls: List of URLs to extract content from.
            objective: Optional objective to focus extraction.
            excerpts: Whether to return focused excerpts (default True).
            full_content: Whether to return full page content (default False).

        Returns:
            Dict with 'results' list containing url, title, excerpts/content.
        """
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        kwargs = {
            "urls": urls,
            "excerpts": excerpts,
            "full_content": full_content,
        }
        if objective:
            kwargs["objective"] = objective

        try:
            if self.client is not None:
                response = self.client.beta.extract(**kwargs)
                raw_results = getattr(response, "results", None) or []
                raw_errors = getattr(response, "errors", None) or []
                extract_id = getattr(response, "extract_id", None)
            else:
                import requests

                resp = requests.post(
                    "https://api.parallel.ai/v1beta/extract",
                    headers={
                        "x-api-key": _get_api_key(),
                        "Content-Type": "application/json",
                    },
                    json=kwargs,
                    timeout=120,
                )
                resp.raise_for_status()
                response = resp.json()
                raw_results = response.get("results") or []
                raw_errors = response.get("errors") or []
                extract_id = response.get("extract_id")

            results = []
            for r in raw_results:
                if isinstance(r, dict):
                    result = {
                        "url": r.get("url", ""),
                        "title": r.get("title", ""),
                        "publish_date": r.get("publish_date"),
                        "excerpts": r.get("excerpts", []),
                        "full_content": r.get("full_content"),
                    }
                else:
                    result = {
                        "url": getattr(r, "url", ""),
                        "title": getattr(r, "title", ""),
                        "publish_date": getattr(r, "publish_date", None),
                        "excerpts": getattr(r, "excerpts", []),
                        "full_content": getattr(r, "full_content", None),
                    }
                results.append(result)

            errors = [str(e) for e in raw_errors]

            return {
                "success": True,
                "urls": urls,
                "results": results,
                "errors": errors,
                "timestamp": timestamp,
                "extract_id": extract_id,
            }

        except Exception as e:
            return {
                "success": False,
                "urls": urls,
                "error": str(e),
                "timestamp": timestamp,
            }


class ParallelDeepResearch:
    """Deep research using the Parallel Chat API (core model).

    Sends complex research queries to the Chat API which performs
    multi-source web research and returns comprehensive reports with citations.
    """

    SYSTEM_PROMPT = (
        "You are a deep research analyst. Provide a comprehensive, well-structured "
        "research report on the user's topic. Include:\n"
        "- Executive summary of key findings\n"
        "- Detailed analysis organized by themes\n"
        "- Specific data, statistics, and quantitative evidence\n"
        "- Multiple authoritative sources\n"
        "- Implications and future outlook where relevant\n"
        "Use markdown formatting with clear section headers. "
        "Cite all sources inline."
    )

    def __init__(self):
        self.chat = ParallelChat()

    def research(
        self,
        query: str,
        model: str = "core",
        system_prompt: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Run deep research via the Chat API.

        Args:
            query: The research question or topic.
            model: Chat model to use ('base' or 'core', default 'core').
            system_prompt: Optional override for the system prompt.

        Returns:
            Dict with 'response' (markdown report), 'citations', and metadata.
        """
        result = self.chat.query(
            user_message=query,
            system_message=system_prompt or self.SYSTEM_PROMPT,
            model=model,
        )

        if not result["success"]:
            return {
                "success": False,
                "query": query,
                "error": result.get("error", "Unknown error"),
                "model": model,
                "timestamp": result["timestamp"],
            }

        return {
            "success": True,
            "query": query,
            "response": result["content"],
            "output": result["content"],
            "citations": result["sources"],
            "sources": result["sources"],
            "citation_count": result["citation_count"],
            "model": model,
            "backend": "parallel-chat",
            "timestamp": result["timestamp"],
        }


# ---------------------------------------------------------------------------
# CLI Interface
# ---------------------------------------------------------------------------

def _print_search_results(result: Dict[str, Any], output_file=None):
    """Print search results (synthesized summary + sources)."""
    def write(text):
        if output_file:
            output_file.write(text + "\n")
        else:
            print(text)

    if not result["success"]:
        write(f"Error: {result.get('error', 'Unknown error')}")
        return

    write(f"\n{'='*80}")
    write(f"Search: {result['objective']}")
    write(f"Model: {result['model']} | Time: {result['timestamp']}")
    write(f"{'='*80}\n")

    write(result.get("response", "No response received."))

    sources = result.get("sources", [])
    if sources:
        write(f"\n\n{'='*40} SOURCES {'='*40}")
        for i, src in enumerate(sources):
            title = src.get("title", "Untitled")
            url = src.get("url", "")
            write(f"  [{i+1}] {title}")
            if url:
                write(f"      {url}")


def _print_extract_results(result: Dict[str, Any], output_file=None):
    """Pretty-print extract results."""
    def write(text):
        if output_file:
            output_file.write(text + "\n")
        else:
            print(text)

    if not result["success"]:
        write(f"Error: {result.get('error', 'Unknown error')}")
        return

    write(f"\n{'='*80}")
    write(f"Extracted from: {', '.join(result['urls'])}")
    write(f"Time: {result['timestamp']}")
    write(f"{'='*80}")

    for i, r in enumerate(result["results"]):
        write(f"\n--- [{i+1}] {r['title']} ---")
        write(f"URL: {r['url']}")
        if r.get("full_content"):
            write(f"\n{r['full_content']}")
        elif r.get("excerpts"):
            for j, excerpt in enumerate(r["excerpts"]):
                write(f"\nExcerpt {j+1}:")
                write(excerpt[:2000] if len(excerpt) > 2000 else excerpt)

    if result.get("errors"):
        write(f"\nErrors: {result['errors']}")


def _print_research_results(result: Dict[str, Any], output_file=None):
    """Print deep research results (report + sources)."""
    def write(text):
        if output_file:
            output_file.write(text + "\n")
        else:
            print(text)

    if not result["success"]:
        write(f"Error: {result.get('error', 'Unknown error')}")
        return

    write(f"\n{'='*80}")
    query_display = result['query'][:100]
    if len(result['query']) > 100:
        query_display += "..."
    write(f"Research: {query_display}")
    write(f"Model: {result['model']} | Citations: {result.get('citation_count', 0)} | Time: {result['timestamp']}")
    write(f"{'='*80}\n")

    write(result.get("response", result.get("output", "No output received.")))

    citations = result.get("citations", result.get("sources", []))
    if citations:
        write(f"\n\n{'='*40} SOURCES {'='*40}")
        seen_urls = set()
        for cit in citations:
            url = cit.get("url", "")
            if url and url not in seen_urls:
                seen_urls.add(url)
                title = cit.get("title", "Untitled")
                write(f"  [{len(seen_urls)}] {title}")
                write(f"      {url}")


def main():
    parser = argparse.ArgumentParser(
        description="Parallel Web Systems API Client - Search, Extract, and Deep Research",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python parallel_web.py search "latest advances in quantum computing"
  python parallel_web.py search "climate policy 2025" --model core
  python parallel_web.py extract "https://example.com" --objective "key findings"
  python parallel_web.py research "comprehensive analysis of EV battery market"
  python parallel_web.py research "compare mRNA vs protein subunit vaccines" --model base
  python parallel_web.py research "AI regulation landscape 2025" -o report.md
        """,
    )

    subparsers = parser.add_subparsers(dest="command", help="API command")

    # --- search subcommand ---
    search_parser = subparsers.add_parser("search", help="Web search via Chat API (synthesized results)")
    search_parser.add_argument("objective", help="Natural language search objective")
    search_parser.add_argument("--model", default="base", choices=["base", "core"],
                               help="Chat model to use (default: base)")
    search_parser.add_argument("-o", "--output", help="Write output to file")
    search_parser.add_argument("--json", action="store_true", help="Output as JSON")

    # --- extract subcommand ---
    extract_parser = subparsers.add_parser("extract", help="Extract content from URLs (verification only)")
    extract_parser.add_argument("urls", nargs="+", help="One or more URLs to extract")
    extract_parser.add_argument("--objective", help="Objective to focus extraction")
    extract_parser.add_argument("--full-content", action="store_true", help="Return full page content")
    extract_parser.add_argument("-o", "--output", help="Write output to file")
    extract_parser.add_argument("--json", action="store_true", help="Output as JSON")

    # --- research subcommand ---
    research_parser = subparsers.add_parser("research", help="Deep research via Chat API (comprehensive report)")
    research_parser.add_argument("query", help="Research question or topic")
    research_parser.add_argument("--model", default="core", choices=["base", "core"],
                                 help="Chat model to use (default: core)")
    research_parser.add_argument("-o", "--output", help="Write output to file")
    research_parser.add_argument("--json", action="store_true", help="Output as JSON")

    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        return 1

    output_file = None
    try:
        if args.command == "search":
            searcher = ParallelSearch()
            result = searcher.search(
                objective=args.objective,
                model=args.model,
            )
        elif args.command == "extract":
            extractor = ParallelExtract()
            result = extractor.extract(
                urls=args.urls,
                objective=args.objective,
                full_content=args.full_content,
            )
        elif args.command == "research":
            researcher = ParallelDeepResearch()
            result = researcher.research(
                query=args.query,
                model=args.model,
            )
        else:
            return 1

        if not result.get("success"):
            print(f"Error: {result.get('error', 'Unknown error')}", file=sys.stderr)
            return 1

        if hasattr(args, "output") and args.output:
            Path(args.output).parent.mkdir(parents=True, exist_ok=True)
            output_file = open(args.output, "w", encoding="utf-8")

        if args.json:
            text = json.dumps(result, indent=2, ensure_ascii=False, default=str)
            (output_file or sys.stdout).write(text + "\n")
        elif args.command == "search":
            _print_search_results(result, output_file)
        elif args.command == "extract":
            _print_extract_results(result, output_file)
        elif args.command == "research":
            _print_research_results(result, output_file)

        return 0

    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    finally:
        if output_file:
            output_file.close()


if __name__ == "__main__":
    sys.exit(main())
