"""
BlueSky public API — zero auth, no account, no keys.
AT Protocol public endpoint: api.bsky.app/xrpc/app.bsky.feed.searchPosts
"""

import re
import httpx
from dex.utils.logger import get_logger

log = get_logger("search")

_SEARCH_URL = "https://public.api.bsky.app/xrpc/app.bsky.feed.searchPosts"
_PROFILE_URL = "https://public.api.bsky.app/xrpc/app.bsky.actor.getProfile"

# Signals that a post is a job announcement not just a mention
_JOB_SIGNALS = re.compile(
    r"\b(hiring|we.re hiring|join our team|open role|job opening|"
    r"apply now|now hiring|careers|we.re looking for|job opportunity)\b",
    re.IGNORECASE,
)

# Extract URLs from post text
_URL_RE = re.compile(r"https?://\S+")


def _extract_url(post: dict) -> str:
    """Get the best apply URL from a post — embed link > text URL > post URL."""
    # Embedded external link (most common for job posts)
    embed = post.get("embed") or {}
    ext = embed.get("external") or {}
    if ext.get("uri"):
        return ext["uri"]

    # URL in post text
    record = post.get("record") or {}
    text = record.get("text") or ""
    m = _URL_RE.search(text)
    if m:
        return m.group(0)

    # Fallback: link to the post itself
    uri = post.get("uri") or ""  # at://did:plc:xxx/app.bsky.feed.post/xxx
    handle = (post.get("author") or {}).get("handle") or ""
    rkey = uri.split("/")[-1] if uri else ""
    if handle and rkey:
        return f"https://bsky.app/profile/{handle}/post/{rkey}"
    return ""


async def search_jobs(query: str, max_results: int = 100) -> list[dict]:
    """
    Search BlueSky for job posts. Fully public — no auth ever.

    Args:
        query: Job title/role to search for.
        max_results: Max posts to return after filtering.

    Returns:
        List of normalized job dicts with source="bluesky".
    """
    # Build queries: role + hiring signal, and role alone for broader coverage
    queries = [
        f"{query} hiring",
        f"{query} job opening",
        f"{query} we're hiring",
    ]

    seen_uris: set[str] = set()
    jobs: list[dict] = []

    async with httpx.AsyncClient(timeout=15) as client:
        for q in queries:
            if len(jobs) >= max_results:
                break
            try:
                resp = await client.get(_SEARCH_URL, params={"q": q, "limit": 50})
                resp.raise_for_status()
                posts = resp.json().get("posts", [])
            except Exception as e:
                log.warning("bluesky_search_failed", query=q, error=str(e))
                continue

            for post in posts:
                uri = post.get("uri") or ""
                if uri in seen_uris:
                    continue
                seen_uris.add(uri)

                record = post.get("record") or {}
                text = record.get("text") or ""

                # Filter: must look like a job announcement
                if not _JOB_SIGNALS.search(text):
                    continue

                author = post.get("author") or {}
                handle = author.get("handle") or ""
                display_name = author.get("displayName") or handle

                url = _extract_url(post)
                if not url:
                    continue

                jobs.append({
                    "title": query,          # BlueSky posts don't have a structured title
                    "company": display_name,
                    "location": "",
                    "salary": "",
                    "url": url,
                    "description": text[:500],
                    "source": "bluesky",
                    "easy_apply": False,
                })

    log.info("bluesky_jobs", query=query, results=len(jobs))
    return jobs[:max_results]
