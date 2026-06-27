"""
Cohere client — emergency fallback only.
Free: 1K requests/month, 20 RPM. Reserve for edge cases.
Keys pulled from vault.
"""

import httpx
from dex.utils.logger import get_logger

log = get_logger("llm")

BASE_URL = "https://api.cohere.com/v2"


class CohereClient:
    async def _get_key(self) -> str:
        from dex.scraping.vault import get_active_key
        return await get_active_key("cohere")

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
            raise RuntimeError("No Cohere API key available")

        payload = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        from dex.storage.config_engine import get_config
        timeout = get_config("http:cohere_timeout", 45.0)
        async with httpx.AsyncClient(base_url=BASE_URL, timeout=timeout) as client:
            resp = await client.post(
                "/chat", json=payload,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
            )

            if resp.status_code in (429, 401):
                from dex.scraping.vault import rotate_on_error
                await rotate_on_error("cohere")
                raise httpx.HTTPStatusError("rate_limited", request=resp.request, response=resp)

            resp.raise_for_status()
            data = resp.json()

        message = data.get("message", {})
        content = message.get("content", [{}])
        text = content[0].get("text", "") if content else ""
        usage = data.get("usage", {})
        # Cohere v2 uses billed_units, fallback to tokens for compat
        billed = usage.get("billed_units", usage.get("tokens", {}))

        return {
            "text": text,
            "input_tokens": billed.get("input_tokens", 0),
            "output_tokens": billed.get("output_tokens", 0),
        }


def init():
    from dex.llm.router import register_provider
    register_provider("cohere", CohereClient())
    log.info("cohere_ready")
