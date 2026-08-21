import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, computed_field


class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    filename: str
    original_name: str
    file_type: str
    file_size: int
    storage_path: str
    is_indexed: bool
    chroma_collection: str | None
    created_at: datetime

    @computed_field
    @property
    def file_url(self) -> str:
        """Derive the public URL from storage_path at serialisation time."""
        from app.config import settings

        relative = self.storage_path.removeprefix(settings.UPLOAD_DIR).lstrip("/")
        return f"{settings.BACKEND_BASE_URL}/uploads/{relative}"
