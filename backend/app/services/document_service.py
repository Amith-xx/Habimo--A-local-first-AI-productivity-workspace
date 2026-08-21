import uuid

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.document import Document


async def create_record(
    db: AsyncSession,
    user_id: uuid.UUID,
    filename: str,
    original_name: str,
    file_type: str,
    file_size: int,
    storage_path: str,
    chroma_collection: str,
) -> Document:
    doc = Document(
        user_id=user_id,
        filename=filename,
        original_name=original_name,
        file_type=file_type,
        file_size=file_size,
        storage_path=storage_path,
        chroma_collection=chroma_collection,
    )
    db.add(doc)
    await db.commit()
    await db.refresh(doc)
    return doc


async def list_documents(db: AsyncSession, user_id: uuid.UUID) -> list[Document]:
    result = await db.execute(
        select(Document)
        .where(Document.user_id == user_id)
        .order_by(Document.created_at.desc())
    )
    return list(result.scalars().all())


async def get(
    db: AsyncSession,
    doc_id: uuid.UUID,
    user_id: uuid.UUID,
) -> Document:
    result = await db.execute(
        select(Document).where(Document.id == doc_id, Document.user_id == user_id)
    )
    doc = result.scalar_one_or_none()
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    return doc


async def mark_indexed(db: AsyncSession, doc_id: uuid.UUID) -> None:
    """Set is_indexed=True. Called by the RAG background task (Phase 7)."""
    result = await db.execute(select(Document).where(Document.id == doc_id))
    doc = result.scalar_one_or_none()
    if doc:
        doc.is_indexed = True
        await db.commit()


async def delete(
    db: AsyncSession,
    doc_id: uuid.UUID,
    user_id: uuid.UUID,
) -> Document:
    """
    Delete the DB record and return it so the caller can clean up disk/ChromaDB.
    expire_on_commit=False (set in database.py) keeps attributes accessible
    after the commit so storage_path is still readable by the router.
    """
    doc = await get(db, doc_id, user_id)
    await db.delete(doc)
    await db.commit()
    return doc
