"""
Jina AI — Reader, Search, Embeddings, Reranker.
Keys pulled from vault. 10M tokens shared. 100 RPM, 2 concurrent.
Tracks token usage for pool monitoring.
"""

import asyncio
import httpx
from dex.utils.logger import get_logger, Timer

log = get_logger("search")

_TIMEOUT_DEFAULT = 30.0


def _get_timeout() -> float:
    try:
        from dex.storage.config_engine import get_config
        return float(get_config("http:jina_timeout", _TIMEOUT_DEFAULT))
    except Exception:
        return _TIMEOUT_DEFAULT


# Lazy semaphore — created on first use so config is already loaded
_semaphore: asyncio.Semaphore | None = None


def _get_semaphore() -> asyncio.Semaphore:
    global _semaphore
    if _semaphore is None:
        try:
            from dex.storage.config_engine import get_config
            limit = int(get_config("jina:concurrent_limit", 5))
        except Exception:
            limit = 5
        _semaphore = asyncio.Semaphore(limit)
    return _semaphore


def _jina_model(key: str, default: str) -> str:
    try:
        from dex.storage.config_engine import get_config
        v = get_config(f"jina:{key}", default)
        return v if isinstance(v, str) else default
    except Exception:
        return default


async def _get_key() -> str:
    from dex.scraping.vault import get_active_key
    return await get_active_key("jina")


async def _track(tokens_in: int = 0, tokens_out: int = 0):
    """Track Jina token usage (shared 10M pool)."""
    try:
        from dex.scraping.vault import track_usage
        await track_usage("jina", tokens_in=tokens_in, tokens_out=tokens_out)
    except Exception:
        pass


async def _jina_request(method: str, url: str, **kwargs) -> dict:
    """Jina API request with concurrency limiter and vault key."""
    api_key = await _get_key()
    if not api_key:
        raise RuntimeError("No Jina API key available")

    async with _get_semaphore():
        async with httpx.AsyncClient(timeout=_get_timeout()) as client:
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            if method == "GET":
                resp = await client.get(url, headers=headers, **kwargs)
            else:
                resp = await client.post(url, headers=headers, **kwargs)

            if resp.status_code in (429, 401):
                from dex.scraping.vault import rotate_on_error
                await rotate_on_error("jina")
                raise httpx.HTTPStatusError("jina_rate_limited", request=resp.request, response=resp)

            resp.raise_for_status()
            data = resp.json()

            # Track token usage from response headers if available
            token_count = int(resp.headers.get("x-jina-tokens-used", 0))
            if token_count:
                await _track(tokens_in=token_count)

            return data


async def read_url(url: str) -> str:
    """Fetch and clean a URL via Jina Reader. Returns markdown."""
    with Timer() as t:
        result = await _jina_request("GET", f"https://r.jina.ai/{url}")
    text = result.get("data", {}).get("content", "") if isinstance(result.get("data"), dict) else str(result.get("data", ""))
    await _track(tokens_in=len(text) // 4)
    log.info("jina_read", url=url[:60], chars=len(text), latency_ms=t.latency_ms)
    return text


async def search_web(query: str, max_results: int = 5) -> list[dict]:
    """Web search via Jina Search."""
    with Timer() as t:
        result = await _jina_request("GET", f"https://s.jina.ai/{query}")
    data = result.get("data", [])
    results = []
    if isinstance(data, list):
        for item in data[:max_results]:
            results.append({
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "body": item.get("content", "")[:500],
            })
    log.info("jina_search", query=query[:60], results=len(results), latency_ms=t.latency_ms)
    return results


async def embed(texts: list[str], task: str = "retrieval.passage", dimensions: int = 1024) -> list[list[float]]:
    """Generate embeddings via Jina."""
    model = _jina_model("embed_model", "jina-embeddings-v3")
    with Timer() as t:
        result = await _jina_request("POST", "https://api.jina.ai/v1/embeddings", json={
            "model": model,
            "input": texts,
            "task": task,
            "dimensions": dimensions,
        })
    embeddings = [item["embedding"] for item in result.get("data", [])]
    usage = result.get("usage", {})
    await _track(tokens_in=usage.get("total_tokens", len(texts) * 50))
    log.info("jina_embed", count=len(texts), dim=dimensions, latency_ms=t.latency_ms)
    return embeddings


async def rerank(query: str, documents: list[str], top_n: int = 5) -> list[dict]:
    """Rerank documents by relevance to query."""
    model = _jina_model("rerank_model", "jina-reranker-v2-base-multilingual")
    with Timer() as t:
        result = await _jina_request("POST", "https://api.jina.ai/v1/rerank", json={
            "model": model,
            "query": query,
            "documents": documents,
            "top_n": top_n,
        })
    ranked = result.get("results", [])
    usage = result.get("usage", {})
    await _track(tokens_in=usage.get("total_tokens", len(documents) * 30))
    log.info("jina_rerank", query=query[:60], docs=len(documents), top_n=top_n, latency_ms=t.latency_ms)
    return ranked
