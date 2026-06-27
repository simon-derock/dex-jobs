"""
Tavily — AI-optimized search with content extraction.
Free: 1,000 credits/month. Keys from vault.
"""

import httpx
from dex.utils.logger import get_logger, Timer

log = get_logger("search")

BASE_URL = "https://api.tavily.com"


async def search(query: str, max_results: int = 5, include_raw: bool = False) -> list[dict]:
    """AI-optimized search via Tavily. Key from vault."""
    from dex.scraping.vault import get_active_key, track_usage
    from dex.storage.config_engine import get_config
    api_key = await get_active_key("tavily")
    if not api_key:
        return []

    timeout = get_config("http:tavily_timeout", 20.0)
    try:
        with Timer() as t:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    f"{BASE_URL}/search",
                    json={
                        "api_key": api_key,
                        "query": query,
                        "max_results": max_results,
                        "include_raw_content": include_raw,
                        "search_depth": "basic",
                    },
                )
                if resp.status_code == 429 or resp.status_code >= 500:
                    from dex.scraping.vault import rotate_on_error
                    await rotate_on_error("tavily")
                    log.warning("tavily_rotated", status=resp.status_code)
                    return []
                resp.raise_for_status()
                data = resp.json()
    except httpx.HTTPStatusError as e:
        log.warning("tavily_http_error", error=str(e))
        return []

    results = []
    for item in data.get("results", []):
        results.append({
            "title": item.get("title", ""),
            "url": item.get("url", ""),
            "body": item.get("content", ""),
            "raw": item.get("raw_content", "") if include_raw else "",
            "score": item.get("score", 0),
        })

    log.info("tavily_search", query=query[:60], results=len(results), latency_ms=t.latency_ms)
    await track_usage("tavily", requests=1)
    return results


async def search_jobs(query: str) -> list[dict]:
    """Job-search wrapper: returns results with 'content' key for pipeline compatibility."""
    results = await search(f"{query} jobs", max_results=10)
    for r in results:
        r["content"] = r.pop("body", "")
    return results
