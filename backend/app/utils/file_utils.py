import uuid
from pathlib import Path
from typing import Tuple

import aiofiles
from fastapi import HTTPException, status

from app.config import settings

ALLOWED_DOC_EXTENSIONS: frozenset[str] = frozenset({"pdf", "docx", "txt"})
ALLOWED_AVATAR_EXTENSIONS: frozenset[str] = frozenset({"jpg", "jpeg", "png", "webp"})

_AVATAR_MAX_BYTES = 5 * 1024 * 1024  # 5 MB


def _extension(filename: str) -> str:
    parts = filename.rsplit(".", 1)
    return parts[-1].lower() if len(parts) == 2 else ""


def validate_file(
    filename: str,
    content_type: str,  # kept for signature compatibility; MIME verified via Pillow for avatars
    size_bytes: int,
    file_kind: str = "doc",
) -> str:
    """
    Validate extension and size. Returns the normalised extension.
    Raises HTTP 400 on failure.
    file_kind must be 'doc' or 'avatar'.
    """
    ext = _extension(filename)

    if file_kind == "doc":
        allowed = ALLOWED_DOC_EXTENSIONS
        max_bytes = settings.max_file_size_bytes
    else:
        allowed = ALLOWED_AVATAR_EXTENSIONS
        max_bytes = _AVATAR_MAX_BYTES

    if ext not in allowed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File type not allowed. Accepted: {', '.join(sorted(allowed))}",
        )

    if size_bytes > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File exceeds the {max_bytes // (1024 * 1024)} MB size limit",
        )

    return ext


async def save_file(
    data: bytes,
    user_id: str,
    subdir: str,
    extension: str,
) -> Tuple[str, str]:
    """
    Write bytes to UPLOAD_DIR/{subdir}/{user_id}/{uuid4}.{ext}.
    Returns (storage_path, public_url).
    """
    unique_name = f"{uuid.uuid4()}.{extension}"
    relative_path = f"{subdir}/{user_id}/{unique_name}"
    full_path = Path(settings.UPLOAD_DIR) / relative_path

    full_path.parent.mkdir(parents=True, exist_ok=True)

    async with aiofiles.open(full_path, "wb") as f:
        await f.write(data)

    storage_path = str(full_path)
    public_url = f"{settings.BACKEND_BASE_URL}/uploads/{relative_path}"
    return storage_path, public_url


def delete_file(storage_path: str) -> None:
    """Remove a file from disk. Silently ignores missing files."""
    try:
        Path(storage_path).unlink(missing_ok=True)
    except Exception:
        pass
