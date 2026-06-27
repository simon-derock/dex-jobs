"""
Stress tests — concurrent route_message() calls.
Verifies no deadlocks, semaphore issues, or shared state corruption.
"""

import sys
import asyncio
import time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

import pytest


class TestConcurrentRouting:

    def test_5_concurrent_status_calls(self):
        """5 simultaneous status queries — no crashes, all respond."""
        async def run():
            from dex.bot.router import route_message
            tasks = [route_message("status", chat_id=i) for i in range(5)]
            start = time.time()
            results = await asyncio.gather(*tasks, return_exceptions=True)
            elapsed = time.time() - start

            errors = [r for r in results if isinstance(r, Exception)]
            assert not errors, f"Errors in concurrent calls: {errors}"
            assert all(isinstance(r, str) for r in results)
            print(f"\n5 concurrent status calls completed in {elapsed:.2f}s")
        asyncio.get_event_loop().run_until_complete(run())

    def test_5_concurrent_help_calls(self):
        async def run():
            from dex.bot.router import route_message
            tasks = [route_message("help", chat_id=i) for i in range(5)]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            errors = [r for r in results if isinstance(r, Exception)]
            assert not errors
        asyncio.get_event_loop().run_until_complete(run())

    def test_3_concurrent_credits_calls(self):
        async def run():
            from dex.bot.router import route_message
            tasks = [route_message("credits", chat_id=i) for i in range(3)]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            errors = [r for r in results if isinstance(r, Exception)]
            assert not errors
        asyncio.get_event_loop().run_until_complete(run())

    def test_mixed_concurrent_prompts(self):
        """Different intent types all at once — tests no shared state pollution."""
        async def run():
            from dex.bot.router import route_message
            prompts = [
                ("status", 1),
                ("help", 2),
                ("credits", 3),
                ("reset history", 4),
                ("hello", 5),
            ]
            tasks = [route_message(p, chat_id=cid) for p, cid in prompts]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            errors = [r for r in results if isinstance(r, Exception)]
            assert not errors, f"Errors: {errors}"
            assert all(isinstance(r, str) and len(r) > 0 for r in results)
        asyncio.get_event_loop().run_until_complete(run())

    def test_no_double_asterisk_under_concurrent_load(self):
        """Concurrent formatting — no markdown corruption."""
        async def run():
            from dex.bot.router import route_message
            tasks = [route_message("help", chat_id=i) for i in range(3)]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for r in results:
                if isinstance(r, str):
                    assert "**" not in r, f"Double asterisk in concurrent response: {r[:100]}"
        asyncio.get_event_loop().run_until_complete(run())
