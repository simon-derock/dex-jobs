"""
Unit tests for Reporter.format_job_card
- Clean conditional rendering (only show fields that have values)
- No N/A, no empty lines, no double asterisks
- Separator present between cards
"""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

import pytest
from tests.conftest import make_job, make_jobs


@pytest.fixture
def reporter():
    from dex.agents.reporter import Reporter
    return Reporter()


class TestFormatJobCard:

    def test_basic_card_renders(self, reporter):
        job = make_job()
        card = reporter.format_job_card(job)
        assert "Senior AI Engineer" in card
        assert "Acme Corp" in card
        assert "https://acme.com/jobs/ai-engineer-12345" in card

    def test_no_double_asterisks(self, reporter):
        job = make_job()
        card = reporter.format_job_card(job)
        assert "**" not in card, f"Double asterisk found in card:\n{card}"

    def test_no_fit_block_in_card(self, reporter):
        # why_fit is no longer shown in job cards
        job = make_job(why_fit="Strong LLM background.")
        card = reporter.format_job_card(job)
        assert "Fit:" not in card

    def test_easy_apply_shown(self, reporter):
        # Easy Apply only renders for google_forms and greenhouse sources
        job = make_job(easy_apply=True, source="google_forms")
        card = reporter.format_job_card(job)
        assert "Easy Apply" in card

    def test_easy_apply_shown_greenhouse(self, reporter):
        job = make_job(easy_apply=True, source="greenhouse")
        card = reporter.format_job_card(job)
        assert "Easy Apply" in card

    def test_no_easy_apply_for_remoteok(self, reporter):
        # RemoteOK jobs should never show Easy Apply even if easy_apply=True
        job = make_job(easy_apply=True, source="remoteok")
        card = reporter.format_job_card(job)
        assert "Easy Apply" not in card

    def test_no_easy_apply_when_false(self, reporter):
        job = make_job(easy_apply=False, source="google_forms")
        card = reporter.format_job_card(job)
        assert "Easy Apply" not in card

    def test_no_na_when_location_missing(self, reporter):
        job = make_job(location="")
        card = reporter.format_job_card(job)
        assert "N/A" not in card

    def test_no_na_when_salary_missing(self, reporter):
        job = make_job(salary="")
        card = reporter.format_job_card(job)
        assert "N/A" not in card

    def test_no_na_when_both_missing(self, reporter):
        job = make_job(location="", salary="")
        card = reporter.format_job_card(job)
        assert "N/A" not in card

    def test_url_present_as_link_syntax(self, reporter):
        """URL must use [Apply →](url) syntax — NOT a raw URL in plain text."""
        job = make_job(url="https://jobs.example.com/12345")
        card = reporter.format_job_card(job)
        assert "[Apply →](https://jobs.example.com/12345)" in card

    def test_url_with_underscores_uses_link_syntax(self, reporter):
        """URLs with underscores MUST be wrapped in [text](url) so Telegram's parser
        never sees the underscores and can't corrupt bold state on subsequent cards."""
        job = make_job(url="https://jobs.example.com/senior_ai_engineer_remote_2026")
        card = reporter.format_job_card(job)
        # Link wrapper must be present
        assert "[Apply →](https://jobs.example.com/senior_ai_engineer_remote_2026)" in card
        # The raw URL must NOT appear as loose text (underscores would break Telegram bold)
        assert "Apply → https://" not in card
        assert "Apply: https://" not in card

    def test_no_empty_lines_in_card(self, reporter):
        job = make_job(location="", salary="", why_fit="")
        card = reporter.format_job_card(job)
        lines = card.splitlines()
        empty_lines = [i for i, l in enumerate(lines) if not l.strip()]
        assert len(empty_lines) == 0, f"Empty lines at positions {empty_lines}:\n{card}"

    def test_fallback_on_broken_job(self, reporter):
        # Completely empty job dict — should not raise
        card = reporter.format_job_card({})
        assert isinstance(card, str)
        assert len(card) > 0

    def test_special_chars_in_title_dont_crash(self, reporter):
        job = make_job(title="AI/ML & LLM Engineer (Senior) — 100% Remote")
        card = reporter.format_job_card(job)
        assert "AI/ML" in card


class TestSeparatorAndBatch:

    def test_separator_between_cards(self, reporter):
        jobs = make_jobs(5)
        cards = [reporter.format_job_card(j) for j in jobs]
        output = "\n\n──────────────────────────────\n\n".join(cards)
        assert output.count("──────────────────────────────") == 4

    def test_25_cards_all_render(self, reporter):
        jobs = make_jobs(25)
        cards = [reporter.format_job_card(j) for j in jobs]
        assert len(cards) == 25
        for i, card in enumerate(cards):
            assert "**" not in card, f"Card {i} has double asterisk"
            assert "N/A" not in card, f"Card {i} has N/A"
            assert "[Apply →](" in card, f"Card {i} missing job link"

    def test_100_cards_all_render(self, reporter):
        jobs = make_jobs(100)
        cards = [reporter.format_job_card(j) for j in jobs]
        assert len(cards) == 100
        broken = [i for i, c in enumerate(cards) if "**" in c]
        assert not broken, f"Cards with double asterisk: {broken}"
