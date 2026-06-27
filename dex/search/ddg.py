"""
DuckDuckGo search — free, unlimited, no API key.
Primary search provider for job discovery.
"""

import asyncio
from dex.utils.logger import get_logger, Timer

log = get_logger("search")


async def search(query: str, max_results: int = 50) -> list[dict]:
    """General web search via DDG. max_results up to 50 per query."""
    with Timer() as t:
        results = await asyncio.to_thread(_search_sync, query, max_results)
    log.info("ddg_search", query=query[:60], results=len(results), latency_ms=t.latency_ms)
    return results


async def search_jobs(query: str, max_results: int = 30) -> list[dict]:
    """Search for job postings via DDG. Returns normalized job dicts."""
    search_queries = [
        f"{query} jobs hiring",
        f"{query} careers open positions",
    ]

    all_results = []
    for q in search_queries:
        raw = await search(q, max_results=max_results)
        for r in raw:
            all_results.append({
                "title": r.get("title", ""),
                "company": _extract_company(r.get("title", ""), r.get("href", "")),
                "url": r.get("href", ""),
                "description": r.get("body", ""),
                "location": "",
                "salary": "",
                "source": "google_jobs",
                "easy_apply": False,
            })

    return all_results


def _search_sync(query: str, max_results: int) -> list[dict]:
    """Synchronous DDG search (run in thread)."""
    try:
        try:
            from ddgs import DDGS
        except ImportError:
            from duckduckgo_search import DDGS
        with DDGS() as ddgs:
            results = list(ddgs.text(query, max_results=max_results))
        return results
    except Exception as e:
        log.warning("ddg_error", error=str(e))
        return []


def _extract_company(title: str, url: str) -> str:
    """Best-effort company extraction from title/URL."""
    # Common patterns: "Role at Company" or "Role - Company"
    for sep in [" at ", " @ ", " - ", " | "]:
        if sep in title:
            return title.split(sep, 1)[1].strip().split(" - ")[0].split(" | ")[0].strip()
    # Fallback: domain name
    from urllib.parse import urlparse
    try:
        netloc = urlparse(url).netloc.replace("www.", "")
        domain = netloc.split(".")[0] if netloc else ""
        return domain.capitalize() if domain else "Unknown"
    except Exception:
        return "Unknown"
