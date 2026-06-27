"""
Job Pipeline — the core flow that chains all agents.

Scrape -> Dedup -> Embed -> Blurb -> Format -> Send

Fully dynamic: LLM extracts filters from natural language,
generates source-specific queries, passes structured params to every source.
Permission gate on large batches.
"""

import asyncio
import os
from datetime import datetime

from dex.agents.scout import Scout
from dex.agents.analyst import Analyst
from dex.agents.writer import Writer
from dex.agents.reporter import Reporter
from dex.rag.embedder import embed_texts
from dex.rag.qdrant_client import (
    point_exists, points_exist_batch, upsert_points, JOBS_COLLECTION,
)
from dex.storage.supabase_client import get_client
from dex.storage.config_engine import get_config
from dex.utils.logger import get_logger, Timer

log = get_logger("pipeline")


class JobPipeline:
    def __init__(self):
        self.scout = Scout()
        self.analyst = Analyst()
        self.writer = Writer()
        self.reporter = Reporter()
        self._permission_callback = None

    def set_permission_callback(self, cb):
        """Set callback for permission gate: async fn(msg) -> bool."""
        self._permission_callback = cb

    async def run_full(self, query: str, chat_id: int | None = None, source_filter: str = "", limit: int = 0) -> str:
        """Run the complete pipeline end-to-end with professional status updates."""
        with Timer() as t:
            # Step 0: Extract dynamic filters from natural language
            from dex.search.query_engine import extract_filters
            filters = await extract_filters(query)

            if not filters.query:
                return f"No job query found in '{query[:80]}'. Try: 'hunt AI engineer remote'"

            # Override source_filter if passed explicitly from orchestrator params
            if source_filter:
                filters.source_filter = source_filter.lower().strip()

            # Effective limit: explicit param > filter-extracted > default 25
            _DEFAULT_SHOW = 25
            effective_limit = limit if limit > 0 else (filters.limit if filters.limit != 0 else _DEFAULT_SHOW)
            unlimited = (limit == -1 or filters.limit == -1)

            # Step 1: Scrape with dynamic filters
            # Pass user's requested limit so scrapers paginate deep enough
            scrape_target = max(limit, 50) if limit > 0 else 50
            await self._send_status(chat_id,
                f"Exhaustive scraping {filters.query} across all sources (target: {scrape_target})...")
            raw_jobs = await self._step_scrape(filters, target=scrape_target)
            if not raw_jobs:
                return f"No jobs found for '{filters.query}'. Filters: location={filters.location}, remote={filters.remote}"

            # Step 2: Dedup
            await self._send_status(chat_id,
                f"Scraped {len(raw_jobs)} raw jobs. Deduplicating...")
            new_jobs = self._step_dedup(raw_jobs)
            if not new_jobs:
                return f"Found {len(raw_jobs)} jobs but all are duplicates."

            # Step 2b: LLM relevance pre-filter
            deduped_count = len(new_jobs)
            await self._send_status(chat_id,
                f"{deduped_count} unique new jobs. Running relevance filter...")
            new_jobs = await self._step_relevance_filter(new_jobs, filters.query, filters.salary_min)
            if not new_jobs:
                return f"All deduplicated jobs were filtered as irrelevant by relevance check."

            # When salary_min is set, surface jobs with matching salary data first,
            # sorted by extracted numeric salary descending within that group.
            if filters.salary_min > 0:
                from dex.utils.normalizer import validate_salary as _vsalary, _parse_salary_amount
                has_salary = [j for j in new_jobs if _vsalary(j.get("salary") or "")]
                no_salary  = [j for j in new_jobs if not _vsalary(j.get("salary") or "")]
                has_salary.sort(key=lambda j: _parse_salary_amount(j.get("salary") or ""), reverse=True)
                new_jobs = has_salary + no_salary

            # Permission gate for large batches
            threshold = get_config("permission_gate:threshold", 100)
            from dex.agents import get_permission_callback
            active_cb = self._permission_callback or get_permission_callback()
            if len(new_jobs) > threshold and active_cb:
                approved = await active_cb(
                    f"Found {len(new_jobs)} new jobs. Process all? Reply YES to confirm.",
                    chat_id=chat_id,
                )
                if not approved:
                    return f"Found {len(new_jobs)} new jobs. Waiting for approval to process."

            # Step 2c: Score top candidates against resume (LLM — cerebras 235B)
            resume_ctx = await self._get_resume_context(filters.query)
            _score_cfg = get_config("pipeline:score_top_n", 200)
            score_n = min(len(new_jobs), int(_score_cfg) if _score_cfg is not None else 200)
            if score_n > 0:
                await self._send_status(chat_id,
                    f"Scoring top {score_n} jobs against your profile...")
                scored_slice = await self.analyst.execute(new_jobs[:score_n], resume_ctx)
                new_jobs = scored_slice + new_jobs[score_n:]
                new_jobs.sort(key=lambda j: j.get("score", 0), reverse=True)

            # Step 3: Embed
            await self._send_status(chat_id,
                f"{len(new_jobs)} relevant jobs. Embedding vectors...")
            await self._step_embed(new_jobs)

            # Step 4: Save — archive any stale queued jobs from previous searches first,
            # so delivery only sees THIS run's jobs and never dumps an old backlog.
            try:
                from dex.storage.supabase_client import get_client as _gc
                _gc().table("jobs").update({"status": "extra"}).eq("status", "queued").execute()
            except Exception:
                pass

            if unlimited:
                queued_jobs = new_jobs
                extra_jobs = []
            else:
                queued_jobs = new_jobs[:effective_limit]
                extra_jobs = new_jobs[effective_limit:]

            # Tag status before save
            for j in queued_jobs:
                j["_status"] = "queued"
            for j in extra_jobs:
                j["_status"] = "extra"

            all_to_save = queued_jobs + extra_jobs
            await self._send_status(chat_id,
                f"Saving {len(all_to_save)} jobs ({len(queued_jobs)} queued, {len(extra_jobs)} held)...")
            await self._step_save(all_to_save)

            # Step 5: Generate why-fit blurbs + format top N cards
            top_n = min(len(queued_jobs), effective_limit if not unlimited else len(queued_jobs))
            top_jobs = queued_jobs[:top_n]
            await self._send_status(chat_id,
                f"Generating match summaries for top {len(top_jobs)} jobs...")
            top_jobs = await self._step_blurbs(top_jobs, resume_ctx)
            cards = self._step_format(top_jobs)
            # Persist blurbs + mark as sent (they ship in the response)
            await self._step_mark_sent(top_jobs)

        log.info("pipeline_complete",
            query=filters.query, filters_location=filters.location,
            filters_remote=filters.remote, total_scraped=len(raw_jobs),
            new_deduped=deduped_count, relevant=len(new_jobs),
            shown=len(cards), latency_ms=t.latency_ms,
        )

        # Per-source yield report — compute after all dedup/relevance stages
        source_scraped: dict[str, int] = {}
        for j in raw_jobs:
            src = j.get("source", "unknown")
            source_scraped[src] = source_scraped.get(src, 0) + 1
        source_new: dict[str, int] = {}
        for j in new_jobs:
            src = j.get("source", "unknown")
            source_new[src] = source_new.get(src, 0) + 1

        # Compact yield line for orchestrator
        yield_parts = []
        for src in sorted(source_scraped, key=lambda s: source_scraped[s], reverse=True)[:8]:
            scraped = source_scraped[src]
            new = source_new.get(src, 0)
            pct = round(new / scraped * 100) if scraped else 0
            yield_parts.append(f"{src}={new}/{scraped}({pct}%)")
        yield_line = " | ".join(yield_parts)

        queued_count = len(queued_jobs)
        extra_count = len(extra_jobs)

        summary = f"*Pipeline Complete*\nQuery: {filters.query}"
        if filters.location:
            summary += f" | Location: {filters.location}"
        if filters.remote:
            summary += " | Remote"
        summary += f"\nScraped: {len(raw_jobs)} | New: {deduped_count} | Relevant: {len(new_jobs)} | Queued: {queued_count}"
        if extra_count > 0:
            summary += f" | Extra: {extra_count}"
        summary += f"\nYield: {yield_line}\n\n"

        if cards:
            summary += "\n\n──────────────────────────────\n\n".join(cards)
        else:
            summary += "No new jobs found."

        # Courtesy ask: if extras are held, append offer to the summary
        if extra_count > 0:
            summary += (
                f"\n\n---\n\n"
                f"I have *{extra_count}* more matching jobs held. "
                f"Reply with a number, \"all\", or \"skip\"."
            )

        # Store yield metadata for orchestrator access
        self._last_yield = {
            "total_scraped": len(raw_jobs),
            "total_new": deduped_count,
            "total_relevant": len(new_jobs),
            "queued": queued_count,
            "extra": extra_count,
            "source_yield": {src: {"scraped": source_scraped.get(src, 0),
                                    "new": source_new.get(src, 0)}
                              for src in source_scraped},
        }

        return summary

    async def _step_scrape(self, filters, target: int = 50) -> list[dict]:
        """Scrape from all active public sources with dynamic filters.
        target: how many NEW jobs the user wants. We overshoot to survive dedup.
        """
        from dex.search.query_engine import build_ddg_queries, build_serper_queries
        per_source = 500
        log.info("step_scrape", query=filters.query, location=filters.location,
                 remote=filters.remote, target=target, per_source=per_source)

        sources = get_config("sources:active", [
            "google_jobs", "ddg", "serper", "tavily", "google_forms",
            "reddit", "remoteok", "arbeitnow", "himalayas", "remotive",
            "weworkremotely", "hackernews", "greenhouse", "bluesky", "mastodon"
        ])

        # Source filter: user asked for a specific source only (e.g. "from reddit")
        sf = getattr(filters, "source_filter", "") or ""
        if sf:
            sf_lower = sf.lower().strip()
            sources = [s for s in sources if sf_lower in s.lower()]
            if not sources:
                sources = [sf_lower]
            log.info("source_filter_applied", filter=sf, resolved=sources)
        
        tasks = []

        # Expanded queries for free source rotation (max 3 to avoid N×M explosion)
        eq_list = list(dict.fromkeys(
            [filters.query] + (filters.expanded_queries or [])
        ))[:3]

        # DDG with dynamic queries
        if "google_jobs" in sources or "ddg" in sources:
            ddg_queries = build_ddg_queries(filters)
            for q in ddg_queries:
                tasks.append(self._with_timeout(self._search_ddg_dynamic(q), "ddg"))

        # Serper — multiple queries (page 1+2 + site dorks) for distinct results
        if "serper" in sources:
            for serper_params in build_serper_queries(filters):
                tasks.append(self._with_timeout(self._search_serper_dynamic(serper_params), "serper"))

        # Tavily
        if "tavily" in sources:
            tasks.append(self._with_timeout(self._search_tavily_dynamic(filters.query), "tavily"))

        # Google Forms (Serper dorks + Reddit forms)
        if "google_forms" in sources:
            tasks.append(self._with_timeout(self._search_google_forms(filters.query, filters.location), "google_forms"))

        # Reddit job posts
        if "reddit" in sources:
            tasks.append(self._with_timeout(self._search_reddit(filters.query), "reddit"))

        # Free APIs — rotate through expanded queries for diverse results
        if "remoteok" in sources:
            for eq in eq_list:
                tasks.append(self._with_timeout(self._search_remoteok(eq, per_source), "remoteok"))

        if "arbeitnow" in sources:
            for eq in eq_list:
                tasks.append(self._with_timeout(self._search_arbeitnow(eq, per_source), "arbeitnow"))

        if "himalayas" in sources:
            for eq in eq_list:
                tasks.append(self._with_timeout(
                    self._search_himalayas(eq, filters.location or "", per_source), "himalayas"))

        if "remotive" in sources:
            for eq in eq_list:
                tasks.append(self._with_timeout(self._search_remotive(eq, per_source), "remotive"))

        if "weworkremotely" in sources:
            tasks.append(self._with_timeout(self._search_weworkremotely(filters.query), "wwr"))

        if "hackernews" in sources:
            tasks.append(self._with_timeout(self._search_hackernews(filters.query), "hackernews"))

        if "greenhouse" in sources:
            tasks.append(self._with_timeout(
                self._search_greenhouse(filters.query, per_source), "greenhouse", timeout=60))

        if "bluesky" in sources:
            tasks.append(self._with_timeout(
                self._search_bluesky(filters.query, per_source), "bluesky"))

        if "mastodon" in sources:
            tasks.append(self._with_timeout(
                self._search_mastodon(filters.query, per_source), "mastodon"))

        results = await asyncio.gather(*tasks, return_exceptions=True)

        all_jobs = []
        for result in results:
            if isinstance(result, list):
                all_jobs.extend(result)
            elif isinstance(result, Exception):
                log.warning("scrape_source_failed", error=str(result))

        from dex.utils.normalizer import normalize_jobs
        all_jobs = normalize_jobs(all_jobs)
        return all_jobs

    async def _with_timeout(self, coro, source_name: str, timeout: int = 120) -> list[dict]:
        """Wrap a source coroutine with a timeout so one hung source can't block the pipeline."""
        try:
            return await asyncio.wait_for(coro, timeout=timeout)
        except asyncio.TimeoutError:
            log.warning("source_timeout", source=source_name, timeout=timeout)
            return []

    async def _search_serper_dynamic(self, params: dict) -> list[dict]:
        """Serper Google Search for jobs."""
        try:
            from dex.search.serper import search
            query = params.get("q", "")
            max_results = params.get("num", 10)
            extra = {k: v for k, v in params.items() if k not in ("q", "num")}
            results = await search(query, max_results=max_results, extra_params=extra or None)
            jobs = []
            for r in results:
                jobs.append({
                    "title": r.get("title", ""),
                    "company": self._extract_company(r.get("title", ""), r.get("url", "")),
                    "url": r.get("url", ""),
                    "description": r.get("body", ""),
                    "location": "", "salary": "",
                    "source": "serper", "easy_apply": False,
                })
            return jobs
        except Exception as e:
            log.warning("serper_dynamic_failed", error=str(e))
            return []

    async def _search_tavily_dynamic(self, query: str) -> list[dict]:
        """Tavily AI-ranked search for jobs."""
        try:
            from dex.search.tavily import search_jobs
            results = await search_jobs(query)
            return [
                {
                    "title": r.get("title", ""),
                    "company": self._extract_company(r.get("title", ""), r.get("url", "")),
                    "url": r.get("url", ""),
                    "description": r.get("content", ""),
                    "location": "", "salary": "",
                    "source": "tavily", "easy_apply": False,
                }
                for r in results
            ]
        except Exception as e:
            log.warning("tavily_dynamic_failed", error=str(e))
            return []

    async def _search_ddg_dynamic(self, query: str) -> list[dict]:
        """DDG search with a dynamic query."""
        try:
            from dex.search.ddg import search
            raw = await search(query, max_results=20)
            return [
                {
                    "title": r.get("title", ""),
                    "company": self._extract_company(r.get("title", ""), r.get("href", "")),
                    "url": r.get("href", ""),
                    "description": r.get("body", ""),
                    "location": "", "salary": "",
                    "source": "google_jobs", "easy_apply": False,
                }
                for r in raw
            ]
        except Exception as e:
            log.warning("ddg_dynamic_failed", error=str(e))
            return []

    async def _search_google_forms(self, query: str, location: str) -> list[dict]:
        """Search Google Forms job applications via Serper dorks + Reddit forms."""
        jobs = []
        try:
            from dex.search.serper import search
            from datetime import datetime
            year = datetime.utcnow().year
            loc = f" {location}" if location else ""
            signals = [
                f'site:docs.google.com/forms "{query}"{loc} hiring OR apply {year}',
                f'site:docs.google.com/forms/d/ "{query}"{loc} "fill" OR "apply here"',
                f'site:docs.google.com/forms "{query}"{loc} "job application"',
            ]
            seen_urls: set[str] = set()
            for q in signals:
                results = await search(q, max_results=8)
                for r in results:
                    url = r.get("url", "")
                    if url and url not in seen_urls:
                        seen_urls.add(url)
                        jobs.append({
                            "title": r.get("title", ""),
                            "company": self._extract_company(r.get("title", ""), url),
                            "url": url,
                            "description": r.get("body", ""),
                            "location": location,
                            "salary": "",
                            "source": "google_forms",
                            "easy_apply": True,
                        })
        except Exception as e:
            log.warning("google_forms_serper_failed", error=str(e))

        try:
            from dex.search.reddit import search_google_forms as reddit_forms
            reddit_jobs = await reddit_forms(query)
            jobs.extend(reddit_jobs)
        except Exception as e:
            log.warning("google_forms_reddit_failed", error=str(e))
        return jobs

    async def _search_reddit(self, query: str) -> list[dict]:
        """Search Reddit job subreddits for regular job posts."""
        try:
            from dex.search.reddit import search_jobs as reddit_jobs
            return await reddit_jobs(query)
        except Exception as e:
            log.warning("reddit_search_failed", error=str(e))
            return []

    async def _search_himalayas(self, query: str, location: str, max_results: int = 100) -> list[dict]:
        """Himalayas.app — free startup/remote jobs JSON API."""
        try:
            from dex.search.himalayas import search_jobs
            return await search_jobs(query, max_results=max_results, location=location)
        except Exception as e:
            log.warning("himalayas_search_failed", error=str(e))
            return []

    async def _search_remotive(self, query: str, max_results: int = 50) -> list[dict]:
        """Remotive — free remote jobs JSON API."""
        try:
            from dex.search.remotive import search_jobs
            return await search_jobs(query, max_results=max_results)
        except Exception as e:
            log.warning("remotive_search_failed", error=str(e))
            return []

    async def _search_weworkremotely(self, query: str) -> list[dict]:
        """WeWorkRemotely — free RSS feed for remote jobs."""
        try:
            from dex.search.weworkremotely import search_jobs
            return await search_jobs(query)
        except Exception as e:
            log.warning("wwr_search_failed", error=str(e))
            return []

    async def _search_hackernews(self, query: str) -> list[dict]:
        """HackerNews Who's Hiring monthly thread."""
        try:
            from dex.search.hackernews import search_jobs
            return await search_jobs(query)
        except Exception as e:
            log.warning("hackernews_search_failed", error=str(e))
            return []

    async def _search_remoteok(self, query: str, max_results: int = 50) -> list[dict]:
        """RemoteOK free JSON feed — no API key needed."""
        try:
            from dex.search.remoteok import search_jobs
            return await search_jobs(query, max_results=max_results)
        except Exception as e:
            log.warning("remoteok_search_failed", error=str(e))
            return []

    async def _search_bluesky(self, query: str, max_results: int = 100) -> list[dict]:
        """BlueSky public API — zero auth, no account."""
        try:
            from dex.search.bluesky import search_jobs
            return await search_jobs(query, max_results=max_results)
        except Exception as e:
            log.warning("bluesky_search_failed", error=str(e))
            return []

    async def _search_mastodon(self, query: str, max_results: int = 50) -> list[dict]:
        """Mastodon hashtag timeline — zero auth, fully public."""
        try:
            from dex.search.mastodon import search_jobs
            return await search_jobs(query, max_results=max_results)
        except Exception as e:
            log.warning("mastodon_search_failed", error=str(e))
            return []

    async def _search_greenhouse(self, query: str, max_results: int = 200) -> list[dict]:
        """Greenhouse public API — 200+ tech companies, no auth, no WAF."""
        try:
            from dex.search.greenhouse import search_jobs
            return await search_jobs(query, max_results=max_results)
        except Exception as e:
            log.warning("greenhouse_search_failed", error=str(e))
            return []

    async def _search_arbeitnow(self, query: str, max_results: int = 50) -> list[dict]:
        """Arbeitnow free paginated API — no API key needed."""
        try:
            from dex.search.arbeitnow import search_jobs
            return await search_jobs(query, max_results=max_results)
        except Exception as e:
            log.warning("arbeitnow_search_failed", error=str(e))
            return []

    def _step_dedup(self, jobs: list[dict]) -> list[dict]:
        log.info("step_dedup", input_count=len(jobs))
        deduped = self.scout._dedup(jobs)
        # Single Qdrant round-trip instead of N individual point_exists calls
        existing = points_exist_batch(JOBS_COLLECTION, [j["hash"] for j in deduped])
        new_jobs = [j for j in deduped if j["hash"] not in existing]
        log.info("dedup_result", before=len(jobs), after_batch=len(deduped), after_qdrant=len(new_jobs))
        return new_jobs

    async def _step_relevance_filter(self, jobs: list[dict], query: str, salary_min: int = 0) -> list[dict]:
        """
        LLM relevance pre-filter — single call with compact title+company format.

        One LLM call for all jobs: ~8 tokens/line × 500 jobs = ~4K tokens.
        Eliminates the N-parallel-batch 429 storm from the old batched approach.
        Falls back to returning all jobs on any failure (fail-open).
        """
        from dex.llm import router as llm
        import json as _json
        import re as _re

        system_parts = [
            "You are a strict job relevance filter. "
            "Return ONLY a raw JSON array of integers — no markdown, no code blocks, no explanation."
        ]
        if salary_min > 0:
            currency = "INR" if salary_min >= 500000 else "USD"
            readable = f"₹{salary_min:,}" if currency == "INR" else f"${salary_min:,}"
            system_parts.append(
                f" Favour jobs whose descriptions mention {readable}+ salary, "
                f"competitive compensation, or high pay packages."
            )
        SYSTEM = "".join(system_parts)

        def _extract_indices(text: str) -> list[int] | None:
            text = text.strip()
            text = _re.sub(r"^```[^\n]*\n?", "", text, flags=_re.MULTILINE)
            text = _re.sub(r"```$", "", text, flags=_re.MULTILINE)
            text = text.strip()
            try:
                parsed = _json.loads(text)
                if isinstance(parsed, list):
                    return [x for x in parsed if isinstance(x, int)]
                if isinstance(parsed, dict):
                    for v in parsed.values():
                        if isinstance(v, list):
                            return [x for x in v if isinstance(x, int)]
            except _json.JSONDecodeError:
                pass
            s = text.find("[")
            e = text.rfind("]")
            if s != -1 and e > s:
                try:
                    parsed = _json.loads(text[s : e + 1])
                    if isinstance(parsed, list):
                        return [x for x in parsed if isinstance(x, int)]
                except _json.JSONDecodeError:
                    pass
            return None

        # Max jobs per call: ~800 titles fit within any model's context and output limit.
        # For larger sets split into 2 sequential calls (still far fewer than old N/40 batches).
        CHUNK = 800

        async def _call_once(chunk: list[dict], offset: int) -> list[int] | None:
            lines = "\n".join(
                f"{offset + idx}. {j.get('title', '') or 'Unknown'} @ {j.get('company', '') or 'Unknown'}"
                for idx, j in enumerate(chunk)
            )
            user_msg = (
                f"Query: \"{query}\"\n\n"
                f"Jobs:\n{lines}\n\n"
                f"Return the 0-based indices of RELEVANT jobs as a JSON array.\n\n"
                f"RULES:\n"
                f"- Include only jobs whose title is in the same role family as \"{query}\" "
                f"(synonyms, specializations, seniority variants).\n"
                f"- EXCLUDE unrelated disciplines: e.g. for 'AI engineer' exclude "
                f"Network/Civil/Mechanical/Structural/Traffic Engineer.\n"
                f"- EXCLUDE discussion posts, [FOR HIRE], category pages, no-title entries.\n"
                f"- When in doubt, EXCLUDE.\n\n"
                f"Output format: [0,3,5]\n"
                f"IMPORTANT: Output the JSON array IMMEDIATELY with no preamble or explanation."
            )
            resp = await llm.call(
                route="classify",
                messages=[
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": user_msg},
                ],
                max_tokens=2048,
                temperature=0.0,
                json_mode=False,
            )
            return _extract_indices(resp.text)

        all_indices: list[int] = []
        failed = False
        chunks = [jobs[i:i + CHUNK] for i in range(0, len(jobs), CHUNK)]
        for chunk_idx, chunk in enumerate(chunks):
            offset = chunk_idx * CHUNK
            try:
                indices = await _call_once(chunk, offset)
                if indices is None:
                    log.warning("relevance_filter_bad_response", chunk=chunk_idx, total_chunks=len(chunks))
                    failed = True
                    break
                all_indices.extend(indices)
            except Exception as e:
                log.warning("relevance_filter_failed", chunk=chunk_idx, error=str(e)[:200])
                failed = True
                break

        if not failed and all_indices is not None:
            relevant = [jobs[i] for i in all_indices if 0 <= i < len(jobs)]
            log.info("relevance_filter",
                     before=len(jobs), after=len(relevant),
                     batches=len(chunks), dropped=len(jobs) - len(relevant))
            return relevant

        log.info("relevance_filter_failopen", count=len(jobs))
        return jobs

    async def _step_embed(self, jobs: list[dict]):
        log.info("step_embed", count=len(jobs))
        embed_chars = get_config("pipeline:description_embed_chars", 3000)
        texts = [
            f"{j.get('title', '')} at {j.get('company', '')}. {j.get('description', '')[:embed_chars]}"
            for j in jobs
        ]
        try:
            vectors = await embed_texts(texts)
            if len(vectors) == len(jobs):
                ids = [j["hash"] for j in jobs]
                payloads = [
                    {
                        "title": j.get("title", ""),
                        "company": j.get("company", ""),
                        "location": j.get("location", ""),
                        "source": j.get("source", ""),
                        "url": j.get("url", ""),
                        "description": j.get("description", "")[:embed_chars],
                        "scraped_at": datetime.utcnow().isoformat(),
                    }
                    for j in jobs
                ]
                upsert_points(JOBS_COLLECTION, ids, vectors, payloads)
        except Exception as e:
            log.warning("embed_failed", count=len(jobs), error=str(e)[:200])

    async def _step_blurbs(self, jobs: list[dict], resume_context: str) -> list[dict]:
        log.info("step_blurbs", count=len(jobs))
        return await self.writer.generate_blurbs(jobs, resume_context)

    async def _step_save(self, jobs: list[dict]):
        """Batch insert with per-job status (queued or extra). Uses ignoreDuplicates
        so existing rows (status=sent/applied) are never overwritten."""
        log.info("step_save", count=len(jobs))
        client = get_client()
        desc_max = get_config("pipeline:description_save_chars", 5000)
        now = datetime.utcnow().isoformat()

        # Prepare all rows
        rows = []
        for job in jobs:
            rows.append({
                "id": job.get("hash", ""),
                "title": job.get("title", ""),
                "company": job.get("company", ""),
                "location": job.get("location", ""),
                "salary": job.get("salary", ""),
                "url": job.get("url", ""),
                "source": job.get("source", ""),
                "description": job.get("description", "")[:desc_max],
                "score": job.get("score", 0),
                "status": job.get("_status", "queued"),
                "match_reasons": job.get("match_reasons", []),
                "why_fit": job.get("why_fit", ""),
                "job_type": job.get("job_type", ""),
                "is_remote": bool(job.get("is_remote")),
                "is_salary": bool(job.get("salary")),
                "easy_apply": bool(job.get("easy_apply")),
                "hash": job.get("hash", ""),
                "scraped_at": now,
            })

        # Batch upsert in chunks of 100 (single HTTP call each)
        # ignoreDuplicates=True → INSERT only, skip existing rows to protect sent/applied status
        _BATCH = 100
        saved = 0
        for i in range(0, len(rows), _BATCH):
            chunk = rows[i:i + _BATCH]
            try:
                client.table("jobs").upsert(chunk, ignore_duplicates=True).execute()
                saved += len(chunk)
            except Exception as e:
                log.warning("batch_save_failed", batch_start=i, error=str(e)[:200])
        log.info("save_complete", saved=saved, total=len(rows))

    async def _step_mark_sent(self, jobs: list[dict]):
        """Persist why_fit blurbs to DB and mark top cards as 'sent'.
        These jobs ship inline in the pipeline response — delivery skips them.

        Two-phase to avoid risky upsert INSERTs:
          1. Single batch UPDATE status=sent for all top job IDs.
          2. Individual UPDATE why_fit per job (only when non-empty).
        """
        if not jobs:
            return
        client = get_client()
        now = datetime.utcnow().isoformat()
        job_ids = [j.get("hash", "") for j in jobs if j.get("hash")]
        if not job_ids:
            return

        # Phase 1: batch mark sent
        try:
            client.table("jobs").update({"status": "sent", "sent_at": now})\
                .in_("id", job_ids).execute()
        except Exception as e:
            log.warning("mark_sent_batch_failed", error=str(e)[:200])

        # Phase 2: write why_fit per job (sequential — sync client, max 25 calls)
        for job in jobs:
            job_id = job.get("hash", "")
            why = (job.get("why_fit") or "").strip()
            if not job_id or not why:
                continue
            try:
                client.table("jobs").update({"why_fit": why})\
                    .eq("id", job_id).execute()
            except Exception as e:
                log.warning("why_fit_update_failed", job_id=job_id[:8], error=str(e)[:100])

        log.info("top_cards_marked_sent", count=len(job_ids))

    def _step_format(self, jobs: list[dict]) -> list[str]:
        return [self.reporter.format_job_card(job) for job in jobs]

    async def _get_resume_context(self, query: str) -> str:
        """Fetch resume context relevant to a specific query/job."""
        try:
            from dex.rag.hybrid_search import search_resume
            chunks = await search_resume(query, top_k=5)
            if chunks:
                return "\n".join(chunks)
            log.info("resume_not_uploaded")
            return ""
        except Exception as e:
            log.warning("resume_context_failed", error=str(e)[:100])
            return ""

    async def _send_status(self, chat_id: int | None, message: str):
        """Send a professional status update to the user's Telegram chat."""
        if not chat_id:
            return
        try:
            from dex.bot.main import send_to_chat
            await send_to_chat(chat_id, f"_{message}_")
        except Exception:
            pass  # status messages are best-effort

    @staticmethod
    def _extract_company(title: str, url: str) -> str:
        from dex.utils.normalizer import extract_company_from_title
        company = extract_company_from_title(title, url)
        return company if company else ""
