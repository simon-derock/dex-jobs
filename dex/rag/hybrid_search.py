"""
Hybrid search — dense (Jina 1024d) + reranker for final ranking.
"""

from dex.rag.embedder import embed_query
from dex.rag.qdrant_client import search_vectors, JOBS_COLLECTION, RESUME_COLLECTION
from dex.search.jina import rerank
from dex.utils.logger import get_logger, Timer

log = get_logger("rag")


async def search_jobs(
    query: str,
    top_k: int = 20,
    rerank_top: int = 10,
    filters: dict | None = None,
) -> list[dict]:
    """
    Hybrid job search:
    1. Dense vector search via Qdrant (Jina 1024d)
    2. Rerank top results via Jina Reranker
    """
    with Timer() as t:
        # Step 1: embed query
        query_vec = await embed_query(query)
        if not query_vec:
            return []

        # Step 2: dense search
        candidates = search_vectors(
            JOBS_COLLECTION, query_vec, top_k=top_k, filters=filters
        )

        if not candidates:
            return []

        # Step 3: rerank with Jina
        docs = [
            f"{c.get('title', '')} at {c.get('company', '')}. {c.get('description', '')[:300]}"
            for c in candidates
        ]

        try:
            ranked = await rerank(query, docs, top_n=rerank_top)
            # Reorder candidates by rerank score
            reranked = []
            for r in ranked:
                idx = r.get("index", 0)
                if idx < len(candidates):
                    candidates[idx]["rerank_score"] = r.get("relevance_score", 0)
                    reranked.append(candidates[idx])
            candidates = reranked
        except Exception as e:
            log.warning("rerank_failed", error=str(e))
            # Fall back to dense-only results
            candidates = candidates[:rerank_top]

    log.info("hybrid_search",
        query=query[:60], candidates=len(candidates),
        latency_ms=t.latency_ms,
    )
    return candidates


async def search_resume(query: str, top_k: int = 5) -> list[str]:
    """Search resume chunks relevant to a query. Used for cover letter generation."""
    query_vec = await embed_query(query)
    if not query_vec:
        return []

    results = search_vectors(RESUME_COLLECTION, query_vec, top_k=top_k)
    return [r.get("text", "") for r in results if r.get("text")]
