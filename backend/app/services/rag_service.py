"""
RAG pipeline: extract → chunk → embed → upsert ChromaDB → query → delete.
index_document runs as a FastAPI BackgroundTask so it never blocks the upload
response. All exceptions inside it are caught and logged — a crash must not
silently leave is_indexed=True or corrupt the ChromaDB collection.

Distance metric note
--------------------
nomic-embed-text via Ollama produces non-unit-norm vectors, so squared-L2
distances are in the hundreds — the original _RELEVANCE_THRESHOLD of 1.2 was
calibrated for normalised cosine space and filtered out ALL chunks.

New collections are created with hnsw:space=cosine so distances are bounded
[0, 2] regardless of vector magnitude.  For legacy collections that still use
the default L2 metric, we skip threshold filtering entirely (returning all
top-k results) rather than discarding valid context.
"""
import logging
import os
from pathlib import Path

import chromadb

from app.config import settings
from app.services import document_service
from app.utils import ollama_client

logger = logging.getLogger(__name__)

# Relevance threshold applied only to cosine-metric collections.
# ChromaDB cosine distance = 1 - cosine_similarity, range [0, 2].
# nomic-embed-text returns distances of ~0.53-0.57 for clearly relevant chunks,
# so a threshold of 0.5 silently drops everything. 0.7 (≈ similarity 0.3)
# admits all reasonably related content while discarding truly off-topic chunks.
# L2 (legacy) collections use float("inf") so no chunks are dropped.
_COSINE_THRESHOLD: float = 0.7


def _threshold_for(collection_metadata: dict | None) -> float:
    """Return the appropriate distance threshold for a collection."""
    space = (collection_metadata or {}).get("hnsw:space", "l2")
    if space == "cosine":
        return _COSINE_THRESHOLD
    # L2 collections: distances are in the hundreds for non-normalised vectors.
    # Return all top-k chunks rather than silently dropping everything.
    return float("inf")


# ---------------------------------------------------------------------------
# ChromaDB client (one per process; HttpClient is thread-safe)
# ---------------------------------------------------------------------------

def get_chroma_client() -> chromadb.HttpClient:
    return chromadb.HttpClient(host=settings.CHROMA_HOST, port=settings.CHROMA_PORT)


# ---------------------------------------------------------------------------
# Text extraction (sync — called inside async tasks via BackgroundTasks)
# ---------------------------------------------------------------------------

def extract_text(file_path: str, file_type: str) -> str:
    """Extract plain text from a PDF, DOCX, or TXT file."""
    if file_type == "pdf":
        import fitz  # PyMuPDF
        doc = fitz.open(file_path)
        return "\n".join(page.get_text() for page in doc)

    if file_type == "docx":
        from docx import Document
        doc = Document(file_path)
        return "\n".join(p.text for p in doc.paragraphs if p.text)

    # txt
    return Path(file_path).read_text(encoding="utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Chunking (DEC-04: character-based, plain Python)
# ---------------------------------------------------------------------------

def chunk_text(
    text: str,
    chunk_size: int = 1000,
    overlap: int = 200,
) -> list[str]:
    """Sliding-window character chunking. Drops chunks shorter than 50 chars."""
    step = chunk_size - overlap
    chunks = [text[i : i + chunk_size] for i in range(0, len(text), step)]
    return [c for c in chunks if len(c) >= 50]


# ---------------------------------------------------------------------------
# Relevance filtering (pure function — no external dependencies)
# ---------------------------------------------------------------------------

def filter_chunks_by_relevance(
    documents: list[str],
    metadatas: list[dict | None],
    distances: list[float],
    threshold: float = _COSINE_THRESHOLD,
) -> list[str]:
    """
    Keep only chunks whose cosine distance is strictly less than threshold.
    Each passing chunk is prefixed with [Source: filename] for citation.
    Returns an empty list when nothing passes (caller falls back to plain chat).
    """
    result: list[str] = []
    for doc, meta, dist in zip(documents, metadatas, distances):
        if dist < threshold:
            filename = (meta or {}).get("filename", "unknown")
            result.append(f"[Source: {filename}]\n{doc}")
        else:
            logger.debug(
                "Dropping chunk (distance=%.3f >= threshold=%.3f)", dist, threshold
            )
    return result


# ---------------------------------------------------------------------------
# Indexing background task
# ---------------------------------------------------------------------------

async def index_document(
    doc_id: str,
    user_id: str,
    file_path: str,
    file_type: str,
    original_name: str | None = None,
) -> None:
    """
    Full RAG indexing pipeline. Called as a BackgroundTask after upload.

    IMPORTANT: creates its own DB session — FastAPI closes the request session
    before background tasks run, so the request session must NOT be passed in.

    Errors are logged but never re-raised — a failure leaves is_indexed=False
    so the frontend can show an error state via the polling endpoint.
    """
    import uuid as _uuid

    from app.database import AsyncSessionLocal

    try:
        # 1. Extract text
        text = extract_text(file_path, file_type)
        if not text.strip():
            logger.warning("doc %s: no text extracted, skipping indexing", doc_id)
            return

        # 2. Chunk
        chunks = chunk_text(text)
        if not chunks:
            logger.warning("doc %s: no usable chunks after filtering, skipping", doc_id)
            return

        # 3. Embed each chunk
        embeddings: list[list[float]] = []
        for chunk in chunks:
            embedding = await ollama_client.get_embedding(chunk)
            embeddings.append(embedding)

        # 4. Upsert into ChromaDB using cosine distance so thresholds are
        #    meaningful regardless of embedding vector magnitude.
        client = get_chroma_client()
        collection_name = f"user_{user_id}_docs"
        collection = client.get_or_create_collection(
            name=collection_name,
            metadata={"hnsw:space": "cosine"},
        )

        filename = original_name or os.path.basename(file_path)
        ids = [f"{doc_id}_chunk_{i}" for i in range(len(chunks))]
        metadatas = [
            {"document_id": str(doc_id), "filename": filename, "chunk_index": i}
            for i in range(len(chunks))
        ]

        collection.upsert(
            ids=ids,
            embeddings=embeddings,
            documents=chunks,
            metadatas=metadatas,
        )

        # 5. Mark indexed — use a fresh session (request session is already closed)
        async with AsyncSessionLocal() as db:
            await document_service.mark_indexed(db, _uuid.UUID(doc_id))

        logger.info("doc %s: indexed %d chunks into %s", doc_id, len(chunks), collection_name)

    except Exception:
        logger.exception("doc %s: indexing failed", doc_id)


# ---------------------------------------------------------------------------
# Query (called at chat time)
# ---------------------------------------------------------------------------

async def query_documents(
    user_id: str,
    query_text: str,
    n_results: int = 5,
    document_ids: list[str] | None = None,
) -> list[str]:
    """
    Embed the query and return the top-k matching document chunks for this user.

    document_ids — when provided, restricts the search to chunks from those
    specific documents only.  None / empty means search all user documents.

    The distance threshold is determined by the collection's distance metric:
    - cosine collections (new): threshold = 0.5 (cosine similarity ≥ 0.75)
    - L2 collections (legacy): threshold = ∞  (all top-k returned)

    Returns an empty list when the collection doesn't exist, is empty, or no
    chunk passes the threshold. Caller falls back to plain chat in that case.
    Each returned string is prefixed with [Source: filename].
    """
    try:
        client = get_chroma_client()
        collection_name = f"user_{user_id}_docs"

        try:
            collection = client.get_collection(name=collection_name)
        except (ValueError, Exception):
            return []

        count = collection.count()
        if count == 0:
            return []

        threshold = _threshold_for(collection.metadata)
        query_embedding = await ollama_client.get_embedding(query_text)

        # Build optional where filter for specific documents.
        # ChromaDB $in requires at least one element; single-item uses equality.
        where_filter: dict | None = None
        effective_doc_ids = [str(d) for d in document_ids] if document_ids else []
        if len(effective_doc_ids) == 1:
            where_filter = {"document_id": effective_doc_ids[0]}
        elif len(effective_doc_ids) > 1:
            where_filter = {"document_id": {"$in": effective_doc_ids}}

        # When filtering by specific docs we cannot use total count as the cap
        # because it includes chunks from OTHER documents.  ChromaDB returns
        # however many matching chunks exist when n_results exceeds that count.
        safe_n = min(n_results, count) if where_filter is None else n_results

        query_kwargs: dict = {
            "query_embeddings": [query_embedding],
            "n_results": safe_n,
            "include": ["documents", "metadatas", "distances"],
        }
        if where_filter is not None:
            query_kwargs["where"] = where_filter

        try:
            results = collection.query(**query_kwargs)
        except Exception:
            # Guard: filtered set may be empty (e.g. docs deleted mid-session)
            logger.warning(
                "RAG query with where=%s returned no results for user %s",
                where_filter,
                user_id,
            )
            return []

        documents: list[str] = results.get("documents", [[]])[0]
        metadatas: list[dict | None] = results.get("metadatas", [[]])[0]
        distances: list[float] = results.get("distances", [[]])[0]

        if not documents:
            return []

        relevant = filter_chunks_by_relevance(documents, metadatas, distances, threshold)

        logger.info(
            "RAG query user=%s filter_docs=%s metric=%s threshold=%s: %d/%d chunks returned",
            user_id,
            effective_doc_ids or "all",
            (collection.metadata or {}).get("hnsw:space", "l2"),
            threshold,
            len(relevant),
            len(documents),
        )
        return relevant

    except Exception:
        logger.exception("RAG query failed for user %s", user_id)
        return []


# ---------------------------------------------------------------------------
# Cleanup (called on document delete)
# ---------------------------------------------------------------------------

async def delete_document_vectors(doc_id: str, user_id: str) -> None:
    """
    Remove all ChromaDB vectors for a document.
    Silently no-ops if the collection doesn't exist.
    """
    try:
        client = get_chroma_client()
        collection_name = f"user_{user_id}_docs"

        try:
            collection = client.get_collection(name=collection_name)
        except (ValueError, Exception):
            return

        collection.delete(where={"document_id": str(doc_id)})
        logger.info("doc %s: vectors deleted from %s", doc_id, collection_name)

    except Exception:
        logger.exception("Failed to delete vectors for doc %s", doc_id)
