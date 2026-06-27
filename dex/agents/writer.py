"""
Writer — cover letters, "why fit" blurbs, tailored messaging.
LLM: Mistral Large (quality writing, batched).
"""

from dex.agents.base import Agent
from dex.storage.config_engine import get_config
from dex.utils.logger import get_logger, Timer

log = get_logger("pipeline")


class Writer(Agent):
    name = "writer"
    default_route = "cover_letter"
    default_prompt = (
        "You are Writer, DEX's cover letter and messaging agent. "
        "You write ATS-optimized, compelling cover letters and 'why fit' blurbs. "
        "Your writing is concise, specific, and tailored to each job. "
        "Never use generic filler. Every sentence must add value."
    )

    async def execute(self, text: str, params: dict) -> str:
        """Generate a cover letter for a specific job."""
        job_id = self._extract_job_id(text)
        if not job_id:
            return "Which job? Example: 'cover letter for #1243'"

        # Fetch job from Supabase (server-side prefix search)
        from dex.storage.supabase_client import get_client
        client = get_client()
        resp = client.table("jobs").select("*").ilike("id", f"{job_id}%").execute()
        matching = resp.data or []
        if not matching:
            return f"No job found with ID starting with #{job_id}"
        if len(matching) > 1:
            ids = ", ".join(f"#{j['id'][:8]}" for j in matching)
            return f"Multiple matches: {ids}. Be more specific."

        job = matching[0]
        style = get_config("cover_letter:style", {"tone": "professional", "max_words": 300})
        if not isinstance(style, dict):
            style = {"tone": "professional", "max_words": 300}

        with Timer() as t:
            cover_letter = await self._generate_cover_letter(job, style)

        # Save to Supabase Storage
        filename = f"cl_{job_id}.txt"
        from dex.storage.supabase_client import upload_file
        await upload_file("cover-letters", filename, cover_letter.encode(), "text/plain")

        job_id = job["id"]
        # Save metadata
        client.table("cover_letters").insert({
            "job_id": job_id,
            "storage_path": f"cover-letters/{filename}",
            "style": style.get("tone", "professional"),
        }).execute()

        log.info("cover_letter_generated",
            job_id=job_id, words=len(cover_letter.split()),
            latency_ms=t.latency_ms,
        )
        return f"Cover letter for #{job_id} generated. Download: cover-letters/{filename}"

    async def generate_blurbs(self, jobs: list[dict], resume_context: str = "") -> list[dict]:
        """
        Batch generate 'why fit' blurbs. Stuff 5-10 jobs per prompt.
        This is where Mistral's 1 RPS becomes 600 jobs/hr.
        """
        blurb_items = []
        for job in jobs:
            blurb_items.append(
                f"{job.get('title', '')} @ {job.get('company', '')} — "
                f"{job.get('description', '')[:300]}"
            )

        instruction = (
            f"For each job, write a 1-2 sentence 'why this is a great fit' blurb. "
            f"Candidate context: {resume_context[:800]}\n"
            f"Be specific. Reference actual skills and job requirements."
        )

        batch_size = get_config("blurb:batch_size", 8)
        results = await self.stuff_and_think(
            blurb_items, instruction,
            route="write_blurb", max_tokens=2048, items_per_batch=batch_size,
        )

        for i, job in enumerate(jobs):
            if i < len(results):
                r = results[i]
                if isinstance(r, dict):
                    r = r.get("blurb") or r.get("text") or r.get("why_fit") or next(iter(r.values()), "")
                job["why_fit"] = str(r).strip() if r else ""

        return jobs

    async def _generate_cover_letter(self, job: dict, style) -> str:
        """Generate a single cover letter."""
        # Fetch resume context from Qdrant
        resume_context = await self._get_resume_context(job)

        if not isinstance(style, dict):
            style = {"tone": "professional", "max_words": 300}
        tone = style.get("tone", "professional")
        max_words = style.get("max_words", 300)

        prompt = (
            f"Write a cover letter for this job.\n\n"
            f"Job: {job.get('title')} at {job.get('company')}\n"
            f"Location: {job.get('location', 'N/A')}\n"
            f"Description:\n{job.get('description', 'N/A')[:2000]}\n\n"
            f"Candidate background:\n{resume_context}\n\n"
            f"Style: {tone}, {max_words} words max.\n"
            f"Be specific. Reference the company by name. Match skills to requirements."
        )
        return await self.think(prompt, route="cover_letter", max_tokens=1024)

    async def _get_resume_context(self, job: dict) -> str:
        """Fetch relevant resume chunks via RAG."""
        try:
            from dex.rag.hybrid_search import search_resume
            top_k = get_config("cover_letter:resume_top_k", 3)
            chunks = await search_resume(job.get("description", ""), top_k=top_k)
            return "\n".join(chunks)
        except Exception:
            return "No resume context available."

    def _extract_job_id(self, text: str) -> str | None:
        """Extract job ID prefix from text like 'cover letter for #abc123'."""
        import re
        match = re.search(r"#([a-f0-9]{6,16})", text, re.IGNORECASE)
        if match:
            return match.group(1).lower()
        return None
