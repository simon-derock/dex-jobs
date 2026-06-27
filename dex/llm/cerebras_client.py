"""
Cerebras client — OpenAI-compatible API.
Speed layer: classification, scoring, intent parsing.
Free: 1M tokens/day, 30 RPM, 8K context.
Keys pulled from vault.
"""

import httpx
from dex.utils.logger import get_logger

log = get_logger("llm")

BASE_URL = "https://api.cerebras.ai/v1"


class CerebrasClient:
    async def _get_key(self) -> str:
        from dex.scraping.vault import get_active_key
        return await get_active_key("cerebras")

    async def chat(
        self,
        model: str,
        messages: list[dict],
        max_tokens: int = 1024,
        temperature: float = 0.3,
        json_mode: bool = False,
    ) -> dict:
        api_key = await self._get_key()
        if not api_key:
            raise RuntimeError("No Cerebras API key available")

        payload = {
            "model": model,
            "messages": messages,
            "max_completion_tokens": max_tokens,
            "temperature": temperature,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        from dex.storage.config_engine import get_config
        timeout = get_config("http:cerebras_timeout", 30.0)
        async with httpx.AsyncClient(base_url=BASE_URL, timeout=timeout) as client:
            resp = await client.post(
                "/chat/completions", json=payload,
                headers={"Authorization": f"Bearer {api_key}"},
            )

            if resp.status_code == 429 or resp.status_code == 401:
                from dex.scraping.vault import rotate_on_error
                await rotate_on_error("cerebras")
                raise httpx.HTTPStatusError("rate_limited", request=resp.request, response=resp)

            resp.raise_for_status()
            data = resp.json()

        choice = data["choices"][0]
        usage = data.get("usage", {})

        return {
            "text": choice["message"]["content"],
            "input_tokens": usage.get("prompt_tokens", 0),
            "output_tokens": usage.get("completion_tokens", 0),
        }


def init():
    from dex.llm.router import register_provider
    # Always register — key availability is checked at call time via vault
    register_provider("cerebras", CerebrasClient())
    log.info("cerebras_ready")
