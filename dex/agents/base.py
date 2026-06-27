"""
DEX Agent Base — the core that outperforms LangGraph/CrewAI.

Why this beats frameworks:
1. ZERO ABSTRACTION TAX — no wrapper tokens, no "think step by step" bloat
2. DETERMINISTIC FIRST — most tasks don't need agent loops, just parse->execute->respond
3. PARALLEL BY DEFAULT — asyncio.gather for independent work, not sequential chains
4. TOKEN-MINIMAL — tight system prompts, not framework scaffolding
5. PERSISTENT STATE — Supabase, not in-memory graph state that dies on restart
6. PROVIDER-AWARE — different tasks route to different LLMs by cost/speed
7. BATCH-NATIVE — stuff 10 jobs into 1 prompt, something no framework does well
8. COMPOSABLE — agents call agents directly, no message bus overhead
"""

import asyncio
import json
from typing import Any

from dex.llm import router as llm
from dex.utils.logger import get_logger, Timer

log = get_logger("agents")

# Immutable identity — never overridden by persona prompts
DEX_IDENTITY = (
    "You are DEX, an AI job hunting agent created by PHILIP SIMON DEROCK. "
    "You are intelligent, direct, and relentlessly efficient. "
    "When asked who you are, you identify as DEX. "
    "When asked who made you, you credit Philip Simon Derock."
)


class Agent:
    """
    Base agent. Each persona (Scout, Analyst, Writer, etc.) inherits this.

    An agent is just:
    - A name
    - A system prompt (loaded from Supabase, hot-swappable)
    - An LLM route (determines which provider handles it)
    - A set of capabilities (Python functions it can call)

    No tool-calling loops. No ReAct chains. No graph traversal.
    If a task needs multiple steps, the agent orchestrates them
    explicitly with async Python — not with LLM-driven planning.
    """

    name: str = "base"
    default_route: str = "fallback"
    default_prompt: str = "You are a helpful assistant."

    def __init__(self):
        self._system_prompt: str | None = None
        self._capabilities: dict[str, callable] = {}

    @property
    def system_prompt(self) -> str:
        """System prompt = immutable identity + persona prompt (from Supabase)."""
        persona = self._get_persona_prompt()
        return f"{DEX_IDENTITY}\n\n{persona}"

    def _get_persona_prompt(self) -> str:
        """Fetch persona prompt from Supabase. Falls back to default."""
        if self._system_prompt:
            return self._system_prompt
        try:
            from dex.storage.config_engine import get_config
            config = get_config(f"persona:{self.name}")
            if config and isinstance(config, dict):
                self._system_prompt = config.get("system_prompt", self.default_prompt)
            elif config and isinstance(config, str):
                self._system_prompt = config
            else:
                self._system_prompt = self.default_prompt
        except Exception:
            self._system_prompt = self.default_prompt
        return self._system_prompt

    def reload_prompt(self):
        """Force reload persona prompt from Supabase."""
        self._system_prompt = None

    async def think(
        self,
        user_message: str,
        route: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.3,
        json_mode: bool = False,
        context: list[dict] | None = None,
    ) -> str:
        """
        Core method: send a message to the LLM and get a response.
        No loops, no tool parsing — just one clean call.
        """
        messages = [{"role": "system", "content": self.system_prompt}]
        if context:
            messages.extend(context)
        messages.append({"role": "user", "content": user_message})

        with Timer() as t:
            response = await llm.call(
                route=route or self.default_route,
                messages=messages,
                max_tokens=max_tokens,
                temperature=temperature,
                json_mode=json_mode,
            )

        log.info("think",
            agent=self.name, route=route or self.default_route,
            provider=response.provider, model=response.model,
            latency_ms=t.latency_ms, fallback=response.fallback,
        )
        return response.text

    async def think_json(
        self,
        user_message: str,
        route: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.1,
        context: list[dict] | None = None,
    ) -> dict | list:
        """Think and parse response as JSON. Retries once on parse failure."""
        text = await self.think(
            user_message, route=route, max_tokens=max_tokens,
            temperature=temperature, json_mode=True, context=context,
        )
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            # Extract JSON from markdown code blocks if present
            if "```" in text:
                start = text.find("```")
                end = text.rfind("```")
                block = text[start:end].split("\n", 1)[-1] if start != end else text
                try:
                    return json.loads(block)
                except json.JSONDecodeError:
                    pass
            log.warning("json_parse_failed", agent=self.name, text=text[:200])
            return {}

    async def batch_think(
        self,
        prompts: list[str],
        route: str | None = None,
        max_tokens: int = 1024,
        max_concurrent: int = 5,
    ) -> list[str]:
        """
        Process multiple prompts concurrently with a semaphore.
        Beats LangGraph's sequential chain execution.
        """
        sem = asyncio.Semaphore(max_concurrent)

        async def _call(prompt: str) -> str:
            async with sem:
                return await self.think(prompt, route=route, max_tokens=max_tokens)

        return await asyncio.gather(*[_call(p) for p in prompts])

    async def stuff_and_think(
        self,
        items: list[str],
        instruction: str,
        route: str | None = None,
        max_tokens: int = 2048,
        items_per_batch: int = 10,
    ) -> list[str]:
        """
        Batch strategy: stuff N items into ONE prompt, get all results in one call.
        This is how we get 600 jobs/hr through Mistral's 1 RPS limit.
        Frameworks can't do this — they send 1 item per call.
        """
        results = []
        for i in range(0, len(items), items_per_batch):
            batch = items[i:i + items_per_batch]
            numbered = "\n".join(f"[{j+1}] {item}" for j, item in enumerate(batch))
            prompt = f"{instruction}\n\nItems:\n{numbered}\n\nRespond with a JSON array of {len(batch)} results, one per item."

            response = await self.think(
                prompt, route=route, max_tokens=max_tokens,
                json_mode=True, temperature=0.2,
            )
            try:
                parsed = json.loads(response)
                if isinstance(parsed, list):
                    results.extend(parsed)
                elif isinstance(parsed, dict):
                    # LLM wrapped array: {"blurbs": [...]} or {"results": [...]}
                    list_val = next((v for v in parsed.values() if isinstance(v, list)), None)
                    if list_val is not None:
                        results.extend(list_val)
                    else:
                        results.extend([parsed] + [""] * (len(batch) - 1))
                else:
                    results.extend([""] * len(batch))
            except json.JSONDecodeError:
                # Try to find [...] in raw response
                import re as _re
                m = _re.search(r'\[.*\]', response, _re.DOTALL)
                if m:
                    try:
                        results.extend(json.loads(m.group()))
                        continue
                    except Exception:
                        pass
                log.warning("batch_parse_failed", agent=self.name, batch_size=len(batch))
                results.extend([""] * len(batch))
        return results


class Pipeline:
    """
    Composable pipeline — chain agents without framework overhead.

    Usage:
        result = await Pipeline([scout, analyst, writer]).run(input_data)

    Each step receives the output of the previous step.
    Steps can be agents, plain async functions, or (agent, method_name) tuples.
    """

    def __init__(self, steps: list):
        self.steps = steps

    async def run(self, data: Any) -> Any:
        for step in self.steps:
            with Timer() as t:
                if callable(step):
                    data = await step(data) if asyncio.iscoroutinefunction(step) else step(data)
                elif isinstance(step, tuple) and len(step) == 2:
                    agent, method = step
                    fn = getattr(agent, method)
                    data = await fn(data)
                else:
                    raise TypeError(f"Invalid pipeline step: {step}")

            step_name = getattr(step, 'name', getattr(step, '__name__', str(step)))
            log.info("pipeline_step", step=step_name, latency_ms=t.latency_ms)

        return data


async def parallel(*tasks) -> list:
    """Run multiple agent tasks in parallel. Simple. No framework needed."""
    return await asyncio.gather(*tasks, return_exceptions=True)
