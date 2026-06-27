"""
Arbeitnow job search — completely free, no API key.
Paginated JSON API: https://www.arbeitnow.com/api/job-board-api
Supports: ?search=<query>&page=<n>
Rate limit: not published; 1 req/s is safe for personal use.
"""

import httpx
from dex.utils.logger import get_logger, Timer

log = get_logger("search")

_BASE_URL = "https://www.arbeitnow.com/api/job-board-api"
_HEADERS = {"User-Agent": "DEXJobBot/1.0 (personal job search agent)"}
_TIMEOUT = 20.0


async def search_jobs(query: str, max_results: int = 500) -> list[dict]:
    """Fetch Arbeitnow jobs matching query. Handles pagination up to max_results."""
    with Timer() as t:
        jobs: list[dict] = []
        page = 1
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT, headers=_HEADERS) as client:
                while len(jobs) < max_results:
                    params = {"search": query, "page": page}
                    resp = await client.get(_BASE_URL, params=params)
                    if resp.status_code == 429:
                        log.warning("arbeitnow_rate_limited")
                        break
                    resp.raise_for_status()
                    data = resp.json()
                    listings = data.get("data", [])
                    if not listings:
                        break
                    for item in listings:
                        jobs.append({
                            "title": item.get("title", ""),
                            "company": item.get("company_name", ""),
                            "location": item.get("location", "Remote") or "Remote",
                            "salary": "",
                            "url": item.get("url", ""),
                            "description": item.get("description", "")[:500],
                            "source": "arbeitnow",
                            "easy_apply": False,
                        })
                        if len(jobs) >= max_results:
                            break
                    # Stop if no next page
                    if not data.get("links", {}).get("next"):
                        break
                    page += 1
        except Exception as e:
            log.warning("arbeitnow_fetch_failed", error=str(e))
            return []

    log.info("arbeitnow_jobs", query=query[:50], results=len(jobs), latency_ms=t.latency_ms)
    return jobs
