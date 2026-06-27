"""
Config Engine — hot-reloadable configs from Supabase, YAML fallback.

Priority chain:
  1. Supabase `configs` table (agent can edit at runtime, 30s TTL cache)
  2. config.yaml (bootstrap defaults, human-editable before first run)

All configs seed into Supabase on first run. The agent can then update
any value via Telegram and it takes effect within 30 seconds — no restart.
"""

import time
from pathlib import Path
from typing import Any

from dex.utils.logger import get_logger

log = get_logger("config")

CACHE_TTL_SECONDS = 30
_cache: dict[str, tuple[Any, float]] = {}

# YAML bootstrap — loaded once at import, used when Supabase is unavailable
_yaml_data: dict = {}
_yaml_loaded = False
_YAML_PATH = Path(__file__).parent.parent.parent / "config.yaml"


def _load_yaml() -> dict:
    """Load config.yaml once. Returns flat and nested access."""
    global _yaml_data, _yaml_loaded
    if _yaml_loaded:
        return _yaml_data
    _yaml_loaded = True
    try:
        import yaml
        with open(_YAML_PATH) as f:
            _yaml_data = yaml.safe_load(f) or {}
        log.info("yaml_loaded", path=str(_YAML_PATH))
    except Exception as e:
        log.warning("yaml_load_failed", error=str(e))
        _yaml_data = {}
    return _yaml_data


def _yaml_get(key: str) -> Any:
    """
    Resolve a config key from YAML.
    Supports colon-delimited paths like "scoring:threshold" -> yaml["scoring"]["threshold"].
    Also tries the key directly (for top-level keys like "llm_routes").
    """
    data = _load_yaml()
    # Direct top-level key
    if key in data:
        return data[key]
    # Colon-separated path
    parts = key.split(":")
    val = data
    for part in parts:
        if isinstance(val, dict) and part in val:
            val = val[part]
        else:
            return None
    return val if val != data else None


def get_config(key: str, default: Any = None) -> Any:
    """
    Get a config value.
    1. Check in-memory cache (30s TTL)
    2. Try Supabase
    3. Try YAML fallback
    4. Return default
    """
    now = time.time()
    if key in _cache:
        value, fetched_at = _cache[key]
        if now - fetched_at < CACHE_TTL_SECONDS:
            return value

    try:
        from dex.storage.supabase_client import get_client
        client = get_client()
        resp = client.table("configs").select("value").eq("key", key).maybe_single().execute()
        if resp.data:
            value = resp.data["value"]
            # Supabase may return dict/list values as JSON strings — parse them
            if isinstance(value, str):
                try:
                    import json as _j
                    value = _j.loads(value)
                except (ValueError, TypeError):
                    pass
            _cache[key] = (value, now)
            return value
    except Exception as e:
        log.debug("supabase_fetch_failed", key=key, error=str(e))
        if key in _cache:
            return _cache[key][0]

    # YAML fallback
    yaml_val = _yaml_get(key)
    result = yaml_val if yaml_val is not None else default
    _cache[key] = (result, now)
    return result


def set_config(key: str, value: Any, updated_by: str = "admin") -> bool:
    """Set a config value. Upserts into Supabase and updates cache."""
    try:
        from dex.storage.supabase_client import get_client
        client = get_client()
        client.table("configs").upsert({
            "key": key,
            "value": value,
            "updated_by": updated_by,
        }).execute()
        _cache[key] = (value, time.time())
        log.info("updated", key=key, updated_by=updated_by)
        return True
    except Exception as e:
        log.error("update_failed", key=key, error=str(e))
        return False


def delete_config(key: str) -> bool:
    """Delete a config key."""
    try:
        from dex.storage.supabase_client import get_client
        client = get_client()
        client.table("configs").delete().eq("key", key).execute()
        _cache.pop(key, None)
        log.info("deleted", key=key)
        return True
    except Exception as e:
        log.error("delete_failed", key=key, error=str(e))
        return False


def get_all_configs() -> dict[str, Any]:
    """Fetch all configs from Supabase. Used for status/debug."""
    try:
        from dex.storage.supabase_client import get_client
        client = get_client()
        resp = client.table("configs").select("key, value").execute()
        result = {row["key"]: row["value"] for row in resp.data}
        now = time.time()
        for k, v in result.items():
            _cache[k] = (v, now)
        return result
    except Exception as e:
        log.error("fetch_all_failed", error=str(e))
        return {}


def invalidate_cache(key: str | None = None):
    """Invalidate cache for a key, or all keys if None."""
    if key:
        _cache.pop(key, None)
    else:
        _cache.clear()


def _flatten_yaml(data: dict, prefix: str = "") -> dict[str, Any]:
    """
    Flatten nested YAML into colon-delimited keys for Supabase seeding.
    e.g. {"scoring": {"threshold": {"min_score": 70}}}
      -> {"scoring:threshold": {"min_score": 70}}
    Only flattens one level of nesting where values are dicts with non-dict children.
    """
    result = {}
    for k, v in data.items():
        full_key = f"{prefix}:{k}" if prefix else k
        if isinstance(v, dict):
            # Check if this dict's values are all primitives/lists (leaf node)
            has_nested_dict = any(isinstance(vv, dict) for vv in v.values())
            if has_nested_dict:
                result.update(_flatten_yaml(v, full_key))
            else:
                result[full_key] = v
        else:
            result[full_key] = v
    return result


async def seed_defaults():
    """
    Seed config.yaml values into Supabase on first run.
    Only sets keys that don't already exist IN SUPABASE (not YAML fallback).
    """
    yaml_data = _load_yaml()
    flat = _flatten_yaml(yaml_data)

    # Check Supabase directly — get_config() falls back to YAML so it's useless here
    try:
        from dex.storage.supabase_client import get_client
        client = get_client()
        resp = client.table("configs").select("key").execute()
        existing_keys = {row["key"] for row in (resp.data or [])}
    except Exception as e:
        log.warning("seed_fetch_failed", error=str(e))
        existing_keys = set()

    seeded = 0
    for key, value in flat.items():
        if key not in existing_keys:
            set_config(key, value, updated_by="system")
            seeded += 1

    log.info("defaults_seeded", count=seeded, total=len(flat), skipped=len(existing_keys))
