"""
Resume ingestion — extract text, chunk, embed, store in Qdrant.
Supports PDF, DOCX, TXT.
"""

import io
from dex.rag.embedder import embed_texts
from dex.rag.qdrant_client import upsert_points, RESUME_COLLECTION, get_client as get_qdrant
from dex.utils.logger import get_logger, Timer

log = get_logger("rag")

def _resume_cfg(key: str, default: int) -> int:
    try:
        from dex.storage.config_engine import get_config
        return int(get_config(f"resume:{key}", default))
    except Exception:
        return default


async def ingest_resume(data: bytes, filename: str) -> int:
    """
    Process a resume file:
    1. Extract text
    2. Chunk into overlapping segments
    3. Embed via Jina (1024-dim)
    4. Upsert into Qdrant resume collection
    Returns number of chunks stored.
    """
    with Timer() as t:
        # Extract text
        text = extract_text(data, filename)
        if not text.strip():
            log.warning("empty_resume", filename=filename)
            return 0

        # Clear existing resume chunks (replace, not append)
        _clear_resume_collection()

        # Chunk
        chunks = chunk_text(text, _resume_cfg("chunk_size", 500), _resume_cfg("chunk_overlap", 100))

        # Embed
        vectors = await embed_texts(chunks, task="retrieval.passage")

        if len(vectors) != len(chunks):
            log.error("embed_mismatch", chunks=len(chunks), vectors=len(vectors))
            return 0

        # Upsert to Qdrant
        ids = [f"resume_chunk_{i}" for i in range(len(chunks))]
        payloads = [
            {"text": chunk, "chunk_index": i, "source": filename}
            for i, chunk in enumerate(chunks)
        ]
        upsert_points(RESUME_COLLECTION, ids, vectors, payloads)

    log.info("resume_ingested",
        filename=filename, text_len=len(text),
        chunks=len(chunks), latency_ms=t.latency_ms,
    )
    return len(chunks)


def extract_text(data: bytes, filename: str) -> str:
    """Extract text from PDF, DOCX, or TXT."""
    lower = filename.lower()

    if lower.endswith(".txt"):
        return data.decode("utf-8", errors="replace")

    if lower.endswith(".pdf"):
        return _extract_pdf(data)

    if lower.endswith(".docx"):
        return _extract_docx(data)

    return data.decode("utf-8", errors="replace")


def _extract_pdf(data: bytes) -> str:
    """Extract text from PDF using fpdf2's parser or fallback."""
    try:
        # Try PyPDF2-style extraction via built-in
        import fitz  # PyMuPDF — if available
        doc = fitz.open(stream=data, filetype="pdf")
        text = "\n".join(page.get_text() for page in doc)
        doc.close()
        return text
    except ImportError:
        pass

    # Fallback: use Jina Reader API for PDF extraction
    try:
        import asyncio
        from dex.search.jina import read_url
        # Save temp and read — but we have raw bytes, not a URL
        # For PDFs without PyMuPDF, ask user to install it
        log.warning("pdf_fallback", msg="Install pymupdf for better PDF extraction")
        return data.decode("utf-8", errors="replace")
    except Exception:
        return ""


def _extract_docx(data: bytes) -> str:
    """Extract text from DOCX."""
    try:
        from zipfile import ZipFile
        from xml.etree import ElementTree
        with ZipFile(io.BytesIO(data)) as z:
            xml_content = z.read("word/document.xml")
            tree = ElementTree.fromstring(xml_content)
            ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
            paragraphs = tree.findall(".//w:p", ns)
            texts = []
            for p in paragraphs:
                runs = p.findall(".//w:t", ns)
                texts.append("".join(r.text or "" for r in runs))
            return "\n".join(texts)
    except Exception as e:
        log.warning("docx_extract_failed", error=str(e))
        return ""


def chunk_text(text: str, chunk_size: int = 500, overlap: int = 100) -> list[str]:
    """Split text into overlapping chunks."""
    if chunk_size <= 0:
        chunk_size = 500
    step = max(chunk_size - overlap, 1)  # guard against infinite loop if overlap >= chunk_size
    chunks = []
    start = 0
    while start < len(text):
        chunk = text[start:start + chunk_size].strip()
        if chunk:
            chunks.append(chunk)
        start += step
    return chunks


def _clear_resume_collection():
    """Delete all points in resume collection before re-ingesting."""
    try:
        client = get_qdrant()
        # Delete collection and recreate
        from dex.rag.qdrant_client import init_collections, RESUME_COLLECTION
        from dex.rag.embedder import EMBEDDING_DIM
        from qdrant_client import models
        try:
            client.delete_collection(RESUME_COLLECTION)
        except Exception:
            pass
        client.create_collection(
            collection_name=RESUME_COLLECTION,
            vectors_config=models.VectorParams(
                size=EMBEDDING_DIM,
                distance=models.Distance.COSINE,
            ),
        )
        log.info("resume_collection_cleared")
    except Exception as e:
        log.warning("clear_failed", error=str(e))
