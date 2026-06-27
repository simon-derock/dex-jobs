"""
End-to-end tests — real LLM, real scrapers, real Supabase, real Qdrant.
Only the Telegram transport is bypassed (call route_message directly).

These tests actually scrape jobs, embed them, generate blurbs, and format output.
Run these manually / sparingly — they consume API credits.

Usage:
    pytest tests/e2e/test_live_pipeline.py -v -s
"""

import sys
import asyncio
import time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

import pytest


class TestLivePipeline:

    def test_small_search_5_jobs(self):
        """Search for 5 jobs — full pipeline, check output quality."""
        async def run():
            from dex.bot.router import route_message
            start = time.time()
            response = await route_message("find 5 AI engineer jobs remote", chat_id=999)
            elapsed = time.time() - start

            print(f"\n⏱  Pipeline completed in {elapsed:.1f}s")
            print(f"📏  Response length: {len(response)} chars")
            print(f"\n--- RESPONSE START ---\n{response[:3000]}\n--- RESPONSE END ---")

            # Structure checks
            assert isinstance(response, str)
            assert len(response) > 100
            assert "**" not in response, "Double asterisk found!"
            assert "N/A" not in response, "N/A found in response!"

            # Content checks
            assert "Job link:" in response or "Pipeline Complete" in response or "No new jobs" in response

            # Speed check (should complete in under 5 minutes)
            assert elapsed < 300, f"Pipeline too slow: {elapsed:.1f}s"

        asyncio.get_event_loop().run_until_complete(run())

    def test_output_has_separators_between_jobs(self):
        """Jobs should be separated by ──────────────────────────────."""
        async def run():
            from dex.bot.router import route_message
            response = await route_message("find 3 ML engineer jobs", chat_id=999)
            print(f"\n{response[:2000]}")
            # If multiple jobs found, separators should be present
            if response.count("Job link:") > 1:
                assert "──────────────────────────────" in response, "Missing separator between jobs!"
        asyncio.get_event_loop().run_until_complete(run())

    def test_query_reflected_in_response(self):
        """The query should appear in the pipeline summary."""
        async def run():
            from dex.bot.router import route_message
            response = await route_message("hunt data scientist remote", chat_id=999)
            # Query should appear somewhere in response
            assert "data scientist" in response.lower() or "Pipeline Complete" in response or "No new jobs" in response
        asyncio.get_event_loop().run_until_complete(run())

    def test_pipeline_stats_in_summary(self):
        """Response should include Scraped/New/Showing stats."""
        async def run():
            from dex.bot.router import route_message
            response = await route_message("find AI engineer jobs", chat_id=999)
            print(f"\n{response[:1000]}")
            # Either has stats or no new jobs message
            has_stats = "Scraped:" in response and "New:" in response
            no_jobs = "No new jobs" in response or "duplicates" in response
            assert has_stats or no_jobs
        asyncio.get_event_loop().run_until_complete(run())

    def test_empty_query_handled_gracefully(self):
        """Edge case: if somehow empty query reaches pipeline, it should not crash."""
        async def run():
            from dex.agents.pipeline import JobPipeline
            pipeline = JobPipeline()
            response = await pipeline.run_full("yes", chat_id=999)
            print(f"\n{response}")
            # Should return the 'no query found' message, not crash
            assert isinstance(response, str)
            assert len(response) > 0
        asyncio.get_event_loop().run_until_complete(run())


class TestLiveDBQueries:

    def test_show_all_jobs_in_db(self):
        """Ask bot to show jobs from DB — tests reporter + Supabase query."""
        async def run():
            from dex.bot.router import route_message
            response = await route_message("report daily", chat_id=999)
            print(f"\n{response[:2000]}")
            assert isinstance(response, str)
            assert len(response) > 20
            assert "**" not in response
        asyncio.get_event_loop().run_until_complete(run())

    def test_status_shows_real_data(self):
        async def run():
            from dex.bot.router import route_message
            response = await route_message("status", chat_id=999)
            print(f"\n{response}")
            assert isinstance(response, str)
            assert "**" not in response
        asyncio.get_event_loop().run_until_complete(run())

    def test_credits_shows_vault_state(self):
        async def run():
            from dex.bot.router import route_message
            response = await route_message("credits", chat_id=999)
            print(f"\n{response}")
            assert isinstance(response, str)
        asyncio.get_event_loop().run_until_complete(run())


class TestLivePromptVariations:
    """All the ways a user might phrase job searches — none should crash."""

    PROMPTS = [
        "find 10 AI engineer jobs remote",
        "get me 5 backend developer roles in India",
        "hunt machine learning engineer positions",
        "search for LLM engineer jobs",
        "give me software engineer jobs at startups",
        "find remote data scientist jobs paying 100k+",
        "20 python developer jobs",
        "AI jobs",
    ]

    def test_all_prompt_variations_respond(self):
        async def run():
            from dex.bot.router import route_message
            # Test just first 3 to save credits — run all manually when needed
            for prompt in self.PROMPTS[:3]:
                print(f"\n🔍 Testing: '{prompt}'")
                try:
                    response = await route_message(prompt, chat_id=999)
                    assert isinstance(response, str), f"Non-string response for '{prompt}'"
                    assert "**" not in response, f"Double asterisk in response for '{prompt}'"
                    print(f"   ✅ {len(response)} chars returned")
                except Exception as e:
                    pytest.fail(f"Prompt '{prompt}' raised: {e}")
        asyncio.get_event_loop().run_until_complete(run())
