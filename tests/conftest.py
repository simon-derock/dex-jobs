"""
Shared fixtures and fake data factories for DEX test suite.
"""

import os
import sys
from pathlib import Path

# Ensure project root is on path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Load .env before any dex imports
from dotenv import load_dotenv
load_dotenv(ROOT / ".env")

import pytest


# ---------------------------------------------------------------------------
# Fake job factory
# ---------------------------------------------------------------------------

def make_job(
    title="Senior AI Engineer",
    company="Acme Corp",
    location="Remote",
    salary="$120K–$160K/year",
    url="https://acme.com/jobs/ai-engineer-12345",
    source="greenhouse",
    why_fit="Strong alignment with LLM infrastructure requirements.",
    description="Build and deploy LLM-based systems at scale.",
    status="new",
    score=0,
    easy_apply=False,
    job_hash=None,
) -> dict:
    import hashlib
    h = job_hash or hashlib.md5(f"{title}{company}{source}".encode()).hexdigest()
    return {
        "title": title,
        "company": company,
        "location": location,
        "salary": salary,
        "url": url,
        "source": source,
        "why_fit": why_fit,
        "description": description,
        "status": status,
        "score": score,
        "hash": h,
        "id": h,
        "match_reasons": [],
        "easy_apply": easy_apply,
    }


def make_jobs(n: int) -> list[dict]:
    """Generate N distinct fake jobs."""
    sources = ["greenhouse", "reddit", "remoteok", "serper", "tavily", "bluesky"]
    roles = [
        "AI Engineer", "ML Engineer", "LLM Engineer", "Data Scientist",
        "Backend Engineer", "Full Stack Engineer", "Platform Engineer",
        "DevOps Engineer", "Software Engineer", "Research Engineer",
    ]
    companies = [
        "OpenAI", "Anthropic", "Google", "Meta", "Netflix", "Stripe",
        "Airbnb", "Uber", "Figma", "Notion", "Linear", "Vercel",
    ]
    return [
        make_job(
            title=f"{roles[i % len(roles)]} L{(i % 3) + 3} #{i}",
            company=companies[i % len(companies)],
            location="Remote" if i % 3 == 0 else "San Francisco, CA",
            salary=f"${100 + i * 2}K–${120 + i * 2}K/year" if i % 4 != 0 else "",
            url=f"https://jobs.example.com/role-{i:04d}",
            source=sources[i % len(sources)],
            why_fit=f"Fit reason for job {i}." if i % 5 != 0 else "",
            job_hash=f"fakehash{i:08x}",
        )
        for i in range(n)
    ]


# ---------------------------------------------------------------------------
# Garbage / noise job factory
# ---------------------------------------------------------------------------

NOISE_JOBS = [
    make_job(title="3,000+ Software Engineer jobs in Chennai", url="https://in.linkedin.com/jobs/software-engineer-jobs-chennai", source="google_jobs"),
    make_job(title="10,331 software engineer jobs in Chennai, March 2026", url="https://www.glassdoor.co.in/Job/chennai-software-engineer-jobs-SRCH.htm", source="google_jobs"),
    make_job(title="Software Engineer Jobs in Chennai | Careerjet", url="https://www.careerjet.co.in/software-engineer-jobs/Chennai", source="google_jobs"),
    make_job(title="Find jobs near you", url="https://www.indeed.com/jobs?q=engineer", source="google_jobs"),
    make_job(title="YouTube — How to get a job at Google", url="https://www.youtube.com/watch?v=abc123", source="google_jobs"),
    make_job(title="Job search tips blog 2026", url="https://medium.com/job-search-tips", source="google_jobs"),
    make_job(title="Work from home jobs - 100% Vetted", url="https://www.remotejobs.io/work-from-home", source="google_jobs"),
    make_job(title="FreelanceJobs and Projects | Freelancer", url="https://www.freelancer.com/job/", source="google_jobs"),
    make_job(title="Hiring now — all roles", url="https://www.naukri.com/", source="google_jobs"),
]

REAL_JOBS = [
    make_job(title="Senior ML Engineer", company="Netflix", url="https://jobs.netflix.com/jobs/senior-ml-engineer-12345"),
    make_job(title="LLM Infrastructure Engineer", company="Anthropic", url="https://boards.greenhouse.io/anthropic/jobs/4567890"),
    make_job(title="AI Platform Engineer", company="OpenAI", url="https://openai.com/careers/ai-platform-engineer"),
]


@pytest.fixture
def fake_job():
    return make_job()


@pytest.fixture
def fake_jobs_25():
    return make_jobs(25)


@pytest.fixture
def fake_jobs_100():
    return make_jobs(100)


@pytest.fixture
def fake_jobs_200():
    return make_jobs(200)
