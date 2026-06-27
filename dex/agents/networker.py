"""
Networker — cold outreach, DM templates, follow-ups.
LLM: Mistral Large.
"""

from dex.agents.base import Agent
from dex.utils.logger import get_logger

log = get_logger("agents")


class Networker(Agent):
    name = "networker"
    default_route = "cover_letter"
    default_prompt = (
        "You are Networker, DEX's outreach agent. "
        "You draft cold DMs, LinkedIn messages, and follow-up emails. "
        "Your messages are short (under 100 words), personal, and never spammy. "
        "Reference something specific about the company or person. "
        "Always include a clear, low-friction ask."
    )

    async def execute(self, text: str, params: dict) -> str:
        """Generate outreach messages."""
        job_context = await self._get_job_context(text)

        prompt = (
            f"Draft a cold outreach message for this opportunity.\n\n"
            f"Context:\n{job_context}\n\n"
            f"Generate 3 versions:\n"
            f"1. LinkedIn connection request (under 300 chars)\n"
            f"2. LinkedIn DM (under 100 words)\n"
            f"3. Email (under 150 words)\n\n"
            f"Be specific. No generic templates."
        )
        return await self.think(prompt, max_tokens=1024)

    async def _get_job_context(self, text: str) -> str:
        import re
        match = re.search(r"#([a-f0-9]{6,16})", text, re.IGNORECASE)
        if match:
            try:
                from dex.storage.supabase_client import get_client
                client = get_client()
                prefix = match.group(1).lower()
                resp = client.table("jobs").select("id, title, company, description").ilike("id", f"{prefix}%").execute()
                matching = resp.data or []
                if matching:
                    j = matching[0]
                    return f"{j['title']} at {j['company']}\n{j.get('description', '')[:1000]}"
            except Exception:
                pass
        return text
