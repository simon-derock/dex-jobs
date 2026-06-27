"""
Scout — job discovery agent.
Runs Apify actors, DDG searches, parses results.
LLM: Cerebras 8B (fast classification).
"""

import asyncio
import hashlib
from typing import Any

from dex.agents.base import Agent
from dex.storage.config_engine import get_config
from dex.utils.logger import get_logger, Timer

log = get_logger("pipeline")


class Scout(Agent):
    name = "scout"
    default_route = "classify"
    default_prompt = (
        "You are Scout, DEX's job discovery agent. "
        "You find relevant job postings from multiple sources. "
        "Focus on roles matching the user's resume and preferences. "
        "Prioritize quality over quantity — skip irrelevant or duplicate listings."
    )

    async def execute(self, text: str, params: dict, chat_id: int | None = None) -> str:
        """Run the full job pipeline: scrape → dedup → embed → score → blurb → send."""
        query = self._extract_query(text)
        if not query:
            return "What should I search for? Example: 'hunt AI/ML remote India'"

        # Delegate to the full pipeline
        from dex.agents.pipeline import JobPipeline
        pipeline = JobPipeline()
        source_filter = params.get("source_filter") or ""
        limit = int(params.get("limit") or 0)
        return await pipeline.run_full(query, chat_id=chat_id, source_filter=source_filter, limit=limit)

    def _extract_query(self, text: str) -> str:
        """Extract search query from command text."""
        lower = text.lower()
        for prefix in ["hunt ", "search ", "find ", "look for ", "scan "]:
            if prefix in lower:
                idx = lower.index(prefix) + len(prefix)
                return text[idx:].strip()
        return text.strip()

    def _dedup(self, jobs: list[dict]) -> list[dict]:
        """Dedup by hash(title + company + source). Also filters junk web results."""
        seen = set()
        unique = []
        for job in jobs:
            if not self._is_real_job(job):
                continue
            h = self._job_hash(job)
            if h not in seen:
                seen.add(h)
                job["hash"] = h
                unique.append(job)
        return unique

    @staticmethod
    def _is_real_job(job: dict) -> bool:
        """Filter out job board search pages, homepages, YouTube videos, articles."""
        import re
        title = (job.get("title") or "").lower()
        url = (job.get("url") or "").lower()

        # Drop aggregate/search-results titles like "3,000+ Software Engineer jobs in Chennai"
        # or "10,331 software engineer jobs" or "1 198 current job offers"
        if re.search(r"\d[\d,]*\+?\s+\w.*\bjobs?\b", title):
            return False
        if re.search(r"\d[\d\s,]*\bcurrent\s+job\s*offers?\b", title):
            return False

        # Drop if title has no job-like content (job board homepages, articles, videos)
        noise_titles = [
            "jobs near you", "job search", "find jobs", "hiring now", "job vacancies",
            "job opportunities", "job postings", "online jobs", "freelance jobs",
            "youtube", "wikipedia", "blog", "insight", "guide", "best ", "top ",
            "how to", "why ", "what is", "millions of", "without the noise",
            "work from home jobs", "jobs in ", "engineer jobs in ", " job search",
            "job listings", "job board", "career opportunities", "apply now",
            "explore remote", "tech & startup jobs", "europe jobs",
            "roles at ", " jobs - ", " internships",
        ]
        if any(n in title for n in noise_titles):
            return False

        # Drop job board search result URLs — these have job-search query paths, not individual listings
        # LinkedIn individual postings are at /jobs/view/ID — everything else is a search/category page
        if "linkedin.com/jobs/" in url and "/jobs/view/" not in url:
            return False
        _search_domains = [
            "glassdoor.co", "glassdoor.com/Job/",
            "indeed.com/jobs", "naukri.com/", "shine.com/job-search/",
            "careerjet.co", "bayt.com/en/", "monster.com/jobs/",
            "simplyhired.com/search", "ziprecruiter.com/jobs",
            "freelancer.com/job/", "remotejobs.io", "remotejobs.place",
            "workindia.in/jobs/", "foundit.in/", "timesjobs.com/",
            "justjoin.it/job-offers/",
        ]
        if any(d in url for d in _search_domains):
            return False

        # Lever: must have a UUID job path — bare company pages are not job postings
        # Valid: jobs.lever.co/company/UUID   Invalid: jobs.lever.co/company, jobs.lever.co/company?location=X
        if "lever.co/" in url:
            # UUID pattern: 8-4-4-4-12 hex chars
            if not re.search(r"/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", url):
                return False

        # Wellfound: only /jobs/NUMERIC-slug is a real posting; /location/, /role/, etc. are browse pages
        if "wellfound.com/" in url:
            if "/jobs/" not in url or not re.search(r"/jobs/\d+", url):
                return False

        # Ashby: must have a UUID job path — bare company pages are not job postings
        if "ashbyhq.com/" in url:
            if not re.search(r"/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", url):
                return False

        # Workday: /company/careers/overview or category pages are not individual postings
        if "workday.com/" in url and "/careers/" in url:
            if "/job/" not in url and not re.search(r"/\d{6,}", url):
                return False

        # Drop homepage URLs (no meaningful path beyond domain)
        from urllib.parse import urlparse
        try:
            path = urlparse(url).path.rstrip("/")
            if not path or path in ("/jobs", "/careers", "/search", "/job/"):
                return False
        except Exception:
            pass

        return True

    @staticmethod
    def _job_hash(job: dict) -> str:
        # Source-agnostic: same job from LinkedIn + Indeed = same hash → deduped
        # URL-based when available (most reliable unique key)
        url = (job.get("url") or "").strip().rstrip("/").lower()
        # Strip tracking params from URL for stable hashing
        import re as _re
        url = _re.sub(r"[?&](utm_|ref|trk|src|campaign)[^&]*", "", url)
        if url and len(url) > 20:
            return hashlib.sha256(url.encode()).hexdigest()[:16]
        # Fallback: title + company (no source — cross-source dedup)
        title = (job.get("title") or "").lower().strip()
        company = (job.get("company") or "").lower().strip()
        key = f"{title}|{company}"
        return hashlib.sha256(key.encode()).hexdigest()[:16]

    async def _search_ddg(self, query: str) -> list[dict]:
        """Search via DuckDuckGo — free, unlimited."""
        try:
            from dex.search.ddg import search_jobs
            return await search_jobs(query)
        except Exception as e:
            log.warning("ddg_failed", error=str(e))
            return []

    async def _search_apify(self, source: str, query: str) -> list[dict]:
        """Search via Apify actor for a specific source."""
        try:
            from dex.scraping.apify_runner import run_actor
            return await run_actor(source, query)
        except Exception as e:
            log.warning("apify_failed", source=source, error=str(e))
            return []
