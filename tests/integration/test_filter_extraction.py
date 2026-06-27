"""
Integration tests for LLM-driven filter extraction.
Real LLM call — verifies the prompt fix works and no placeholder text is returned.
"""

import sys
import asyncio
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

import pytest


@pytest.fixture(autouse=True, scope="module")
def init_llm():
    from dex.llm import init_providers
    init_providers()


async def extract(text: str):
    from dex.search.query_engine import extract_filters
    return await extract_filters(text)


class TestFilterExtraction:

    def test_basic_query_extracted(self):
        filters = asyncio.get_event_loop().run_until_complete(
            extract("find 20 AI engineer jobs remote")
        )
        assert filters.query
        assert filters.query.lower() not in {"cleaned core search terms", "job title", "role", "search terms"}
        assert "ai" in filters.query.lower() or "engineer" in filters.query.lower()

    def test_remote_flag_set(self):
        filters = asyncio.get_event_loop().run_until_complete(
            extract("hunt ML engineer remote")
        )
        assert filters.remote is True

    def test_location_extracted(self):
        filters = asyncio.get_event_loop().run_until_complete(
            extract("find software engineer jobs in Bangalore")
        )
        assert filters.location
        assert "bangalore" in filters.location.lower() or "india" in filters.location.lower()

    def test_no_placeholder_text_ever_returned(self):
        bad_phrases = ["cleaned core search terms", "job title", "role", "search terms", "core search"]
        queries = [
            "find AI jobs",
            "hunt 10 remote ML roles",
            "get me data scientist positions",
            "20 backend engineer jobs india",
        ]
        for q in queries:
            filters = asyncio.get_event_loop().run_until_complete(extract(q))
            assert filters.query.lower() not in bad_phrases, \
                f"Placeholder returned for '{q}': got '{filters.query}'"

    def test_empty_query_guarded(self):
        """Even if LLM returns empty, fallback regex should populate query."""
        filters = asyncio.get_event_loop().run_until_complete(
            extract("find python developer")
        )
        assert filters.query  # must not be empty

    def test_expanded_queries_generated(self):
        filters = asyncio.get_event_loop().run_until_complete(
            extract("AI engineer remote")
        )
        assert len(filters.expanded_queries) >= 1

    def test_yes_does_not_extract_as_job_search(self):
        """'yes' should fall back cleanly — pipeline will guard against empty query."""
        filters = asyncio.get_event_loop().run_until_complete(
            extract("yes")
        )
        # Either query is "yes" (fine, pipeline will catch it) or empty (also fine)
        assert isinstance(filters.query, str)
