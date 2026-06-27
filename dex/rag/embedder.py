"""
Jina embedding pipeline — 1024-dim dense vectors.
"""

from dex.search.jina import embed
from dex.utils.logger import get_logger

log = get_logger("rag")

# Read from config if available; fall back to 1024 (Jina v3 default)
try:
    from dex.storage.config_engine import get_config as _cfg
    EMBEDDING_DIM: int = _cfg("qdrant:embedding_dim", 1024)
except Exception:
    EMBEDDING_DIM = 1024


async def embed_texts(texts: list[str], task: str = "retrieval.passage") -> list[list[float]]:
    """Embed texts via Jina. 1024-dim. Batches automatically."""
    if not texts:
        return []

    try:
        from dex.storage.config_engine import get_config
        batch_size = get_config("jina:embed_batch_size", 50)
    except Exception:
        batch_size = 50
    all_embeddings = []

    for i in range(0, len(texts), batch_size):
        batch = texts[i:i + batch_size]
        embeddings = await embed(batch, task=task, dimensions=EMBEDDING_DIM)
        all_embeddings.extend(embeddings)

    log.info("embedded", count=len(texts), dim=EMBEDDING_DIM)
    return all_embeddings


async def embed_query(query: str) -> list[float]:
    """Embed a single query for search."""
    embeddings = await embed([query], task="retrieval.query", dimensions=EMBEDDING_DIM)
    return embeddings[0] if embeddings else []
