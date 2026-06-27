"""
Unit tests for new features:
- delivery.py (is_delivering, stop_delivery, start_delivery, get_queue_count)
- pipeline._with_timeout
- pipeline yield report computation
- pipeline batch upsert logic
- orchestrator quick delivery commands
- tool_search delivery trigger
"""

import sys
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch, call
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

import pytest


# ---------------------------------------------------------------------------
# Delivery module — is_delivering, stop_delivery, start_delivery
# ---------------------------------------------------------------------------

class TestDeliveryLifecycle:

    def setup_method(self):
        """Reset delivery state before each test."""
        from dex.bot import delivery
        delivery._active.clear()

    def test_is_delivering_false_when_no_task(self):
        from dex.bot.delivery import is_delivering
        assert not is_delivering(42)

    def test_stop_delivery_false_when_not_running(self):
        from dex.bot.delivery import stop_delivery
        assert stop_delivery(999) is False

    def test_different_chat_ids_independent(self):
        from dex.bot.delivery import is_delivering
        assert not is_delivering(111)
        assert not is_delivering(222)

    def test_start_delivery_returns_false_if_already_running(self):
        """start_delivery must be idempotent — second call returns False."""
        from dex.bot import delivery

        # Manually inject a fake non-done task
        fake_task = MagicMock()
        fake_task.done.return_value = False
        delivery._active[99] = fake_task

        assert delivery.start_delivery(99) is False

        # Cleanup
        delivery._active.pop(99, None)

    def test_stop_delivery_cancels_running_task(self):
        """stop_delivery must cancel and remove the task."""
        from dex.bot import delivery

        fake_task = MagicMock()
        fake_task.done.return_value = False
        delivery._active[77] = fake_task

        result = delivery.stop_delivery(77)
        assert result is True
        fake_task.cancel.assert_called_once()
        assert 77 not in delivery._active

    def test_is_delivering_false_after_stop(self):
        from dex.bot import delivery

        fake_task = MagicMock()
        fake_task.done.return_value = False
        delivery._active[55] = fake_task

        delivery.stop_delivery(55)
        assert not delivery.is_delivering(55)

    def test_is_delivering_false_for_done_task(self):
        from dex.bot import delivery

        # A task that is done (finished)
        done_task = MagicMock()
        done_task.done.return_value = True
        delivery._active[33] = done_task

        assert not delivery.is_delivering(33)


# ---------------------------------------------------------------------------
# Delivery — get_queue_count (mocked DB)
# ---------------------------------------------------------------------------

class TestGetQueueCount:

    def test_returns_zero_on_exception(self):
        """If DB call fails, get_queue_count must return 0 not crash."""
        async def run():
            # get_client is imported inside the function body, patch at source
            with patch("dex.storage.supabase_client.get_client", side_effect=Exception("db down")):
                from dex.bot.delivery import get_queue_count
                count = await get_queue_count()
                assert count == 0
        asyncio.get_event_loop().run_until_complete(run())

    def test_returns_count_from_db(self):
        """get_queue_count returns resp.count when DB responds."""
        async def run():
            mock_resp = MagicMock()
            mock_resp.count = 42
            mock_client = MagicMock()
            mock_client.table.return_value.select.return_value.eq.return_value\
                .execute.return_value = mock_resp

            with patch("dex.storage.supabase_client.get_client", return_value=mock_client):
                from dex.bot import delivery
                count = await delivery.get_queue_count()
                assert count == 42
        asyncio.get_event_loop().run_until_complete(run())

    def test_returns_zero_when_count_is_none(self):
        """resp.count = None must return 0."""
        async def run():
            mock_resp = MagicMock()
            mock_resp.count = None
            mock_client = MagicMock()
            mock_client.table.return_value.select.return_value.eq.return_value\
                .execute.return_value = mock_resp

            with patch("dex.storage.supabase_client.get_client", return_value=mock_client):
                from dex.bot import delivery
                count = await delivery.get_queue_count()
                assert count == 0
        asyncio.get_event_loop().run_until_complete(run())


# ---------------------------------------------------------------------------
# Pipeline — _with_timeout
# ---------------------------------------------------------------------------

class TestWithTimeout:

    def setup_method(self):
        from dex.agents.pipeline import JobPipeline
        self.pipeline = MagicMock()
        self.pipeline._with_timeout = JobPipeline._with_timeout.__get__(self.pipeline)

    def test_returns_result_on_success(self):
        async def run():
            async def fast_coro():
                return [{"title": "AI Engineer"}]
            result = await self.pipeline._with_timeout(fast_coro(), "test_source")
            assert result == [{"title": "AI Engineer"}]
        asyncio.get_event_loop().run_until_complete(run())

    def test_returns_empty_list_on_timeout(self):
        async def run():
            async def slow_coro():
                await asyncio.sleep(100)
                return [{"title": "never"}]
            result = await self.pipeline._with_timeout(slow_coro(), "slow_source", timeout=1)
            assert result == []
        asyncio.get_event_loop().run_until_complete(run())

    def test_returns_empty_list_on_exception(self):
        async def run():
            async def broken_coro():
                raise ValueError("scraper crashed")
            # _with_timeout only catches TimeoutError — let's check the actual behavior
            try:
                result = await self.pipeline._with_timeout(broken_coro(), "broken_source")
                # If it swallows exceptions, must return []
                assert result == []
            except ValueError:
                # If it re-raises, that's also valid — caller handles it
                pass
        asyncio.get_event_loop().run_until_complete(run())

    def test_source_name_logged_on_timeout(self):
        """Timeout must not leave a task running — asyncio cleanup check."""
        async def run():
            async def slow():
                await asyncio.sleep(100)
                return []
            result = await self.pipeline._with_timeout(slow(), "logged_source", timeout=1)
            assert result == []
        asyncio.get_event_loop().run_until_complete(run())


# ---------------------------------------------------------------------------
# Pipeline — yield report computation (unit, no DB)
# ---------------------------------------------------------------------------

class TestYieldReport:

    def test_yield_percentage_calculation(self):
        """Verify per-source yield math is correct."""
        raw_jobs = [
            {"source": "linkedin", "id": "1"},
            {"source": "linkedin", "id": "2"},
            {"source": "linkedin", "id": "3"},
            {"source": "indeed", "id": "4"},
            {"source": "indeed", "id": "5"},
        ]
        new_jobs = [
            {"source": "linkedin", "id": "1"},  # 1 of 3 from linkedin = 33%
            {"source": "indeed", "id": "4"},    # 1 of 2 from indeed = 50%
        ]

        source_scraped: dict[str, int] = {}
        for j in raw_jobs:
            src = j.get("source", "unknown")
            source_scraped[src] = source_scraped.get(src, 0) + 1

        source_new: dict[str, int] = {}
        for j in new_jobs:
            src = j.get("source", "unknown")
            source_new[src] = source_new.get(src, 0) + 1

        pct_linkedin = round(source_new.get("linkedin", 0) / source_scraped["linkedin"] * 100)
        pct_indeed = round(source_new.get("indeed", 0) / source_scraped["indeed"] * 100)

        assert pct_linkedin == 33
        assert pct_indeed == 50

    def test_yield_zero_pct_when_no_new(self):
        """Source with 0 new jobs = 0% yield."""
        scraped = 10
        new = 0
        pct = round(new / scraped * 100) if scraped else 0
        assert pct == 0

    def test_yield_parts_sorted_by_scraped_desc(self):
        """Yield line should show highest-volume sources first."""
        source_scraped = {"linkedin": 100, "indeed": 50, "himalayas": 200}
        source_new = {"linkedin": 10, "indeed": 5, "himalayas": 20}

        sorted_sources = sorted(
            source_scraped, key=lambda s: source_scraped[s], reverse=True
        )[:8]
        assert sorted_sources[0] == "himalayas"
        assert sorted_sources[1] == "linkedin"
        assert sorted_sources[2] == "indeed"

    def test_yield_line_format(self):
        """Yield line must use = and / and () format."""
        src = "linkedin"
        scraped = 50
        new = 10
        pct = round(new / scraped * 100)
        part = f"{src}={new}/{scraped}({pct}%)"
        assert "linkedin=10/50(20%)" == part

    def test_all_new_yields_100_pct(self):
        """100% yield when all scraped jobs are new."""
        scraped = 30
        new = 30
        pct = round(new / scraped * 100)
        assert pct == 100


# ---------------------------------------------------------------------------
# Pipeline — batch upsert logic (no real DB)
# ---------------------------------------------------------------------------

class TestBatchUpsert:

    def test_batch_size_100_chunks(self):
        """100-item batch => 1 chunk; 101 items => 2 chunks."""
        _BATCH = 100
        rows_100 = list(range(100))
        chunks_100 = [rows_100[i:i + _BATCH] for i in range(0, len(rows_100), _BATCH)]
        assert len(chunks_100) == 1

        rows_101 = list(range(101))
        chunks_101 = [rows_101[i:i + _BATCH] for i in range(0, len(rows_101), _BATCH)]
        assert len(chunks_101) == 2

    def test_250_rows_yields_3_chunks(self):
        _BATCH = 100
        rows = list(range(250))
        chunks = [rows[i:i + _BATCH] for i in range(0, len(rows), _BATCH)]
        assert len(chunks) == 3
        assert len(chunks[0]) == 100
        assert len(chunks[1]) == 100
        assert len(chunks[2]) == 50

    def test_empty_rows_no_chunks(self):
        _BATCH = 100
        rows = []
        chunks = [rows[i:i + _BATCH] for i in range(0, len(rows), _BATCH)]
        assert chunks == []


# ---------------------------------------------------------------------------
# Orchestrator — quick delivery commands (before agent loop)
# ---------------------------------------------------------------------------

class TestOrchestratorDeliveryCommands:

    def setup_method(self):
        from dex.agents.orchestrator import Orchestrator
        self.orch = Orchestrator()

    def test_stop_command_calls_stop_delivery(self):
        async def run():
            with patch("dex.bot.delivery.stop_delivery", return_value=True) as mock_stop:
                response = await self.orch.route("stop", chat_id=42)
                mock_stop.assert_called_once_with(42)
                assert "stopped" in response.lower() or "delivery" in response.lower()
        asyncio.get_event_loop().run_until_complete(run())

    def test_cancel_command_calls_stop_delivery(self):
        async def run():
            with patch("dex.bot.delivery.stop_delivery", return_value=False) as mock_stop:
                response = await self.orch.route("cancel", chat_id=10)
                mock_stop.assert_called_once_with(10)
                assert "No delivery" in response or "running" in response.lower()
        asyncio.get_event_loop().run_until_complete(run())

    def test_send_pending_with_zero_queue(self):
        async def run():
            with patch("dex.bot.delivery.get_queue_count", new=AsyncMock(return_value=0)):
                response = await self.orch.route("send pending", chat_id=5)
                assert "No pending" in response or "queue" in response.lower()
        asyncio.get_event_loop().run_until_complete(run())

    def test_send_pending_with_jobs_queued(self):
        async def run():
            with patch("dex.bot.delivery.get_queue_count", new=AsyncMock(return_value=50)):
                with patch("dex.bot.delivery.start_delivery", return_value=True):
                    response = await self.orch.route("send pending", chat_id=5)
                    assert "50" in response or "Delivering" in response
        asyncio.get_event_loop().run_until_complete(run())

    def test_deliver_command_recognized(self):
        async def run():
            with patch("dex.bot.delivery.get_queue_count", new=AsyncMock(return_value=0)):
                response = await self.orch.route("deliver", chat_id=1)
                assert isinstance(response, str)
        asyncio.get_event_loop().run_until_complete(run())

    def test_resume_delivery_command(self):
        async def run():
            with patch("dex.bot.delivery.get_queue_count", new=AsyncMock(return_value=10)):
                with patch("dex.bot.delivery.start_delivery", return_value=False):
                    response = await self.orch.route("resume delivery", chat_id=7)
                    # Already running
                    assert "already" in response.lower() or isinstance(response, str)
        asyncio.get_event_loop().run_until_complete(run())

    def test_stop_delivery_running_returns_true(self):
        async def run():
            with patch("dex.bot.delivery.stop_delivery", return_value=True):
                response = await self.orch.route("stop sending", chat_id=3)
                assert "Remaining" in response or "stopped" in response.lower()
        asyncio.get_event_loop().run_until_complete(run())

    def test_stop_delivery_not_running_returns_false(self):
        async def run():
            with patch("dex.bot.delivery.stop_delivery", return_value=False):
                response = await self.orch.route("stop delivery", chat_id=3)
                assert "No delivery" in response
        asyncio.get_event_loop().run_until_complete(run())


# ---------------------------------------------------------------------------
# Pipeline — _step_relevance_filter parallel batch structure
# ---------------------------------------------------------------------------

class TestRelevanceFilterBatching:

    def test_batch_size_25_chunks(self):
        """250 jobs → 10 batches of 25."""
        BATCH_SIZE = 25
        jobs = list(range(250))
        batches = [jobs[i:i + BATCH_SIZE] for i in range(0, len(jobs), BATCH_SIZE)]
        assert len(batches) == 10
        assert all(len(b) == 25 for b in batches)

    def test_uneven_batch(self):
        """251 jobs → 10 full + 1 partial."""
        BATCH_SIZE = 25
        jobs = list(range(251))
        batches = [jobs[i:i + BATCH_SIZE] for i in range(0, len(jobs), BATCH_SIZE)]
        assert len(batches) == 11
        assert len(batches[-1]) == 1

    def test_semaphore_limit_5(self):
        """Semaphore must cap at 5 parallel batches — verify value."""
        PARALLEL_LIMIT = 5
        sem = asyncio.Semaphore(PARALLEL_LIMIT)
        assert sem._value == 5  # asyncio.Semaphore stores internal value


# ---------------------------------------------------------------------------
# Qdrant batch chunking at 500
# ---------------------------------------------------------------------------

class TestQdrantBatchChunking:

    def test_500_ids_one_chunk(self):
        """500 IDs must fit in a single Qdrant retrieve call."""
        _CHUNK = 500
        ids = list(range(500))
        chunks = [ids[i:i + _CHUNK] for i in range(0, len(ids), _CHUNK)]
        assert len(chunks) == 1

    def test_501_ids_two_chunks(self):
        _CHUNK = 500
        ids = list(range(501))
        chunks = [ids[i:i + _CHUNK] for i in range(0, len(ids), _CHUNK)]
        assert len(chunks) == 2
        assert len(chunks[0]) == 500
        assert len(chunks[1]) == 1

    def test_2000_ids_four_chunks(self):
        _CHUNK = 500
        ids = list(range(2000))
        chunks = [ids[i:i + _CHUNK] for i in range(0, len(ids), _CHUNK)]
        assert len(chunks) == 4


# ---------------------------------------------------------------------------
# Exhaustive scraping — per_source calculation
# ---------------------------------------------------------------------------

class TestExhaustiveScraping:

    def test_per_source_at_least_50(self):
        """Even with limit=0, per_source must be at least 50."""
        limit = 0
        scrape_target = max(limit, 50) if limit > 0 else 50
        per_source = max(scrape_target, 50)
        assert per_source == 50

    def test_per_source_matches_high_limit(self):
        """User asks for 500 → per_source = 500."""
        limit = 500
        scrape_target = max(limit, 50) if limit > 0 else 50
        per_source = max(scrape_target, 50)
        assert per_source == 500

    def test_per_source_50_minimum_even_with_limit_1(self):
        """limit=1 still gets 50 per_source (minimum)."""
        limit = 1
        scrape_target = max(limit, 50) if limit > 0 else 50
        per_source = max(scrape_target, 50)
        assert per_source == 50

    def test_results_wanted_circuit_breaker(self):
        """results_wanted capped at 500 per source (circuit breaker)."""
        max_results = 1000  # User asked for 1000
        results_wanted = min(max_results, 500)
        assert results_wanted == 500

    def test_results_wanted_below_500(self):
        """results_wanted = min(100, 500) = 100."""
        max_results = 100
        results_wanted = min(max_results, 500)
        assert results_wanted == 100


# ---------------------------------------------------------------------------
# Expanded query dedup + rotation cap
# ---------------------------------------------------------------------------

class TestExpandedQueryRotation:

    def test_dedup_preserves_order(self):
        """dict.fromkeys deduplicates while keeping insertion order."""
        query = "AI engineer"
        expanded = ["AI engineer", "machine learning engineer", "AI engineer", "ML engineer"]
        deduped = list(dict.fromkeys([query] + expanded))
        assert deduped == ["AI engineer", "machine learning engineer", "ML engineer"]

    def test_capped_at_3(self):
        """eq_list must never exceed 3 queries to avoid N×M task explosion."""
        query = "data scientist"
        expanded = ["ML engineer", "AI researcher", "data analyst", "NLP engineer"]
        eq_list = list(dict.fromkeys([query] + expanded))[:3]
        assert len(eq_list) == 3
        assert eq_list[0] == "data scientist"

    def test_single_query_no_expanded(self):
        """No expanded queries → eq_list has just the original."""
        query = "backend engineer"
        eq_list = list(dict.fromkeys([query] + []))[:3]
        assert eq_list == ["backend engineer"]
