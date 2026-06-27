"""
Analyst — dedup, classify, score against resume.
LLM: Cerebras 235B (quality scoring).
"""

import json
import re
from typing import Any

from dex.agents.base import Agent
from dex.storage.config_engine import get_config
from dex.utils.logger import get_logger, Timer

log = get_logger("pipeline")


class Analyst(Agent):
    name = "analyst"
    default_route = "score"
    default_prompt = (
        "You are Analyst, DEX's job scoring agent. "
        "You evaluate job postings against the user's resume and preferences. "
        "Score each job 0-100 based on: skill match, location fit, salary range, "
        "role seniority, and company quality. Be strict — only high-relevance jobs "
        "should score above 70."
    )

    async def execute(self, jobs: list[dict], resume_context: str = "") -> list[dict]:
        """Score a batch of jobs against resume. Returns jobs with scores."""
        if not jobs:
            return []

        weights = get_config("scoring:weights", {
            "skills": 40, "location": 30, "salary": 20, "recency": 10
        })
        threshold_raw = get_config("scoring:threshold", {"min_score": 70})
        threshold = threshold_raw.get("min_score", 70) if isinstance(threshold_raw, dict) else int(threshold_raw)

        log.info("scoring_started", job_count=len(jobs), threshold=threshold)

        with Timer() as t:
            scored = await self._score_batch(jobs, resume_context, weights)

        above = [j for j in scored if j.get("score", 0) >= threshold]
        log.info("scoring_complete",
            total=len(scored), above_threshold=len(above),
            threshold=threshold, latency_ms=t.latency_ms,
        )
        return scored

    async def _score_batch(
        self, jobs: list[dict], resume_context: str, weights: dict
    ) -> list[dict]:
        """
        Concurrent batch scoring — all batches fire in parallel up to PARALLEL_LIMIT.
        Each batch: 10 jobs per prompt → 10x fewer API calls than 1-at-a-time.
        """
        batch_size = get_config("scoring:batch_size", 10)
        PARALLEL_LIMIT = 5

        def _build_prompt(batch: list[dict]) -> str:
            summaries = []
            for idx, job in enumerate(batch):
                summaries.append(
                    f"[{idx+1}] {job.get('title', 'Unknown')} @ {job.get('company', 'Unknown')}\n"
                    f"Location: {job.get('location', 'N/A')}\n"
                    f"Description: {(job.get('description') or 'N/A')[:400]}"
                )
            return (
                f"Score these jobs against the candidate profile.\n\n"
                f"Candidate:\n{resume_context[:1500]}\n\n"
                f"Scoring weights: {json.dumps(weights)}\n\n"
                f"Jobs:\n{'---'.join(summaries)}\n\n"
                f"Respond with a JSON array — one object per job. "
                f"Enum fields must use ONLY these exact values:\n"
                f"  work_arrangement: remote | hybrid | onsite | flexible\n"
                f"  experience_level: internship | entry | mid | senior | lead | principal\n\n"
                f'[{{"index":1,"score":0-100,"match_reasons":["reason"],"why_fit":"one line",'
                f'"work_arrangement":"remote","experience_level":"senior",'
                f'"is_equity":false,"is_visa_sponsored":false,"requires_degree":false}}]'
            )

        import asyncio as _asyncio

        async def _score_one_batch(batch: list[dict], sem: _asyncio.Semaphore) -> list[dict]:
            async with sem:
                raw = await self.think(
                    _build_prompt(batch), route="score", max_tokens=2048, temperature=0.1
                )
            result = self._extract_json_array(raw)
            scored_indices = set()
            if isinstance(result, list):
                for item in result:
                    idx = item.get("index", 1) - 1
                    if 0 <= idx < len(batch):
                        from dex.utils.normalizer import WORK_ARRANGEMENTS, EXPERIENCE_LEVELS
                        batch[idx]["score"]         = item.get("score", 0)
                        batch[idx]["match_reasons"] = item.get("match_reasons", [])
                        batch[idx]["why_fit"]       = item.get("why_fit", "")
                        # Classification fields — clamp to valid enum values, keep
                        # rule-based pre-fill as fallback if LLM returns garbage.
                        wa = item.get("work_arrangement", "")
                        if wa in WORK_ARRANGEMENTS:
                            batch[idx]["work_arrangement"] = wa
                            batch[idx]["is_hybrid"] = wa == "hybrid"
                        el = item.get("experience_level", "")
                        if el in EXPERIENCE_LEVELS:
                            batch[idx]["experience_level"] = el
                        if isinstance(item.get("is_equity"), bool):
                            batch[idx]["is_equity"] = item["is_equity"]
                        if isinstance(item.get("is_visa_sponsored"), bool):
                            batch[idx]["is_visa_sponsored"] = item["is_visa_sponsored"]
                        if isinstance(item.get("requires_degree"), bool):
                            batch[idx]["requires_degree"] = item["requires_degree"]
                        scored_indices.add(idx)
            # Jobs not scored (parse failed) get neutral score so they aren't buried
            for i, job in enumerate(batch):
                if i not in scored_indices and not job.get("score"):
                    job["score"] = 50
            return batch

        sem = _asyncio.Semaphore(PARALLEL_LIMIT)
        batches = [jobs[i:i + batch_size] for i in range(0, len(jobs), batch_size)]
        results = await _asyncio.gather(*[_score_one_batch(b, sem) for b in batches])
        return [job for batch in results for job in batch]

    @staticmethod
    def _extract_json_array(text: str) -> list:
        """Extract a JSON array from an LLM response that may include prose or markdown."""
        text = text.strip()

        # Strip markdown code fences (```json ... ``` or ``` ... ```)
        text = re.sub(r'^```(?:json)?\s*', '', text, flags=re.MULTILINE)
        text = re.sub(r'```\s*$', '', text, flags=re.MULTILINE)
        text = text.strip()

        # Try direct parse
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return parsed
            if isinstance(parsed, dict):
                for v in parsed.values():
                    if isinstance(v, list):
                        return v
        except json.JSONDecodeError:
            pass

        # Find the outermost [...] block (greedy — handles nested objects in the array)
        start = text.find('[')
        end = text.rfind(']')
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                pass

        log.warning("score_parse_failed", preview=text[:200])
        return []
