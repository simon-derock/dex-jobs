"""
WeWorkRemotely — free RSS feed, no API key.
~100 remote jobs, updated continuously.

Feeds:
  Main:        https://weworkremotely.com/remote-jobs.rss
  Programming: https://weworkremotely.com/categories/remote-programming-jobs.rss
  DevOps:      https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss
  Design:      https://weworkremotely.com/categories/remote-design-jobs.rss
  Product:     https://weworkremotely.com/categories/remote-product-jobs.rss
"""
import re
import httpx
from dex.utils.logger import get_logger, Timer

log = get_logger("search")

_FEEDS = {
    "programming": "https://weworkremotely.com/categories/remote-programming-jobs.rss",
    "devops":      "https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss",
    "design":      "https://weworkremotely.com/categories/remote-design-jobs.rss",
    "product":     "https://weworkremotely.com/categories/remote-product-jobs.rss",
    "all":         "https://weworkremotely.com/remote-jobs.rss",
}

_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; DEX-bot/1.0)"}


def _parse_rss(xml: str) -> list[dict]:
    jobs = []
    items = re.findall(r"<item>(.*?)</item>", xml, re.DOTALL)
    for item in items:
        def tag(name):
            m = re.search(rf"<{name}(?:[^>]*)>(.*?)</{name}>", item, re.DOTALL)
            if not m:
                return ""
            return re.sub(r"<[^>]+>", "", m.group(1)).strip()

        title_raw = tag("title")
        # WWR title format: "Company: Role Title"
        if ": " in title_raw:
            company, title = title_raw.split(": ", 1)
        else:
            company, title = "", title_raw

        url_m = re.search(r"<link>(.*?)</link>", item)
        url = url_m.group(1).strip() if url_m else ""
        if not title or not url:
            continue

        region = tag("region") or "Remote"
        desc = tag("description")[:2000]
        jobs.append({
            "title": title,
            "company": company,
            "location": region,
            "salary": "",
            "url": url,
            "description": desc,
            "source": "weworkremotely",
            "easy_apply": False,
        })
    return jobs


async def search_jobs(query: str, max_results: int = 50) -> list[dict]:
    q = query.lower()
    # Pick the most relevant feed categories based on query keywords
    selected = []
    if any(w in q for w in ["dev", "engineer", "python", "js", "react", "backend", "frontend", "full stack", "ml", "ai"]):
        selected.append("programming")
    if any(w in q for w in ["devops", "infra", "cloud", "k8s", "docker", "sre", "platform"]):
        selected.append("devops")
    if any(w in q for w in ["design", "ux", "ui", "figma", "product design"]):
        selected.append("design")
    if any(w in q for w in ["product", "pm", "manager", "owner"]):
        selected.append("product")
    if not selected:
        selected = ["all"]

    all_jobs: list[dict] = []
    with Timer() as t:
        async with httpx.AsyncClient(timeout=15, headers=_HEADERS) as client:
            for feed_key in selected:
                try:
                    resp = await client.get(_FEEDS[feed_key])
                    resp.raise_for_status()
                    jobs = _parse_rss(resp.text)
                    # Filter by query keyword
                    filtered = [
                        j for j in jobs
                        if any(w in (j["title"] + j["description"]).lower() for w in q.split())
                    ]
                    all_jobs.extend(filtered)
                except Exception as e:
                    log.warning("wwr_feed_failed", feed=feed_key, error=str(e))

    # Dedupe by URL
    seen: set[str] = set()
    unique = []
    for j in all_jobs:
        if j["url"] not in seen:
            seen.add(j["url"])
            unique.append(j)

    log.info("wwr_jobs", query=query[:60], results=len(unique), latency_ms=t.latency_ms)
    return unique[:max_results]
