from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.routers import auth, chat, documents, todos, users


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Ensure upload subdirectories exist at startup (idempotent).
    # start.sh also creates them, but this handles cases where the app
    # is run without the startup script (e.g. local dev outside Docker).
    Path(settings.UPLOAD_DIR).mkdir(parents=True, exist_ok=True)
    Path(f"{settings.UPLOAD_DIR}/docs").mkdir(parents=True, exist_ok=True)
    Path(f"{settings.UPLOAD_DIR}/avatars").mkdir(parents=True, exist_ok=True)
    yield


app = FastAPI(
    title="Habimo API",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Serve uploaded files (avatars, documents) as static assets.
# The /uploads directory is created by start.sh before uvicorn starts.
app.mount("/uploads", StaticFiles(directory=settings.UPLOAD_DIR), name="uploads")

# Routers
app.include_router(auth.router)
app.include_router(users.router)
app.include_router(todos.router)
app.include_router(documents.router)
app.include_router(chat.router)


@app.get("/", include_in_schema=False)
async def root() -> RedirectResponse:
    return RedirectResponse(url="/docs")


@app.get("/health", tags=["health"])
async def health() -> dict:
    return {"status": "ok"}
