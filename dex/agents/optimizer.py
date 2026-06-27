"""
Optimizer — self-improvement agent.
Reviews pipeline performance, suggests prompt improvements.
LLM: Mistral Large (analytical reasoning).
"""

from dex.agents.base import Agent
from dex.utils.logger import get_logger

log = get_logger("agents")


class Optimizer(Agent):
    name = "optimizer"
    default_route = "report"
    default_prompt = (
        "You are Optimizer, DEX's self-improvement agent. "
        "You analyze pipeline performance: which prompts produce low scores, "
        "which sources yield junk, which scoring weights need tuning. "
        "Your suggestions are specific, actionable, and backed by data."
    )

    async def execute(self, text: str, params: dict) -> str:
        """Run a self-review of the pipeline."""
        from dex.storage.supabase_client import get_client
        client = get_client()

        from dex.storage.config_engine import get_config
        job_limit = get_config("optimizer:job_limit", 200)
        usage_days = get_config("optimizer:usage_days", 7)
        jobs_resp = client.table("jobs").select("source, score, status")\
            .order("scraped_at", desc=True).limit(job_limit).execute()
        jobs = jobs_resp.data or []

        source_stats: dict[str, dict] = {}
        for job in jobs:
            src = job.get("source", "unknown")
            if src not in source_stats:
                source_stats[src] = {"count": 0, "total_score": 0, "sent": 0}
            source_stats[src]["count"] += 1
            source_stats[src]["total_score"] += job.get("score", 0)
            if job.get("status") == "sent":
                source_stats[src]["sent"] += 1

        for src in source_stats:
            s = source_stats[src]
            s["avg_score"] = round(s["total_score"] / max(s["count"], 1), 1)

        usage_resp = client.table("usage_tracking").select("*")\
            .order("date", desc=True).limit(usage_days).execute()
        usage = usage_resp.data or []

        prompt = (
            f"Review DEX pipeline performance and suggest improvements.\n\n"
            f"Source performance (last {job_limit} jobs):\n{source_stats}\n\n"
            f"API usage (last {usage_days} days):\n{usage}\n\n"
            f"Analyze:\n"
            f"1. Which sources have low avg scores? Should any be disabled?\n"
            f"2. Are we spending API credits efficiently?\n"
            f"3. What scoring or prompt adjustments would improve signal?\n\n"
            f"Be specific. Give exact config commands the admin can run."
        )

        return await self.think(prompt, route="report", max_tokens=1500)
