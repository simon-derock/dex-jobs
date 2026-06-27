"""
Reddit job search — no API key needed, uses public .json endpoints.

20 subreddits organized by category with flair-aware searching.
Extracts structured data from [Hiring] post titles (location, salary, company).
Rate limit: 100 QPM (we stay well under with User-Agent only).
"""

import asyncio
import re
import httpx
from dex.utils.logger import get_logger, Timer

log = get_logger("search")

_HEADERS = {"User-Agent": "DEXJobBot/1.0 (personal job search agent)"}
_TIMEOUT = 15.0

# ---------------------------------------------------------------------------
# Subreddit registry — categorized for optimal scraping strategy
# ---------------------------------------------------------------------------

# Pure job boards: most posts are job listings, high limit, light filter
_JOB_BOARDS = [
    "forhire",        # [Hiring]/[For Hire] tags, weekly limit per poster
    "hiring",         # Dedicated job board
    "jobbit",         # Job board style
    "remotejobs",     # Remote-only job listings
]

# Freelance/gig: mix of [Hiring] posts and freelancer discussion
_FREELANCE = [
    "freelance",           # Freelance gigs + advice
    "Upwork",              # Platform gigs + advice
    "freelanceWriters",    # Writing gigs
    "VirtualAssistants",   # VA job postings
]

# Role-specific: [Hiring] posts mixed with tech/career discussion
_ROLE_SPECIFIC = [
    "webdev",           # Web dev hiring posts
    "datascience",      # DS/ML job posts
    "copywriting",      # Copywriting gigs
    "graphic_design",   # Design gigs
]

# Industry: occasional job posts buried in industry discussion
_INDUSTRY = [
    "socialmedia",       # Social media jobs
    "marketing",         # Marketing jobs
    "CustomerSuccess",   # CS roles (rare but targeted)
]

# Remote/lifestyle: jobs mixed with remote work lifestyle content
_REMOTE_LIFESTYLE = [
    "remotework",     # Remote jobs + discussion
    "WorkOnline",     # Online work opportunities
    "digitalnomad",   # Nomad lifestyle + occasional jobs
]

# Career: mostly advice, rarely actual job postings
_CAREER = [
    "learnprogramming",  # Learning + rare entry-level jobs
    "careerguidance",    # Career advice, very rare postings
]

# Combined: all 20 subreddits with scraping config
_SUBREDDIT_CONFIG: dict[str, dict] = {}
for sub in _JOB_BOARDS:
    _SUBREDDIT_CONFIG[sub] = {"limit": 50, "use_flair": False, "strict_filter": False}
for sub in _FREELANCE:
    _SUBREDDIT_CONFIG[sub] = {"limit": 30, "use_flair": True, "strict_filter": False}
for sub in _ROLE_SPECIFIC:
    _SUBREDDIT_CONFIG[sub] = {"limit": 25, "use_flair": True, "strict_filter": True}
for sub in _INDUSTRY:
    _SUBREDDIT_CONFIG[sub] = {"limit": 20, "use_flair": True, "strict_filter": True}
for sub in _REMOTE_LIFESTYLE:
    _SUBREDDIT_CONFIG[sub] = {"limit": 25, "use_flair": True, "strict_filter": True}
for sub in _CAREER:
    _SUBREDDIT_CONFIG[sub] = {"limit": 10, "use_flair": True, "strict_filter": True}

# Subreddits to also search for Google Forms job applications
_FORM_SUBREDDITS = _JOB_BOARDS + _FREELANCE + ["remotework", "WorkOnline"]

# ---------------------------------------------------------------------------
# Title parsing — extract structured data from [Hiring] posts
# ---------------------------------------------------------------------------

# Pattern: [Hiring] (Location) Role Title - $Rate/hr
_HIRING_TITLE_RE = re.compile(
    r'^\s*\[?\s*hiring\s*\]?\s*'       # [Hiring] or Hiring prefix
    r'(?:\(([^)]+)\)\s*)?'              # Optional (Location)
    r'(.+?)'                            # Role title (non-greedy)
    r'(?:\s*[-|]\s*\$?([\d,]+(?:\.\d+)?(?:\s*[-/]\s*\$?[\d,]+(?:\.\d+)?)?'
    r'(?:\s*(?:per\s+)?(?:/\s*)?(?:hr|hour|yr|year|month|mo|week|wk|k))?))?'  # Optional salary
    r'\s*$',
    re.IGNORECASE,
)

# Broader signal detection for discussion subs
_JOB_TITLE_SIGNALS = re.compile(
    r'\b(hiring|job|position|role|opening|vacancy|opportunity|recruit|'
    r'needed|wanted|looking\s+for|we\s+need|join\s+(?:our|the)\s+team|'
    r'apply|application|freelancer?\s+wanted|gig|contract|part[- ]time|full[- ]time)\b',
    re.IGNORECASE,
)

# Negative signals — these are people seeking work, NOT offering jobs
_FOR_HIRE_RE = re.compile(r'\[?\s*for\s+hire\s*\]?', re.IGNORECASE)
_SEEKING_RE = re.compile(r'\b(looking\s+for\s+work|seeking\s+employment|available\s+for\s+hire|'
                          r'need\s+a\s+job|unemployed|job\s+hunting)\b', re.IGNORECASE)


def _parse_hiring_title(title: str) -> dict:
    """Extract location, role, salary from structured [Hiring] title."""
    m = _HIRING_TITLE_RE.match(title)
    if m:
        return {
            "location": (m.group(1) or "").strip(),
            "role": m.group(2).strip(),
            "salary": (m.group(3) or "").strip(),
        }
    return {"location": "", "role": title, "salary": ""}


# ---------------------------------------------------------------------------
# Reddit API
# ---------------------------------------------------------------------------

async def search_subreddit(subreddit: str, query: str, limit: int = 25,
                            use_flair: bool = False) -> list[dict]:
    """Search a subreddit via .json endpoint. No auth required.
    If use_flair=True, prepends flair:"Hiring" to narrow results."""
    url = f"https://www.reddit.com/r/{subreddit}/search.json"
    search_query = f'flair:"Hiring" {query}' if use_flair else query
    params = {"q": search_query, "sort": "new", "limit": limit,
              "restrict_sr": "on", "t": "month"}
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT, headers=_HEADERS,
                                      follow_redirects=True) as client:
            resp = await client.get(url, params=params)
            if resp.status_code == 429:
                log.warning("reddit_rate_limited", subreddit=subreddit)
                return []
            resp.raise_for_status()
            data = resp.json()
        posts = data.get("data", {}).get("children", [])
        return [p["data"] for p in posts if p.get("data")]
    except Exception as e:
        log.warning("reddit_fetch_failed", subreddit=subreddit, error=str(e)[:150])
        return []


async def _fetch_new_posts(subreddit: str, limit: int = 50) -> list[dict]:
    """Fetch newest posts from a subreddit (no search query — catches all new [Hiring] posts)."""
    url = f"https://www.reddit.com/r/{subreddit}/new.json"
    params = {"limit": limit}
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT, headers=_HEADERS,
                                      follow_redirects=True) as client:
            resp = await client.get(url, params=params)
            if resp.status_code == 429:
                return []
            resp.raise_for_status()
            data = resp.json()
        posts = data.get("data", {}).get("children", [])
        return [p["data"] for p in posts if p.get("data")]
    except Exception as e:
        log.warning("reddit_new_failed", subreddit=subreddit, error=str(e)[:150])
        return []


# ---------------------------------------------------------------------------
# Post to job conversion
# ---------------------------------------------------------------------------

def _extract_form_urls(text: str) -> list[str]:
    """Pull all docs.google.com/forms URLs from a block of text."""
    return re.findall(r"https?://docs\.google\.com/forms/[^\s)\]>\"']+", text or "")


def _post_to_job(post: dict, strict: bool = False) -> dict | None:
    """Convert a Reddit post to a normalized job dict. Returns None if unusable."""
    title = (post.get("title") or "").strip()
    body = (post.get("selftext") or "").strip()
    subreddit = (post.get("subreddit") or "").lower()
    url = post.get("url") or f"https://reddit.com{post.get('permalink', '')}"
    flair = (post.get("link_flair_text") or "").lower()

    if not title:
        return None

    # ALWAYS skip [For Hire] posts (people seeking work, not offering jobs)
    if _FOR_HIRE_RE.search(title) or _FOR_HIRE_RE.search(flair):
        return None
    if _SEEKING_RE.search(title) or _SEEKING_RE.search(body[:200]):
        return None

    # Check if this is a [Hiring] post (flair or title tag)
    is_hiring_post = ("hiring" in flair or
                      re.search(r'\[\s*hiring\s*\]', title, re.IGNORECASE) is not None)

    # For strict-filter subs (discussion-heavy), require [Hiring] flair or strong signals
    if strict and not is_hiring_post:
        if not _JOB_TITLE_SIGNALS.search(title):
            return None

    # For non-strict subs, still need at least one job signal
    if not is_hiring_post and not _JOB_TITLE_SIGNALS.search(title):
        if not _JOB_TITLE_SIGNALS.search(body[:300]):
            return None

    # Parse structured title if it's a [Hiring] post
    parsed = _parse_hiring_title(title) if is_hiring_post else {
        "location": "", "role": title, "salary": ""
    }

    # Try to extract company from body (common pattern: "Company: Foo" or "**Company**: Foo")
    company = ""
    company_match = re.search(
        r'(?:company|org|employer|client|startup|we\s+are)\s*[:\-]\s*\*{0,2}([^\n*]+)',
        body[:500], re.IGNORECASE
    )
    if company_match:
        company = company_match.group(1).strip()[:80]

    # Extract salary from body if not in title
    salary = parsed["salary"]
    if not salary:
        salary_match = re.search(
            r'\$\s*([\d,]+(?:\.\d+)?(?:\s*[-/]\s*\$?\s*[\d,]+(?:\.\d+)?)?'
            r'(?:\s*(?:per\s+)?(?:/\s*)?(?:hr|hour|yr|year|month|mo|week|wk|k))?)',
            body[:800], re.IGNORECASE
        )
        if salary_match:
            salary = salary_match.group(1).strip()

    return {
        "title": parsed["role"] if is_hiring_post else title,
        "company": company,
        "location": parsed["location"],
        "salary": f"${salary}" if salary and not salary.startswith("$") else salary,
        "url": url,
        "description": body[:500],
        "source": f"reddit/{subreddit}",
        "easy_apply": False,
    }


def _form_post_to_job(post: dict, form_url: str) -> dict:
    """Convert a Reddit post containing a Google Form link into a job dict."""
    title = (post.get("title") or "Untitled Job Application").strip()
    body = (post.get("selftext") or "").strip()
    subreddit = (post.get("subreddit") or "").lower()
    return {
        "title": title,
        "company": "",
        "location": "",
        "salary": "",
        "url": form_url,
        "description": body[:500],
        "source": f"google_forms/reddit/{subreddit}",
        "easy_apply": True,
    }


# ---------------------------------------------------------------------------
# Main search functions
# ---------------------------------------------------------------------------

async def search_jobs(query: str, max_per_sub: int = 0) -> list[dict]:
    """
    Search all 20 job subreddits with category-aware strategy.
    - Job boards: search + fetch /new (catches all posts, not just query matches)
    - Discussion subs: flair-filtered search only
    Returns normalized job dicts.
    """
    with Timer() as t:
        tasks = []
        sub_names = []

        for sub, cfg in _SUBREDDIT_CONFIG.items():
            limit = max_per_sub if max_per_sub > 0 else cfg["limit"]

            # Search with query
            tasks.append(search_subreddit(sub, query, limit=limit,
                                           use_flair=cfg["use_flair"]))
            sub_names.append(sub)

        # For pure job boards, also fetch /new to catch ALL recent hiring posts
        # (some don't match the exact query but are still relevant jobs)
        for sub in _JOB_BOARDS:
            tasks.append(_fetch_new_posts(sub, limit=50))
            sub_names.append(f"{sub}/new")

        results = await asyncio.gather(*tasks, return_exceptions=True)

    jobs = []
    seen_urls: set[str] = set()

    for sub_name, posts in zip(sub_names, results):
        if isinstance(posts, Exception):
            continue
        # Determine if this sub uses strict filtering
        base_sub = sub_name.replace("/new", "")
        cfg = _SUBREDDIT_CONFIG.get(base_sub, {"strict_filter": True})
        strict = cfg.get("strict_filter", True)

        for post in posts:
            job = _post_to_job(post, strict=strict)
            if job and job["url"] not in seen_urls:
                seen_urls.add(job["url"])
                jobs.append(job)

    log.info("reddit_jobs", query=query[:50], results=len(jobs),
             subs_searched=len(_SUBREDDIT_CONFIG), latency_ms=t.latency_ms)
    return jobs


async def search_google_forms(query: str, max_per_sub: int = 25) -> list[dict]:
    """
    Search Reddit for Google Form job application links.
    Pulls docs.google.com/forms URLs from post bodies.
    """
    form_query = f"docs.google.com/forms {query}"
    with Timer() as t:
        tasks = [
            search_subreddit(sub, form_query, limit=max_per_sub)
            for sub in _FORM_SUBREDDITS
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

    jobs = []
    seen_forms: set[str] = set()
    for sub, posts in zip(_FORM_SUBREDDITS, results):
        if isinstance(posts, Exception):
            continue
        for post in posts:
            text = (post.get("title") or "") + " " + (post.get("selftext") or "")
            for form_url in _extract_form_urls(text):
                if form_url not in seen_forms:
                    seen_forms.add(form_url)
                    jobs.append(_form_post_to_job(post, form_url))

    log.info("reddit_forms", query=query[:50], forms_found=len(jobs), latency_ms=t.latency_ms)
    return jobs
