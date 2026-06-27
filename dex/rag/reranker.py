"""
Reranker — thin wrapper around Jina reranker for convenience.
"""

from dex.search.jina import rerank as jina_rerank


async def rerank(query: str, documents: list[str], top_n: int = 5) -> list[dict]:
    """Rerank documents by relevance to query via Jina."""
    return await jina_rerank(query, documents, top_n=top_n)
