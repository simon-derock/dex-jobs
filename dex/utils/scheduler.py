"""
Scheduler — cron-like job scheduling using APScheduler.
Handles: periodic job scans, daily/weekly/monthly reports, auto-export.
"""

import asyncio
from datetime import datetime
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from dex.utils.logger import get_logger

log = get_logger("scheduler")

_scheduler: AsyncIOScheduler | None = None


def get_scheduler() -> AsyncIOScheduler:
    global _scheduler
    if _scheduler is None:
        _scheduler = AsyncIOScheduler(timezone="Asia/Kolkata")
    return _scheduler


async def setup_schedules(app=None):
    """Set up all scheduled tasks. Called at bot startup."""
    scheduler = get_scheduler()

    # Morning snapshot — 8:00 AM IST daily
    scheduler.add_job(
        _run_morning_snapshot, CronTrigger(hour=8, minute=0),
        id="morning_snapshot", replace_existing=True,
    )

    # Daily digest — 9:00 PM IST daily
    scheduler.add_job(
        _run_daily_digest, CronTrigger(hour=21, minute=0),
        id="daily_digest", replace_existing=True,
    )

    # Weekly summary — Sunday 8:00 PM IST
    scheduler.add_job(
        _run_weekly_summary, CronTrigger(day_of_week="sun", hour=20, minute=0),
        id="weekly_summary", replace_existing=True,
    )

    # Monthly analysis — 1st of month 9:00 AM IST
    scheduler.add_job(
        _run_monthly_analysis, CronTrigger(day=1, hour=9, minute=0),
        id="monthly_analysis", replace_existing=True,
    )

    # Job scan — every 4 hours (configurable)
    from dex.storage.config_engine import get_config
    freq = get_config("schedule:frequency", {"hours": 4})
    hours = freq.get("hours", 4) if isinstance(freq, dict) else 4
    scheduler.add_job(
        _run_job_scan, CronTrigger(hour=f"*/{hours}"),
        id="job_scan", replace_existing=True,
    )

    # Weekly XLSX export — Friday 6:00 PM IST
    scheduler.add_job(
        _run_weekly_export, CronTrigger(day_of_week="fri", hour=18, minute=0),
        id="weekly_export", replace_existing=True,
    )

    # Vault daily counter reset — midnight IST (clears per-key tokens/requests/cooldowns)
    scheduler.add_job(
        _reset_vault_counters, CronTrigger(hour=0, minute=0),
        id="vault_reset", replace_existing=True,
    )

    scheduler.start()
    log.info("scheduler_started", jobs=len(scheduler.get_jobs()))


async def _run_morning_snapshot():
    log.info("scheduled_run", task="morning_snapshot")
    try:
        from dex.agents import get_orchestrator
        orch = get_orchestrator()
        reporter = orch.get_agent("reporter")
        if reporter:
            report = await reporter.generate_report("morning")
            await _send_to_admin(report)
    except Exception as e:
        log.error("scheduled_failed", task="morning_snapshot", error=str(e))


async def _run_daily_digest():
    log.info("scheduled_run", task="daily_digest")
    try:
        from dex.agents import get_orchestrator
        orch = get_orchestrator()
        reporter = orch.get_agent("reporter")
        if reporter:
            report = await reporter.generate_report("daily")
            await _send_to_admin(report)
    except Exception as e:
        log.error("scheduled_failed", task="daily_digest", error=str(e))


async def _run_weekly_summary():
    log.info("scheduled_run", task="weekly_summary")
    try:
        from dex.agents import get_orchestrator
        orch = get_orchestrator()
        reporter = orch.get_agent("reporter")
        if reporter:
            report = await reporter.generate_report("weekly")
            await _send_to_admin(report)
    except Exception as e:
        log.error("scheduled_failed", task="weekly_summary", error=str(e))


async def _run_monthly_analysis():
    log.info("scheduled_run", task="monthly_analysis")
    try:
        from dex.agents import get_orchestrator
        orch = get_orchestrator()
        reporter = orch.get_agent("reporter")
        if reporter:
            report = await reporter.generate_report("monthly")
            await _send_to_admin(report)
    except Exception as e:
        log.error("scheduled_failed", task="monthly_analysis", error=str(e))


async def _run_job_scan():
    log.info("scheduled_run", task="job_scan")
    try:
        import os
        from dex.agents.pipeline import JobPipeline
        from dex.storage.config_engine import get_config

        # Supports single query string OR list of queries
        # Set via: set schedule:default_query to ["AI engineer remote", "ML researcher India"]
        raw = get_config("schedule:default_query", "software engineer remote")
        queries = raw if isinstance(raw, list) else [raw]

        group_id = int(os.environ.get("GROUP_CHAT_ID", "0"))
        pipeline = JobPipeline()
        for query in queries:
            log.info("scheduled_scan", query=query)
            response = await pipeline.run_full(query)
            # Send pipeline summary (top scored cards) to admin + group
            await _send_to_admin(response)
            # Auto-deliver remaining queued jobs to group (top cards already marked sent)
            if group_id:
                from dex.bot.delivery import start_delivery
                start_delivery(group_id)
                log.info("auto_delivery_started", group_id=group_id)
    except Exception as e:
        log.error("scheduled_failed", task="job_scan", error=str(e))


async def _run_weekly_export():
    log.info("scheduled_run", task="weekly_export")
    try:
        from dex.storage.export import generate_xlsx
        path = await generate_xlsx()
        await _send_to_admin(f"Weekly export ready: {path}")
    except Exception as e:
        log.error("scheduled_failed", task="weekly_export", error=str(e))


async def _reset_vault_counters():
    log.info("scheduled_run", task="vault_reset")
    try:
        from dex.scraping.vault import reset_daily_counters
        await reset_daily_counters()
    except Exception as e:
        log.error("scheduled_failed", task="vault_reset", error=str(e))


async def _send_to_admin(text: str):
    """Send to admin DM. If GROUP_CHAT_ID set, also posts to group."""
    import os
    from telegram import Bot
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    admin_id = int(os.environ.get("ADMIN_CHAT_ID", "0"))
    group_id = int(os.environ.get("GROUP_CHAT_ID", "0"))
    if not token or not admin_id:
        log.warning("cant_send", reason="no token or chat_id")
        return
    bot = Bot(token=token)
    targets = [admin_id] + ([group_id] if group_id else [])
    from dex.bot.main import _split_message
    for chat_id in targets:
        for chunk in _split_message(text):
            try:
                await bot.send_message(chat_id=chat_id, text=chunk, parse_mode="Markdown")
            except Exception:
                try:
                    await bot.send_message(chat_id=chat_id, text=chunk)
                except Exception as e:
                    log.error("send_failed", chat_id=chat_id, error=str(e))
