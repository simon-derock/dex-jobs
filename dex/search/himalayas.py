"""
Himalayas.app — free remote/startup jobs JSON API.
No API key. 98k+ jobs. Replaces Wellfound for startup/remote coverage.

Endpoint: GET https://himalayas.app/jobs/api?q=<query>&limit=50&offset=0
"""
import httpx
from dex.utils.logger import get_logger, Timer

log = get_logger("search")

_BASE = "https://himalayas.app/jobs/api"
_PAGE_SIZE = 50


async def search_jobs(query: str, max_results: int = 500, location: str = "") -> list[dict]:
    """Paginate until empty response or max_results hit. No static page cap."""
    q = query.strip()
    if location:
        q = f"{q} {location}"
    jobs = []
    page = 0
    with Timer() as t:
        async with httpx.AsyncClient(timeout=15) as client:
            while len(jobs) < max_results:
                offset = page * _PAGE_SIZE
                try:
                    resp = await client.get(_BASE, params={"q": q, "limit": _PAGE_SIZE, "offset": offset})
                    resp.raise_for_status()
                    data = resp.json()
                    items = data.get("jobs", [])
                    if not items:
                        break
                    for item in items:
                        title = (item.get("title") or "").strip()
                        url = item.get("applicationLink") or item.get("guid") or ""
                        if not title or not url:
                            continue
                        sal_min = item.get("minSalary")
                        sal_max = item.get("maxSalary")
                        salary = ""
                        if sal_min and sal_max:
                            salary = f"${sal_min//1000}k–${sal_max//1000}k"
                        elif sal_min:
                            salary = f"${sal_min//1000}k+"
                        locs = item.get("locationRestrictions") or []
                        location_str = ", ".join(locs) if locs else "Remote"
                        jobs.append({
                            "title": title,
                            "company": (item.get("companyName") or "").strip(),
                            "location": location_str,
                            "salary": salary,
                            "url": url,
                            "description": (item.get("description") or "")[:2000],
                            "source": "himalayas",
                            "easy_apply": False,
                        })
                    if len(jobs) >= max_results or len(items) < _PAGE_SIZE:
                        break
                    page += 1
                except Exception as e:
                    log.warning("himalayas_page_failed", page=page, error=str(e))
                    break
    log.info("himalayas_jobs", query=query[:60], results=len(jobs), latency_ms=t.latency_ms)
    return jobs[:max_results]
