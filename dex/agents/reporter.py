"""
Reporter — format job cards, daily/weekly/monthly summaries, XLSX export.
LLM: Mistral Large (long-form generation).
"""

import json
from datetime import datetime, timedelta
from dex.agents.base import Agent
from dex.storage.config_engine import get_config
from dex.utils.logger import get_logger, Timer

log = get_logger("pipeline")


class Reporter(Agent):
    name = "reporter"
    default_route = "report"
    default_prompt = (
        "You are Reporter, DEX's formatting and reporting agent. "
        "You create clear, data-driven job summaries and market reports. "
        "Keep reports to ONE Telegram message — concise, scannable, high-signal."
    )

    async def execute(self, text: str, params: dict) -> str:
        """Generate a report based on type."""
        report_type = self._detect_report_type(text)
        return await self.generate_report(report_type)

    async def generate_report(self, report_type: str = "daily") -> str:
        """Generate a report from job data in Supabase."""
        from dex.storage.supabase_client import get_client
        client = get_client()

        config = get_config(f"report:{report_type}", {})
        top_n = config.get("top_n", 10) if isinstance(config, dict) else 10

        since = self._get_time_window(report_type)
        resp = client.table("jobs").select("*")\
            .gte("scraped_at", since.isoformat())\
            .order("score", desc=True)\
            .limit(top_n)\
            .execute()

        jobs = resp.data or []

        total_resp = client.table("jobs").select("id", count="exact")\
            .gte("scraped_at", since.isoformat())\
            .execute()
        total = total_resp.count or 0

        applied_resp = client.table("jobs").select("id", count="exact")\
            .gte("scraped_at", since.isoformat())\
            .eq("status", "applied")\
            .execute()
        applied = applied_resp.count or 0

        with Timer() as t:
            prompt = (
                f"Generate a {report_type} job report.\n\n"
                f"Stats: {total} jobs found, {applied} marked applied, top {len(jobs)} shown.\n"
                f"Time window: since {since.strftime('%Y-%m-%d %H:%M')}\n\n"
                f"Top jobs:\n{json.dumps(jobs[:top_n], default=str)[:3000]}\n\n"
                f"Format as a single Telegram message. Use Telegram Markdown v1: "
                f"*single asterisks* for bold — NEVER **double asterisks**. "
                f"Keep it scannable. Include key stats at top."
            )
            report = await self.think(prompt, route="report", max_tokens=2048)

        client.table("reports").insert({
            "report_type": report_type,
            "content": report,
        }).execute()

        log.info("report_generated", type=report_type, jobs=len(jobs), latency_ms=t.latency_ms)
        return report

    # Clean display names for source badges
    _SOURCE_LABELS = {
        # Search / feeds / web
        "ddg": "Web", "serper": "Web", "tavily": "Web", "google_jobs": "Google Jobs",
        # Community / forums
        "reddit": "Reddit", "hackernews": "HackerNews",
        # Free job APIs
        "remoteok": "RemoteOK", "arbeitnow": "Arbeitnow",
        "himalayas": "Himalayas", "remotive": "Remotive",
        "weworkremotely": "WeWorkRemotely",
        # ATS direct (detected from URL)
        "greenhouse": "Greenhouse", "lever": "Lever",
        "ashby": "Ashby", "workday": "Workday",
        "workable": "Workable", "smartrecruiters": "SmartRecruiters",
        # Google Forms
        "google_forms": "Google Forms",
        # Free social/public APIs
        "bluesky": "BlueSky",
        "mastodon": "Mastodon",
    }

    def format_job_card(self, job: dict) -> str:
        """Format a single job card for Telegram Markdown v1. Only shows fields with values."""
        import re as _re
        from dex.utils.normalizer import clean_field, clean_title, validate_salary

        lines = []

        # ── Title + Company ────────────────────────────────────────────────────
        title = clean_title(job.get("title") or "").strip() or "Unknown Position"
        title = title.replace("*", "")  # belt-and-suspenders: clean_title already strips * via _MD_UNSAFE
        company = clean_field(job.get("company") or "").replace("@", "").strip()
        header = f"*{title}*"
        if company:
            header += f" — {company}"
        lines.append(header)

        # ── Location · Salary (only fields that exist and are valid) ──────────
        meta = []
        location = clean_field(job.get("location") or "")
        # Don't echo "Remote" in the location line — it already appears in the tags line
        if location and location.lower() not in ("remote", "remote work", "work from home", "wfh"):
            meta.append(location)
        salary = validate_salary(job.get("salary") or "")
        if salary:
            # Strip markdown chars so a malformed salary string can't break italic state
            import re as _re2
            salary = _re2.sub(r'[*_`\[\]]', '', salary)
            meta.append(salary)
        if meta:
            lines.append(" · ".join(meta))

        # ── Tags: Remote, job type, Easy Apply, posted age ────────────────────
        tags = []
        if job.get("is_remote"):
            tags.append("Remote")
        job_type = clean_field(job.get("job_type") or "")
        if job_type:
            tags.append(job_type)
        _EASY_APPLY_SOURCES = {
            "google_forms", "greenhouse",
        }
        if job.get("easy_apply") and job.get("source", "") in _EASY_APPLY_SOURCES:
            tags.append("Easy Apply")
        posted = job.get("posted_date") or job.get("date_posted")
        if posted:
            age = self._relative_age(posted)
            if age:
                tags.append(age)
        if tags:
            lines.append(" · ".join(tags))

        # ── Match score bar ────────────────────────────────────────────────────
        score = job.get("score") or 0
        if score:
            filled = round(score / 10)
            bar = "█" * filled + "░" * (10 - filled)
            lines.append(f"Match {bar} {score}/100")

        # ── Why-fit blurb ──────────────────────────────────────────────────────
        # Strip ALL markdown chars before wrapping in _..._  — LLM output often
        # contains **bold** or *italic* which would break Telegram's v1 parser
        # when nested inside an italic span.
        why_fit = (job.get("why_fit") or "").strip()
        if why_fit:
            why_fit = _re.sub(r'[*_`\[\]\\]', '', why_fit)  # remove markdown + backslash escapes
            why_fit = _re.sub(r'\s{2,}', ' ', why_fit).strip()
        if why_fit:
            lines.append(f"_{why_fit}_")

        # ── Apply link ────────────────────────────────────────────────────────
        # Use [text](url) link syntax — Telegram does not parse the URL portion
        # for markdown characters, so underscores in URL paths never trigger
        # italic mode and corrupt bold rendering in subsequent cards.
        if job.get("url"):
            lines.append(f"[Apply →]({job['url']})")

        # ── Footer: source label + job ID ─────────────────────────────────────
        source = job.get("source", "")
        label = self._SOURCE_LABELS.get(source, source.replace("_", " ").title() if source else "")
        job_id = (job.get("id") or job.get("hash") or "")[:8]
        footer_parts = []
        if label:
            footer_parts.append(label)
        if job_id:
            footer_parts.append(f"#{job_id}")
        if footer_parts:
            lines.append(" · ".join(footer_parts))

        return "\n".join(lines)

    async def export_xlsx(self) -> str:
        """Generate XLSX export of all jobs."""
        from dex.storage.export import generate_xlsx
        path = await generate_xlsx()
        return f"Export ready: {path}"

    @staticmethod
    def _relative_age(posted) -> str:
        """Convert a posted date to relative age string like '2d ago'."""
        try:
            if isinstance(posted, str):
                # Handle ISO format and common date strings
                from dateutil.parser import parse as dtparse
                posted_dt = dtparse(posted)
            elif isinstance(posted, datetime):
                posted_dt = posted
            else:
                return ""
            now = datetime.utcnow()
            if posted_dt.tzinfo:
                from datetime import timezone
                now = datetime.now(timezone.utc)
            delta = now - posted_dt
            days = delta.days
            if days < 0:
                return ""
            if days == 0:
                hours = delta.seconds // 3600
                if hours == 0:
                    return "just now"
                return f"{hours}h ago"
            if days == 1:
                return "1d ago"
            if days < 7:
                return f"{days}d ago"
            if days < 30:
                weeks = days // 7
                return f"{weeks}w ago"
            return f"{days // 30}mo ago"
        except Exception:
            return ""

    def _detect_report_type(self, text: str) -> str:
        lower = text.lower()
        if "weekly" in lower:
            return "weekly"
        if "monthly" in lower:
            return "monthly"
        if "morning" in lower or "snapshot" in lower:
            return "morning"
        return "daily"

    def _get_time_window(self, report_type: str) -> datetime:
        now = datetime.utcnow()
        windows = {
            "morning": now.replace(hour=0, minute=0, second=0),
            "daily": now - timedelta(days=1),
            "weekly": now - timedelta(weeks=1),
            "monthly": now - timedelta(days=30),
        }
        return windows.get(report_type, now - timedelta(days=1))
