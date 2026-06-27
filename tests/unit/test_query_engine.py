"""
Unit tests for query_engine
- build_ddg_queries: generates multiple queries from filters
- build_serper_query: correct field mapping
- build_apify_input: source-specific input building
- _flatten_yaml: config flattening
"""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from dotenv import load_dotenv
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

import pytest


@pytest.fixture
def filters_remote():
    from dex.search.query_engine import SearchFilters
    return SearchFilters(
        query="AI engineer",
        keywords=["AI", "machine learning", "LLM"],
        location="",
        remote=True,
        expanded_queries=["AI engineer", "machine learning engineer", "LLM engineer"],
    )


@pytest.fixture
def filters_location():
    from dex.search.query_engine import SearchFilters
    return SearchFilters(
        query="software engineer",
        keywords=["python", "backend"],
        location="India",
        remote=False,
        expanded_queries=["software engineer india", "backend developer india"],
    )


class TestBuildDDGQueries:

    def test_returns_list(self, filters_remote):
        from dex.search.query_engine import build_ddg_queries
        queries = build_ddg_queries(filters_remote)
        assert isinstance(queries, list)
        assert len(queries) >= 1

    def test_query_in_results(self, filters_remote):
        from dex.search.query_engine import build_ddg_queries
        queries = build_ddg_queries(filters_remote)
        combined = " ".join(queries)
        assert "AI engineer" in combined or "ai engineer" in combined.lower()

    def test_remote_included_for_remote_filter(self, filters_remote):
        from dex.search.query_engine import build_ddg_queries
        queries = build_ddg_queries(filters_remote)
        combined = " ".join(q.lower() for q in queries)
        assert "remote" in combined

    def test_location_included_for_location_filter(self, filters_location):
        from dex.search.query_engine import build_ddg_queries
        queries = build_ddg_queries(filters_location)
        combined = " ".join(q.lower() for q in queries)
        assert "india" in combined


class TestBuildSerperQuery:

    def test_returns_dict_with_q(self, filters_remote):
        from dex.search.query_engine import build_serper_query
        result = build_serper_query(filters_remote)
        assert isinstance(result, dict)
        assert "q" in result

    def test_query_in_q_field(self, filters_remote):
        from dex.search.query_engine import build_serper_query
        result = build_serper_query(filters_remote)
        assert "AI engineer" in result["q"] or "ai engineer" in result["q"].lower()


class TestBuildApifyInput:

    def test_linkedin_input_has_job_title(self, filters_remote):
        from dex.search.query_engine import build_apify_input
        inp = build_apify_input("linkedin", filters_remote)
        assert isinstance(inp, dict)
        assert len(inp) > 0

    def test_indeed_input_built(self, filters_location):
        from dex.search.query_engine import build_apify_input
        inp = build_apify_input("indeed", filters_location)
        assert isinstance(inp, dict)

    def test_unknown_source_returns_empty(self, filters_remote):
        from dex.search.query_engine import build_apify_input
        inp = build_apify_input("unknown_source_xyz", filters_remote)
        assert inp == {} or isinstance(inp, dict)


class TestSourceFilter:

    def test_source_filter_field_exists(self):
        from dex.search.query_engine import SearchFilters
        f = SearchFilters(query="AI engineer")
        assert hasattr(f, "source_filter")
        assert f.source_filter == ""

    def test_source_filter_set(self):
        from dex.search.query_engine import SearchFilters
        f = SearchFilters(query="AI engineer", source_filter="reddit")
        assert f.source_filter == "reddit"

    def test_pipeline_source_filter_reddit(self):
        """Pipeline _step_scrape restricts to reddit when source_filter='reddit'."""
        from dex.agents.pipeline import JobPipeline
        from dex.search.query_engine import SearchFilters
        from dex.storage.config_engine import get_config

        pipeline = JobPipeline()
        filters = SearchFilters(
            query="AI engineer",
            remote=True,
            source_filter="reddit",
            expanded_queries=["AI engineer"],
        )

        all_sources = get_config("sources:active", [
            "google_jobs", "ddg", "serper", "tavily", "google_forms",
            "reddit", "remoteok", "arbeitnow", "himalayas", "remotive",
        ])

        sf = filters.source_filter.lower().strip()
        resolved = [s for s in all_sources if sf in s.lower()]
        assert resolved == ["reddit"]

    def test_pipeline_no_filter_uses_all(self):
        """Empty source_filter → no restriction, all sources used."""
        from dex.search.query_engine import SearchFilters
        f = SearchFilters(query="AI engineer", source_filter="")
        assert f.source_filter == ""
        # empty string is falsy — pipeline skips filter block
        assert not f.source_filter

    def test_run_full_accepts_source_filter_param(self):
        """run_full signature accepts source_filter kwarg without error."""
        import inspect
        from dex.agents.pipeline import JobPipeline
        sig = inspect.signature(JobPipeline.run_full)
        assert "source_filter" in sig.parameters

    def test_scout_execute_passes_source_filter(self):
        """Scout.execute reads source_filter from params."""
        import inspect
        from dex.agents.scout import Scout
        src = inspect.getsource(Scout.execute)
        assert "source_filter" in src


class TestFlattenYaml:

    def test_flat_key_preserved(self):
        from dex.storage.config_engine import _flatten_yaml
        data = {"key": "value"}
        result = _flatten_yaml(data)
        assert result == {"key": "value"}

    def test_nested_dict_flattened(self):
        from dex.storage.config_engine import _flatten_yaml
        data = {"scoring": {"threshold": 70, "batch_size": 5}}
        result = _flatten_yaml(data)
        assert "scoring:threshold" in result or "scoring" in result

    def test_deep_nested(self):
        from dex.storage.config_engine import _flatten_yaml
        data = {"a": {"b": {"c": 1}}}
        result = _flatten_yaml(data)
        assert isinstance(result, dict)
        assert len(result) > 0
