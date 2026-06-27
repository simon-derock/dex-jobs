"""
Greenhouse Public API scraper — no auth, no WAF, full job data.

Endpoint: https://boards-api.greenhouse.io/v1/boards/{company}/jobs

Iterates a curated list of tech company Greenhouse slugs, fetches all
open jobs, then keyword-filters to match the user's query.
"""

import asyncio
import re
import httpx
from dex.utils.logger import get_logger

log = get_logger("search")

_BASE = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"

# Curated list of companies using Greenhouse ATS (slug = subdomain on greenhouse.io)
# Covers ~200 well-known tech/startup companies — no auth required for any.
_COMPANY_SLUGS = [
    # AI / ML
    "anthropic", "openai", "cohere", "scale", "huggingface", "together",
    "mistral", "groq", "perplexity", "anyscale", "weights-biases",
    "deepgram", "assemblyai", "runway", "stability", "inflection",
    # Cloud / Infra
    "hashicorp", "databricks", "snowflake", "confluent", "elastic",
    "grafana", "datadoghq", "pagerduty", "launchdarkly", "honeycomb",
    "sentry", "netlify", "vercel", "railway", "render", "fly",
    "supabase", "planetscale", "cockroachdb", "neon", "turso",
    # DevOps / Security
    "snyk", "lacework", "wiz", "orca", "chainguard", "aquasecurity",
    "jetbrains", "circleci", "buildkite", "depot", "trunk",
    "teleport", "1password", "bitwarden",
    # FinTech
    "stripe", "brex", "ramp", "mercury", "plaid", "marqeta",
    "chime", "robinhood", "coinbase", "kraken", "ripple",
    # E-commerce / Consumer
    "shopify", "faire", "lattice", "rippling", "gusto",
    # SaaS / B2B
    "notion", "airtable", "linear", "loom", "figma", "canva",
    "intercom", "amplitude", "mixpanel", "posthog", "segment",
    "twilio", "sendgrid", "postman", "readme",
    # Health / Bio
    "tempus", "flatiron", "recursion", "insitro",
    # Remote-first
    "gitlab", "automattic", "basecamp", "zapier", "hubspot",
    "cloudflare", "fastly", "okta", "auth0",
    # Indian tech ecosystem
    "razorpay", "zerodha", "groww", "cred", "meesho",
    "browserstack", "postman", "freshworks",
]


def _keyword_match(text: str, keywords: list[str]) -> bool:
    """True if any keyword matches the text (case-insensitive)."""
    text_lower = text.lower()
    return any(kw.lower() in text_lower for kw in keywords)


async def _fetch_company_jobs(client: httpx.AsyncClient, slug: str, keywords: list[str]) -> list[dict]:
    """Fetch all jobs from one company board and keyword-filter them."""
    url = _BASE.format(slug=slug)
    try:
        resp = await client.get(url, timeout=10)
        if resp.status_code == 404:
            return []  # company not on Greenhouse or wrong slug
        resp.raise_for_status()
        data = resp.json()
    except Exception:
        return []

    jobs = data.get("jobs", [])
    results = []
    for job in jobs:
        title = job.get("title", "")
        location_data = job.get("location", {})
        location = location_data.get("name", "") if isinstance(location_data, dict) else ""
        job_url = job.get("absolute_url", "")
        content = job.get("content", "")  # HTML job description (stripped below)

        # Keyword filter against title + stripped description
        description_text = re.sub(r"<[^>]+>", " ", content or "")[:500]
        full_text = f"{title} {description_text}"

        if not _keyword_match(full_text, keywords):
            continue

        results.append({
            "title": title,
            "company": slug.replace("-", " ").title(),
            "location": location,
            "url": job_url,
            "description": description_text.strip(),
            "salary": "",
            "source": "greenhouse",
            "easy_apply": False,
        })
    return results


async def search_jobs(query: str, max_results: int = 200, slugs: list[str] | None = None) -> list[dict]:
    """
    Fetch jobs from all Greenhouse company boards and filter by keyword.

    Args:
        query: Job title / role keywords (e.g. "DevOps engineer").
        max_results: Stop accumulating after this many matches (0 = unlimited).
        slugs: Override the default company slug list.

    Returns:
        List of normalized job dicts with source="greenhouse".
    """
    keywords = [kw.strip() for kw in re.split(r"[\s,/|]+", query) if len(kw.strip()) > 2]
    if not keywords:
        keywords = [query]

    company_list = slugs or _COMPANY_SLUGS

    results: list[dict] = []
    # Fetch up to 10 companies concurrently — stay under Greenhouse's rate limit
    sem = asyncio.Semaphore(10)

    async def _bounded(client, slug):
        async with sem:
            return await _fetch_company_jobs(client, slug, keywords)

    async with httpx.AsyncClient(
        headers={"User-Agent": "DEX-bot/1.0 (job aggregator; contact@example.com)"},
        follow_redirects=True,
    ) as client:
        tasks = [_bounded(client, slug) for slug in company_list]
        batch_results = await asyncio.gather(*tasks, return_exceptions=True)

    for br in batch_results:
        if isinstance(br, list):
            results.extend(br)
        if max_results and len(results) >= max_results:
            break

    log.info("greenhouse_jobs", query=query, companies_checked=len(company_list),
             results=len(results))
    return results[:max_results] if max_results else results
