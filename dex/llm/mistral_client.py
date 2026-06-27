"""
Mistral client — primary writer.
Cover letters, blurbs, reports, persona reasoning.
Free: ~2M tokens/month estimate, 1 RPS (60 RPM). Batch 5-10 jobs per prompt.
Keys pulled from vault.
"""

import httpx
from dex.utils.logger import get_logger

log = get_logger("llm")

BASE_URL = "https://api.mistral.ai/v1"


class MistralClient:
    async def _get_key(self) -> str:
        from dex.scraping.vault import get_active_key
        return await get_active_key("mistral")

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
            raise RuntimeError("No Mistral API key available")

        payload = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        from dex.storage.config_engine import get_config
        timeout = get_config("http:mistral_timeout", 60.0)
        async with httpx.AsyncClient(base_url=BASE_URL, timeout=timeout) as client:
            resp = await client.post(
                "/chat/completions", json=payload,
                headers={"Authorization": f"Bearer {api_key}"},
            )

            if resp.status_code in (429, 401):
                from dex.scraping.vault import rotate_on_error
                await rotate_on_error("mistral")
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
    register_provider("mistral", MistralClient())
    log.info("mistral_ready")
