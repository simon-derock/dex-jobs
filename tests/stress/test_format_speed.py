"""
Stress tests — formatting speed and correctness at scale.
200 jobs formatted, measured, validated.
"""

import sys
import time
import asyncio
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

import pytest
from tests.conftest import make_jobs


class TestFormatSpeed:

    def test_200_jobs_format_under_1s(self):
        from dex.agents.reporter import Reporter
        reporter = Reporter()
        jobs = make_jobs(200)

        # Prime the template cache (one DB fetch), then time pure formatting
        reporter.format_job_card(jobs[0])

        start = time.time()
        cards = [reporter.format_job_card(j) for j in jobs]
        elapsed = time.time() - start

        assert len(cards) == 200
        assert elapsed < 1.0, f"Formatting 200 jobs took {elapsed:.2f}s — too slow"

    def test_200_jobs_no_double_asterisks(self):
        from dex.agents.reporter import Reporter
        reporter = Reporter()
        jobs = make_jobs(200)
        cards = [reporter.format_job_card(j) for j in jobs]
        broken = [i for i, c in enumerate(cards) if "**" in c]
        assert not broken, f"{len(broken)} cards have double asterisks at indexes: {broken[:10]}"

    def test_200_jobs_no_na(self):
        from dex.agents.reporter import Reporter
        reporter = Reporter()
        # Half with missing fields
        jobs = make_jobs(100)
        for j in jobs[::2]:
            j["location"] = ""
            j["salary"] = ""
        cards = [reporter.format_job_card(j) for j in jobs]
        broken = [i for i, c in enumerate(cards) if "N/A" in c]
        assert not broken, f"{len(broken)} cards have N/A at indexes: {broken[:10]}"

    def test_100_jobs_separator_count(self):
        from dex.agents.reporter import Reporter
        reporter = Reporter()
        jobs = make_jobs(100)
        cards = [reporter.format_job_card(j) for j in jobs]
        output = "\n\n──────────────────────────────\n\n".join(cards)
        assert output.count("──────────────────────────────") == 99

    def test_all_cards_have_job_link(self):
        from dex.agents.reporter import Reporter
        reporter = Reporter()
        jobs = make_jobs(50)
        cards = [reporter.format_job_card(j) for j in jobs]
        missing = [i for i, c in enumerate(cards) if "Job link:" not in c]
        assert not missing, f"{len(missing)} cards missing job link at: {missing[:10]}"


class TestDeduplicationSpeed:

    def test_dedup_500_jobs_under_2s(self):
        from dex.agents.scout import Scout
        scout = Scout()
        # Mix real and duplicates
        base = make_jobs(250)
        dupes = make_jobs(250)  # same hashes as base
        all_jobs = base + dupes

        start = time.time()
        result = scout._dedup(all_jobs)
        elapsed = time.time() - start

        assert elapsed < 2.0, f"Dedup 500 jobs took {elapsed:.2f}s"
        assert len(result) == 250  # duplicates removed

    def test_dedup_removes_noise_at_scale(self):
        from dex.agents.scout import Scout
        from tests.conftest import NOISE_JOBS
        scout = Scout()

        real = make_jobs(50)
        noise = NOISE_JOBS * 10  # 90 noise jobs
        mixed = real + noise

        result = scout._dedup(mixed)
        assert len(result) == 50
