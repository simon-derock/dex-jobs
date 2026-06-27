"""
Unit tests for Scout
- _is_real_job: noise/garbage filtering
- _dedup: hash deduplication
- _extract_query: query parsing from natural language
"""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

import pytest
from tests.conftest import make_job, NOISE_JOBS, REAL_JOBS


@pytest.fixture
def scout():
    from dex.agents.scout import Scout
    return Scout()


class TestIsRealJob:

    def test_real_jobs_pass(self, scout):
        for job in REAL_JOBS:
            assert scout._is_real_job(job), f"Real job rejected: {job['title']} | {job['url']}"

    def test_aggregate_count_title_rejected(self, scout):
        job = make_job(title="3,000+ Software Engineer jobs in Chennai", url="https://example.com/job/123")
        assert not scout._is_real_job(job)

    def test_aggregate_count_title_no_plus_rejected(self, scout):
        job = make_job(title="10331 software engineer jobs", url="https://example.com/job/123")
        assert not scout._is_real_job(job)

    def test_linkedin_search_page_rejected(self, scout):
        job = make_job(title="Senior Engineer", url="https://in.linkedin.com/jobs/software-engineer-jobs-chennai")
        assert not scout._is_real_job(job)

    def test_glassdoor_search_page_rejected(self, scout):
        job = make_job(title="Engineer", url="https://www.glassdoor.co.in/Job/chennai-jobs-SRCH.htm")
        assert not scout._is_real_job(job)

    def test_youtube_rejected(self, scout):
        job = make_job(title="YouTube - How to get a job at Google", url="https://youtube.com/watch?v=abc")
        assert not scout._is_real_job(job)

    def test_job_board_homepage_rejected(self, scout):
        job = make_job(title="Find jobs near you", url="https://indeed.com/jobs")
        assert not scout._is_real_job(job)

    def test_freelancer_homepage_rejected(self, scout):
        job = make_job(title="FreelanceJobs and Projects | Freelancer", url="https://www.freelancer.com/job/")
        assert not scout._is_real_job(job)

    def test_remotejobs_io_rejected(self, scout):
        job = make_job(title="Work from home jobs", url="https://www.remotejobs.io/work-from-home")
        assert not scout._is_real_job(job)

    def test_naukri_homepage_rejected(self, scout):
        job = make_job(title="Jobs in India", url="https://www.naukri.com/")
        assert not scout._is_real_job(job)

    def test_all_noise_jobs_rejected(self, scout):
        for job in NOISE_JOBS:
            assert not scout._is_real_job(job), f"Noise job not rejected: {job['title']} | {job['url']}"

    def test_specific_job_url_passes(self, scout):
        job = make_job(title="Senior ML Engineer", url="https://jobs.netflix.com/jobs/12345678")
        assert scout._is_real_job(job)

    def test_greenhouse_url_passes(self, scout):
        job = make_job(title="LLM Engineer", url="https://boards.greenhouse.io/anthropic/jobs/4567890")
        assert scout._is_real_job(job)


class TestDedup:

    def test_identical_jobs_deduped(self, scout):
        jobs = [make_job() for _ in range(5)]  # all identical
        result = scout._dedup(jobs)
        assert len(result) == 1

    def test_distinct_jobs_kept(self, scout):
        from tests.conftest import make_jobs
        jobs = make_jobs(10)
        result = scout._dedup(jobs)
        assert len(result) == 10

    def test_noise_removed_during_dedup(self, scout):
        jobs = NOISE_JOBS + REAL_JOBS
        result = scout._dedup(jobs)
        assert len(result) == len(REAL_JOBS)
        titles = [j["title"] for j in result]
        for real in REAL_JOBS:
            assert real["title"] in titles

    def test_hash_assigned_to_jobs(self, scout):
        from tests.conftest import make_jobs
        jobs = make_jobs(5)
        # Remove hash to simulate pre-dedup state
        for j in jobs:
            j.pop("hash", None)
        result = scout._dedup(jobs)
        for job in result:
            assert "hash" in job
            assert len(job["hash"]) > 0

    def test_same_title_different_source_deduped(self, scout):
        # Same title+company from two sources = same job → deduplicated (source-agnostic hash)
        job1 = make_job(title="AI Engineer", company="OpenAI", source="greenhouse", url="https://a.com/1")
        job2 = make_job(title="AI Engineer", company="OpenAI", source="remoteok", url="https://b.com/2")
        result = scout._dedup([job1, job2])
        assert len(result) == 1

    def test_different_urls_both_kept(self, scout):
        # Different full URLs = different jobs → both kept
        job1 = make_job(title="AI Engineer", company="OpenAI", source="greenhouse",
                        url="https://boards.greenhouse.io/openai/jobs/123456789")
        job2 = make_job(title="AI Engineer", company="OpenAI", source="remoteok",
                        url="https://remoteok.com/remote-jobs/12345")
        result = scout._dedup([job1, job2])
        assert len(result) == 2


class TestExtractQuery:

    def test_hunt_prefix(self, scout):
        assert scout._extract_query("hunt AI engineer remote") == "AI engineer remote"

    def test_find_prefix(self, scout):
        assert scout._extract_query("find 20 ML jobs") == "20 ML jobs"

    def test_search_prefix(self, scout):
        assert scout._extract_query("search data scientist india") == "data scientist india"

    def test_no_prefix_returns_full_text(self, scout):
        assert scout._extract_query("AI engineer remote") == "AI engineer remote"

    def test_empty_string_returns_empty(self, scout):
        assert scout._extract_query("") == ""
