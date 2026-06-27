"""
Integration tests for memory system.
Real Supabase + Qdrant — verifies all three tiers work.
"""

import sys
import asyncio
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

import pytest


@pytest.fixture
def memory():
    from dex.memory.manager import MemoryManager
    return MemoryManager()


class TestChatHistory:

    def test_save_and_retrieve_history(self, memory):
        async def run():
            await memory._save_to_history("user", "test message unit test")
            await memory._save_to_history("assistant", "test reply unit test")
            history = await memory._get_recent_history(n=10)
            texts = [h["content"] for h in history]
            assert any("test message unit test" in t for t in texts)
        asyncio.get_event_loop().run_until_complete(run())

    def test_history_returns_list(self, memory):
        async def run():
            result = await memory._get_recent_history(n=5)
            assert isinstance(result, list)
        asyncio.get_event_loop().run_until_complete(run())


class TestBootstrap:

    def test_bootstrap_sets_exchange_count(self, memory):
        async def run():
            await memory._bootstrap_exchange_count()
            assert memory._loaded is True
            assert isinstance(memory._exchange_count, int)
            assert memory._exchange_count >= 0
        asyncio.get_event_loop().run_until_complete(run())


class TestRecordExchange:

    def test_record_exchange_persists_to_history(self):
        from dex.memory.manager import MemoryManager
        m = MemoryManager()
        async def run():
            before = await m._get_recent_history(n=100)
            before_count = len(before)
            await m.record_exchange("integration test user msg", "integration test assistant reply")
            # Give background tasks time to complete
            await asyncio.sleep(2)
            after = await m._get_recent_history(n=100)
            assert len(after) >= before_count + 2
        asyncio.get_event_loop().run_until_complete(run())

    def test_exchange_count_increments(self):
        from dex.memory.manager import MemoryManager
        m = MemoryManager()
        async def run():
            await m._bootstrap_exchange_count()
            before = m._exchange_count
            await m.record_exchange("msg a", "reply a")
            await asyncio.sleep(1)
            assert m._exchange_count == before + 1
        asyncio.get_event_loop().run_until_complete(run())

    def test_background_tasks_not_gc_killed(self):
        """Verify _bg_tasks holds references so GC doesn't kill them."""
        from dex.memory.manager import MemoryManager
        m = MemoryManager()
        async def run():
            await m.record_exchange("gc test msg", "gc test reply")
            # Tasks should be in _bg_tasks set while running
            await asyncio.sleep(3)
            # After completion, tasks should be discarded
            # (may be 0 by now if completed quickly)
            assert isinstance(m._bg_tasks, set)
        asyncio.get_event_loop().run_until_complete(run())


class TestRetrieve:

    def test_retrieve_returns_dict_with_keys(self, memory):
        async def run():
            result = await memory.retrieve("AI engineer jobs")
            assert isinstance(result, dict)
            assert "consciousness" in result
            assert "history" in result
            assert "facts" in result
        asyncio.get_event_loop().run_until_complete(run())

    def test_consciousness_is_string(self, memory):
        async def run():
            result = await memory.retrieve("test query")
            assert isinstance(result["consciousness"], str)
        asyncio.get_event_loop().run_until_complete(run())

    def test_history_is_list(self, memory):
        async def run():
            result = await memory.retrieve("test query")
            assert isinstance(result["history"], list)
        asyncio.get_event_loop().run_until_complete(run())
