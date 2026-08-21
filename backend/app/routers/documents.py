import uuid
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import get_current_user, get_db
from app.models.user import User
from app.schemas.document import DocumentResponse
from app.services import document_service, rag_service
from app.utils import file_utils

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])


# ---------------------------------------------------------------------------
# POST /api/v1/documents/upload
# ---------------------------------------------------------------------------

@router.post("/upload", response_model=DocumentResponse, status_code=status.HTTP_201_CREATED)
async def upload_document(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DocumentResponse:
    content = await file.read()

    ext = file_utils.validate_file(
        filename=file.filename or "",
        content_type=file.content_type or "",
        size_bytes=len(content),
        file_kind="doc",
    )

    storage_path, _ = await file_utils.save_file(
        data=content,
        user_id=str(current_user.id),
        subdir="docs",
        extension=ext,
    )

    try:
        doc = await document_service.create_record(
            db=db,
            user_id=current_user.id,
            filename=Path(storage_path).name,          # uuid-based storage name
            original_name=file.filename or Path(storage_path).name,
            file_type=ext,
            file_size=len(content),
            storage_path=storage_path,
            chroma_collection=f"user_{current_user.id}_docs",
        )
    except HTTPException:
        # HTTPException carries a meaningful status/detail — clean up and re-raise
        file_utils.delete_file(storage_path)
        raise
    except Exception:
        # Unexpected DB/IO error — clean up disk write and return 500
        file_utils.delete_file(storage_path)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to save document record",
        )

    # Trigger background indexing (non-blocking; is_indexed stays False until done).
    # rag_service.index_document creates its own DB session — never pass the
    # request session, which is closed before background tasks execute.
    background_tasks.add_task(
        rag_service.index_document,
        doc_id=str(doc.id),
        user_id=str(current_user.id),
        file_path=doc.storage_path,
        file_type=doc.file_type,
        original_name=doc.original_name,
    )

    return DocumentResponse.model_validate(doc)


# ---------------------------------------------------------------------------
# GET /api/v1/documents
# ---------------------------------------------------------------------------

@router.get("/", response_model=list[DocumentResponse])
async def list_documents(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[DocumentResponse]:
    docs = await document_service.list_documents(db, current_user.id)
    return [DocumentResponse.model_validate(d) for d in docs]


# ---------------------------------------------------------------------------
# GET /api/v1/documents/{doc_id}
# ---------------------------------------------------------------------------

@router.get("/{doc_id}", response_model=DocumentResponse)
async def get_document(
    doc_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DocumentResponse:
    doc = await document_service.get(db, doc_id, current_user.id)
    return DocumentResponse.model_validate(doc)


# ---------------------------------------------------------------------------
# DELETE /api/v1/documents/{doc_id}
# ---------------------------------------------------------------------------

@router.delete("/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    doc_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    # Delete ChromaDB vectors first (best-effort; errors are logged, not raised)
    await rag_service.delete_document_vectors(str(doc_id), str(current_user.id))
    # Delete DB record (returns doc so we can clean up disk)
    doc = await document_service.delete(db, doc_id, current_user.id)
    file_utils.delete_file(doc.storage_path)
