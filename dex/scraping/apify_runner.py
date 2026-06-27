"""
Apify actor runner — execute scrapers and normalize results.
Actor IDs loaded from config (Supabase -> YAML -> hardcoded fallback).
Agent can add/change actors at runtime: "set apify_actors to {...}"
"""

import asyncio
from dex.utils.logger import get_logger, Timer

log = get_logger("pipeline")

# Hardcoded fallback only — real values come from config.yaml / Supabase
_ACTORS_FALLBACK = {
    "linkedin":     "worldunboxer/rapid-linkedin-scraper",
    "indeed":       "misceres/indeed-scraper",
    "wellfound":    "shahidirfan/Wellfound-Jobs-Scraper",
    "naukri":       "muhammetakkurtt/naukri-job-scraper",
    "internshala":  "bareezh_codes/internshala-scrapper",
    "google_jobs":  "epctex/google-jobs-scraper",
    "glassdoor":    "silo/glassdoor-jobs-scraper",
    "ziprecruiter": "memo23/apify-ziprecruiter-scraper",  # no free alt — disabled in active sources
    "upwork":       "neatrat/upwork-job-scraper",
    "twitter":      "powerai/twitter-jobs-search-scraper",
}


def _get_actor(source: str) -> str | None:
    """Get actor ID for a source from config, falling back to hardcoded."""
    try:
        from dex.storage.config_engine import get_config
        actors = get_config("apify_actors", {})
        if isinstance(actors, dict) and source in actors:
            return actors[source]
    except Exception:
        pass
    return _ACTORS_FALLBACK.get(source)


async def run_actor_with_input(source: str, actor_input: dict) -> list[dict]:
    """Run an Apify actor with pre-built dynamic input. Primary entry point."""
    actor_id = _get_actor(source)
    if not actor_id:
        log.warning("unknown_source", source=source)
        return []

    from dex.scraping.vault import get_active_key, record_key_usage, rotate_on_error, track_usage
    api_key = await get_active_key("apify")
    if not api_key:
        log.warning("no_apify_key", source=source)
        return []

    with Timer() as t:
        raw_results, error_msg = await asyncio.to_thread(
            _run_actor_sync, api_key, actor_id, actor_input
        )

    # Rotate key on monthly limit or auth errors, then retry once with new key
    if error_msg and ("monthly" in error_msg.lower() or "limit exceeded" in error_msg.lower()
                      or "exceed" in error_msg.lower() or "remaining usage" in error_msg.lower()
                      or "unauthorized" in error_msg.lower() or "invalid token" in error_msg.lower()):
        log.warning("apify_key_exhausted", source=source, error=error_msg)
        await rotate_on_error("apify", cooldown_minutes=60 * 24 * 30)  # 30-day cooldown
        api_key2 = await get_active_key("apify")
        if api_key2 and api_key2 != api_key:
            log.info("apify_key_rotated", source=source)
            raw_results, error_msg = await asyncio.to_thread(
                _run_actor_sync, api_key2, actor_id, actor_input
            )

    jobs = _normalize(raw_results, source)
    await record_key_usage("apify", tokens_in=0, tokens_out=0, requests=1)
    await track_usage("apify", requests=1, credits=0.05)

    # Debug: log first raw item keys when normalized=0 to diagnose extractor mismatches
    if raw_results and not jobs:
        log.warning("normalize_zero", source=source, sample_keys=list(raw_results[0].keys()))

    log.info("apify_run",
        source=source, actor=actor_id,
        input_keys=list(actor_input.keys()),
        raw=len(raw_results), normalized=len(jobs),
        latency_ms=t.latency_ms,
    )
    return jobs


async def run_actor(source: str, query: str) -> list[dict]:
    """Legacy: run with a plain query string. Builds dynamic input via query engine."""
    from dex.search.query_engine import extract_filters, build_apify_input
    filters = await extract_filters(query)
    actor_input = build_apify_input(source, filters)
    return await run_actor_with_input(source, actor_input)


def _run_actor_sync(api_key: str, actor_id: str, actor_input: dict) -> tuple[list[dict], str | None]:
    """Synchronous Apify actor run (in thread). Returns (items, error_message).
    memory_mbytes=512 caps each actor — 3 concurrent = 1536MB, safely under 8192MB free tier limit.
    """
    try:
        from apify_client import ApifyClient
        client = ApifyClient(api_key)
        run = client.actor(actor_id).call(
            run_input=actor_input,
            timeout_secs=120,
            memory_mbytes=512,
        )
        items = list(client.dataset(run["defaultDatasetId"]).iterate_items())
        return items, None
    except Exception as e:
        log.error("apify_actor_failed", actor=actor_id, error=str(e))
        return [], str(e)


def _dig(item: dict, *keys, default: str = "") -> str:
    """Safely navigate nested dicts."""
    val = item
    for k in keys:
        if not isinstance(val, dict):
            return default
        val = val.get(k, default)
    return val or default


def _fmt_salary(salary_obj: dict) -> str:
    if not isinstance(salary_obj, dict):
        return ""
    sym = salary_obj.get("currency_symbol") or salary_obj.get("currency") or ""
    lo = salary_obj.get("min") or salary_obj.get("minimumSalary") or ""
    hi = salary_obj.get("max") or salary_obj.get("maximumSalary") or ""
    period = salary_obj.get("pay_period") or ""
    if lo and hi:
        return f"{sym}{lo}–{sym}{hi}/{period}".strip("/")
    return ""


# --- per-source extractors ---

def _extract_twitter(item: dict) -> dict:
    core = item.get("core") or {}
    company = _dig(item, "company_profile_results", "result", "core", "name")
    salary_parts = [str(v) for v in [core.get("salary_min"), core.get("salary_max")] if v]
    return {
        "title":       core.get("title") or "",
        "company":     company,
        "location":    core.get("location") or "",
        "salary":      " – ".join(salary_parts) or core.get("formatted_salary") or "",
        "url":         core.get("redirect_url") or "",
        "description": "",
        "easy_apply":  False,
    }


def _extract_linkedin(item: dict) -> dict:
    # worldunboxer/rapid-linkedin-scraper output schema
    return {
        "title":       item.get("job_title") or "",
        "company":     item.get("company_name") or "",
        "location":    item.get("job_location") or "",
        "salary":      item.get("salary_range") or "",
        "url":         item.get("job_url") or item.get("apply_url") or "",
        "description": item.get("job_description") or "",
        "easy_apply":  False,
    }


def _extract_indeed(item: dict) -> dict:
    return {
        "title":       item.get("positionName") or "",
        "company":     item.get("company") or "",
        "location":    item.get("location") or "",
        "salary":      item.get("salary") or "",
        "url":         item.get("url") or "",
        "description": item.get("description") or "",
        "easy_apply":  False,
    }


def _extract_wellfound(item: dict) -> dict:
    # shahidirfan/Wellfound-Jobs-Scraper output schema
    return {
        "title":       item.get("title") or "",
        "company":     item.get("company") or "",
        "location":    item.get("location") or "",
        "salary":      item.get("salary") or "",
        "url":         item.get("applyUrl") or item.get("companyUrl") or "",
        "description": item.get("description_text") or "",
        "easy_apply":  False,
    }


def _extract_naukri(item: dict) -> dict:
    return {
        "title":       item.get("title") or "",
        "company":     item.get("companyName") or "",
        "location":    item.get("location") or "",
        "salary":      item.get("salary") or "",
        "url":         item.get("jdURL") or "",
        "description": item.get("jobDescription") or "",
        "easy_apply":  False,
    }


def _extract_internshala(item: dict) -> dict:
    # Try multiple field name variants — actor schema not fully documented
    title = (item.get("title") or item.get("jobTitle") or item.get("job_title")
             or item.get("position") or item.get("name") or "")
    company = (item.get("company") or item.get("companyName") or item.get("company_name")
               or item.get("employer") or "")
    url = (item.get("apply_link") or item.get("applyLink") or item.get("url")
           or item.get("link") or item.get("jobUrl") or "")
    if not title and not url:
        # Last resort: log all keys to help diagnose on next run
        log.debug("internshala_unknown_schema", keys=list(item.keys()))
    return {
        "title":       title,
        "company":     company,
        "location":    item.get("location") or item.get("city") or "",
        "salary":      item.get("stipend") or item.get("salary") or "",
        "url":         url,
        "description": item.get("description") or item.get("type") or item.get("skills") or "",
        "easy_apply":  False,
    }


def _extract_google_jobs(item: dict) -> dict:
    # csvFriendlyOutput=true → flat items; each has applyLink array
    apply_links = item.get("applyLink") or []
    url = apply_links[0].get("link") if apply_links else ""
    return {
        "title":       item.get("title") or "",
        "company":     item.get("companyName") or "",
        "location":    item.get("location") or "",
        "salary":      _dig(item, "metadata", "salary"),
        "url":         url,
        "description": item.get("description") or "",
        "easy_apply":  False,
    }


def _extract_glassdoor(item: dict) -> dict:
    # silo/glassdoor-jobs-scraper — nested header/job/overview structure
    header = item.get("header") or {}
    job = item.get("job") or {}
    pay = header.get("payPeriodAdjustedPay") or {}
    salary = _fmt_salary(pay) if pay else ""
    base_url = "https://www.glassdoor.com"
    job_link = header.get("jobLink") or ""
    url = f"{base_url}{job_link}" if job_link and not job_link.startswith("http") else job_link
    return {
        "title":       header.get("jobTitleText") or job.get("jobTitleText") or "",
        "company":     header.get("employerNameFromSearch") or "",
        "location":    header.get("locationName") or "",
        "salary":      salary,
        "url":         url,
        "description": " ".join(job.get("descriptionFragments") or []),
        "easy_apply":  header.get("easyApply", False),
    }


def _extract_ziprecruiter(item: dict) -> dict:
    city, state = item.get("City") or "", item.get("State") or ""
    location = f"{city}, {state}".strip(", ") if city or state else ""
    description = _dig(item, "jobDetails", "Description") or item.get("Snippet") or ""
    return {
        "title":       item.get("Title") or "",
        "company":     item.get("OrgName") or "",
        "location":    location,
        "salary":      item.get("FormattedSalary") or "",
        "url":         item.get("JobURL") or "",
        "description": description,
        "easy_apply":  item.get("HasZipApply", False),
    }


def _extract_upwork(item: dict) -> dict:
    budget = item.get("budget") or {}
    salary = ""
    if isinstance(budget, dict):
        amount = budget.get("amount") or budget.get("min") or ""
        salary = str(amount) if amount else ""
    return {
        "title":       item.get("title") or "",
        "company":     item.get("company") or item.get("clientName") or "",
        "location":    item.get("location") or item.get("clientLocation") or "",
        "salary":      salary,
        "url":         item.get("url") or item.get("jobUrl") or "",
        "description": item.get("description") or "",
        "easy_apply":  False,
    }


def _extract_generic(item: dict) -> dict:
    return {
        "title":       item.get("title") or item.get("jobTitle") or item.get("positionName") or "",
        "company":     item.get("company") or item.get("companyName") or item.get("employer") or "",
        "location":    item.get("location") or item.get("jobLocation") or "",
        "salary":      item.get("salary") or item.get("salaryRange") or "",
        "url":         item.get("url") or item.get("jobUrl") or item.get("link") or "",
        "description": item.get("description") or item.get("jobDescription") or "",
        "easy_apply":  item.get("easyApply", False),
    }


_EXTRACTORS = {
    "twitter":      _extract_twitter,
    "linkedin":     _extract_linkedin,
    "indeed":       _extract_indeed,
    "wellfound":    _extract_wellfound,
    "naukri":       _extract_naukri,
    "internshala":  _extract_internshala,
    "google_jobs":  _extract_google_jobs,
    "glassdoor":    _extract_glassdoor,
    "ziprecruiter": _extract_ziprecruiter,
    "upwork":       _extract_upwork,
}


def _normalize(items: list[dict], source: str) -> list[dict]:
    """Normalize raw Apify output to standard job dict using per-source extractors."""
    extractor = _EXTRACTORS.get(source, _extract_generic)
    # Sources where URL may be absent but job is still valid
    _title_only_sources = {"internshala"}
    jobs = []
    for item in items:
        job = extractor(item)
        job["source"] = source
        if job.get("title") and (job.get("url") or source in _title_only_sources):
            jobs.append(job)
    return jobs
