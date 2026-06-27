"""
Preemptive rate limiter — throttle BEFORE hitting provider 429s.

Limits loaded from config (Supabase -> YAML -> hardcoded fallback).
Agent can update limits at runtime: "set rate_limits to {cerebras: 60, ...}"
"""

import asyncio
import time
from collections import defaultdict
from dex.utils.logger import get_logger

log = get_logger("llm")

# Hardcoded fallback only — real values come from config.yaml / Supabase
_LIMITS_FALLBACK = {
    "cerebras": 30,
    "mistral": 60,
    "cloudflare": 300,
    "cohere": 20,
    "jina": 500,
    "serper": 100,
    "tavily": 100,
    "apify": 10,
}

# Sliding window: provider -> list of timestamps
_windows: dict[str, list[float]] = defaultdict(list)
_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


def _get_rpm(provider: str) -> int:
    """Get RPM limit for a provider from config, falling back to hardcoded."""
    try:
        from dex.storage.config_engine import get_config
        limits = get_config("rate_limits", {})
        if isinstance(limits, dict) and provider in limits:
            return int(limits[provider])
    except Exception:
        pass
    return _LIMITS_FALLBACK.get(provider, 60)


async def acquire(provider: str):
    """
    Wait until we can make a request to this provider.
    Preemptive — prevents 429s rather than reacting to them.
    """
    rpm = _get_rpm(provider)
    window_secs = 60.0

    async with _locks[provider]:
        now = time.monotonic()
        _windows[provider] = [t for t in _windows[provider] if now - t < window_secs]

        if len(_windows[provider]) >= rpm:
            oldest = _windows[provider][0]
            wait = window_secs - (now - oldest) + 0.1
            if wait > 0:
                log.debug("rate_limit_wait", provider=provider, wait_ms=int(wait * 1000))
                await asyncio.sleep(wait)

        _windows[provider].append(time.monotonic())


def get_usage_pct(provider: str) -> float:
    """Current window usage as percentage. For health checks."""
    rpm = _get_rpm(provider)
    now = time.monotonic()
    recent = [t for t in _windows.get(provider, []) if now - t < 60.0]
    return (len(recent) / rpm) * 100 if rpm > 0 else 0
