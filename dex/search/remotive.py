"""
Remotive.com — free remote jobs JSON API.
No API key. Updated daily. Remote-only listings.

Endpoint: GET https://remotive.com/api/remote-jobs?search=<query>&limit=50
"""
import httpx
from dex.utils.logger import get_logger, Timer

log = get_logger("search")

_BASE = "https://remotive.com/api/remote-jobs"


async def search_jobs(query: str, max_results: int = 500) -> list[dict]:
    with Timer() as t:
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                resp = await client.get(_BASE, params={"search": query, "limit": max_results})
                resp.raise_for_status()
                data = resp.json()
                items = data.get("jobs", [])
                jobs = []
                for item in items:
                    title = (item.get("title") or "").strip()
                    url = item.get("url") or ""
                    if not title or not url:
                        continue
                    jobs.append({
                        "title": title,
                        "company": (item.get("company_name") or "").strip(),
                        "location": item.get("candidate_required_location") or "Remote",
                        "salary": (item.get("salary") or "").strip(),
                        "url": url,
                        "description": (item.get("description") or "")[:2000],
                        "source": "remotive",
                        "easy_apply": False,
                    })
        except Exception as e:
            log.warning("remotive_failed", query=query[:60], error=str(e))
            return []
    log.info("remotive_jobs", query=query[:60], results=len(jobs), latency_ms=t.latency_ms)
    return jobs
