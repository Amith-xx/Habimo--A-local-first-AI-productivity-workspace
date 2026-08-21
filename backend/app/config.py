from typing import List
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Database
    DATABASE_URL: str
    POSTGRES_USER: str
    POSTGRES_PASSWORD: str
    POSTGRES_DB: str

    # Auth
    SECRET_KEY: str
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # ChromaDB
    CHROMA_HOST: str = "chromadb"
    CHROMA_PORT: int = 8000  # internal Docker port; host port is 8001

    # Ollama
    OLLAMA_BASE_URL: str = "http://ollama:11434"
    OLLAMA_CHAT_MODEL: str = "llama3.2"
    OLLAMA_EMBED_MODEL: str = "nomic-embed-text"

    # File storage
    UPLOAD_DIR: str = "/uploads"
    MAX_FILE_SIZE_MB: int = 20
    BACKEND_BASE_URL: str = "http://localhost:8000"

    # CORS — comma-separated string in env, exposed as a list via property
    CORS_ORIGINS: str = "http://localhost:3000"

    # Cookie security — must be True + "none" when frontend and backend are on
    # different domains (e.g. Vercel frontend + VPS backend). SameSite=None
    # requires Secure=True (HTTPS). Keep False/"lax" for local HTTP dev.
    COOKIE_SECURE: bool = False
    COOKIE_SAMESITE: str = "lax"

    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=True,
        extra="ignore",
    )

    @property
    def cors_origins_list(self) -> List[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def max_file_size_bytes(self) -> int:
        return self.MAX_FILE_SIZE_MB * 1024 * 1024


settings = Settings()
