import io

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from PIL import Image
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.dependencies import get_current_user, get_db
from app.models.user import User
from app.schemas.user import UpdateUserRequest, UserResponse
from app.utils import file_utils

router = APIRouter(prefix="/api/v1/users", tags=["users"])


# ---------------------------------------------------------------------------
# GET /api/v1/users/me
# ---------------------------------------------------------------------------

@router.get("/me", response_model=UserResponse)
async def get_me(current_user: User = Depends(get_current_user)) -> UserResponse:
    return UserResponse.model_validate(current_user)


# ---------------------------------------------------------------------------
# PATCH /api/v1/users/me
# ---------------------------------------------------------------------------

@router.patch("/me", response_model=UserResponse)
async def update_me(
    data: UpdateUserRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    # full_name is nullable — use model_fields_set so the user can explicitly
    # clear it by sending {"full_name": null}. username is NOT NULL in the DB,
    # so we keep the is-not-None guard to avoid a constraint violation.
    if "full_name" in data.model_fields_set:
        current_user.full_name = data.full_name
    if data.username is not None:
        current_user.username = data.username

    try:
        await db.commit()
        await db.refresh(current_user)
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username is already taken",
        )
    return UserResponse.model_validate(current_user)


# ---------------------------------------------------------------------------
# POST /api/v1/users/me/avatar
# ---------------------------------------------------------------------------

@router.post("/me/avatar", response_model=UserResponse)
async def upload_avatar(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserResponse:
    content = await file.read()

    ext = file_utils.validate_file(
        filename=file.filename or "",
        content_type=file.content_type or "",
        size_bytes=len(content),
        file_kind="avatar",
    )

    # Verify actual image content with Pillow (per CLAUDE.md)
    try:
        img = Image.open(io.BytesIO(content))
        img.verify()
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File does not appear to be a valid image",
        )

    # Delete old avatar from disk if we can derive its storage path
    if current_user.avatar_url:
        prefix = f"{settings.BACKEND_BASE_URL}/uploads/"
        if current_user.avatar_url.startswith(prefix):
            old_relative = current_user.avatar_url[len(prefix):]
            old_storage_path = f"{settings.UPLOAD_DIR}/{old_relative}"
            file_utils.delete_file(old_storage_path)

    _, public_url = await file_utils.save_file(
        data=content,
        user_id=str(current_user.id),
        subdir="avatars",
        extension=ext,
    )

    current_user.avatar_url = public_url
    await db.commit()
    await db.refresh(current_user)
    return UserResponse.model_validate(current_user)
