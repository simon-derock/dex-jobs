"""
E2E prompt quality tests.
Tests follow-up flows, all intent types, and output quality with real LLM.
"""

import sys
import asyncio
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

import pytest


class TestFollowUpFlows:

    def test_search_then_report(self):
        """Search → then ask for a report — should work in sequence."""
        async def run():
            from dex.bot.router import route_message
            await route_message("status", chat_id=999)
            response = await route_message("report daily", chat_id=999)
            print(f"\n{response[:1000]}")
            assert isinstance(response, str)
            assert "**" not in response
        asyncio.get_event_loop().run_until_complete(run())

    def test_config_then_verify(self):
        """Change config → verify it took effect."""
        async def run():
            from dex.bot.router import route_message
            from dex.storage.config_engine import get_config, invalidate_cache

            # Set top_n to 15
            r1 = await route_message("set pipeline:format_top_n to 15", chat_id=999)
            print(f"\nConfig update response: {r1}")
            assert any(w in r1.lower() for w in ("updated", "set", "config", "pipeline", "15"))

            # Verify in DB
            invalidate_cache("pipeline:format_top_n")
            val = get_config("pipeline:format_top_n")
            assert val == 15 or str(val) == "15", f"Expected 15, got {val}"

            # Reset to 25
            await route_message("set pipeline:format_top_n to 25", chat_id=999)
        asyncio.get_event_loop().run_until_complete(run())

    def test_reset_history_then_fresh_context(self):
        """Reset history → memory should be cleared."""
        async def run():
            from dex.bot.router import route_message
            r = await route_message("reset history", chat_id=999)
            assert "cleared" in r.lower() or "reset" in r.lower()
        asyncio.get_event_loop().run_until_complete(run())


class TestAllIntentTypesLive:
    """Every intent type — real LLM response, check no crashes, no ** markdown."""

    async def _r(self, prompt: str) -> str:
        from dex.bot.router import route_message
        return await route_message(prompt, chat_id=999)

    def test_help(self):
        async def run():
            r = await self._r("help")
            assert "**" not in r
            assert len(r) > 50
            print(f"\nhelp: {r[:300]}")
        asyncio.get_event_loop().run_until_complete(run())

    def test_status(self):
        async def run():
            r = await self._r("status")
            assert "**" not in r
            print(f"\nstatus: {r[:300]}")
        asyncio.get_event_loop().run_until_complete(run())

    def test_credits(self):
        async def run():
            r = await self._r("credits")
            assert isinstance(r, str)
            print(f"\ncredits: {r[:300]}")
        asyncio.get_event_loop().run_until_complete(run())

    def test_report_daily(self):
        async def run():
            r = await self._r("report daily")
            assert "**" not in r
            print(f"\nreport: {r[:500]}")
        asyncio.get_event_loop().run_until_complete(run())

    def test_show_job_nonexistent(self):
        async def run():
            r = await self._r("show job #000000ab")
            assert isinstance(r, str)
            assert "**" not in r
            print(f"\nshow_job: {r}")
        asyncio.get_event_loop().run_until_complete(run())

    def test_mark_applied_nonexistent(self):
        async def run():
            r = await self._r("mark applied #000000ab")
            assert isinstance(r, str)
            assert "**" not in r
            print(f"\nmark_applied: {r}")
        asyncio.get_event_loop().run_until_complete(run())

    def test_greeting_gets_response(self):
        async def run():
            r = await self._r("hello DEX")
            assert isinstance(r, str)
            assert len(r) > 5
            print(f"\ngreeting: {r}")
        asyncio.get_event_loop().run_until_complete(run())

    def test_casual_chat(self):
        async def run():
            r = await self._r("what can you do?")
            assert isinstance(r, str)
            assert len(r) > 10
            print(f"\nchat: {r[:300]}")
        asyncio.get_event_loop().run_until_complete(run())

    def test_yes_no_no_pipeline(self):
        async def run():
            for word in ["yes", "no", "yeah", "ok", "sure"]:
                r = await self._r(word)
                assert "Scraped:" not in r, f"'{word}' triggered pipeline!"
                assert "Pipeline" not in r, f"'{word}' triggered pipeline!"
                print(f"\n'{word}' → {r[:100]}")
        asyncio.get_event_loop().run_until_complete(run())
