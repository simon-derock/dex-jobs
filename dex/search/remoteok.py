"""
RemoteOK job search — completely free, no API key.
Public JSON feed: https://remoteok.com/api
Rate limit: undocumented, but ~60 RPH is safe for personal use.
"""

import httpx
from dex.utils.logger import get_logger, Timer

log = get_logger("search")

_URL = "https://remoteok.com/api"
_HEADERS = {
    "User-Agent": "DEXJobBot/1.0 (personal job search agent)",
    "Accept": "application/json",
}
_TIMEOUT = 20.0


async def search_jobs(query: str, max_results: int = 500) -> list[dict]:
    """
    Fetch RemoteOK jobs matching query.
    The API returns all remote jobs; we filter client-side by keyword match.
    """
    with Timer() as t:
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT, headers=_HEADERS) as client:
                resp = await client.get(_URL)
                resp.raise_for_status()
                data = resp.json()
        except Exception as e:
            log.warning("remoteok_fetch_failed", error=str(e))
            return []

    # First element is a meta entry, skip it
    listings = [item for item in data if isinstance(item, dict) and item.get("position")]

    # Client-side filter by query keywords
    q_lower = query.lower()
    keywords = [w for w in q_lower.split() if len(w) > 2]
    matches = []
    for job in listings:
        text = (
            (job.get("position") or "") + " " +
            (job.get("company") or "") + " " +
            " ".join(job.get("tags") or [])
        ).lower()
        if any(kw in text for kw in keywords):
            matches.append(job)
        if len(matches) >= max_results:
            break

    jobs = []
    for job in matches:
        jobs.append({
            "title": job.get("position", ""),
            "company": job.get("company", ""),
            "location": "Remote",
            "salary": _parse_salary(job),
            "url": job.get("url") or f"https://remoteok.com/l/{job.get('id', '')}",
            "description": job.get("description", "")[:500],
            "source": "remoteok",
            "easy_apply": False,
        })

    log.info("remoteok_jobs", query=query[:50], results=len(jobs), latency_ms=t.latency_ms)
    return jobs


def _parse_salary(job: dict) -> str:
    lo = job.get("salary_min")
    hi = job.get("salary_max")
    if lo and hi:
        return f"${lo:,}–${hi:,}"
    if lo:
        return f"${lo:,}+"
    return ""
