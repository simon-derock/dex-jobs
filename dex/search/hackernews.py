"""
HackerNews "Who's Hiring" monthly thread — free, no API key.
Finds the latest monthly thread via Algolia, fetches top-level comments.
Each comment is a job post (free-form text, parsed with regex).

Algolia: https://hn.algolia.com/api/v1/search?query=Ask+HN+Who+is+Hiring&tags=story,ask_hn
HN API:  https://hacker-news.firebaseio.com/v0/item/{id}.json
"""
import re
import asyncio
import httpx
from dex.utils.logger import get_logger, Timer

log = get_logger("search")

_ALGOLIA = "https://hn.algolia.com/api/v1/search"
_HN_ITEM = "https://hacker-news.firebaseio.com/v0/item/{}.json"
_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; DEX-bot/1.0)"}

# Max comments to fetch per thread (each is a job post)
_MAX_COMMENTS = 80
# Fetch comments concurrently in batches
_BATCH = 20


async def _fetch_thread_id(client: httpx.AsyncClient) -> int | None:
    try:
        resp = await client.get(_ALGOLIA, params={
            "query": "Ask HN Who is Hiring",
            "tags": "story,ask_hn",
            "hitsPerPage": 3,
        })
        resp.raise_for_status()
        hits = resp.json().get("hits", [])
        if hits:
            return int(hits[0]["objectID"])
    except Exception as e:
        log.warning("hn_thread_fetch_failed", error=str(e))
    return None


async def _fetch_item(client: httpx.AsyncClient, item_id: int) -> dict | None:
    try:
        resp = await client.get(_HN_ITEM.format(item_id))
        resp.raise_for_status()
        return resp.json()
    except Exception:
        return None


def _parse_comment(text: str) -> dict | None:
    """Extract job info from free-text HN comment."""
    if not text or len(text) < 50:
        return None
    text_clean = re.sub(r"<[^>]+>", " ", text).strip()

    # Skip job seekers (seeking posts)
    if re.search(r"\b(seeking|looking for|available|open to work|hire me)\b", text_clean[:200], re.I):
        return None

    # Extract pipe-separated header: "Company | Role | Location | Remote"
    first_line = text_clean.split("\n")[0][:300]
    parts = [p.strip() for p in first_line.split("|")]

    company = parts[0] if parts else ""
    title = parts[1] if len(parts) > 1 else "Software Engineer"
    location = parts[2] if len(parts) > 2 else ""

    # Detect remote
    is_remote = bool(re.search(r"\bremote\b", text_clean[:400], re.I))
    if is_remote and not location:
        location = "Remote"

    # Extract salary
    sal_m = re.search(r"\$[\d,]+k?\s*[-–]\s*\$[\d,]+k?|\$[\d,]+k\+?", text_clean[:400], re.I)
    salary = sal_m.group(0) if sal_m else ""

    # Need at least a company name
    if not company or len(company) > 80:
        return None

    return {
        "title": title or "Software Engineer",
        "company": company,
        "location": location,
        "salary": salary,
        "url": "",  # no direct URL in comment
        "description": text_clean[:1500],
        "source": "hackernews",
        "easy_apply": False,
    }


async def search_jobs(query: str, max_results: int = 40) -> list[dict]:
    q = query.lower().split()
    with Timer() as t:
        async with httpx.AsyncClient(timeout=20, headers=_HEADERS) as client:
            thread_id = await _fetch_thread_id(client)
            if not thread_id:
                return []

            thread = await _fetch_item(client, thread_id)
            if not thread:
                return []

            comment_ids = (thread.get("kids") or [])[:_MAX_COMMENTS]
            if not comment_ids:
                return []

            # Fetch comments in batches
            comments = []
            for i in range(0, len(comment_ids), _BATCH):
                batch = comment_ids[i:i + _BATCH]
                results = await asyncio.gather(*[_fetch_item(client, cid) for cid in batch])
                comments.extend(r for r in results if r)

    jobs = []
    for comment in comments:
        text = comment.get("text") or ""
        job = _parse_comment(text)
        if job is None:
            continue
        # Filter by query keywords
        searchable = (job["title"] + " " + job["company"] + " " + job["description"]).lower()
        if q and not any(w in searchable for w in q):
            continue
        # Skip comments without a real URL — use HN comment URL
        if not job["url"]:
            job["url"] = f"https://news.ycombinator.com/item?id={comment.get('id', '')}"
        jobs.append(job)
        if len(jobs) >= max_results:
            break

    log.info("hackernews_jobs", query=query[:60], results=len(jobs), latency_ms=t.latency_ms)
    return jobs
