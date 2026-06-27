"""
Tool registry for DEX ReAct agent loop.

Each tool wraps existing functionality (pipeline, Supabase, vault, agents).
Tools are thin async wrappers — no business logic here, just dispatch + error handling.
All tools return strings (for LLM consumption). Errors return "TOOL_ERROR: ..." prefix.
"""

import asyncio
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Awaitable

from dex.utils.logger import get_logger

log = get_logger("tools")

_CURATE_MAX_JOBS = 200  # max job summaries sent to LLM for curation


async def _curate_jobs(
    job_summaries: list[dict],
    filters: dict,
    user_limit: int,
) -> list[str]:
    """
    One LLM call (Cloudflare-first) to filter and rank jobs.
    Returns ordered list of job IDs matching the user's filters.
    Falls back to returning all IDs on any failure.
    """
    from dex.llm import router as llm

    # Build a plain-English description of what the user wants
    wants = []
    if filters.get("location"):
        wants.append(f"location: {filters['location']} (use common knowledge — 'New York, NY' counts as USA)")
    if filters.get("has_salary"):
        wants.append("must have salary info (non-empty salary field)")
    if filters.get("is_remote"):
        wants.append("remote only")

    if not wants:
        return [j["id"] for j in job_summaries]

    wants_str = "\n".join(f"- {w}" for w in wants)
    summaries_str = "\n".join(
        f'{i+1}. id={j["id"]} | {j["title"]} @ {j["company"]} | {j["location"] or "?"} | salary={j["salary"] or "none"}'
        for i, j in enumerate(job_summaries)
    )

    prompt = (
        f"You are a job filter agent. Filter and rank the jobs below based on the user's requirements.\n\n"
        f"Requirements:\n{wants_str}\n\n"
        f"Jobs:\n{summaries_str}\n\n"
        f"Return ONLY a JSON array of matching job IDs sorted best-first (highest salary first if salary filter is set). "
        f"Limit to {user_limit} results. No explanation, no markdown — ONLY the JSON array.\n"
        f'Example: ["a3f92c1b", "b2e81d4a"]'
    )

    try:
        response = await llm.call(
            route="curate",
            messages=[{"role": "user", "content": prompt}],
            max_tokens=1024,
            temperature=0.0,
        )
        text = response.text.strip()
        # Extract JSON array from response
        start, end = text.find("["), text.rfind("]")
        if start != -1 and end > start:
            ids = json.loads(text[start:end + 1])
            if isinstance(ids, list) and ids:
                valid = {j["id"] for j in job_summaries}
                filtered = [i for i in ids if i in valid][:user_limit]
                log.info("curate_ok", provider=response.provider,
                         input=len(job_summaries), output=len(filtered))
                return filtered
        log.warning("curate_empty_response", preview=text[:200])
    except Exception as e:
        log.warning("curate_failed", error=str(e)[:200])

    # Return empty list — caller falls back to column-based filtering
    return []


@dataclass
class ToolDef:
    name: str
    description: str
    parameters: dict  # JSON Schema for args
    fn: Callable[..., Awaitable[str]]


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, ToolDef] = {}

    def register(self, tool: ToolDef):
        self._tools[tool.name] = tool

    def get(self, name: str) -> ToolDef | None:
        return self._tools.get(name)

    def tool_names(self) -> list[str]:
        return list(self._tools.keys())

    def get_schemas(self) -> list[dict]:
        """Return compact tool schemas for embedding in system prompt."""
        schemas = []
        for t in self._tools.values():
            schemas.append({
                "name": t.name,
                "description": t.description,
                "parameters": t.parameters,
            })
        return schemas


# ---------------------------------------------------------------------------
# Tool implementations — each returns a string
# ---------------------------------------------------------------------------

async def tool_search(
    query: str = "",
    source: str = "",
    limit: int = 0,
    has_salary: bool = False,
    is_remote: bool = False,
    location: str = "",
    chat_id: int = 0,
) -> str:
    """Search for fresh jobs from the internet. Triggers background delivery."""
    from dex.agents.pipeline import JobPipeline
    pipeline = JobPipeline()
    try:
        from dex.agents import get_permission_callback
        cb = get_permission_callback()
        if cb:
            pipeline.set_permission_callback(cb)
    except Exception:
        pass
    result = await pipeline.run_full(
        query=query or "software engineer",
        source_filter=source,
        limit=limit,
        chat_id=chat_id,
    )

    # Auto-start background delivery capped to THIS search's queued count.
    if chat_id:
        try:
            m = re.search(r'Queued:\s*(\d+)', result)
            queued_this_run = int(m.group(1)) if m else 0
            if queued_this_run > 0:
                from dex.bot.delivery import start_delivery
                from dex.storage.supabase_client import get_client

                active_filters = {k: v for k, v in {
                    "has_salary": has_salary,
                    "is_remote": is_remote,
                    "location": location,
                }.items() if v}

                if active_filters:
                    # LLM curation path: fetch compact summaries of newly queued jobs,
                    # ask LLM to filter + rank, deliver only matching IDs in order.
                    try:
                        since = (datetime.utcnow() - timedelta(minutes=5)).isoformat()
                        client = get_client()
                        resp = client.table("jobs")\
                            .select("id,title,company,location,salary")\
                            .eq("status", "queued")\
                            .gte("scraped_at", since)\
                            .order("score", desc=True)\
                            .limit(_CURATE_MAX_JOBS)\
                            .execute()
                        summaries = resp.data or []
                        if summaries:
                            ordered_ids = await _curate_jobs(summaries, active_filters, queued_this_run)
                        else:
                            ordered_ids = []
                        if ordered_ids:
                            start_delivery(chat_id, ordered_ids=ordered_ids)
                        else:
                            # LLM curate failed or returned nothing — use column filters
                            log.info("curate_fallback_to_columns", filters=active_filters)
                            start_delivery(chat_id, cap=queued_this_run, filters=active_filters)
                    except Exception as e:
                        log.warning("curate_step_failed", error=str(e)[:200])
                        start_delivery(chat_id, cap=queued_this_run, filters=active_filters)
                else:
                    start_delivery(chat_id, cap=queued_this_run)
        except Exception:
            pass

    return result


async def tool_get_db(
    limit: int = 25,
    source: str = "",
    days: int = 0,
    min_score: int = 0,
    status: str = "",
    has_salary: bool = False,
    is_remote: bool = False,
    work_arrangement: str = "",
    experience_level: str = "",
    is_equity: bool = False,
    is_visa_sponsored: bool = False,
) -> str:
    """Retrieve already-scraped jobs from the database."""
    from dex.storage.supabase_client import get_client
    from dex.agents.reporter import Reporter

    limit = max(1, min(int(limit), 500))
    client = get_client()
    query = client.table("jobs").select("*").order("scraped_at", desc=True)

    if source:
        query = query.eq("source", source)
    if status:
        query = query.eq("status", status)
    if min_score:
        query = query.gte("score", int(min_score))
    if days:
        from datetime import datetime, timedelta
        since = (datetime.utcnow() - timedelta(days=int(days))).isoformat()
        query = query.gte("scraped_at", since)
    if has_salary:
        query = query.eq("is_salary", True)
    if is_remote:
        query = query.eq("is_remote", True)
    if work_arrangement:
        query = query.eq("work_arrangement", work_arrangement)
    if experience_level:
        query = query.eq("experience_level", experience_level)
    if is_equity:
        query = query.eq("is_equity", True)
    if is_visa_sponsored:
        query = query.eq("is_visa_sponsored", True)

    resp = query.limit(limit).execute()
    jobs = resp.data or []

    if not jobs:
        return "No saved jobs found matching your criteria."

    reporter = Reporter()
    cards = [reporter.format_job_card(j) for j in jobs]
    header = f"*{len(jobs)} saved jobs*"
    if source:
        header += f" from {source}"
    return header + "\n\n" + "\n\n──────────────────────────────\n\n".join(cards)


async def tool_send(chat_id: int = 0, text: str = "", target: str = "dm") -> str:
    """Send a message to Telegram (DM, group, or both)."""
    from dex.bot.main import send_to_chat, GROUP_CHAT_ID

    if target in ("group", "both"):
        if GROUP_CHAT_ID:
            await send_to_chat(GROUP_CHAT_ID, text)
        else:
            return "TOOL_ERROR: GROUP_CHAT_ID not configured."

    if target in ("dm", "both"):
        if chat_id:
            await send_to_chat(chat_id, text)

    return "sent"


async def tool_status(chat_id: int = 0, message: str = "") -> str:
    """Send a live status update to the user in Telegram."""
    if not chat_id or not message:
        return "sent"
    try:
        from dex.bot.main import send_to_chat
        await send_to_chat(chat_id, message)
    except Exception:
        pass  # status messages are best-effort, never fail the loop
    return "sent"


async def tool_get_resume() -> str:
    """Get the user's resume summary from vector store."""
    try:
        from dex.rag.qdrant_client import get_client as get_qdrant
        qdrant = get_qdrant()
        results = qdrant.scroll(
            collection_name="resume",
            limit=20,
            with_payload=True,
            with_vectors=False,
        )
        points = results[0] if results else []
        if not points:
            return "No resume uploaded yet. Send your resume as a file attachment."
        chunks = [p.payload.get("text", "") for p in points if p.payload]
        return "\n".join(chunks)[:3000]
    except Exception as e:
        return f"No resume available: {str(e)[:100]}"


async def tool_web_search(query: str = "") -> str:
    """Search the web for information (salary data, career advice, etc.)."""
    results = []
    try:
        from dex.search.ddg import search as ddg_search
        results = await ddg_search(query, max_results=10)
    except Exception:
        pass

    if not results:
        try:
            from dex.search.serper import search as serper_search
            results = await serper_search(query, max_results=10)
        except Exception:
            pass

    if not results:
        return "Web search returned no results."

    lines = []
    for r in results[:10]:
        title = r.get("title", "")
        snippet = r.get("body", r.get("snippet", ""))[:150]
        url = r.get("url", r.get("link", ""))
        lines.append(f"- {title}: {snippet}\n  {url}")
    return "\n".join(lines)


async def tool_cover_letter(job_id: str = "") -> str:
    """Generate a cover letter for a specific job."""
    from dex.agents import get_orchestrator
    writer = get_orchestrator().get_agent("writer")
    if not writer:
        return "TOOL_ERROR: Writer agent not available."
    return await writer.execute(f"cover letter for #{job_id}", {})


async def tool_get_credits() -> str:
    """Get current API credit/key vault status."""
    from dex.scraping.vault import get_credits_report
    return await get_credits_report()


async def tool_get_health() -> str:
    """Get system health status."""
    from dex.utils.health import get_system_status
    return await get_system_status()


async def tool_reset(target: str = "") -> str:
    """Reset a specific subsystem. Targets: config, keys, jobs, resume, reports, usage, history, all"""
    target = target.lower().strip()

    if target == "config":
        from dex.storage.config_engine import seed_defaults, invalidate_cache
        from dex.storage.supabase_client import purge_table
        purge_table("configs", pk="key", pk_is_int=False)
        invalidate_cache()
        await seed_defaults()
        return "Config reset to defaults."

    if target.startswith("keys"):
        from dex.scraping.vault import reset_keys
        # Check for service-specific: "keys cerebras", "keys:cerebras"
        parts = target.replace(":", " ").split()
        svc = parts[1] if len(parts) > 1 else None
        count = await reset_keys(svc)
        return f"Vault cleared: {count} keys removed for {svc or 'all services'}."

    if target == "jobs":
        from dex.storage.supabase_client import purge_table
        purge_table("jobs", pk="id", pk_is_int=False)
        try:
            from dex.rag.qdrant_client import get_client as get_qdrant
            from dex.rag.embedder import EMBEDDING_DIM
            from qdrant_client import models
            qdrant = get_qdrant()
            try:
                qdrant.delete_collection("jobs")
            except Exception:
                pass
            qdrant.create_collection(
                collection_name="jobs",
                vectors_config=models.VectorParams(size=EMBEDDING_DIM, distance=models.Distance.COSINE),
            )
        except Exception as e:
            log.warning("qdrant_reset_failed", error=str(e))
        return "All jobs cleared from DB and vector store."

    if target == "resume":
        try:
            from dex.rag.qdrant_client import get_client as get_qdrant
            from dex.rag.embedder import EMBEDDING_DIM
            from qdrant_client import models
            qdrant = get_qdrant()
            try:
                qdrant.delete_collection("resume")
            except Exception:
                pass
            qdrant.create_collection(
                collection_name="resume",
                vectors_config=models.VectorParams(size=EMBEDDING_DIM, distance=models.Distance.COSINE),
            )
        except Exception:
            pass
        try:
            from dex.storage.supabase_client import get_client
            client = get_client()
            files = client.storage.from_("resumes").list()
            for f in files:
                client.storage.from_("resumes").remove([f["name"]])
        except Exception:
            pass
        return "Resume cleared from vector store and storage."

    if target == "reports":
        from dex.storage.supabase_client import purge_table
        purge_table("reports", pk="id", pk_is_int=True)
        return "Report cache cleared."

    if target == "usage":
        from dex.scraping.vault import reset_usage
        count = await reset_usage()
        return f"Usage tracking cleared: {count} records removed."

    if target == "history":
        from dex.agents import get_orchestrator
        orch = get_orchestrator()
        orch._history.clear()
        memory = orch._get_memory()
        if memory:
            await memory.clear()
        return "Conversation memory cleared."

    if target == "all":
        results = []
        for t in ["config", "jobs", "resume", "reports", "usage", "history"]:
            r = await tool_reset(t)
            results.append(r)
        results.append("Keys NOT reset (use 'reset keys' separately).")
        return "\n".join(results)

    return (
        "Reset options: config, keys, keys:<service>, jobs, resume, "
        "reports, usage, history, all"
    )


async def tool_add_key(service: str = "", api_key: str = "", label: str = "") -> str:
    """Add an API key to the vault."""
    if not service or not api_key:
        return "TOOL_ERROR: service and api_key are required."
    from dex.scraping.vault import add_key
    success = await add_key(service, api_key, label)
    if success:
        return f"Key added: service={service}, label={label or 'default'}"
    return f"Failed to add key for {service}."


async def tool_update_config(key: str = "", value: Any = None) -> str:
    """Update a runtime config setting."""
    if not key or value is None:
        return "TOOL_ERROR: key and value are required."
    from dex.storage.config_engine import set_config
    success = set_config(key, value, updated_by="admin")
    if success:
        return f"Config '{key}' updated. Takes effect on next operation."
    return f"Failed to update config '{key}'."


async def tool_mark_applied(job_id: str = "") -> str:
    """Mark a job as applied by ID prefix."""
    if not job_id:
        return "TOOL_ERROR: job_id is required. Example: mark_applied('abc123')"
    from dex.storage.supabase_client import get_client
    from datetime import datetime, timezone

    job_id_prefix = job_id.lower().lstrip("#")
    client = get_client()
    result = client.table("jobs").select("id, title, company")\
        .ilike("id", f"{job_id_prefix}%").execute()
    matching = result.data or []

    if not matching:
        return f"No job found with ID starting with #{job_id_prefix}"
    if len(matching) > 1:
        ids = ", ".join(f"#{j['id'][:8]}" for j in matching)
        return f"Multiple matches: {ids}. Be more specific."

    job = matching[0]
    now = datetime.now(timezone.utc).isoformat()
    client.table("jobs").update({"status": "applied", "sent_at": now}).eq("id", job["id"]).execute()
    return f"Marked as applied: *{job['title']}* @ {job['company']} (#{job['id'][:8]})"


async def tool_get_job(job_id: str = "") -> str:
    """Show full details for a specific job by ID prefix."""
    if not job_id:
        return "TOOL_ERROR: job_id is required."
    from dex.storage.supabase_client import get_client
    from dex.storage.config_engine import get_config

    job_id_prefix = job_id.lower().lstrip("#")
    client = get_client()
    result = client.table("jobs").select("*")\
        .ilike("id", f"{job_id_prefix}%").execute()
    matching = result.data or []

    if not matching:
        return f"No job found with ID starting with #{job_id_prefix}"
    if len(matching) > 1:
        ids = ", ".join(f"#{j['id'][:8]}" for j in matching)
        return f"Multiple matches: {ids}. Be more specific."

    j = matching[0]
    parts = [
        f"*{j['title']}* @ {j['company']}",
        f"ID: #{j['id'][:8]}  |  Status: {j.get('status', 'new')}",
    ]
    if j.get("location"):
        parts.append(f"Location: {j['location']}")
    if j.get("salary"):
        parts.append(f"Salary: {j['salary']}")
    if j.get("url"):
        parts.append(f"URL: {j['url']}")
    if j.get("description"):
        max_chars = get_config("show_job:description_chars", 800)
        desc = j["description"][:max_chars]
        parts.append(f"\n*Description:*\n{desc}{'...' if len(j['description']) > max_chars else ''}")
    return "\n".join(parts)


async def tool_export_xlsx() -> str:
    """Export all jobs to XLSX file."""
    from dex.storage.export import generate_xlsx
    path = await generate_xlsx()
    return f"Export ready: {path}"


async def tool_export_links(period: str = "today", fmt: str = "all", chat_id: int = 0) -> str:
    """
    Export jobs and send to Telegram.
    period: today | yesterday | week | month | all | 'last N days/hours' | YYYY-MM-DD | YYYY-MM-DD:YYYY-MM-DD
    fmt:    all (default — sends txt + json + csv together) | txt | json | csv
    """
    from datetime import datetime, timedelta
    import re as _re
    from dex.storage.supabase_client import get_client

    now = datetime.utcnow()
    p = period.lower().strip()
    fmt = fmt.lower().strip() if fmt else "all"
    if fmt not in ("txt", "json", "csv", "all"):
        fmt = "all"

    _named = {
        "today":     now.replace(hour=0, minute=0, second=0, microsecond=0),
        "yesterday": now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1),
        "week":      now - timedelta(weeks=1),
        "month":     now - timedelta(days=30),
        "all":       None,
    }

    since = until = None
    if p in _named:
        since = _named[p]
    elif m := _re.search(r"last\s+(\d+)\s*(day|hour|week|month)", p):
        n, unit = int(m.group(1)), m.group(2)
        delta = {"day": timedelta(days=n), "hour": timedelta(hours=n),
                 "week": timedelta(weeks=n), "month": timedelta(days=n*30)}[unit]
        since = now - delta
    elif m := _re.search(r"(\d{4}-\d{2}-\d{2})[:\s]+(\d{4}-\d{2}-\d{2})", p):
        since = datetime.strptime(m.group(1), "%Y-%m-%d")
        until = datetime.strptime(m.group(2), "%Y-%m-%d").replace(hour=23, minute=59, second=59)
    elif m := _re.search(r"(\d{4}-\d{2}-\d{2})", p):
        since = datetime.strptime(m.group(1), "%Y-%m-%d")
        until = since.replace(hour=23, minute=59, second=59)
    else:
        since = _named["today"]

    client = get_client()
    base = client.table("jobs").select(
        "title,company,location,salary,url,score,source,why_fit,scraped_at,"
        "job_type,work_arrangement,experience_level,salary_currency,"
        "is_remote,is_hybrid,is_salary,is_equity,is_visa_sponsored,is_easy_apply:easy_apply,requires_degree"
    ).order("score", desc=True)
    if since:
        base = base.gte("scraped_at", since.isoformat())
    if until:
        base = base.lte("scraped_at", until.isoformat())

    jobs: list[dict] = []
    PAGE = 1000
    offset = 0
    while True:
        page = base.range(offset, offset + PAGE - 1).execute()
        rows = page.data or []
        jobs.extend(j for j in rows if j.get("url"))
        if len(rows) < PAGE:
            break
        offset += PAGE

    if not jobs:
        return f"No jobs found for period: {period}"

    label = period.capitalize()

    # ------------------------------------------------------------------ TXT --
    def _build_txt() -> bytes:
        def _score_bar(score: int) -> str:
            filled = round(max(0, min(score, 100)) / 10)
            return "█" * filled + "░" * (10 - filled)

        def _clean(text: str) -> str:
            return _re.sub(r'[*_`\[\]]', '', text or "").strip()

        SEP = "──────────────────────────────"
        lines = [f"DEX  ·  {label}  ·  {now.strftime('%d %b %Y %H:%M')} UTC  ·  {len(jobs)} jobs", ""]
        for i, j in enumerate(jobs, 1):
            title   = _clean(j.get("title") or "Unknown")
            company = _clean(j.get("company") or "")
            loc     = _clean(j.get("location") or "")
            salary  = _clean(j.get("salary") or "")
            url     = (j.get("url") or "").strip()
            score   = int(j.get("score") or 0)
            blurb   = _clean(j.get("why_fit") or "")

            lines.append(f"{i}.  {title} — {company}" if company else f"{i}.  {title}")
            meta = "    " + "  ·  ".join(x for x in [loc, salary] if x)
            if meta.strip():
                lines.append(meta)
            if score:
                lines.append(f"    Match {_score_bar(score)} {score}/100")
            if blurb:
                lines.append(f"    {blurb}")
            lines.append(f"    {url}")
            lines.append("")
            lines.append(SEP)
            lines.append("")
        return "\n".join(lines).encode("utf-8")

    # ----------------------------------------------------------------- JSON --
    def _build_json() -> bytes:
        import json as _json
        from dex.utils.normalizer import (
            WORK_ARRANGEMENTS, JOB_TYPES, EXPERIENCE_LEVELS,
            SALARY_CURRENCIES, classify_work_arrangement,
            classify_experience_level, classify_salary_currency,
        )

        schema = {
            "work_arrangement":  list(WORK_ARRANGEMENTS),
            "job_type":          list(JOB_TYPES),
            "experience_level":  list(EXPERIENCE_LEVELS),
            "salary_currency":   list(SALARY_CURRENCIES),
            "is_remote":         [True, False],
            "is_hybrid":         [True, False],
            "is_salary":         [True, False],
            "is_equity":         [True, False],
            "is_visa_sponsored": [True, False],
            "is_easy_apply":     [True, False],
            "requires_degree":   [True, False],
        }

        def _b(val, default=False) -> bool:
            return bool(val) if val is not None else default

        def _enum(val, valid, fallback_fn=None, *args) -> str:
            if val in valid:
                return val
            return fallback_fn(*args) if fallback_fn else valid[-1]

        records = []
        for j in jobs:
            salary = (j.get("salary") or "").strip()
            loc    = (j.get("location") or "").strip()
            desc   = (j.get("description") or "")
            records.append({
                "title":             (j.get("title") or "").strip(),
                "company":           (j.get("company") or "").strip(),
                "location":          loc,
                "salary":            salary,
                "url":               (j.get("url") or "").strip(),
                "score":             int(j.get("score") or 0),
                "source":            (j.get("source") or "").strip(),
                "why_fit":           (j.get("why_fit") or "").strip(),
                "scraped_at":        (j.get("scraped_at") or ""),
                "job_type":          _enum(j.get("job_type"), JOB_TYPES),
                "work_arrangement":  _enum(j.get("work_arrangement"), WORK_ARRANGEMENTS, classify_work_arrangement, loc, desc),
                "experience_level":  _enum(j.get("experience_level"), EXPERIENCE_LEVELS, classify_experience_level, j.get("title", "")),
                "salary_currency":   _enum(j.get("salary_currency"), SALARY_CURRENCIES, classify_salary_currency, salary),
                "is_remote":         _b(j.get("is_remote")),
                "is_hybrid":         _b(j.get("is_hybrid")),
                "is_salary":         bool(salary),
                "is_equity":         _b(j.get("is_equity")),
                "is_visa_sponsored": _b(j.get("is_visa_sponsored")),
                "is_easy_apply":     _b(j.get("is_easy_apply")),
                "requires_degree":   _b(j.get("requires_degree")),
            })

        payload = {
            "metadata": {
                "version":     "2.0",
                "exported_at": now.strftime("%Y-%m-%d %H:%M UTC"),
                "period":      label,
                "total":       len(records),
                "schema":      schema,
            },
            "jobs": records,
        }
        return _json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")

    # ------------------------------------------------------------------ CSV --
    def _build_csv() -> bytes:
        import csv, io as _io
        COLS = [
            "title", "company", "location", "salary", "score", "source",
            "job_type", "work_arrangement", "experience_level", "salary_currency",
            "is_remote", "is_hybrid", "is_salary", "is_equity",
            "is_visa_sponsored", "is_easy_apply", "requires_degree",
            "why_fit", "url", "scraped_at",
        ]
        buf = _io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=COLS, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        from dex.utils.normalizer import (
            classify_work_arrangement, classify_experience_level, classify_salary_currency,
            WORK_ARRANGEMENTS, JOB_TYPES, EXPERIENCE_LEVELS, SALARY_CURRENCIES,
        )
        for j in jobs:
            salary = (j.get("salary") or "").strip()
            loc    = (j.get("location") or "").strip()
            desc   = (j.get("description") or "")
            def _e(val, valid, fn=None, *a): return val if val in valid else (fn(*a) if fn else "")
            writer.writerow({
                "title":             (j.get("title") or "").strip(),
                "company":           (j.get("company") or "").strip(),
                "location":          loc,
                "salary":            salary,
                "score":             int(j.get("score") or 0),
                "source":            (j.get("source") or "").strip(),
                "job_type":          _e(j.get("job_type"), JOB_TYPES),
                "work_arrangement":  _e(j.get("work_arrangement"), WORK_ARRANGEMENTS, classify_work_arrangement, loc, desc),
                "experience_level":  _e(j.get("experience_level"), EXPERIENCE_LEVELS, classify_experience_level, j.get("title", "")),
                "salary_currency":   _e(j.get("salary_currency"), SALARY_CURRENCIES, classify_salary_currency, salary),
                "is_remote":         str(bool(j.get("is_remote"))),
                "is_hybrid":         str(bool(j.get("is_hybrid"))),
                "is_salary":         str(bool(salary)),
                "is_equity":         str(bool(j.get("is_equity"))),
                "is_visa_sponsored": str(bool(j.get("is_visa_sponsored"))),
                "is_easy_apply":     str(bool(j.get("is_easy_apply"))),
                "requires_degree":   str(bool(j.get("requires_degree"))),
                "why_fit":           (j.get("why_fit") or "").strip(),
                "url":               (j.get("url") or "").strip(),
                "scraped_at":        (j.get("scraped_at") or ""),
            })
        return buf.getvalue().encode("utf-8")

    builders  = {"txt": _build_txt, "json": _build_json, "csv": _build_csv}
    formats   = ["txt", "json", "csv"] if fmt == "all" else [fmt]
    stamp     = now.strftime('%Y%m%d')

    from dex.bot.main import send_document_to_chat
    import tempfile, os
    sent = []
    for f in formats:
        content  = builders[f]()
        filename = f"dex_jobs_{period}_{stamp}.{f}"
        caption  = f"{len(jobs)} jobs — {label} ({f.upper()})"
        if chat_id:
            await send_document_to_chat(chat_id, filename, content, caption)
        else:
            path = os.path.join(tempfile.gettempdir(), filename)
            with open(path, "wb") as fh:
                fh.write(content)
        sent.append(f)

    files = " + ".join(f"`{f.upper()}`" for f in sent)
    return f"Sent {len(jobs)} jobs — {files}"


async def tool_interview(job_id: str = "", topic: str = "") -> str:
    """Run a mock interview (for a specific job or general topic)."""
    from dex.agents import get_orchestrator
    oracle = get_orchestrator().get_agent("oracle")
    if not oracle:
        return "TOOL_ERROR: Oracle agent not available."
    text = f"interview me for #{job_id}" if job_id else f"mock interview {topic}"
    return await oracle.execute(text, {})


async def tool_salary_check(role: str = "", location: str = "") -> str:
    """Research salary data for a role."""
    from dex.agents import get_orchestrator
    oracle = get_orchestrator().get_agent("oracle")
    if not oracle:
        return "TOOL_ERROR: Oracle agent not available."
    text = f"salary for {role}"
    if location:
        text += f" in {location}"
    return await oracle.execute(text, {})


async def tool_outreach(job_id: str = "") -> str:
    """Draft cold outreach DMs/emails for a job."""
    from dex.agents import get_orchestrator
    networker = get_orchestrator().get_agent("networker")
    if not networker:
        return "TOOL_ERROR: Networker agent not available."
    return await networker.execute(f"outreach for #{job_id}", {})


async def tool_report(report_type: str = "daily") -> str:
    """Generate a job market report (daily/weekly/monthly)."""
    from dex.agents import get_orchestrator
    reporter = get_orchestrator().get_agent("reporter")
    if not reporter:
        return "TOOL_ERROR: Reporter agent not available."
    return await reporter.generate_report(report_type)


async def tool_optimize() -> str:
    """Run self-optimization analysis on sources and settings."""
    from dex.agents import get_orchestrator
    optimizer = get_orchestrator().get_agent("optimizer")
    if not optimizer:
        return "TOOL_ERROR: Optimizer agent not available."
    return await optimizer.execute("optimize", {})


async def tool_more_jobs(amount: str = "all", chat_id: int = 0) -> str:
    """Release held extra jobs for delivery. User replies after courtesy ask."""
    from dex.bot.delivery import release_extras, archive_extras, start_delivery, get_extra_count

    extra = await get_extra_count()
    if extra == 0:
        return "No extra jobs waiting. Search for more if you need them."

    clean = amount.strip().lower()

    if clean in ("skip", "none", "no", "cancel", "0"):
        archived = await archive_extras()
        return f"Skipped — {archived} extra jobs archived."

    if clean in ("all", "everything", "yes", "send all", "give me all"):
        released = await release_extras(None)
        if chat_id:
            start_delivery(chat_id)
        return f"Releasing all {released} extra jobs. Delivering now..."

    # Try to parse a number
    import re
    m = re.search(r'(\d+)', clean)
    if m:
        n = int(m.group(1))
        released = await release_extras(n)
        if chat_id:
            start_delivery(chat_id)
        remaining = extra - released
        msg = f"Releasing {released} jobs. Delivering now..."
        if remaining > 0:
            msg += f" ({remaining} still held — ask again for more.)"
        return msg

    return f"I have {extra} extra jobs. Reply with a number, 'all', or 'skip'."


async def tool_clear_queue(older_than_hours: int = 24, unscored_only: bool = True) -> str:
    """Archive stale queued jobs so they don't flood delivery.

    older_than_hours: only affect jobs scraped more than N hours ago (default 24)
    unscored_only: if True (default), only archive jobs with score=0
    """
    from datetime import datetime, timedelta
    from dex.storage.supabase_client import get_client
    client = get_client()

    cutoff = (datetime.utcnow() - timedelta(hours=older_than_hours)).isoformat()

    # Count first
    q = client.table("jobs").select("id", count="exact").eq("status", "queued").lt("scraped_at", cutoff)
    if unscored_only:
        q = q.eq("score", 0)
    count_resp = q.execute()
    count = count_resp.count or 0

    if count == 0:
        label = "unscored " if unscored_only else ""
        return f"No {label}queued jobs older than {older_than_hours}h found."

    # Archive them
    u = client.table("jobs").update({"status": "archived"}).eq("status", "queued").lt("scraped_at", cutoff)
    if unscored_only:
        u = u.eq("score", 0)
    u.execute()

    label = "unscored " if unscored_only else ""
    return (
        f"Archived {count} {label}queued jobs older than {older_than_hours}h. "
        f"They won't appear in delivery. Run 'send pending' to deliver any remaining scored jobs."
    )


# ---------------------------------------------------------------------------
# Registry builder
# ---------------------------------------------------------------------------

def build_registry() -> ToolRegistry:
    """Build the complete tool registry with all tool definitions."""
    reg = ToolRegistry()

    def _wrap(fn):
        """Wrap tool function with error handling. Errors become TOOL_ERROR strings."""
        async def _safe(**kwargs):
            try:
                return await fn(**kwargs)
            except Exception as e:
                log.warning("tool_error", tool=fn.__name__, error=str(e)[:200])
                return f"TOOL_ERROR: {type(e).__name__}: {str(e)[:200]}"
        _safe.__name__ = fn.__name__
        return _safe

    reg.register(ToolDef(
        name="search",
        description="Search for FRESH jobs from the internet. Only use when user explicitly wants new jobs (find/search/hunt). Expensive — scrapes 14 sources.",
        parameters={
            "query": "str — job role to search",
            "source": "str — specific source (greenhouse/reddit/remoteok etc) or empty for all",
            "limit": "int — max jobs to show (0=default 25)",
            "has_salary": "bool — only deliver jobs that include salary info",
            "is_remote": "bool — only deliver remote jobs",
            "location": "str — filter delivery by country/city e.g. 'india', 'usa', 'london'",
            "chat_id": "int — auto-injected",
        },
        fn=_wrap(tool_search),
    ))

    reg.register(ToolDef(
        name="get_db",
        description="Retrieve already-scraped jobs from the database. Use for 'show saved', 'last N jobs', 'what jobs do you have'. Fast, no scraping.",
        parameters={
            "limit": "int — max jobs (default 25, max 500)",
            "source": "str — filter by source",
            "days": "int — only jobs from last N days",
            "min_score": "int — minimum score filter",
            "status": "str — filter by status (queued/sent/applied)",
            "has_salary": "bool — only jobs with salary info",
            "is_remote": "bool — only remote jobs",
            "work_arrangement": "str — remote|hybrid|onsite|flexible",
            "experience_level": "str — internship|entry|mid|senior|lead|principal",
            "is_equity": "bool — only jobs with equity/RSU/stock options",
            "is_visa_sponsored": "bool — only jobs offering visa sponsorship",
        },
        fn=_wrap(tool_get_db),
    ))

    reg.register(ToolDef(
        name="send",
        description="Send formatted text/job cards to Telegram (DM, group, or both).",
        parameters={"chat_id": "int — target chat ID", "text": "str — message content", "target": "str — dm/group/both"},
        fn=_wrap(tool_send),
    ))

    reg.register(ToolDef(
        name="status",
        description="Send a live progress update to the user. Call BEFORE long-running tools like search, cover_letter, interview.",
        parameters={"chat_id": "int — target chat ID", "message": "str — status message"},
        fn=_wrap(tool_status),
    ))

    reg.register(ToolDef(
        name="get_resume",
        description="Get the user's uploaded resume text.",
        parameters={},
        fn=_wrap(tool_get_resume),
    ))

    reg.register(ToolDef(
        name="web_search",
        description="Search the web for information (salary data, career advice, company info).",
        parameters={"query": "str — search query"},
        fn=_wrap(tool_web_search),
    ))

    reg.register(ToolDef(
        name="cover_letter",
        description="Generate a cover letter for a specific job.",
        parameters={"job_id": "str — job ID (hex prefix, e.g. 'abc123')"},
        fn=_wrap(tool_cover_letter),
    ))

    reg.register(ToolDef(
        name="get_credits",
        description="Show current API credit/key vault status and usage.",
        parameters={},
        fn=_wrap(tool_get_credits),
    ))

    reg.register(ToolDef(
        name="get_health",
        description="Show system health: job counts, LLM providers, uptime.",
        parameters={},
        fn=_wrap(tool_get_health),
    ))

    reg.register(ToolDef(
        name="reset",
        description="Reset a subsystem. Targets: config, keys, keys:<service>, jobs, resume, reports, usage, history, all.",
        parameters={"target": "str — what to reset"},
        fn=_wrap(tool_reset),
    ))

    reg.register(ToolDef(
        name="add_key",
        description="Add an API key to the credit vault.",
        parameters={"service": "str — provider name (cerebras/mistral/apify/etc)", "api_key": "str — the key", "label": "str — optional label"},
        fn=_wrap(tool_add_key),
    ))

    reg.register(ToolDef(
        name="update_config",
        description="Update a runtime config setting (takes effect within 30s).",
        parameters={"key": "str — config key path", "value": "any — new value"},
        fn=_wrap(tool_update_config),
    ))

    reg.register(ToolDef(
        name="mark_applied",
        description="Mark a job as applied by its ID prefix.",
        parameters={"job_id": "str — job ID hex prefix"},
        fn=_wrap(tool_mark_applied),
    ))

    reg.register(ToolDef(
        name="get_job",
        description="Show full details for a specific job by ID prefix.",
        parameters={"job_id": "str — job ID hex prefix"},
        fn=_wrap(tool_get_job),
    ))

    reg.register(ToolDef(
        name="export_xlsx",
        description="Export all jobs to an XLSX spreadsheet.",
        parameters={},
        fn=_wrap(tool_export_xlsx),
    ))

    reg.register(ToolDef(
        name="export_links",
        description="Export jobs as files sent to Telegram. Default sends all 3 formats (txt+json+csv) at once. Use when user asks for export, job links, download, or file.",
        parameters={
            "period": "str — today | yesterday | week | month | all | 'last N days' | 'last N hours' | 'YYYY-MM-DD' | 'YYYY-MM-DD:YYYY-MM-DD'",
            "fmt":    "str — all (default, sends txt+json+csv together) | txt | json | csv",
            "chat_id": "int — auto-injected",
        },
        fn=_wrap(tool_export_links),
    ))

    reg.register(ToolDef(
        name="interview",
        description="Run a mock interview (3 tough questions + feedback).",
        parameters={"job_id": "str — job ID for role-specific questions", "topic": "str — general topic if no job_id"},
        fn=_wrap(tool_interview),
    ))

    reg.register(ToolDef(
        name="salary_check",
        description="Research salary ranges for a role and location.",
        parameters={"role": "str — job title/role", "location": "str — city/country (optional)"},
        fn=_wrap(tool_salary_check),
    ))

    reg.register(ToolDef(
        name="outreach",
        description="Draft cold outreach messages (LinkedIn DM + email, 3 variants).",
        parameters={"job_id": "str — job ID hex prefix"},
        fn=_wrap(tool_outreach),
    ))

    reg.register(ToolDef(
        name="report",
        description="Generate a job market report (daily/weekly/monthly narrative summary).",
        parameters={"report_type": "str — daily/weekly/monthly"},
        fn=_wrap(tool_report),
    ))

    reg.register(ToolDef(
        name="optimize",
        description="Run self-optimization: analyze source quality, suggest setting changes.",
        parameters={},
        fn=_wrap(tool_optimize),
    ))

    reg.register(ToolDef(
        name="more_jobs",
        description=(
            "Release held extra jobs for delivery. Use when user replies to the courtesy ask "
            "with a number, 'all', 'send more', 'skip', 'none', etc. after a search that had extras."
        ),
        parameters={
            "amount": "str — 'all'/'everything'/'yes' to send all, 'skip'/'none'/'no' to discard, or a number like '50'",
            "chat_id": "int — auto-injected",
        },
        fn=_wrap(tool_more_jobs),
    ))

    reg.register(ToolDef(
        name="clear_queue",
        description=(
            "Archive stale queued jobs so they don't clutter delivery. "
            "Use when: 'clear queue', 'remove old jobs', 'flush unscored jobs', 'clean up backlog'. "
            "By default archives unscored (score=0) queued jobs older than 24h."
        ),
        parameters={
            "older_than_hours": "int — only archive jobs scraped more than N hours ago (default 24)",
            "unscored_only": "bool — if true, only archive jobs with score=0 (default true)",
        },
        fn=_wrap(tool_clear_queue),
    ))

    return reg
