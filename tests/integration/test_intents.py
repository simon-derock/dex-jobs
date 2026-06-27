"""
Integration tests — ReAct agent loop via real orchestrator + real LLM.
Tests that different user messages produce correct tool calls / responses.
No mocks on LLM or DB. Only bypasses Telegram transport.
"""

import sys
import asyncio
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

import pytest


@pytest.fixture
def orchestrator():
    from dex.agents.orchestrator import Orchestrator
    return Orchestrator()


class TestRegexFallback:
    """Emergency regex fallback — only covers critical intents when all LLMs fail."""

    def test_search_fallback(self, orchestrator):
        result = orchestrator._regex_fallback("hunt AI engineer remote", 123)
        assert "Got it" in result or "Working" in result

    def test_find_fallback(self, orchestrator):
        result = orchestrator._regex_fallback("find 20 ML jobs", 123)
        assert "Got it" in result or "Working" in result

    def test_status_fallback(self, orchestrator):
        result = orchestrator._regex_fallback("status", 123)
        assert "Got it" in result or "Working" in result

    def test_credits_fallback(self, orchestrator):
        result = orchestrator._regex_fallback("credits", 123)
        assert "Got it" in result or "Working" in result

    def test_help_fallback(self, orchestrator):
        result = orchestrator._regex_fallback("help", 0)
        assert "DEX Commands" in result

    def test_reset_fallback(self, orchestrator):
        result = orchestrator._regex_fallback("reset history", 123)
        assert "Got it" in result or "Working" in result

    def test_show_saved_fallback(self, orchestrator):
        result = orchestrator._regex_fallback("show saved jobs", 123)
        assert "Got it" in result or "Working" in result

    def test_last_n_fallback(self, orchestrator):
        result = orchestrator._regex_fallback("send last 100 jobs", 123)
        assert "Got it" in result or "Working" in result

    def test_bare_yes_no_match(self, orchestrator):
        result = orchestrator._regex_fallback("yes", 0)
        assert "trouble" in result.lower() or "try again" in result.lower()

    def test_bare_no_no_match(self, orchestrator):
        result = orchestrator._regex_fallback("no", 0)
        assert "trouble" in result.lower() or "try again" in result.lower()


class TestRoutedResponses:
    """Call route() with real LLM — check response shape and content."""

    def test_help_returns_commands(self):
        from dex.bot.router import route_message
        response = asyncio.get_event_loop().run_until_complete(
            route_message("help", chat_id=999)
        )
        assert isinstance(response, str)
        assert len(response) > 50
        # Agent should return help text (either via tool or DONE)
        lower = response.lower()
        assert "search" in lower or "hunt" in lower or "find" in lower

    def test_status_returns_info(self):
        from dex.bot.router import route_message
        response = asyncio.get_event_loop().run_until_complete(
            route_message("status", chat_id=999)
        )
        assert isinstance(response, str)
        assert len(response) > 20

    def test_credits_returns_vault_info(self):
        from dex.bot.router import route_message
        response = asyncio.get_event_loop().run_until_complete(
            route_message("credits", chat_id=999)
        )
        assert isinstance(response, str)
        assert len(response) > 20

    def test_yes_does_not_trigger_job_search(self):
        from dex.bot.router import route_message
        response = asyncio.get_event_loop().run_until_complete(
            route_message("yes", chat_id=999)
        )
        # Should NOT start scraping
        assert "Scraped:" not in response
        assert "Pipeline" not in response

    def test_bare_no_does_not_trigger_job_search(self):
        from dex.bot.router import route_message
        response = asyncio.get_event_loop().run_until_complete(
            route_message("no", chat_id=999)
        )
        assert "Scraped:" not in response

    def test_reset_history_works(self):
        from dex.bot.router import route_message
        response = asyncio.get_event_loop().run_until_complete(
            route_message("reset history", chat_id=999)
        )
        lower = response.lower()
        assert "cleared" in lower or "reset" in lower or "conversation" in lower

    def test_unknown_greeting_gets_response(self):
        from dex.bot.router import route_message
        response = asyncio.get_event_loop().run_until_complete(
            route_message("hello", chat_id=999)
        )
        assert isinstance(response, str)
        assert len(response) > 5

    def test_concurrent_lock_rejects_duplicate(self):
        """Second request while first is running should be rejected."""
        from dex.agents.orchestrator import Orchestrator
        orch = Orchestrator()
        lock = orch._get_lock(999)

        # Manually lock to simulate in-flight request
        loop = asyncio.get_event_loop()
        loop.run_until_complete(lock.acquire())

        # Second request should return "still working" message
        response = loop.run_until_complete(orch.route("hello", chat_id=999))
        assert "still working" in response.lower() or "wait" in response.lower()

        lock.release()


class TestFollowUpFlow:
    """Multi-turn conversation state tests."""

    def test_last_result_stored(self):
        from dex.agents.orchestrator import Orchestrator
        orch = Orchestrator()
        orch._last_result = "fake job results"
        assert orch._last_result == "fake job results"

    def test_history_persists_across_calls(self):
        from dex.agents.orchestrator import Orchestrator
        orch = Orchestrator()
        orch._add_to_history("user", "hello")
        orch._add_to_history("assistant", "hi there")
        assert len(orch._history) == 2
