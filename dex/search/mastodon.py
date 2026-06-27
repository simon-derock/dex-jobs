"""
Mastodon public API — zero auth, no account, completely open.

Searches the #hiring hashtag timeline across major tech-friendly instances
and keyword-filters posts to find job announcements.
"""

import re
import httpx
from dex.utils.logger import get_logger

log = get_logger("search")

# Mastodon instances with good tech/hiring communities
_INSTANCES = [
    "mastodon.social",
    "fosstodon.org",      # FOSS/tech community
    "hachyderm.io",       # tech & open source
    "infosec.exchange",   # security/DevOps
    "mastodon.online",
]

_HASHTAGS = ["hiring", "jobs", "devjobs", "techjobs", "remotework"]

_URL_RE = re.compile(r"https?://[^\s<>\"']+")
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(text: str) -> str:
    text = _HTML_TAG_RE.sub(" ", text)
    return re.sub(r"\s{2,}", " ", text).strip()


def _keyword_match(text: str, query: str) -> bool:
    """True if any word from query appears in the post text."""
    words = [w.strip().lower() for w in re.split(r"[\s,/|]+", query) if len(w.strip()) >= 2]
    text_lower = text.lower()
    return any(w in text_lower for w in words)


def _extract_url(post: dict, clean_text: str) -> str:
    """Get apply URL — card URL > text URL > post URL."""
    card = post.get("card") or {}
    if card.get("url"):
        return card["url"]
    m = _URL_RE.search(clean_text)
    if m:
        return m.group(0)
    return post.get("url") or ""


async def _fetch_tag_timeline(client: httpx.AsyncClient, instance: str, tag: str) -> list[dict]:
    """Fetch recent posts for a hashtag from one instance."""
    url = f"https://{instance}/api/v1/timelines/tag/{tag}"
    try:
        resp = await client.get(url, params={"limit": 40}, timeout=10)
        if resp.status_code in (404, 403, 410):
            return []
        resp.raise_for_status()
        return resp.json()
    except Exception:
        return []


async def search_jobs(query: str, max_results: int = 50) -> list[dict]:
    """
    Search Mastodon for job posts matching query. Zero auth required.

    Args:
        query: Job title/role.
        max_results: Max jobs to return.

    Returns:
        List of normalized job dicts with source="mastodon".
    """
    seen_ids: set[str] = set()
    jobs: list[dict] = []

    async with httpx.AsyncClient(
        headers={"User-Agent": "DEX-bot/1.0 (job aggregator)"},
        follow_redirects=True,
        timeout=12,
    ) as client:
        for instance in _INSTANCES:
            if len(jobs) >= max_results:
                break
            for tag in _HASHTAGS[:3]:  # top 3 tags per instance
                posts = await _fetch_tag_timeline(client, instance, tag)
                for post in posts:
                    post_id = str(post.get("id") or "")
                    if post_id in seen_ids:
                        continue
                    seen_ids.add(post_id)

                    raw_content = post.get("content") or ""
                    text = _strip_html(raw_content)

                    # Must match the job query
                    if not _keyword_match(text, query):
                        continue

                    url = _extract_url(post, text)
                    if not url:
                        url = post.get("url") or ""

                    account = post.get("account") or {}
                    company = account.get("display_name") or account.get("username") or ""

                    jobs.append({
                        "title": query,
                        "company": company,
                        "location": "",
                        "salary": "",
                        "url": url,
                        "description": text[:500],
                        "source": "mastodon",
                        "easy_apply": False,
                    })

                if len(jobs) >= max_results:
                    break

    log.info("mastodon_jobs", query=query, results=len(jobs))
    return jobs[:max_results]
