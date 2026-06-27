"""
Job normalizer — cleans raw scraped data before anything else touches it.
Handles: title cleanup, HTML entities, ad URL filtering, company extraction,
         category page detection, newline stripping.
"""

import html
import re
from urllib.parse import urlparse

# Site name suffixes to strip from titles (DDG/Serper/Tavily results)
_TITLE_SUFFIXES = re.compile(
    r'\s*[-|–|—]\s*('
    r'LinkedIn|Indeed|Glassdoor|ZipRecruiter|Monster|CareerBuilder|Dice|'
    r'SimplyHired|Jobera|Dailyremote|Aijobs|Remotive|Wellfound|AngelList|'
    r'Naukri|Internshala|Jooble|Adzuna|Careerjet|Jobrxiv|Jobsearcher|'
    r'Zippia|Builtin|Getwork|Hirist|Shine|Timesjobs|Foundit|IIMJobs|'
    r'Instahyre|Remoteok|RemoteOK|Arbeitnow|Stepstone|Xing|Talent\.com|'
    r'Jobgether|Flexjobs|Weworkremotely|Remote\.co|Himalayas|Greenhouse|'
    r'Lever|Workable|Ashby|Rippling|Gusto|Bamboohr|Atomic HR|'
    r'Jobs?|Careers?|Hiring'
    r')\s*$',
    re.IGNORECASE,
)

# "(1,620 new in Mar 2026)" or "(245 open roles)" patterns
_COUNT_PATTERN = re.compile(r'\s*\(\d[\d,]*\s+(new|open|jobs?|roles?)[^)]*\)', re.IGNORECASE)

# Category/listing page titles — not actual job postings
_CATEGORY_PATTERNS = [
    re.compile(r'^\s*Remote\s+\w[\w\s]*\s+Jobs?\s*$', re.IGNORECASE),
    re.compile(r'^\s*(Top|Best|Latest|New|All)\s+\w[\w\s]*\s+Jobs?\s*$', re.IGNORECASE),
    re.compile(r'Jobs?\s+\(\d', re.IGNORECASE),
    # "XxxEngineerJobsin London" or "RemoteDevOpsJobsin the US" — spaces stripped by DDG
    re.compile(r'Jobs?\s*in\s+\w', re.IGNORECASE),
    # "XxxEngineerJobs| Site.com" — aggregator page title
    re.compile(r'Jobs?\s*[|–—]', re.IGNORECASE),
    # "(Hiring Now!)" or "(X open roles)" in title = listing page
    re.compile(r'\(Hiring\s*Now', re.IGNORECASE),
    re.compile(r'\d+\s+(open|new|available)\s+(roles?|jobs?|positions?)', re.IGNORECASE),
    # "Jobs at Company" / "Jobsat Company" — Greenhouse company listing pages (not individual jobs)
    re.compile(r'^\s*Jobs?\s*at\s+\w[\w\s]*$', re.IGNORECASE),
    # "Careers and Life at X" / "Careers at X" — company careers landing pages
    re.compile(r'^\s*Careers?\s*(and\s+\w[\w\s]*)?\s*at\s+\w', re.IGNORECASE),
    # "Join Our Team" / "We're Hiring" — recruiting marketing pages
    re.compile(r'\b(Join\s+Our\s+Team|We.re\s+Hiring|Now\s+Hiring)\b', re.IGNORECASE),
]

# Aggregator site names in title — title is a listing page not a job post
_AGGREGATOR_IN_TITLE = re.compile(
    r'\b(Reed\.co\.uk|Dice\.com|Zippia|Builtin|Crossover|SimplyHired|'
    r'Jooble|Talent\.com|Careerjet|Jobsearcher|Adzuna|Getwork|'
    r'Jobrxiv|Shine\.com|Timesjobs|Foundit|IIMJobs|Instahyre)\b',
    re.IGNORECASE,
)

# Reddit [FOR HIRE] posts — freelancers seeking work, not job listings
_FOR_HIRE_PATTERN = re.compile(r'^\s*\[?\s*FOR\s+HIRE\s*\]?', re.IGNORECASE)

# Ad/tracking URLs to discard entirely
_AD_URL_FRAGMENTS = [
    'bing.com/aclick', 'googleadservices.com', 'doubleclick.net',
    '/aclk?', 'google.com/pagead', 'bing.com/ck/a',
]

# Search/listing page URL patterns — not individual job postings
_LISTING_URL_PATTERNS = re.compile(
    r'indeed\.com/q-|'              # Indeed search results: /q-ai-engineer-l-...-jobs.html
    r'indeed\.com/jobs\?|'          # Indeed jobs listing
    r'remote-jobs/all-jobs|'        # RemoteOK listing page
    r'remote-jobs/[^/]+$|'          # RemoteOK category (no job ID)
    r'weworkremotely\.com/remote-jobs/$|'  # WeWorkRemotely root
    r'linkedin\.com/jobs/search|'   # LinkedIn search results
    r'reed\.co\.uk/jobs/|'          # Reed.co.uk job category/search pages
    r'dice\.com/jobs\?|'            # Dice.com search results
    r'dice\.com/job-search|'        # Dice.com search
    r'zippia\.com/.*-jobs/|'        # Zippia category pages
    r'builtin\.com/jobs|'           # Builtin job listings
    r'simplyhired\.com/search|'     # SimplyHired search
    r'jobsearcher\.com/.*jobs|'     # Jobsearcher category
    r'jooble\.org/jobs-|'           # Jooble search
    r'talent\.com/jobs\?|'          # Talent.com search
    r'careerjet\.com/.*jobs\.|'     # Careerjet category
    r'greenhouse\.io/[^/]+\?error=true|'  # Greenhouse broken redirect (no job ID)
    r'greenhouse\.io/[^/]+/?$',     # Greenhouse company page with no job path
    re.IGNORECASE
)

# Markdown special chars that break Telegram Markdown v1
_MD_UNSAFE = re.compile(r'[*_`\[\]]')
# "@Company" suffix already in title (google_jobs pattern: "Engineer @ Acme")
_AT_SUFFIX = re.compile(r'\s+@\s+.+$')

# Salary validation patterns
_SALARY_GARBAGE_RE = re.compile(
    r'^(0|0\.0|nan|none|null|n/?a|not\s+specified|tbd|tba|to\s+be\s+(discussed|announced)|'
    r'undisclosed|-+|\s*)$',
    re.IGNORECASE,
)
_SALARY_AMOUNT_RE = re.compile(
    r'\$|€|£|₹|₱|Rs\.?|\bINR\b|\bUSD\b|\bEUR\b|\bGBP\b|\bAUD\b|\bCAD\b|\bSGD\b'  # currency
    r'|\bLPA\b|\bpa\b|per\s+year|/yr|/year|per\s+annum|per\s+month|/mo\b'           # pay period
    r'|\blakh\b|\blac\b|\bcrore\b|\bCTC\b',                                          # Indian terms
    re.IGNORECASE,
)

# Salary mining — finds salary/compensation mentions buried in description text.
# Ordered from most specific (currency + range) to least specific (Indian LPA shorthands).
_SALARY_MINE_PATTERNS = [
    # "$80,000 – $120,000 /year"  |  "$80k–$150k per annum"  |  "USD 100,000"
    re.compile(
        r'(?:[\$€£₹₱]|Rs\.?|USD|EUR|GBP|INR|AUD|CAD|SGD)\s?'
        r'[\d,]+(?:\.\d+)?(?:k|K)?'
        r'(?:\s*[-–—to]+\s*(?:[\$€£₹₱]|Rs\.?|USD|EUR|GBP|INR|AUD|CAD|SGD)?\s?[\d,]+(?:\.\d+)?(?:k|K)?)?'
        r'(?:\s*(?:per\s+(?:year|annum|month|yr)|/yr?|/year|/mo\b|p\.a\.|CTC|LPA))?',
        re.IGNORECASE,
    ),
    # "20 LPA"  |  "15-25 LPA"  |  "20 lakh"  |  "1.5 crore"
    re.compile(
        r'[\d,]+(?:\.\d+)?\s*(?:[-–—to]+\s*[\d,]+(?:\.\d+)?\s*)?'
        r'(?:LPA|lpa|L\.P\.A|lakh(?:s)?\s+per\s+annum|crore(?:s)?)',
        re.IGNORECASE,
    ),
    # "Salary: $120k"  |  "Compensation: $90,000"  |  "Package: 18 LPA"
    re.compile(
        r'(?:salary|compensation|package|ctc|pay|stipend)\s*[:\-–]\s*'
        r'(?:[\$€£₹₱]|Rs\.?|USD|EUR|GBP|INR)?'
        r'\s?[\d,]+(?:\.\d+)?(?:k|K|L|lakh|LPA|lpa)?'
        r'(?:\s*[-–—to]+\s*(?:[\$€£₹₱]|Rs\.?)?[\d,]+(?:\.\d+)?(?:k|K|L|lakh|LPA|lpa)?)?',
        re.IGNORECASE,
    ),
]

# "Title at Company" extraction
_AT_COMPANY = re.compile(r'^(.+?)\s+(?:at|@)\s+(.+?)(?:\s*[-|–].*)?$', re.IGNORECASE)


# ---------------------------------------------------------------------------
# Classification enums — fixed value sets used in exports and LLM prompts.
# Any AI agent consuming DEX exports can validate against these sets.
# ---------------------------------------------------------------------------
WORK_ARRANGEMENTS  = ("remote", "hybrid", "onsite", "flexible")
JOB_TYPES          = ("full-time", "part-time", "contract", "internship", "freelance", "co-op")
EXPERIENCE_LEVELS  = ("internship", "entry", "mid", "senior", "lead", "principal")
SALARY_CURRENCIES  = ("USD", "INR", "EUR", "GBP", "AUD", "CAD", "SGD", "unknown")

_JOB_TYPE_MAP = {
    "fulltime": "full-time", "full-time": "full-time", "full_time": "full-time", "full time": "full-time",
    "parttime": "part-time", "part-time": "part-time", "part_time": "part-time", "part time": "part-time",
    "contract": "contract", "contractor": "contract", "freelance": "freelance",
    "internship": "internship", "intern": "internship",
    "temporary": "contract", "temp": "contract",
    "co-op": "co-op", "coop": "co-op",
}

# Regex patterns for boolean flag detection (searched against description[:1000])
_EQUITY_RE        = re.compile(r'\b(equity|RSUs?|stock\s+option|vesting|ESOP|phantom\s+shares?)\b', re.IGNORECASE)
_VISA_RE          = re.compile(r'\b(visa\s+sponsor|h.?1.?b|work\s+authoriz|sponsorship\s+available|will\s+sponsor|relocation\s+support)\b', re.IGNORECASE)
_DEGREE_RE        = re.compile(r"\b(bachelor'?s?\s+degree\s+required|master'?s?\s+degree\s+required|BS\s+required|MS\s+required|degree\s+required|must\s+have\s+a\s+degree)\b", re.IGNORECASE)

# Experience level title keywords — checked in priority order (most specific first)
_EXP_TITLE_MAP = [
    ("principal",    ("principal", "distinguished", "fellow")),
    ("lead",         ("lead", "staff", "head of", "director", "vp ", "vice president")),
    ("senior",       ("senior", "sr.", "sr ", " iii", "level 5", "l5", "ic5")),
    ("mid",          ("mid-level", "mid level", "intermediate", " ii", "level 3", "level 4", "l3", "l4", "ic3", "ic4")),
    ("entry",        ("junior", "jr.", "jr ", "entry", "associate", "graduate", "new grad", "fresher", "level 1", "level 2", "l1", "l2", "ic1", "ic2")),
    ("internship",   ("intern", "internship", "co-op", "coop", "trainee", "apprentice", "placement")),
]


def _normalize_job_type(raw: str) -> str:
    if not raw:
        return ""
    parts = [p.strip().lower() for p in raw.replace(",", " ").split() if p.strip()]
    mapped = []
    for p in parts:
        canonical = _JOB_TYPE_MAP.get(p)
        if canonical and canonical not in mapped:
            mapped.append(canonical)
    return mapped[0] if mapped else ""


def _infer_job_type_from_title(title: str) -> str:
    t = title.lower()
    if any(x in t for x in ("intern", "internship", "co-op", "coop", "trainee", "apprentice")):
        return "internship"
    if any(x in t for x in ("contract", "freelance", "consultant")):
        return "contract"
    if any(x in t for x in ("part-time", "part time")):
        return "part-time"
    return "full-time"


def classify_work_arrangement(location: str, description: str) -> str:
    loc  = (location or "").lower()
    desc = (description or "").lower()[:1000]
    if "hybrid" in loc or "hybrid" in desc:
        return "hybrid"
    if any(x in loc for x in ("remote", "work from home", "wfh", "anywhere", "worldwide", "global")):
        return "remote"
    if any(x in desc for x in ("fully remote", "100% remote", "work from home", "remote-first", "remote first")):
        return "remote"
    if loc and loc not in ("", "unknown", "n/a", "not specified"):
        return "onsite"
    return "remote"


def classify_experience_level(title: str) -> str:
    t = title.lower()
    for level, keywords in _EXP_TITLE_MAP:
        if any(k in t for k in keywords):
            return level
    return "mid"


def classify_salary_currency(salary: str) -> str:
    s = (salary or "").lower()
    raw = salary or ""
    if "$" in raw or "usd" in s:
        return "USD"
    if any(x in raw for x in ("₹",)) or any(x in s for x in ("inr", "rs.", "lpa", "lakh", "lac", "crore", "ctc")):
        return "INR"
    if "€" in raw or "eur" in s:
        return "EUR"
    if "£" in raw or "gbp" in s:
        return "GBP"
    if "a$" in raw.lower() or "aud" in s:
        return "AUD"
    if "c$" in raw.lower() or "cad" in s:
        return "CAD"
    if "s$" in raw.lower() or "sgd" in s:
        return "SGD"
    return "unknown"


def is_ad_url(url: str) -> bool:
    url_lower = (url or "").lower()
    return any(frag in url_lower for frag in _AD_URL_FRAGMENTS)


def is_listing_url(url: str) -> bool:
    """Detect search results / category listing pages — not individual job postings."""
    return bool(_LISTING_URL_PATTERNS.search(url or ""))


def is_category_page(title: str) -> bool:
    for pat in _CATEGORY_PATTERNS:
        if pat.search(title):
            return True
    return False


def _parse_salary_amount(s: str) -> float:
    """Convert a salary string to a comparable float (annual, currency-normalised).

    Used only for sorting — not display.  Returns 0.0 when not parseable.
    Rough normalisation: LPA → multiply by 100000; k → multiply by 1000.
    INR amounts are divided by 83 (approx USD rate) so they compare sensibly
    with USD amounts when both appear in the same result set.
    """
    if not s:
        return 0.0
    s_lower = s.lower()
    # Extract the first numeric value (handles commas and decimals)
    m = re.search(r'[\d,]+(?:\.\d+)?', s.replace(",", ""))
    if not m:
        return 0.0
    try:
        amount = float(m.group(0))
    except ValueError:
        return 0.0
    # Unit multipliers
    if "crore" in s_lower:
        amount *= 10_000_000
    elif "lpa" in s_lower or "lakh" in s_lower or "lac" in s_lower:
        amount *= 100_000
    elif re.search(r'\d[kK]\b', s):  # "80k", "120K" — NOT "work", "package", "stack"
        amount *= 1_000
    # Rough INR → USD normalisation for cross-currency comparison (sort only, not display).
    # Rate comes from config key "salary:inr_usd_rate"; falls back to 84.0.
    if any(x in s_lower for x in ("₹", "inr", "rs.", "lpa", "lakh", "lac", "crore")):
        try:
            from dex.storage.config_engine import get_config
            rate = float(get_config("salary:inr_usd_rate", 84.0))
        except Exception:
            rate = 84.0
        amount /= rate
    return amount


def mine_salary_from_description(description: str) -> str:
    """Extract a salary string from free-text description when the structured field is empty.

    Tries each pattern in priority order and returns the first match that also passes
    validate_salary.  Searches only the first 3000 characters to stay fast.
    """
    if not description:
        return ""
    text = description[:3000]
    for pattern in _SALARY_MINE_PATTERNS:
        m = pattern.search(text)
        if m:
            candidate = m.group(0).strip().rstrip(":-–—")
            validated = validate_salary(candidate)
            if validated:
                return validated
    return ""


def validate_salary(s: str) -> str:
    """Return s if it looks like a genuine salary value, empty string otherwise.

    Rules:
    - Garbage values (0, nan, N/A, TBD…) → ""
    - Text-only without digits (e.g. "Competitive", "Negotiable") → keep if >= 8 chars
    - Has digits → must also carry a currency symbol or pay-period keyword; bare numbers rejected
    """
    if not s:
        return ""
    s = s.strip()
    if _SALARY_GARBAGE_RE.match(s):
        return ""
    if not re.search(r'\d', s):
        # Pure text like "Competitive" — keep if descriptive enough
        return s if len(s) >= 8 else ""
    # Has digits — require a currency/unit marker to reject hallucinated bare integers
    if not _SALARY_AMOUNT_RE.search(s):
        if re.fullmatch(r'[\d,\.\s]+', s):
            return ""  # bare number like "80000" — no unit, ambiguous
    return s


def clean_field(text) -> str:
    """Strip HTML entities and Markdown-unsafe chars from a data field."""
    if text is None:
        return ""
    text = str(text)
    # NaN/null string values from pandas/JobSpy
    if text.lower() in ("nan", "none", "null", "n/a", "na"):
        return ""
    text = html.unescape(text)          # &amp; → &, &lt; → <
    text = _MD_UNSAFE.sub("", text)     # remove *, _, `, [
    text = text.replace("\n", " ").replace("\r", " ")
    return text.strip()


def clean_title_field(title: str) -> str:
    """Clean a job title specifically — strips embedded '@ Company' suffix
    that google_jobs/DDG puts in titles, then applies clean_field."""
    if not title:
        return ""
    # Remove "@ Company" suffix baked into title by aggregators
    title = _AT_SUFFIX.sub("", title).strip()
    return clean_field(title)


_GREENHOUSE_WRAPPER = re.compile(
    r'^\s*Job\s+Application\s+for\s+(.+?)(?:\s+at\s+\w[\w\s]*)?$',
    re.IGNORECASE,
)


def clean_title(title: str) -> str:
    """Strip site suffixes, count patterns, fix HTML, remove unsafe chars."""
    if not title:
        return title
    title = html.unescape(title)
    # Unwrap Greenhouse "Job Application for X at Company" → "X"
    gm = _GREENHOUSE_WRAPPER.match(title)
    if gm:
        title = gm.group(1).strip()
    # Fix jammed words from DDG/Serper: "MachineLearningEngineer" → "Machine Learning Engineer"
    # Insert space before uppercase letter following a lowercase letter
    title = re.sub(r'([a-z])([A-Z])', r'\1 \2', title)
    # Insert space between uppercase block and next capitalized word: "AIEngineer" → "AI Engineer"
    title = re.sub(r'([A-Z]{2,})([A-Z][a-z])', r'\1 \2', title)
    # Insert space before "(" if preceded by a word char: "Engineer(Remote)" → "Engineer (Remote)"
    title = re.sub(r'(\w)\(', r'\1 (', title)
    title = _COUNT_PATTERN.sub("", title)
    title = _TITLE_SUFFIXES.sub("", title)
    # Strip trailing |Remote, (Remote), |Worldwide etc. that aren't part of actual title
    title = re.sub(r'\s*[|(]\s*(Remote|Worldwide|Global|Anywhere)\s*\)?\s*$', "", title, flags=re.IGNORECASE)
    title = title.strip(" -|–—")
    title = _MD_UNSAFE.sub("", title)
    title = re.sub(r"\s{2,}", " ", title)
    title = title.replace("\n", " ").replace("\r", " ")
    return title.strip()


def extract_company_from_title(title: str, url: str = "") -> str:
    """
    Try to extract company name when company field is empty.
    Pattern: 'Job Title at Company Name'
    Fallback: domain name from URL.
    """
    m = _AT_COMPANY.match(title)
    if m:
        return m.group(2).strip()
    if url:
        try:
            domain = urlparse(url).netloc.replace("www.", "")
            # Skip ATS subdomain hosts — they're not company names
            _ATS_HOSTS = {"job-boards.greenhouse.io", "boards.greenhouse.io",
                          "jobs.lever.co", "jobs.ashbyhq.com", "myworkdayjobs.com"}
            if domain in _ATS_HOSTS or any(domain.endswith(h) for h in _ATS_HOSTS):
                return ""
            # Skip generic non-company subdomains as the first token
            first = domain.split(".")[0].lower()
            if first in ("jobs", "careers", "job", "apply", "hire", "hiring", "recruiting", "talent"):
                return ""
            return first.capitalize()
        except Exception:
            pass
    return ""


def normalize_job(job: dict) -> dict | None:
    """
    Normalize a raw scraped job dict.
    Returns None if the job should be discarded (ad URL, category page).
    Modifies and returns the dict in-place otherwise.
    """
    url = (job.get("url") or "").strip()

    # Discard ad/tracking URLs
    if is_ad_url(url):
        return None

    # Discard search results / listing pages (not individual job postings)
    if is_listing_url(url):
        return None

    title = clean_title(job.get("title") or "")
    if not title:
        return None

    # Discard category/listing pages
    if is_category_page(title):
        return None

    # Discard titles that name an aggregator site — it's a listing page, not a job post
    if _AGGREGATOR_IN_TITLE.search(title):
        return None

    # Discard Reddit [FOR HIRE] posts (freelancers seeking work)
    if _FOR_HIRE_PATTERN.search(title):
        return None

    job["title"] = title

    # Clean company
    company = clean_field(job.get("company") or "")
    if not company:
        company = extract_company_from_title(title, url)
    job["company"] = company

    # Clean other fields
    job["location"] = clean_field(job.get("location") or "")
    job["salary"] = validate_salary(clean_field(job.get("salary") or ""))
    # Unescape description before mining — mine from full text, then truncate for storage.
    # Sources like LinkedIn guest, DDG, Serper never populate salary; many job
    # descriptions embed salary ranges as plain text.
    full_description = html.unescape(job.get("description") or "")
    if not job["salary"] and full_description:
        job["salary"] = mine_salary_from_description(full_description)
    job["description"] = full_description[:500]

    # Normalize job_type — scraper field first, infer from title as fallback
    job["job_type"] = _normalize_job_type(job.get("job_type") or "") \
                      or _infer_job_type_from_title(job["title"])

    # Preserve easy_apply boolean
    job["easy_apply"] = bool(job.get("easy_apply"))

    # Infer is_remote from location text or source or existing flag
    loc_lower = job["location"].lower()
    job["is_remote"] = bool(
        job.get("is_remote")
        or "remote" in loc_lower
        or job.get("source", "") in ("remoteok", "weworkremotely", "remotive", "himalayas")
    )

    # Rule-based classification — all deterministic, zero LLM tokens.
    # LLM analyst overwrites these with higher-accuracy values for scored jobs.
    desc = job.get("description") or ""
    job["work_arrangement"]  = classify_work_arrangement(job["location"], desc)
    job["experience_level"]  = classify_experience_level(job["title"])
    job["salary_currency"]   = classify_salary_currency(job.get("salary") or "")
    job["is_salary"]         = bool(job.get("salary"))
    job["is_hybrid"]         = job["work_arrangement"] == "hybrid"
    job["is_equity"]         = bool(_EQUITY_RE.search(desc[:1000]))
    job["is_visa_sponsored"] = bool(_VISA_RE.search(desc[:1000]))
    job["requires_degree"]   = bool(_DEGREE_RE.search(desc[:1000]))

    return job


def relabel_source(job: dict) -> dict:
    """Re-label source based on URL for jobs found via web search.
    A Greenhouse URL found via DDG/Serper should say 'Greenhouse', not 'Google Jobs'."""
    source = (job.get("source") or "").lower()
    if source not in ("google_jobs", "ddg", "serper", "tavily"):
        return job
    url = (job.get("url") or "").lower()
    _URL_TO_SOURCE = [
        ("greenhouse.io/", "greenhouse"),
        ("boards.greenhouse.io/", "greenhouse"),
        ("job-boards.greenhouse.io/", "greenhouse"),
        ("jobs.lever.co/", "lever"),
        ("jobs.ashbyhq.com/", "ashby"),
        ("myworkdayjobs.com/", "workday"),
        ("workable.com/", "workable"),
        ("smartrecruiters.com/", "smartrecruiters"),
        ("wellfound.com/jobs/", "wellfound"),
        ("linkedin.com/jobs/", "linkedin"),
        ("remoteok.com/", "remoteok"),
        ("weworkremotely.com/", "weworkremotely"),
        ("remotive.com/", "remotive"),
        ("himalayas.app/", "himalayas"),
    ]
    for pattern, new_source in _URL_TO_SOURCE:
        if pattern in url:
            job["source"] = new_source
            return job
    return job


def normalize_jobs(jobs: list[dict]) -> list[dict]:
    """Normalize a list of jobs, dropping invalid ones."""
    result = []
    for job in jobs:
        normalized = normalize_job(job)
        if normalized is not None:
            relabel_source(normalized)
            result.append(normalized)
    return result
