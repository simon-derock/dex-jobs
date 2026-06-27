"""
Qdrant vector store — jobs + resume collections.
1024-dim dense + BM25 sparse hybrid search.
"""

import os
from qdrant_client import QdrantClient, models
from dex.rag.embedder import EMBEDDING_DIM
from dex.utils.logger import get_logger

log = get_logger("rag")

_client: QdrantClient | None = None

JOBS_COLLECTION = "jobs"
RESUME_COLLECTION = "resume"
MEMORY_COLLECTION = "memory"


def get_client() -> QdrantClient:
    global _client
    if _client is None:
        url = os.environ.get("QDRANT_URL", "")
        api_key = os.environ.get("QDRANT_API_KEY", "")
        if url:
            _client = QdrantClient(url=url, api_key=api_key)
        else:
            # Local fallback (for dev)
            _client = QdrantClient(path="./qdrant_data")
        log.info("qdrant_connected", url=url or "local")
    return _client


async def init_collections():
    """Create collections if they don't exist."""
    client = get_client()

    for name in [JOBS_COLLECTION, RESUME_COLLECTION, MEMORY_COLLECTION]:
        try:
            client.get_collection(name)
            log.debug("collection_exists", name=name)
        except Exception:
            client.create_collection(
                collection_name=name,
                vectors_config=models.VectorParams(
                    size=EMBEDDING_DIM,
                    distance=models.Distance.COSINE,
                ),
            )
            log.info("collection_created", name=name, dim=EMBEDDING_DIM)


def _to_uuid(point_id: str) -> str:
    """Convert any string ID to a valid UUID for Qdrant.
    Qdrant requires UUID or unsigned int — hex job IDs must be converted.
    """
    import uuid
    try:
        # Already a valid UUID
        return str(uuid.UUID(point_id))
    except ValueError:
        # Derive a deterministic UUID from the string via uuid5
        return str(uuid.uuid5(uuid.NAMESPACE_OID, point_id))


def point_exists(collection: str, point_id: str) -> bool:
    """Check if a single point exists (for dedup)."""
    client = get_client()
    try:
        result = client.retrieve(collection, [_to_uuid(point_id)])
        return len(result) > 0
    except Exception:
        return False


def points_exist_batch(collection: str, point_ids: list[str]) -> set[str]:
    """
    Batch check which point_ids already exist in Qdrant.
    Returns set of existing point_ids (original strings, not UUIDs).
    Chunks into batches of 500 to avoid Qdrant retrieve limits.
    """
    if not point_ids:
        return set()
    client = get_client()
    _CHUNK = 500
    all_existing: set[str] = set()
    try:
        id_map = {_to_uuid(pid): pid for pid in point_ids}
        uuid_list = list(id_map.keys())
        for i in range(0, len(uuid_list), _CHUNK):
            chunk = uuid_list[i:i + _CHUNK]
            result = client.retrieve(collection, chunk)
            all_existing.update(
                id_map[str(r.id)] for r in result if str(r.id) in id_map
            )
        return all_existing
    except Exception:
        return set()  # fail open — treat all as new


def upsert_points(
    collection: str,
    ids: list[str],
    vectors: list[list[float]],
    payloads: list[dict],
    batch_size: int = 50,
):
    """Upsert vectors with payloads. Chunks into batches to avoid cloud timeouts."""
    client = get_client()
    points = [
        models.PointStruct(id=_to_uuid(pid), vector=vec, payload=pay)
        for pid, vec, pay in zip(ids, vectors, payloads)
    ]
    for i in range(0, len(points), batch_size):
        client.upsert(collection_name=collection, points=points[i:i + batch_size])
    log.info("upserted", collection=collection, count=len(points))


def search_vectors(
    collection: str,
    query_vector: list[float],
    top_k: int = 10,
    filters: dict | None = None,
) -> list[dict]:
    """Search by vector similarity. Returns payloads with scores."""
    client = get_client()

    query_filter = None
    if filters:
        conditions = []
        for key, value in filters.items():
            conditions.append(models.FieldCondition(
                key=key,
                match=models.MatchValue(value=value),
            ))
        query_filter = models.Filter(must=conditions)

    results = client.query_points(
        collection_name=collection,
        query=query_vector,
        limit=top_k,
        query_filter=query_filter,
    )

    return [
        {**hit.payload, "similarity": hit.score}
        for hit in results.points
    ]
