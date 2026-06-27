"""
Dynamic Query Engine — LLM-driven query expansion and filter extraction.

Converts natural language like "AI/ML remote India 20LPA+" into:
- Structured filters (location, salary, remote, experience, date)
- Multiple expanded search queries per source
- Source-specific Apify actor inputs

Source configs loaded from config.yaml / Supabase — zero hardcoded field names.
Agent can add new sources or change field mappings at runtime.
"""

import json
from dataclasses import dataclass, field
from dex.utils.logger import get_logger, Timer

log = get_logger("search")

# Hardcoded fallback source configs — real values from config.yaml / Supabase
_SOURCES_FALLBACK = {
    "linkedin": {
        "max_items": 25,
        "build_type": "fields",
        "max_field": "jobs_entries",
        "field_map": {"query": "job_title", "location": "location"},
        "date_field": "job_post_time",
        "date_map": {"24h": "r86400", "7d": "r604800", "30d": "r2592000"},
        "remote_field": "work_schedule",
        "remote_value": "2",    # "1"=onsite, "2"=remote, "3"=hybrid
        "exp_level_field": "experience_level",
        "exp_level_map": {"0": "2", "3": "3", "5": "4", "10": "5"},  # 1=intern,2=entry,3=assoc,4=mid-senior,5=director
        # no proxy needed for worldunboxer/rapid-linkedin-scraper
    },
    "indeed": {
        "max_items": 25,
        "build_type": "fields",
        "field_map": {"query": "position", "location": "location"},
        "default_country_field": "country",
        "default_country": "IN",
        # maxAge, jobType, salary do not exist in misceres/indeed-scraper input schema
    },
    "wellfound": {
        "max_items": 25,
        "build_type": "fields",
        "max_field": "results_wanted",
        "field_map": {"query": "keyword"},   # location is a slug (e.g. "remote", "san-francisco") — not plain text
        "fixed_fields": {"proxyConfiguration": {"useApifyProxy": True, "apifyProxyGroups": ["RESIDENTIAL"]}},
    },
    "naukri": {
        "max_items": 50,                         # actor minimum is 50
        "build_type": "fields",
        "max_field": "maxJobs",
        "field_map": {"query": "keyword"},       # no plain location — needs city IDs
        "exp_min_field": "experience",           # single field, not min/max pair
        "date_field": "freshness",
        "date_map": {"24h": "1", "7d": "7", "30d": "30"},
        "remote_field": "workMode",
        "remote_value": ["remote"],              # array value
        # city_id_field: "cities"  # array of opaque Naukri city IDs — not publicly documented; omitted
    },
    "internshala": {
        "max_items": 30,
        "build_type": "fields",
        "max_field": "max_results",
        "field_map": {"query": "job_category", "location": "location"},
        "remote_field": "work_from_home",
    },
    "google_jobs": {
        "max_items": 25,
        "build_type": "fields",
        "field_map": {"query": "queries"},   # array field — no plain location supported
        "array_query": True,                 # wrap query string in a list
        "fixed_fields": {"proxy": {"useApifyProxy": True}, "csvFriendlyOutput": True},
        "country_code_field": "countryCode",
        "country_code_map": {                # location keyword → ISO-2 country code
            "india": "IN", "us": "US", "usa": "US", "united states": "US",
            "uk": "GB", "united kingdom": "GB", "canada": "CA",
            "australia": "AU", "germany": "DE", "singapore": "SG",
        },
    },
    "glassdoor": {
        # silo/glassdoor-jobs-scraper — currently under maintenance, may fail gracefully
        "max_items": 30,
        "build_type": "fields",
        "max_field": "limit",
        "field_map": {"query": "keyword", "location": "location"},
        "default_location_field": "location",
        "default_location": "India",
        "default_country_field": "country",
        "default_country": "India",
    },
    "ziprecruiter": {
        "max_items": 25,
        "build_type": "url",
        "url_base": "https://www.ziprecruiter.in/jobs/search?",
        "url_params": {
            "query_key": "q",
            "location_key": "l",
            "date_24h": "d=1",
            "date_7d": "d=7",
            "date_30d": "d=30",
        },
        "output_field": "startUrls",
        "url_as_array": True,   # startUrls takes [{"url": "..."}]
        "fixed_fields": {"proxy": {"useApifyProxy": True, "apifyProxyGroups": ["RESIDENTIAL"]}},
    },
    "upwork": {
        "max_items": 25,
        "build_type": "fields",
        "max_field": "resultsPerPage",
        "field_map": {"query": "query"},        # no plain location field
        "location_array_field": "locations",    # takes ["India"], not a string
        "date_object_field": "maxJobAge",       # {"value": N, "unit": "days"}
        "date_object_unit": "days",
        "date_object_map": {"24h": 1, "7d": 7, "30d": 30},
    },
    "twitter": {
        "max_items": 50,
        "build_type": "fields",
        "max_field": "maxResults",
        "field_map": {"query": "keyword"},
        "remote_field": "jobLocationType",
        "remote_value": "remote",
        "job_type_field": "employmentType",
        "job_type_map": {
            "full-time": "full_time",
            "contract": "full_time_contract",
            "part-time": "part_time",
        },
        "seniority_field": "seniorityLevel",
        "seniority_map": {"0": "entry_level", "3": "mid_level", "7": "senior"},
    },
}


def _get_source_configs() -> dict:
    try:
        from dex.storage.config_engine import get_config
        cfg = get_config("apify_sources", {})
        if isinstance(cfg, dict) and cfg:
            return cfg
    except Exception:
        pass
    return _SOURCES_FALLBACK


@dataclass
class SearchFilters:
    """Structured filters extracted from user query."""
    query: str = ""
    keywords: list[str] = field(default_factory=list)
    location: str = ""
    remote: bool | None = None        # True=remote, False=onsite, None=any
    work_type: str = ""               # "remote", "onsite", "hybrid", or "" (any)
    salary_min: int = 0
    salary_currency: str = "INR"
    experience_min: int = 0
    experience_max: int = 0
    job_type: str = ""
    date_posted: str = ""         # legacy bucket: "24h"/"7d"/"30d"/"any"
    posted_within_hours: int = 0  # exact hours — set from natural language; 0=no filter
    company_type: str = ""
    exclude: list[str] = field(default_factory=list)
    expanded_queries: list[str] = field(default_factory=list)
    source_filter: str = ""   # if set, scrape only this source (e.g. "reddit", "linkedin")
    easy_apply: bool | None = None  # True = easy apply only, None = all
    limit: int = 0             # 0=default(25), -1=unlimited("all"), >0=exact count


async def extract_filters(user_text: str) -> SearchFilters:
    """
    Use LLM to extract structured search filters from natural language.
    Fast path via Cerebras — one call, JSON response.
    """
    from dex.llm import router as llm

    prompt = (
        "Extract job search filters from this user query. Respond ONLY with JSON.\n\n"
        f"User query: \"{user_text}\"\n\n"
        "JSON fields:\n"
        "- query: the core job title/role to search (e.g. 'AI engineer', 'data scientist'). MUST be extracted from the user query above, NOT placeholder text.\n"
        "- keywords: list of relevant skill/role keywords\n"
        "- location: city or country, empty string if not mentioned\n"
        "- remote: true if remote mentioned, false if onsite, null if unspecified\n"
        "- work_type: 'remote' if remote mentioned, 'hybrid' if hybrid mentioned, 'onsite' if onsite mentioned, '' if unspecified\n"
        "- salary_min: minimum salary as integer (20LPA=2000000, 50K USD=50000). "
        "For vague high-pay phrases with no explicit number ('high pay', 'high salary', 'well paid', "
        "'top salary', 'good pay', 'premium pay', 'high compensation'): "
        "set 2000000 if context is India/INR, 120000 if context is US/global/USD. "
        "0 if no salary intent mentioned at all.\n"
        "- salary_currency: 'INR' or 'USD'\n"
        "- experience_min: minimum years, 0 if unspecified\n"
        "- experience_max: maximum years, 0 if unspecified\n"
        "- job_type: 'full-time', 'part-time', 'contract', 'internship', or 'any'\n"
        "- posted_within_hours: integer — how many hours ago the job was posted. "
        "Convert any time expression: '1 hour'=1, '3 hours'=3, '12 hours'=12, "
        "'1 day'/'24h'=24, '2 days'=48, '3 days'=72, '1 week'=168, '2 weeks'=336, "
        "'1 month'=720. Set 0 if no time filter mentioned.\n"
        "- date_posted: '24h', '7d', '30d', or 'any' (set to match posted_within_hours; 'any' if 0)\n"
        "- company_type: 'startup', 'mnc', 'yc', or 'any'\n"
        "- exclude: list of terms to exclude\n"
        "- expanded_queries: 3-5 alternate phrasings of the same role for different job boards\n"
        "- source_filter: source name if user wants jobs from a specific source only "
        "(e.g. 'reddit', 'greenhouse', 'remoteok', 'ddg', 'serper', 'tavily', 'google_forms'), empty string if not specified\n"
        "- easy_apply: true if user says 'easy apply', 'one-click apply', 'quick apply', null otherwise\n"
        "- limit: integer — if user specifies a count (e.g. '20 jobs', 'top 50', 'give me 100'), "
        "set to that number. If user says 'all'/'everything'/'as many as possible', set to -1. "
        "If no count specified, set to 0 (system default).\n\n"
        "Example for 'find 20 AI engineer jobs remote':\n"
        "{\"query\": \"AI engineer\", \"keywords\": [\"AI\", \"machine learning\", \"LLM\"], "
        "\"location\": \"\", \"remote\": true, \"salary_min\": 0, \"salary_currency\": \"USD\", "
        "\"experience_min\": 0, \"experience_max\": 0, \"job_type\": \"any\", \"date_posted\": \"any\", "
        "\"company_type\": \"any\", \"exclude\": [], "
        "\"expanded_queries\": [\"AI engineer\", \"machine learning engineer\", \"LLM engineer\", \"deep learning engineer\"], "
        "\"limit\": 20}\n\n"
        "Now extract from the user query above. Use empty/0/null for unspecified fields."
    )

    with Timer() as t:
        response = await llm.call(
            route="intent_parse",
            messages=[
                {"role": "system", "content": "You extract structured data from text. JSON only."},
                {"role": "user", "content": prompt},
            ],
            max_tokens=512,
            temperature=0.1,
            json_mode=True,
        )

    try:
        data = json.loads(response.text)
    except json.JSONDecodeError:
        # Thinking models prepend reasoning prose before JSON — find the last {...} block
        import re as _re
        data = None
        start = response.text.rfind('{')
        end = response.text.rfind('}')
        if start != -1 and end > start:
            try:
                data = json.loads(response.text[start:end + 1])
            except Exception:
                pass
        if data is None:
            log.warning("filter_parse_failed", text=response.text[:200])
            fallback_query = _re.sub(
                r"^(find|hunt|search|get|show me|give me|look for)\s+\d*\s*",
                "", user_text, flags=_re.IGNORECASE
            ).strip() or user_text
            # Strip time phrases from the fallback query so they don't become part of role name
            fallback_query = _re.sub(
                r"\s+(from|in|posted?|within)?\s*(the\s+)?last\s+\d+\s*(hour|hr|day|week|month)s?\b.*",
                "", fallback_query, flags=_re.IGNORECASE
            ).strip() or fallback_query
            fallback_query = _re.sub(
                r"\s+(jobs?|positions?|roles?|openings?|listings?)\s*$",
                "", fallback_query, flags=_re.IGNORECASE
            ).strip() or fallback_query
            # Extract time filter via regex from original text
            _time_regex = _re.search(
                r"last\s+(\d+)\s*(hour|hr|day|week|month)s?",
                user_text, _re.IGNORECASE
            )
            _fb_hours = 0
            if _time_regex:
                n = int(_time_regex.group(1))
                unit = _time_regex.group(2).lower()
                _mult = {"hour": 1, "hr": 1, "day": 24, "week": 168, "month": 720}
                _fb_hours = n * _mult.get(unit, 1)
            _fb_date = ""
            if _fb_hours > 0:
                _fb_date = "24h" if _fb_hours <= 24 else ("7d" if _fb_hours <= 168 else "30d")
            return SearchFilters(
                query=fallback_query,
                keywords=fallback_query.split(),
                expanded_queries=[fallback_query],
                posted_within_hours=_fb_hours,
                date_posted=_fb_date,
            )

    extracted_query = data.get("query", "").strip()
    # Guard: LLM sometimes echoes the example/placeholder text — detect and fall back
    _bogus = {"cleaned core search terms", "job title", "role", "search terms", "core search"}
    if not extracted_query or extracted_query.lower() in _bogus:
        # Fall back to stripping command words from the raw text
        import re as _re
        extracted_query = _re.sub(
            r"^(find|hunt|search|get|show me|give me|look for)\s+\d*\s*", "", user_text, flags=_re.IGNORECASE
        ).strip() or user_text

    # Parse limit — also regex fallback for when LLM misses the number
    import re as _re
    llm_limit = data.get("limit", 0)
    try:
        llm_limit = int(llm_limit) if llm_limit is not None else 0
    except (ValueError, TypeError):
        llm_limit = 0
    # Regex fallback: catch "20 jobs", "top 50", "hunt 50", "5 frontend react jobs"
    if llm_limit == 0:
        _limit_match = _re.search(
            r'\b(?:find|get|get\s+me|show|give\s+me|top|first|hunt|search)\s+(\d{1,4})\b'
            r'|\b(\d{1,4})\s+(?!(?:h|hr|hrs?|hours?|d|days?|lpa|k|cr|lakhs?|min)\b)\w[\w\s]*?(?:jobs?|roles?|positions?|openings?)\b',
            user_text, _re.IGNORECASE
        )
        if _limit_match:
            llm_limit = int(_limit_match.group(1) or _limit_match.group(2))
    # "all" / "everything" detection
    if llm_limit == 0 and _re.search(r'\b(all|everything|as many as)\b', user_text, _re.IGNORECASE):
        llm_limit = -1

    # posted_within_hours: exact integer (LLM converts "3 days" → 72, "1 hour" → 1, etc.)
    llm_hours = data.get("posted_within_hours", 0)
    try:
        posted_within_hours = int(llm_hours) if llm_hours else 0
    except (ValueError, TypeError):
        posted_within_hours = 0

    # Derive legacy date_posted bucket from posted_within_hours for sources that still need it.
    # Also accept whatever the LLM put in date_posted as a fallback.
    if posted_within_hours > 0:
        if posted_within_hours <= 24:
            date_posted = "24h"
        elif posted_within_hours <= 168:
            date_posted = "7d"
        else:
            date_posted = "30d"
    else:
        date_posted = data.get("date_posted", "")

    filters = SearchFilters(
        query=extracted_query,
        keywords=data.get("keywords", []),
        location=data.get("location", ""),
        remote=data.get("remote"),
        work_type=data.get("work_type", ""),
        salary_min=data.get("salary_min", 0),
        salary_currency=data.get("salary_currency", "INR"),
        experience_min=data.get("experience_min", 0),
        experience_max=data.get("experience_max", 0),
        job_type=data.get("job_type", ""),
        date_posted=date_posted,
        posted_within_hours=posted_within_hours,
        easy_apply=data.get("easy_apply"),
        company_type=data.get("company_type", ""),
        exclude=data.get("exclude", []),
        expanded_queries=data.get("expanded_queries", [user_text]),
        source_filter=data.get("source_filter", ""),
        limit=llm_limit,
    )

    if not filters.expanded_queries:
        filters.expanded_queries = [filters.query]

    log.info("filters_extracted",
        query=filters.query, location=filters.location,
        remote=filters.remote, salary_min=filters.salary_min,
        limit=filters.limit, posted_within_hours=filters.posted_within_hours,
        date_posted=filters.date_posted,
        expanded=len(filters.expanded_queries), latency_ms=t.latency_ms,
    )
    return filters


def build_apify_input(source: str, filters: SearchFilters) -> dict:
    """
    Build dynamic Apify actor input from extracted filters.
    Fully data-driven — source configs come from config.yaml / Supabase.
    No if/elif per source. Adding a new source = adding a config entry.
    """
    configs = _get_source_configs()
    cfg = configs.get(source)

    if not cfg:
        log.warning("unknown_source_config", source=source)
        return {"keyword": filters.query, "maxItems": 25}

    max_items = cfg.get("max_items", 25)

    if cfg.get("build_type") == "url":
        return _build_url_input(cfg, filters, max_items)
    else:
        return _build_field_input(cfg, filters, max_items)


def _build_url_input(cfg: dict, filters: SearchFilters, max_items: int) -> dict:
    """Build a URL-based input (e.g. LinkedIn search URL with query params)."""
    url_params = cfg.get("url_params", {})
    parts = []

    query_key = url_params.get("query_key", "keywords")
    parts.append(f"{query_key}={filters.query}")

    if filters.location:
        loc_key = url_params.get("location_key", "location")
        parts.append(f"{loc_key}={filters.location}")

    if filters.remote and url_params.get("remote_param"):
        parts.append(url_params["remote_param"])

    date_key = f"date_{filters.date_posted}"
    if filters.date_posted and date_key in url_params:
        parts.append(url_params[date_key])

    entry_exp_max = url_params.get("entry_exp_max", 2)
    if 0 < filters.experience_max <= entry_exp_max and url_params.get("entry_level_param"):
        parts.append(url_params["entry_level_param"])

    search_url = cfg.get("url_base", "") + "&".join(p for p in parts if p)
    output_field = cfg.get("output_field", "searchUrl")
    max_field = cfg.get("max_field", "maxItems")

    url_value = [{"url": search_url}] if cfg.get("url_as_array") else search_url
    result = {output_field: url_value, max_field: max_items}

    if cfg.get("fixed_fields"):
        result.update(cfg["fixed_fields"])
    return result


def _build_field_input(cfg: dict, filters: SearchFilters, max_items: int) -> dict:
    """Build a field dict input (most Apify actors)."""
    field_map = cfg.get("field_map", {})

    query_field = field_map.get("query", "keyword")
    max_field = cfg.get("max_field", "maxItems")
    query_value = [filters.query] if cfg.get("array_query") else filters.query
    inp = {query_field: query_value, max_field: max_items}

    # Fixed fields always included (e.g. proxy config)
    if cfg.get("fixed_fields"):
        inp.update(cfg["fixed_fields"])

    # Location — plain string field
    location_field = field_map.get("location")
    if location_field:
        if filters.location:
            inp[location_field] = filters.location
        elif cfg.get("default_location"):
            inp[location_field] = cfg["default_location"]
    elif cfg.get("default_location_field") and not filters.location:
        inp[cfg["default_location_field"]] = cfg["default_location"]
    if cfg.get("default_country_field") and not filters.location:
        inp[cfg["default_country_field"]] = cfg["default_country"]

    # Location — array field (e.g. Upwork's "locations": ["India"])
    if cfg.get("location_array_field") and filters.location:
        inp[cfg["location_array_field"]] = [filters.location]

    # Remote flag
    if filters.remote and cfg.get("remote_field"):
        inp[cfg["remote_field"]] = cfg.get("remote_value", True)

    # Job type
    job_type_field = cfg.get("job_type_field")
    job_type_map = cfg.get("job_type_map", {})
    if job_type_field and filters.job_type in job_type_map:
        inp[job_type_field] = job_type_map[filters.job_type]

    # Date posted — simple value mapping
    date_field = cfg.get("date_field")
    date_map = cfg.get("date_map", {})
    if date_field and filters.date_posted in date_map:
        inp[date_field] = date_map[filters.date_posted]

    # Date posted — object format (e.g. Upwork's {"value": 7, "unit": "days"})
    date_obj_field = cfg.get("date_object_field")
    date_obj_map = cfg.get("date_object_map", {})
    if date_obj_field and filters.date_posted in date_obj_map:
        inp[date_obj_field] = {
            "value": date_obj_map[filters.date_posted],
            "unit": cfg.get("date_object_unit", "days"),
        }

    # Salary
    salary_field = cfg.get("salary_field")
    if salary_field and filters.salary_min > 0:
        divisor = cfg.get("salary_divisor", 1)
        inp[salary_field] = str(filters.salary_min // divisor)

    # Experience range
    if cfg.get("exp_min_field") and filters.experience_min > 0:
        inp[cfg["exp_min_field"]] = str(filters.experience_min)
    if cfg.get("exp_max_field") and filters.experience_max > 0:
        inp[cfg["exp_max_field"]] = str(filters.experience_max)

    # Experience level enum (threshold map, e.g. LinkedIn experienceLevel "1"–"6")
    exp_level_field = cfg.get("exp_level_field")
    exp_level_map = cfg.get("exp_level_map", {})
    if exp_level_field and exp_level_map and (filters.experience_min > 0 or filters.experience_max > 0):
        level = None
        for threshold in sorted(int(k) for k in exp_level_map):
            if filters.experience_min >= threshold:
                level = exp_level_map[str(threshold)]
        if level:
            inp[exp_level_field] = level

    # Seniority level string (threshold map, e.g. Twitter seniorityLevel)
    seniority_field = cfg.get("seniority_field")
    seniority_map = cfg.get("seniority_map", {})
    if seniority_field and seniority_map and (filters.experience_min > 0 or filters.experience_max > 0):
        seniority = None
        for threshold in sorted(int(k) for k in seniority_map):
            if filters.experience_min >= threshold:
                seniority = seniority_map[str(threshold)]
        if seniority:
            inp[seniority_field] = seniority

    # Country code (location keyword → ISO-2 code, e.g. Google Jobs countryCode)
    country_code_field = cfg.get("country_code_field")
    country_code_map = cfg.get("country_code_map", {})
    if country_code_field and country_code_map and filters.location:
        loc_lower = filters.location.lower()
        for keyword, code in country_code_map.items():
            if keyword in loc_lower:
                inp[country_code_field] = code
                break

    # City ID (location keyword → city ID string, e.g. Naukri)
    city_id_field = cfg.get("city_id_field")
    city_id_map = cfg.get("city_id_map", {})
    if city_id_field and city_id_map and filters.location:
        loc_lower = filters.location.lower()
        for keyword, city_id in city_id_map.items():
            if keyword in loc_lower:
                inp[city_id_field] = city_id
                break

    return inp


def build_ddg_queries(filters: SearchFilters) -> list[str]:
    """
    Generate diverse DDG search queries from filters.
    Uses query variants + site-specific dorks so each query hits
    different SERP results — avoids returning the same top-10 repeatedly.
    """
    queries = []
    base = filters.query
    loc = f" {filters.location}" if filters.location else ""
    remote_tag = " remote" if filters.remote else ""

    # Expanded query variants (synonym rotation)
    for eq in filters.expanded_queries[:2]:
        queries.append(f"{eq}{loc}{remote_tag} jobs hiring")

    # Site-specific dorks — target ATS systems that JobSpy can't reach.
    # LinkedIn/Indeed are already scraped directly via JobSpy — dorks for them are redundant.
    site_dorks = [
        f"{base}{loc}{remote_tag} jobs site:greenhouse.io",
        f"{base}{loc}{remote_tag} jobs site:lever.co",
        f"{base}{loc}{remote_tag} jobs site:ashbyhq.com",
        f"{base}{loc}{remote_tag} jobs site:myworkdayjobs.com OR site:workday.com",
        f"{base}{loc}{remote_tag} jobs site:workable.com OR site:smartrecruiters.com",
        # Wellfound (startup jobs) — indexed by Google, no WAF on search results
        f"{base}{remote_tag} startup jobs site:wellfound.com",
        # Internshala (Indian internships/jobs) — Google-indexed
        f"{base} jobs OR internship site:internshala.com",
        # Twitter/X job posts — companies post openings publicly
        f"site:x.com \"{base}\" \"hiring\" OR \"we're hiring\" OR \"join our team\"",
    ]
    queries.extend(site_dorks)

    # Company-type specific
    if filters.company_type == "yc":
        queries.append(f"{base} site:workatastartup.com")
    if filters.company_type == "startup":
        queries.append(f"{base}{remote_tag} jobs site:wellfound.com OR site:workatastartup.com")

    # Date-scoped query — use exact hours if available for precision
    _h = filters.posted_within_hours or 0
    if _h > 0:
        if _h <= 24:
            date_label = "today"
        elif _h <= 168:
            date_label = "this week"
        else:
            date_label = "this month"
        queries.append(f"{base}{loc}{remote_tag} jobs posted {date_label}")
    elif filters.date_posted in ("24h", "7d", "30d"):
        date_labels = {"24h": "today", "7d": "this week", "30d": "this month"}
        queries.append(f"{base}{loc}{remote_tag} jobs posted {date_labels[filters.date_posted]}")

    if filters.exclude:
        exclude_str = " ".join(f"-{e}" for e in filters.exclude)
        queries = [f"{q} {exclude_str}" for q in queries]

    return queries or [f"{base} jobs hiring"]


def build_serper_queries(filters: SearchFilters) -> list[dict]:
    """
    Build multiple Serper query param dicts — different pages and angles
    so we get different Google results instead of the same top-10 every time.
    """
    base = filters.query
    loc = f" {filters.location}" if filters.location else ""
    remote_tag = " remote" if filters.remote else ""

    date_tbs = {"24h": "qdr:d", "7d": "qdr:w", "30d": "qdr:m"}
    # Derive tbs from exact hours first, fall back to bucket
    _h = filters.posted_within_hours or 0
    if _h > 0:
        if _h <= 24:
            tbs = "qdr:d"
        elif _h <= 168:
            tbs = "qdr:w"
        else:
            tbs = "qdr:m"
    else:
        tbs = date_tbs.get(filters.date_posted, "")

    def _params(q: str, page: int = 1) -> dict:
        p = {"q": q, "num": 10}
        if tbs:
            p["tbs"] = tbs
        if page > 1:
            p["page"] = page
        return p

    queries = [
        # General — pages 1,2,3 for depth
        _params(f"{base}{loc}{remote_tag} jobs hiring"),
        _params(f"{base}{loc}{remote_tag} jobs hiring", page=2),
        _params(f"{base}{loc}{remote_tag} jobs hiring", page=3),
        # ATS dorks — pages 1+2
        _params(f"{base}{loc}{remote_tag} jobs site:greenhouse.io OR site:lever.co"),
        _params(f"{base}{loc}{remote_tag} jobs site:greenhouse.io OR site:lever.co", page=2),
        _params(f"{base}{loc}{remote_tag} jobs site:ashbyhq.com OR site:workable.com"),
        _params(f"{base}{loc}{remote_tag} jobs site:ashbyhq.com OR site:workable.com", page=2),
        # Startup job boards — Google-indexed, no WAF
        _params(f"{base}{remote_tag} startup jobs site:wellfound.com"),
        _params(f"{base}{remote_tag} startup jobs site:wellfound.com", page=2),
        # Twitter/X job posts
        _params(f"site:x.com \"{base}\" \"hiring\" OR \"we're hiring\" OR \"join our team\""),
        # Google Forms job applications
        _params(f"site:docs.google.com/forms \"{base}\" hiring OR apply"),
        _params(f"site:docs.google.com/forms/d/ \"{base}\" \"fill\" OR \"apply\" OR \"application\""),
        _params(f"site:docs.google.com/forms \"{base}\" \"job application\""),
    ]

    if filters.location and "india" in filters.location.lower():
        # Internshala — indexed by Google, popular for Indian jobs/internships
        queries.append(_params(f"{base} jobs OR internship site:internshala.com"))

    if filters.company_type in ("yc", "startup"):
        queries.append(_params(f"{base}{remote_tag} jobs site:workatastartup.com"))

    return queries


def build_serper_query(filters: SearchFilters) -> dict:
    """Single Serper query — kept for backward compatibility."""
    return build_serper_queries(filters)[0]
