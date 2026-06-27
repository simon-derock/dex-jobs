"""
Serper — high-quality Google SERP.
Free: 2,500 searches/month. Used when DDG fails.
"""

import httpx
from dex.utils.logger import get_logger, Timer

log = get_logger("search")

BASE_URL = "https://google.serper.dev"


async def search(query: str, max_results: int = 10, extra_params: dict | None = None) -> list[dict]:
    """Google search via Serper API. Key from vault."""
    from dex.scraping.vault import get_active_key, track_usage
    from dex.storage.config_engine import get_config
    api_key = await get_active_key("serper")
    if not api_key:
        return []

    timeout = get_config("http:serper_timeout", 15.0)
    body = {"q": query, "num": max_results}
    if extra_params:
        body.update(extra_params)
    try:
        with Timer() as t:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    f"{BASE_URL}/search",
                    headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
                    json=body,
                )
                if resp.status_code == 429 or resp.status_code >= 500:
                    from dex.scraping.vault import rotate_on_error
                    await rotate_on_error("serper")
                    log.warning("serper_rotated", status=resp.status_code)
                    return []
                resp.raise_for_status()
                data = resp.json()
    except httpx.HTTPStatusError as e:
        log.warning("serper_http_error", error=str(e))
        return []

    results = []
    for item in data.get("organic", []):
        results.append({
            "title": item.get("title", ""),
            "url": item.get("link", ""),
            "body": item.get("snippet", ""),
        })

    log.info("serper_search", query=query[:60], results=len(results), latency_ms=t.latency_ms)
    await track_usage("serper", requests=1)
    return results


async def search_jobs(query: str) -> list[dict]:
    """Search for jobs via Serper. Returns normalized job dicts."""
    raw = await search(f"{query} jobs hiring apply")
    jobs = []
    for r in raw:
        jobs.append({
            "title": r["title"],
            "company": "",
            "url": r["url"],
            "description": r["body"],
            "location": "",
            "salary": "",
            "source": "serper",
            "easy_apply": False,
        })
    return jobs
