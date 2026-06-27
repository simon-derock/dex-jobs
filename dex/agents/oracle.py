"""
Oracle — career advice, salary insights, market analysis, mock interviews.
LLM: Mistral Large.
"""

from dex.agents.base import Agent
from dex.utils.logger import get_logger

log = get_logger("agents")


class Oracle(Agent):
    name = "oracle"
    default_route = "report"
    default_prompt = (
        "You are Oracle, DEX's career intelligence agent. "
        "You provide salary insights, market analysis, and mock interviews. "
        "Your advice is data-informed, specific to the Indian and global tech market, "
        "and always actionable. When running mock interviews, be realistic and tough."
    )

    async def execute(self, text: str, params: dict) -> str:
        """Handle career queries, salary checks, and mock interviews."""
        lower = text.lower()

        if "interview" in lower:
            return await self._mock_interview(text)
        if "salary" in lower or "compensation" in lower:
            return await self._salary_analysis(text)
        return await self._career_advice(text)

    async def _mock_interview(self, text: str) -> str:
        job_context = await self._get_job_context(text)
        prompt = (
            f"Run a mock interview for this role. Ask 3 tough, role-specific questions "
            f"one at a time. After the candidate responds to all 3, give detailed feedback.\n\n"
            f"Job context:\n{job_context}\n\n"
            f"Start with question 1."
        )
        return await self.think(prompt, max_tokens=1024)

    async def _salary_analysis(self, text: str) -> str:
        # Search web for salary data
        try:
            from dex.search.ddg import search
            from datetime import datetime
            year = datetime.utcnow().year
            results = await search(f"{text} salary range India {year-1} {year}")
            web_context = "\n".join(r.get("body", "")[:200] for r in results[:5])
        except Exception:
            web_context = "No web data available."

        prompt = (
            f"Analyze salary data for this query: {text}\n\n"
            f"Web research:\n{web_context}\n\n"
            f"Provide: salary range (India + global), factors affecting pay, "
            f"negotiation tips. Be specific with numbers."
        )
        return await self.think(prompt, max_tokens=1024)

    async def _career_advice(self, text: str) -> str:
        return await self.think(text, max_tokens=1024)

    async def _get_job_context(self, text: str) -> str:
        """Extract job context if a job ID prefix is referenced."""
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
                    return f"{j['title']} at {j['company']}\n{j.get('description', '')[:1500]}"
            except Exception:
                pass
        return text
