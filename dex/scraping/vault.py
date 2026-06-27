"""
Credit Vault — basic API key manager for all providers.

Retrieves and caches the active API key for each configured provider.
Provides fallback to standard single environment variables (e.g., CEREBRAS_API_KEY).
Does not perform multi-account pooling or multi-key rotation.
"""

import os
import time
from datetime import datetime
from dex.storage.supabase_client import get_client
from dex.utils.logger import get_logger

log = get_logger("credits")

# Key cache: service -> {key, fetched_at}
_key_cache: dict[str, dict] = {}

_ENV_PATTERNS = {
    "cerebras":           ["CEREBRAS_API_KEY"],
    "mistral":            ["MISTRAL_API_KEY"],
    "cloudflare_account": ["CLOUDFLARE_ACCOUNT_ID"],
    "cloudflare_token":   ["CLOUDFLARE_API_TOKEN"],
    "cohere":             ["COHERE_API_KEY"],
    "jina":               ["JINA_API_KEY"],
    "serper":             ["SERPER_API_KEY"],
    "tavily":             ["TAVILY_API_KEY"],
}


def _get_cache_ttl() -> int:
    try:
        from dex.storage.config_engine import get_config
        v = get_config("vault:cache_ttl", 60)
        return int(v)
    except Exception:
        return 60


async def get_active_key(service: str) -> str:
    """
    Get the configured active API key for a service.
    Retrieves from credit_vault database if available, otherwise falls back to environment variable.
    """
    now = time.time()
    cached = _key_cache.get(service)
    cache_ttl = _get_cache_ttl()
    if cached and (now - cached["fetched_at"]) < cache_ttl:
        return cached["key"]

    try:
        client = get_client()
        resp = client.table("credit_vault")\
            .select("api_key")\
            .eq("service", service)\
            .eq("is_active", True)\
            .limit(1)\
            .execute()

        if resp.data:
            key_val = resp.data[0]["api_key"]
            _key_cache[service] = {
                "key": key_val,
                "fetched_at": now,
            }
            return key_val
    except Exception as e:
        log.debug("vault_fetch_failed", service=service, error=str(e))
        if service in _key_cache:
            return _key_cache[service]["key"]

    # Env var fallback
    for env_var in _ENV_PATTERNS.get(service, []):
        val = os.environ.get(env_var, "")
        if val:
            _key_cache[service] = {"key": val, "fetched_at": now}
            return val
    return ""


def invalidate_key_cache(service: str | None = None):
    if service:
        _key_cache.pop(service, None)
    else:
        _key_cache.clear()


async def record_key_usage(service: str, tokens_in: int, tokens_out: int, requests: int = 1):
    """Placeholder to maintain interface compatibility."""
    pass


async def rotate_on_error(service: str, cooldown_minutes: int | None = None):
    """Placeholder to maintain interface compatibility. Simply invalidates the cache."""
    invalidate_key_cache(service)
    return await get_active_key(service)


async def reset_daily_counters():
    """Placeholder to maintain interface compatibility."""
    invalidate_key_cache()


async def seed_env_keys():
    """
    Import standard single env vars into vault if not already there.
    Idempotent: checks by (service, label) to avoid duplicates.
    """
    client = get_client()
    seeded = 0

    for service, env_vars in _ENV_PATTERNS.items():
        for env_var in env_vars:
            val = os.environ.get(env_var, "")
            if not val:
                continue
            label = f"env_{env_var.lower()}"

            # Check if already in vault
            existing = client.table("credit_vault")\
                .select("id")\
                .eq("service", service)\
                .eq("label", label)\
                .execute()
            if existing.data:
                continue  # already seeded

            client.table("credit_vault").insert({
                "service": service,
                "api_key": val,
                "label": label,
                "is_active": True,
            }).execute()
            seeded += 1
            log.info("env_key_seeded", service=service, env_var=env_var)

    if seeded:
        log.info("env_seed_complete", seeded=seeded)
        invalidate_key_cache()


async def add_key(service: str, api_key: str, label: str = "",
                  credits: float | None = None,
                  daily_limit_tokens: int | None = None,
                  daily_limit_requests: int | None = None) -> bool:
    """Add a new API key."""
    client = get_client()
    try:
        client.table("credit_vault").insert({
            "service": service,
            "api_key": api_key,
            "label": label,
            "is_active": True,
        }).execute()
        invalidate_key_cache(service)
        log.info("key_added", service=service, label=label)
        return True
    except Exception as e:
        log.error("key_add_failed", service=service, error=str(e))
        return False


async def list_keys(service: str | None = None) -> list[dict]:
    client = get_client()
    q = client.table("credit_vault").select("service, label, is_active")
    if service:
        q = q.eq("service", service)
    resp = q.order("service").execute()
    return resp.data or []


async def track_usage(service: str, requests: int = 1, tokens_in: int = 0,
                      tokens_out: int = 0, credits: float = 0, errors: int = 0):
    """Aggregate usage tracking (service-level, for reports). Fire-and-forget."""
    try:
        client = get_client()
        today = datetime.utcnow().strftime("%Y-%m-%d")
        resp = client.table("usage_tracking")\
            .select("id, requests, tokens_input, tokens_output, errors")\
            .eq("service", service).eq("date", today).execute()
        rows = resp.data or []

        if rows:
            r = rows[0]
            client.table("usage_tracking").update({
                "requests":      (r["requests"]      or 0) + requests,
                "tokens_input":  (r["tokens_input"]  or 0) + tokens_in,
                "tokens_output": (r["tokens_output"] or 0) + tokens_out,
                "errors":        (r.get("errors")    or 0) + errors,
            }).eq("id", r["id"]).execute()
        else:
            client.table("usage_tracking").insert({
                "service": service, "date": today,
                "requests": requests, "tokens_input": tokens_in,
                "tokens_output": tokens_out, "errors": errors,
            }).execute()
    except Exception as e:
        log.debug("track_failed", service=service, error=str(e))


async def get_credits_report(query: str = "") -> str:
    client = get_client()
    keys = (client.table("credit_vault")
            .select("service, label, is_active")
            .execute().data or [])

    lines = ["*API Keys Configuration*\n"]
    for k in keys:
        status = "Active" if k["is_active"] else "Inactive"
        lines.append(f"  {k['service']}/{k.get('label','?')}: {status}")

    if not keys:
        lines.append("  No keys in database — using environment variables.")

    return "\n".join(lines)


async def reset_keys(service: str | None = None) -> int:
    from dex.storage.supabase_client import purge_table
    if service:
        client = get_client()
        resp = client.table("credit_vault").delete().eq("service", service).execute()
        count = len(resp.data) if resp.data else 0
    else:
        count = purge_table("credit_vault", pk="id", pk_is_int=True)
    invalidate_key_cache(service)
    log.info("keys_reset", service=service or "all", deleted=count)
    return count


async def reset_usage() -> int:
    from dex.storage.supabase_client import purge_table
    count = purge_table("usage_tracking", pk="id", pk_is_int=True)
    log.info("usage_reset", deleted=count)
    return count
