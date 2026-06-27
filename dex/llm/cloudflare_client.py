"""
Cloudflare Workers AI client — cheap inference for classify/summarize tasks.
Free: 10K neurons/day, 300 RPM for text generation.
Model map loaded from config (Supabase -> YAML -> fallback).
"""

import httpx
from dex.utils.logger import get_logger

log = get_logger("llm")

# Hardcoded fallback only — real values come from config.yaml / Supabase
_MODEL_MAP_FALLBACK = {
    "qwen3-30b-a3b": "@cf/qwen/qwen3-30b-a3b-fp8",
    "llama-3.2-1b": "@cf/meta/llama-3.2-1b-instruct",
    "llama-3.3-70b": "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
    "gemma-3-12b": "@cf/google/gemma-3-12b-it",
}


def _get_model_map() -> dict:
    try:
        from dex.storage.config_engine import get_config
        cfg = get_config("cloudflare_models", {})
        if isinstance(cfg, dict) and cfg:
            return cfg
    except Exception:
        pass
    return _MODEL_MAP_FALLBACK


class CloudflareClient:
    async def _get_creds(self) -> tuple[str, str]:
        from dex.scraping.vault import get_active_key
        account_id = await get_active_key("cloudflare_account")
        api_token = await get_active_key("cloudflare_token")
        return account_id, api_token

    async def chat(
        self,
        model: str,
        messages: list[dict],
        max_tokens: int = 1024,
        temperature: float = 0.3,
        json_mode: bool = False,
    ) -> dict:
        account_id, api_token = await self._get_creds()
        if not account_id or not api_token:
            raise RuntimeError("No Cloudflare credentials available")

        model_map = _get_model_map()
        cf_model = model_map.get(model, model)
        url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{cf_model}"

        payload = {
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        # qwen3 models are thinking models by default — disable thinking so content
        # field is populated (otherwise content=null and response is empty)
        if "qwen3" in cf_model.lower():
            payload["thinking"] = {"type": "disabled"}

        from dex.storage.config_engine import get_config
        timeout = get_config("http:cloudflare_timeout", 30.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(
                url, json=payload,
                headers={"Authorization": f"Bearer {api_token}"},
            )
            resp.raise_for_status()
            data = resp.json()

        result = data.get("result", {})

        # Chat completions format: result.choices[0].message.content
        text = ""
        choices = result.get("choices", [])
        if choices:
            msg = choices[0].get("message", {})
            text = msg.get("content") or msg.get("reasoning_content") or ""
        # Fallback: older Workers AI format uses result.response
        if not text:
            text = result.get("response", "")
        # Some models return content as a parsed JSON object (list/dict) instead of a string
        if not isinstance(text, str):
            import json as _json
            text = _json.dumps(text)

        usage = result.get("usage", {})
        return {
            "text": text,
            "input_tokens": usage.get("prompt_tokens", 0),
            "output_tokens": usage.get("completion_tokens", 0),
        }


def init():
    from dex.llm.router import register_provider
    register_provider("cloudflare", CloudflareClient())
    log.info("cloudflare_ready")
