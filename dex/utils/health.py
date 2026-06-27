"""
Health check — system status, credit balances, job counts.
"""

from datetime import datetime, timedelta
from dex.utils.logger import get_logger

log = get_logger("bot")


async def get_system_status() -> str:
    """Generate system health report."""
    lines = ["*DEX Status*\n"]

    # Job counts
    try:
        from dex.storage.supabase_client import get_client
        client = get_client()

        total = client.table("jobs").select("id", count="exact").execute()
        today = client.table("jobs").select("id", count="exact")\
            .gte("scraped_at", datetime.utcnow().replace(hour=0, minute=0).isoformat())\
            .execute()

        lines.append(f"Jobs total: {total.count or 0}")
        lines.append(f"Jobs today: {today.count or 0}")
    except Exception as e:
        lines.append(f"DB: Error ({str(e)[:50]})")

    # LLM providers
    from dex.llm.router import _providers
    active = list(_providers.keys())
    lines.append(f"\nLLM providers: {', '.join(active) if active else 'none'}")

    # Credit summary (short version)
    try:
        from dex.scraping.vault import get_credits_report
        from dex.storage.config_engine import get_config
        credits = await get_credits_report()
        n = get_config("health:credits_lines", 8)
        credit_lines = credits.split("\n")[:n]
        lines.append("\n" + "\n".join(credit_lines))
    except Exception:
        lines.append("\nCredits: unavailable")

    lines.append(f"\nUptime: online")
    lines.append(f"Time: {datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}")

    return "\n".join(lines)
