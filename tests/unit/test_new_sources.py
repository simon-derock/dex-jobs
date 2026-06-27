"""
Unit tests for the active compliant job sources: bluesky and mastodon.
All tests are fully offline — no real HTTP calls made.
"""

import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

def run(coro):
    """Helper: run an async coroutine from a sync test method."""
    return asyncio.get_event_loop().run_until_complete(coro)

# ─────────────────────────────────────────────
# BlueSky
# ─────────────────────────────────────────────

class TestBlueSky:
    def _make_post(self, text: str, uri: str = "at://did/app.bsky.feed.post/abc",
                   handle: str = "company.bsky.social", embed_url: str = "") -> dict:
        return {
            "uri": uri,
            "record": {"text": text},
            "author": {"handle": handle, "displayName": "Acme Corp"},
            "embed": {"external": {"uri": embed_url}} if embed_url else {},
        }

    def test_job_signal_filter_passes_hiring_post(self):
        from dex.search.bluesky import search_jobs
        post = self._make_post(
            "We're hiring a backend engineer! Apply now: https://jobs.example.com",
            embed_url="https://jobs.example.com"
        )
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {"posts": [post]}

        with patch("httpx.AsyncClient") as mock_cls:
            mock_c = AsyncMock()
            mock_c.__aenter__ = AsyncMock(return_value=mock_c)
            mock_c.__aexit__ = AsyncMock(return_value=False)
            mock_c.get = AsyncMock(return_value=mock_resp)
            mock_cls.return_value = mock_c
            results = run(search_jobs("backend engineer", max_results=10))

        assert len(results) >= 1
        assert results[0]["source"] == "bluesky"
        assert results[0]["url"] == "https://jobs.example.com"
        assert results[0]["company"] == "Acme Corp"

    def test_non_job_post_filtered_out(self):
        from dex.search.bluesky import search_jobs
        post = self._make_post(
            "Just had coffee. Backend engineers are cool people.",
            embed_url="https://coffee.example.com"
        )
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {"posts": [post]}

        with patch("httpx.AsyncClient") as mock_cls:
            mock_c = AsyncMock()
            mock_c.__aenter__ = AsyncMock(return_value=mock_c)
            mock_c.__aexit__ = AsyncMock(return_value=False)
            mock_c.get = AsyncMock(return_value=mock_resp)
            mock_cls.return_value = mock_c
            results = run(search_jobs("backend engineer", max_results=10))

        assert len(results) == 0

    def test_dedup_same_uri(self):
        from dex.search.bluesky import search_jobs
        post = self._make_post(
            "We're hiring! https://jobs.example.com",
            uri="at://did/post/same123",
            embed_url="https://jobs.example.com"
        )
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {"posts": [post, post]}  # same URI twice

        with patch("httpx.AsyncClient") as mock_cls:
            mock_c = AsyncMock()
            mock_c.__aenter__ = AsyncMock(return_value=mock_c)
            mock_c.__aexit__ = AsyncMock(return_value=False)
            mock_c.get = AsyncMock(return_value=mock_resp)
            mock_cls.return_value = mock_c
            results = run(search_jobs("backend engineer", max_results=10))

        urls = [r["url"] for r in results]
        assert len(urls) == len(set(urls))

    def test_http_error_returns_empty(self):
        from dex.search.bluesky import search_jobs
        with patch("httpx.AsyncClient") as mock_cls:
            mock_c = AsyncMock()
            mock_c.__aenter__ = AsyncMock(return_value=mock_c)
            mock_c.__aexit__ = AsyncMock(return_value=False)
            mock_c.get = AsyncMock(side_effect=Exception("connection refused"))
            mock_cls.return_value = mock_c
            results = run(search_jobs("backend engineer"))
        assert results == []

    def test_max_results_cap(self):
        from dex.search.bluesky import search_jobs
        posts = [
            self._make_post(
                f"Now hiring engineer #{i}! https://jobs.example.com/{i}",
                uri=f"at://did/post/{i}",
                embed_url=f"https://jobs.example.com/{i}"
            )
            for i in range(20)
        ]
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {"posts": posts}

        with patch("httpx.AsyncClient") as mock_cls:
            mock_c = AsyncMock()
            mock_c.__aenter__ = AsyncMock(return_value=mock_c)
            mock_c.__aexit__ = AsyncMock(return_value=False)
            mock_c.get = AsyncMock(return_value=mock_resp)
            mock_cls.return_value = mock_c
            results = run(search_jobs("engineer", max_results=5))

        assert len(results) <= 5

    def test_job_signals_regex(self):
        from dex.search.bluesky import _JOB_SIGNALS
        assert _JOB_SIGNALS.search("We're hiring a DevOps engineer")
        assert _JOB_SIGNALS.search("Join our team — apply now!")
        assert _JOB_SIGNALS.search("Open role: backend engineer")
        assert _JOB_SIGNALS.search("Now hiring ML engineers")
        assert not _JOB_SIGNALS.search("I love working with engineers")
        assert not _JOB_SIGNALS.search("Coffee chat about backend systems")


# ─────────────────────────────────────────────
# Mastodon
# ─────────────────────────────────────────────

class TestMastodon:
    def _make_post(self, text: str, post_id: str = "123",
                   card_url: str = "") -> dict:
        return {
            "id": post_id,
            "content": f"<p>{text}</p>",
            "url": f"https://mastodon.social/@techco/{post_id}",
            "account": {"display_name": "TechCo", "username": "techco"},
            "card": {"url": card_url} if card_url else {},
        }

    def test_strip_html(self):
        from dex.search.mastodon import _strip_html
        assert _strip_html("<p>We're <b>hiring</b> engineers!</p>") == "We're hiring engineers!"
        assert _strip_html("plain text") == "plain text"
        assert _strip_html("<a href='x'>Link</a>") == "Link"

    def test_keyword_match(self):
        from dex.search.mastodon import _keyword_match
        assert _keyword_match("hiring a DevOps engineer today", "devops engineer")
        assert _keyword_match("ML roles available", "ML engineer")
        assert _keyword_match("Backend engineer position open", "backend engineer")
        assert not _keyword_match("random tweet about coffee", "devops engineer")
        assert not _keyword_match("cloud infrastructure talk", "devops engineer")

    def test_extract_url_card_first(self):
        from dex.search.mastodon import _extract_url
        post = {"card": {"url": "https://apply.company.com/job/123"}, "url": "https://mastodon.social/@co/999"}
        assert _extract_url(post, "text with https://other.com") == "https://apply.company.com/job/123"

    def test_extract_url_text_fallback(self):
        from dex.search.mastodon import _extract_url
        post = {"card": {}, "url": "https://mastodon.social/@co/999"}
        assert _extract_url(post, "Apply at https://jobs.startup.io/role") == "https://jobs.startup.io/role"

    def test_extract_url_post_fallback(self):
        from dex.search.mastodon import _extract_url
        post = {"card": {}, "url": "https://mastodon.social/@co/999"}
        assert _extract_url(post, "no URL in here") == "https://mastodon.social/@co/999"

    def test_keyword_match_filter(self):
        from dex.search.mastodon import search_jobs
        matching = self._make_post(
            "We are hiring a DevOps engineer! Apply at https://jobs.co/devops",
            post_id="1", card_url="https://jobs.co/devops"
        )
        irrelevant = self._make_post(
            "Great article about cloud infrastructure",
            post_id="2", card_url="https://blog.co/cloud"
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = [matching, irrelevant]

        with patch("httpx.AsyncClient") as mock_cls:
            mock_c = AsyncMock()
            mock_c.__aenter__ = AsyncMock(return_value=mock_c)
            mock_c.__aexit__ = AsyncMock(return_value=False)
            mock_c.get = AsyncMock(return_value=mock_resp)
            mock_cls.return_value = mock_c
            results = run(search_jobs("devops engineer", max_results=10))

        assert all(r["source"] == "mastodon" for r in results)
        texts = [r["description"] for r in results]
        assert not any("article about cloud" in t for t in texts)

    def test_404_instance_returns_empty(self):
        from dex.search.mastodon import search_jobs
        mock_resp = MagicMock()
        mock_resp.status_code = 404

        with patch("httpx.AsyncClient") as mock_cls:
            mock_c = AsyncMock()
            mock_c.__aenter__ = AsyncMock(return_value=mock_c)
            mock_c.__aexit__ = AsyncMock(return_value=False)
            mock_c.get = AsyncMock(return_value=mock_resp)
            mock_cls.return_value = mock_c
            results = run(search_jobs("ml engineer"))

        assert results == []

    def test_dedup_same_post_id(self):
        from dex.search.mastodon import search_jobs
        post = self._make_post(
            "We're hiring ML engineers! https://jobs.ai/ml",
            post_id="999", card_url="https://jobs.ai/ml"
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = [post, post]

        with patch("httpx.AsyncClient") as mock_cls:
            mock_c = AsyncMock()
            mock_c.__aenter__ = AsyncMock(return_value=mock_c)
            mock_c.__aexit__ = AsyncMock(return_value=False)
            mock_c.get = AsyncMock(return_value=mock_resp)
            mock_cls.return_value = mock_c
            results = run(search_jobs("ml engineer", max_results=50))

        assert len(results) == 1

    def test_network_error_returns_empty(self):
        from dex.search.mastodon import search_jobs
        with patch("httpx.AsyncClient") as mock_cls:
            mock_c = AsyncMock()
            mock_c.__aenter__ = AsyncMock(return_value=mock_c)
            mock_c.__aexit__ = AsyncMock(return_value=False)
            mock_c.get = AsyncMock(side_effect=Exception("timeout"))
            mock_cls.return_value = mock_c
            results = run(search_jobs("backend engineer"))
        assert results == []


# ─────────────────────────────────────────────
# Pipeline integration — new sources wired in
# ─────────────────────────────────────────────

class TestPipelineNewSources:
    def test_new_source_labels_in_reporter(self):
        """All active sources must have display labels."""
        from dex.agents.reporter import Reporter
        r = Reporter()
        expected = {
            "bluesky": "BlueSky",
            "mastodon": "Mastodon",
            "greenhouse": "Greenhouse",
            "himalayas": "Himalayas",
            "remotive": "Remotive",
            "weworkremotely": "WeWorkRemotely",
            "hackernews": "HackerNews",
        }
        for source, label in expected.items():
            assert r._SOURCE_LABELS.get(source) == label, \
                f"'{source}' label: got {r._SOURCE_LABELS.get(source)!r}, expected {label!r}"

    def test_pipeline_methods_exist(self):
        """Active search methods must exist on JobPipeline."""
        from dex.agents.pipeline import JobPipeline
        p = JobPipeline()
        for method in ["_search_bluesky", "_search_mastodon"]:
            assert hasattr(p, method), f"Missing method: {method}"
            assert callable(getattr(p, method))

    def test_pipeline_bluesky_returns_empty_on_error(self):
        from dex.agents.pipeline import JobPipeline
        p = JobPipeline()
        with patch("dex.search.bluesky.search_jobs", side_effect=Exception("boom")):
            result = run(p._search_bluesky("engineer"))
        assert result == []

    def test_pipeline_mastodon_returns_empty_on_error(self):
        from dex.agents.pipeline import JobPipeline
        p = JobPipeline()
        with patch("dex.search.mastodon.search_jobs", side_effect=Exception("boom")):
            result = run(p._search_mastodon("engineer"))
        assert result == []
