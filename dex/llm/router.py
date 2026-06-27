"""
LLM Router — cascade with fallbacks on 429/5xx/timeout.

Routes and models loaded from config (Supabase -> YAML -> hardcoded fallback).
Agent can update routes at runtime: "set llm_routes to {...}"
Tracks usage per provider per day in Supabase.
"""

import asyncio
from dataclasses import dataclass
from typing import Any

from dex.utils.logger import get_logger, Timer

log = get_logger("llm")

# Hardcoded fallback only — real values come from config.yaml / Supabase
_ROUTES_FALLBACK: dict[str, list[str]] = {
    "classify":     ["cerebras:llama3.1-8b", "cloudflare:qwen3-30b-a3b", "mistral:mistral-small-latest"],
    "score":        ["cerebras:qwen-3-235b-a22b-instruct-2507", "mistral:mistral-large-latest", "cohere:command-a-03-2025"],
    "write_blurb":  ["mistral:mistral-large-latest", "cerebras:qwen-3-235b-a22b-instruct-2507", "cohere:command-a-03-2025"],
    "cover_letter": ["mistral:mistral-large-latest", "cerebras:qwen-3-235b-a22b-instruct-2507", "cohere:command-a-03-2025"],
    "report":       ["mistral:mistral-large-latest", "cerebras:qwen-3-235b-a22b-instruct-2507", "cohere:command-a-03-2025"],
    "intent_parse": ["cerebras:llama3.1-8b", "cloudflare:qwen3-30b-a3b", "mistral:mistral-small-latest"],
    "summarize":    ["cloudflare:qwen3-30b-a3b", "cerebras:llama3.1-8b", "mistral:mistral-small-latest"],
    "curate":       ["cloudflare:qwen3-30b-a3b", "cerebras:llama3.1-8b", "mistral:mistral-small-latest"],
    "fallback":     ["cohere:command-a-03-2025", "mistral:mistral-small-latest"],
}


def _get_routes() -> dict[str, list[str]]:
    """Load routes from config, falling back to hardcoded defaults."""
    try:
        from dex.storage.config_engine import get_config
        routes = get_config("llm_routes", {})
        if isinstance(routes, dict) and routes:
            return routes
    except Exception:
        pass
    return _ROUTES_FALLBACK


@dataclass
class LLMResponse:
    text: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    latency_ms: float
    attempt: int
    fallback: bool


# Provider client registry — populated by each client module on import
_providers: dict[str, Any] = {}


def register_provider(name: str, client: Any):
    """Register a provider client. Called by each client module."""
    _providers[name] = client
    log.info("provider_registered", provider=name)


async def call(
    route: str,
    messages: list[dict[str, str]],
    max_tokens: int = 1024,
    temperature: float = 0.3,
    json_mode: bool = False,
) -> LLMResponse:
    """
    Call an LLM via the route cascade.
    Tries each provider in order. Falls back on 429, 5xx, timeout, or any exception.
    """
    routes = _get_routes()
    providers = routes.get(route, routes.get("fallback", _ROUTES_FALLBACK["fallback"]))

    last_error = None
    for attempt, provider_model in enumerate(providers, 1):
        if ":" not in provider_model:
            log.warning("invalid_provider_model", entry=provider_model, route=route)
            continue
        provider_name, model = provider_model.split(":", 1)
        provider = _providers.get(provider_name)

        if provider is None:
            log.warning("provider_not_available", provider=provider_name, route=route)
            continue

        try:
            from dex.utils.rate_limiter import acquire
            await acquire(provider_name)

            with Timer() as t:
                result = await provider.chat(
                    model=model,
                    messages=messages,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    json_mode=json_mode,
                )

            response = LLMResponse(
                text=result["text"],
                provider=provider_name,
                model=model,
                input_tokens=result.get("input_tokens", 0),
                output_tokens=result.get("output_tokens", 0),
                latency_ms=t.latency_ms,
                attempt=attempt,
                fallback=attempt > 1,
            )

            log.info("call",
                provider=provider_name, model=model, route=route,
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                latency_ms=t.latency_ms,
                fallback=response.fallback, attempt=attempt,
            )

            # Per-key usage tracking
            asyncio.create_task(_record_key_usage(
                provider_name, response.input_tokens, response.output_tokens
            ))
            # Aggregate service-level tracking (for reports)
            asyncio.create_task(_track_usage(
                provider_name, response.input_tokens, response.output_tokens
            ))

            return response

        except Exception as e:
            last_error = e
            error_type = type(e).__name__
            status = getattr(e, "status_code", getattr(e, "status", None))

            log.warning("call_failed",
                provider=provider_name, model=model, route=route,
                attempt=attempt, error=error_type, status=status,
                message=str(e)[:200],
            )

            # 429 or auth error — invalidate key cache, try next provider
            if status in (429, 401, 403):
                asyncio.create_task(_invalidate_cache_on_error(provider_name))

            if attempt < len(providers):
                await asyncio.sleep(0.5 * attempt)

    log.error("all_providers_failed", route=route, last_error=str(last_error))
    raise RuntimeError(f"All LLM providers failed for route '{route}': {last_error}")


async def _record_key_usage(service: str, input_tokens: int, output_tokens: int):
    """Update per-key counters in credit_vault. Drives vault scoring."""
    try:
        from dex.scraping.vault import record_key_usage
        await record_key_usage(service, input_tokens, output_tokens)
    except Exception as e:
        log.debug("key_usage_failed", service=service, error=str(e))


async def _invalidate_cache_on_error(service: str):
    """Invalidate current key cache on error."""
    try:
        from dex.scraping.vault import rotate_on_error
        await rotate_on_error(service)
    except Exception as e:
        log.debug("cache_invalidation_failed", service=service, error=str(e))


async def _track_usage(service: str, input_tokens: int, output_tokens: int):
    """Aggregate service-level usage for reports. Fire-and-forget."""
    try:
        from dex.scraping.vault import track_usage
        await track_usage(service, requests=1, tokens_in=input_tokens, tokens_out=output_tokens)
    except Exception as e:
        log.debug("usage_track_failed", service=service, error=str(e))
