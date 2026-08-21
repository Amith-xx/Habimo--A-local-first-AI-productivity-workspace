<div align="center">

# Habimo

**A local-first AI productivity workspace — RAG-grounded chat, document management, and todos.**
**No API keys. No cloud. No data leaving your machine.**

[![Next.js](https://img.shields.io/badge/Next.js-16-000000?logo=next.js&logoColor=white)](https://nextjs.org/)
[![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)](https://react.dev/)
[![TypeScript](https://img.shields.io/badge/TypeScript-5-3178C6?logo=typescript&logoColor=white)](https://www.typescriptlang.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-async-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-15-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![ChromaDB](https://img.shields.io/badge/ChromaDB-vectors-FF6B6B)](https://www.trychroma.com/)
[![Ollama](https://img.shields.io/badge/Ollama-llama3.2-000000?logo=ollama&logoColor=white)](https://ollama.com/)
[![Docker](https://img.shields.io/badge/Docker%20Compose-5%20services-2496ED?logo=docker&logoColor=white)](https://docs.docker.com/compose/)
[![Tests](https://img.shields.io/badge/tests-137%20passing-brightgreen)](#testing)

</div>

---

![Habimo demo — login, document upload, RAG-grounded streaming chat, and todos](docs/demo.gif)

---

## Table of contents

- [What is Habimo?](#what-is-habimo)
- [Features](#features)
- [Architecture](#architecture)
- [How RAG works here](#how-rag-works-here)
- [Authentication design](#authentication-design)
- [Quick start](#quick-start)
- [Project structure](#project-structure)
- [API reference](#api-reference)
- [Configuration](#configuration)
- [Testing](#testing)
- [Troubleshooting](#troubleshooting)
- [Engineering notes](#engineering-notes)

---

## What is Habimo?

Habimo is a full-stack AI productivity app that runs **entirely on your own hardware**. You upload documents, and the assistant answers questions grounded in their contents — with streaming responses, per-user vector isolation, and source citations.

The catch with most "AI chat with your docs" projects is that they're thin wrappers around a paid API. Habimo isn't: inference and embeddings both run locally through [Ollama](https://ollama.com/), vectors live in a self-hosted [ChromaDB](https://www.trychroma.com/), and the whole system — five containers — comes up with a single `docker compose up`.

That constraint drove most of the interesting engineering decisions in this repo: streaming without a managed service, retrieval quality tuning without a framework, and a token strategy that survives a page refresh without ever touching `localStorage`.

---

## Features

| | Feature | Details |
|---|---|---|
| 💬 | **Streaming chat** | Token-by-token responses over SSE. Full session history, Markdown rendering, auto-titled conversations. |
| 📚 | **RAG over your documents** | Upload PDF / DOCX / TXT. Ask questions and get answers grounded in the text, with `[Source: filename]` citations. |
| 🎯 | **Scoped retrieval** | Query across all your documents, or narrow the search to specific ones. |
| ⚡ | **Non-blocking indexing** | Uploads return instantly; extraction → chunking → embedding runs as a background task with live *Pending → Indexed* status. |
| ✅ | **Todos** | Create, edit, complete, and filter by status or priority with due dates. |
| 🔐 | **Production-shaped auth** | JWT access tokens in memory, rotating refresh tokens in HttpOnly cookies, bcrypt-hashed passwords. |
| 👤 | **Profiles** | Display name and avatar upload with real image-content verification. |
| 🔒 | **Per-user isolation** | Each user gets their own ChromaDB collection — no cross-tenant filtering to get wrong. |

---

## Architecture

Five containers on one Docker network. The browser loads the app from the Next.js container but talks to FastAPI **directly** for all data — including the chat stream.

```mermaid
flowchart TB
    Browser["🌐 Browser<br/>Zustand: access token (in-memory)<br/>Cookie: refresh_token (HttpOnly)"]

    subgraph Compose["Docker Compose network"]
        FE["frontend<br/>Next.js App Router · :3000"]
        BE["backend<br/>FastAPI async · :8000"]
        PG[("postgres · :5432<br/>users · refresh_tokens<br/>chat_sessions · chat_messages<br/>documents · todos")]
        CH[("chromadb · :8001<br/>one collection per user<br/>user_ID_docs")]
        OL["ollama · :11434<br/>llama3.2 · chat<br/>nomic-embed-text · embeddings"]
        UP[("uploads volume<br/>docs/USER_ID/<br/>avatars/USER_ID/")]
    end

    Browser -->|"page load"| FE
    Browser -->|"REST · Axios · Bearer token"| BE
    Browser -->|"POST /stream · fetch + ReadableStream"| BE
    Browser -->|"refresh cookie · /api/v1/auth/* only"| BE

    BE -->|"SQLAlchemy async · asyncpg"| PG
    BE -->|"upsert / query vectors"| CH
    BE -->|"chat + embedding HTTP"| OL
    BE -->|"read / write / delete files"| UP
```

### Layers

**Frontend** — Next.js App Router with two route groups: `(auth)` for public pages and `(app)` for protected ones, gated by a layout that restores the session on every hard load. Server state (todos, documents, sessions, messages) comes from SWR hooks. The only global client state is a Zustand auth store. Every REST call flows through one Axios instance with a response interceptor that performs a **queued** silent refresh on `401` — concurrent requests share a single refresh instead of stampeding.

**Backend** — FastAPI, async end to end. Routers stay thin: validate, authorize, delegate. All business logic lives in a service layer (`auth_service`, `chat_service`, `document_service`, `rag_service`), which owns transactions. Every protected route resolves the current user through a single `get_current_user` dependency.

**Data** — PostgreSQL via async SQLAlchemy + `asyncpg`, migrated with Alembic. Six UUID-keyed tables with `ON DELETE CASCADE` from `users` downward, so deleting an account cleans up everything it owns.

---

## How RAG works here

Two distinct paths: **indexing** (once, on upload, in the background) and **retrieval** (on every RAG-enabled message).

```mermaid
sequenceDiagram
    participant U as Browser
    participant BE as FastAPI
    participant PG as PostgreSQL
    participant CH as ChromaDB
    participant OL as Ollama

    U->>BE: POST /chat/sessions/{id}/stream
    BE->>PG: save user message
    BE->>PG: fetch session history

    alt RAG enabled
        BE->>BE: build query from message + last 2 user turns
        BE->>OL: POST /api/embeddings
        OL-->>BE: embedding vector
        BE->>CH: query top-5 (optional document filter)
        CH-->>BE: chunks + cosine distances
        BE->>BE: drop chunks past relevance threshold
    end

    BE->>BE: build system prompt (+ context chunks)
    BE->>OL: POST /api/chat (stream=true)

    loop token stream
        OL-->>BE: token
        BE-->>U: SSE data: token
    end

    OL-->>BE: done
    BE->>PG: save assembled reply
    BE-->>U: SSE data: [DONE]
```

**Indexing pipeline:** extract text (PyMuPDF for PDF, `python-docx` for DOCX, direct read for TXT) → character-based chunking at **1000 chars with 200 overlap** → embed each chunk via `nomic-embed-text` → upsert into the user's collection. No LangChain, no tiktoken — the chunker is ~5 lines of plain Python, which is all this actually needs.

**Three details worth calling out:**

1. **Cosine, not L2.** `nomic-embed-text` returns non-unit-norm vectors, so squared-L2 distances land in the hundreds and any fixed threshold silently discards *everything*. Collections are created with `hnsw:space=cosine` so distances stay bounded in `[0, 2]` and the threshold is actually meaningful.

2. **Follow-ups get context.** "Can you elaborate on that?" embeds terribly on its own — it carries no topical signal. The retrieval query prepends the last two user turns so vague follow-ups still hit the right chunks.

3. **Graceful degradation.** If nothing clears the relevance threshold, retrieval returns empty and the request falls back to plain chat instead of stuffing irrelevant context into the prompt.

---

## Authentication design

A deliberately production-shaped token strategy rather than the usual `localStorage.setItem('token', ...)`.

```
Login  ──▶  access token  (JWT, 30 min)  ──▶  response body ──▶ Zustand (memory only)
       └─▶  refresh token (JWT,  7 days) ──▶  HttpOnly cookie, scoped to /api/v1/auth
                                               stored server-side as SHA-256 hash
```

- **Access tokens never touch disk.** They live in memory, so XSS can't read them out of `localStorage` and they vanish when the tab closes.
- **Refresh tokens are HttpOnly** and path-scoped — JavaScript can't read them, and they're only transmitted to auth endpoints.
- **Refresh tokens are stored hashed.** Only a SHA-256 digest hits the database, so a DB leak alone can't be replayed.
- **Rotation on every refresh.** The old token is revoked and a new one issued, limiting the window on a stolen token.
- **Page refresh recovery.** Memory-only tokens die on reload, so the protected layout immediately calls `/auth/refresh` — the browser attaches the cookie automatically — and restores the session before rendering.
- **Passwords:** bcrypt at cost factor 12, with a SHA-256 pre-hash to stay under bcrypt's 72-byte input cap without truncating long passwords.

---

## Quick start

### Prerequisites

| Requirement | Notes |
|---|---|
| Docker Desktop 4.x+ | with `docker compose` v2 |
| ~8 GB free RAM | Ollama runs `llama3.2` on CPU |
| ~6 GB free disk | container images + model weights |

Ports used: **3000** · **8000** · **8001** · **11434** (Postgres stays internal to the Docker network).

### Run it

```bash
git clone <your-repo-url>
cd habimo

# 1. Create your environment file
cp .env.example .env

# 2. Generate a real signing secret and paste it into SECRET_KEY
python -c "import secrets; print(secrets.token_hex(32))"

# 3. Start everything
docker compose up --build
```

Then open **http://localhost:3000** and register an account.

> **First run takes 5–15 minutes.** Ollama downloads `llama3.2` (~2 GB) and `nomic-embed-text` (~274 MB). Models are cached in a named volume, so every later start is ~30 seconds. Follow along with `docker compose logs ollama -f`.

| Endpoint | URL |
|---|---|
| App | http://localhost:3000 |
| Interactive API docs | http://localhost:8000/docs |
| Health check | http://localhost:8000/health |

### Everyday commands

```bash
docker compose up -d          # start (detached)
docker compose ps             # check service health
docker compose logs -f backend
docker compose down           # stop, keep all data
docker compose down -v        # stop and wipe volumes (DB, uploads, models)
```

### GPU acceleration (optional)

CPU inference gives roughly 3–5 s responses once the model is warm. If you have an NVIDIA GPU, uncomment the `deploy.resources` block under the `ollama` service in `docker-compose.yml` for a large speedup.

---

## Project structure

```
habimo/
├── backend/
│   ├── app/
│   │   ├── main.py               # app factory, CORS, static mounts, routers
│   │   ├── config.py             # pydantic-settings, env-driven
│   │   ├── database.py           # async engine + session factory
│   │   ├── dependencies.py       # get_db, get_current_user
│   │   ├── models/               # SQLAlchemy ORM (6 tables)
│   │   ├── schemas/              # Pydantic request/response contracts
│   │   ├── routers/              # auth · users · todos · documents · chat
│   │   ├── services/             # business logic (incl. rag_service)
│   │   └── utils/                # ollama_client, file_utils
│   ├── alembic/                  # migrations
│   └── tests/                    # 137 tests
├── frontend/
│   └── src/
│       ├── app/
│       │   ├── (auth)/           # login · register
│       │   └── (app)/            # chat · documents · todos · profile
│       ├── components/           # chat/ documents/ todos/ layout/ ui/
│       ├── hooks/                # SWR data hooks
│       ├── lib/                  # api.ts (Axios) · sse.ts (streaming) · auth.ts
│       ├── store/                # Zustand auth store
│       └── types/                # shared TypeScript interfaces
├── ollama/entrypoint.sh          # auto-pulls models if absent
└── docker-compose.yml
```

---

## API reference

All routes are prefixed `/api/v1`. Every endpoint except register/login/refresh requires `Authorization: Bearer <access_token>`.

<details>
<summary><b>Authentication</b></summary>

| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/auth/register` | Create an account |
| `POST` | `/auth/login` | Returns access token; sets refresh cookie |
| `POST` | `/auth/refresh` | Rotates refresh cookie, returns new access token |
| `POST` | `/auth/logout` | Revokes refresh token, clears cookie |

</details>

<details>
<summary><b>Users</b></summary>

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/users/me` | Current user profile |
| `PATCH` | `/users/me` | Update display name / username |
| `POST` | `/users/me/avatar` | Upload avatar (JPG/PNG/WEBP, ≤5 MB) |

</details>

<details>
<summary><b>Chat</b></summary>

| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/chat/sessions` | Create a session |
| `GET` | `/chat/sessions` | List sessions (newest activity first) |
| `PATCH` | `/chat/sessions/{id}` | Rename |
| `DELETE` | `/chat/sessions/{id}` | Delete session and its messages |
| `GET` | `/chat/sessions/{id}/messages` | Full message history |
| `POST` | `/chat/sessions/{id}/stream` | **SSE stream** — accepts `use_rag` and optional `document_ids` |

</details>

<details>
<summary><b>Documents</b></summary>

| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/documents/upload` | Upload PDF/DOCX/TXT (≤20 MB); indexes in background |
| `GET` | `/documents/` | List documents with `is_indexed` status |
| `GET` | `/documents/{id}` | Single document |
| `DELETE` | `/documents/{id}` | Removes vectors → file → DB record |

</details>

<details>
<summary><b>Todos</b></summary>

| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/todos/` | Create |
| `GET` | `/todos/` | List, filterable by `completed` and `priority` |
| `GET` | `/todos/{id}` | Single todo |
| `PATCH` | `/todos/{id}` | Update |
| `PATCH` | `/todos/{id}/complete` | Toggle completion |
| `DELETE` | `/todos/{id}` | Delete |

</details>

---

## Configuration

Everything is environment-driven — see `.env.example` for the complete annotated list.

| Variable | Default | Purpose |
|---|---|---|
| `SECRET_KEY` | — | JWT signing secret. **Must be changed.** |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `30` | Access token lifetime |
| `REFRESH_TOKEN_EXPIRE_DAYS` | `7` | Refresh token lifetime |
| `OLLAMA_CHAT_MODEL` | `llama3.2` | Swap in any Ollama chat model |
| `OLLAMA_EMBED_MODEL` | `nomic-embed-text` | Embedding model |
| `MAX_FILE_SIZE_MB` | `20` | Document upload cap |
| `CORS_ORIGINS` | `http://localhost:3000` | Comma-separated allowed origins |
| `COOKIE_SECURE` / `COOKIE_SAMESITE` | `false` / `lax` | Set to `true` / `none` for cross-domain HTTPS |

---

## Testing

```bash
docker compose exec backend pytest tests/ -v
```

**137 tests** covering authentication (registration, login, token rotation, revocation, expiry, ownership boundaries), todos CRUD with filtering, and document upload/validation/deletion — including the pure retrieval-filtering logic, which is unit-tested independently of ChromaDB.

---

## Troubleshooting

<details>
<summary><b>First chat message after a restart is slow (~20–30 s)</b></summary>

Expected. Ollama loads the model into RAM on first inference. Subsequent messages take 3–5 s on CPU.
</details>

<details>
<summary><b>Document stays "Pending" and never becomes "Indexed"</b></summary>

The embedding model may still be downloading, or extraction found no text (e.g. a scanned image-only PDF — there's no OCR).

```bash
docker compose logs ollama --tail=20
docker compose logs backend --tail=50
```
</details>

<details>
<summary><b>Frontend spins forever</b></summary>

The backend or Ollama is still starting. `docker compose ps` — wait for healthy services.
</details>

<details>
<summary><b>RAG answers ignore my document</b></summary>

Confirm the document shows **Indexed**, that **Use Documents** is toggled on, and — if you've scoped the query — that the right documents are selected.
</details>

<details>
<summary><b>Port already in use</b></summary>

Edit the host-side port mapping in `docker-compose.yml` (e.g. `"3001:3000"`).
</details>

---

## Engineering notes

A few decisions that shaped the codebase:

- **`fetch` + `ReadableStream`, not `EventSource`.** The chat endpoint is `POST` (it carries a message body and RAG options); the browser's `EventSource` API is `GET`-only. The SSE parser is hand-rolled in `lib/sse.ts` and buffers partial lines across chunk boundaries.
- **Per-user ChromaDB collections instead of metadata filtering.** Isolation is structural — `user_{id}_docs` — so there's no `where` clause that can be forgotten and leak another user's documents.
- **Background indexing owns its own DB session.** FastAPI closes the request session before background tasks run, so passing the request session in would fail intermittently under load.
- **Assistant replies are persisted before `[DONE]`.** The frontend revalidates on `[DONE]`; saving first guarantees the refetch sees the completed message rather than racing it.
- **History is windowed, not truncated.** Only the last 20 messages go into the prompt to protect the context window — the full history stays in Postgres and in the UI.

### Known limitations

- No OCR — scanned/image-only PDFs yield no text to index.
- CPU inference is the default; expect 3–5 s responses without a GPU.
- Single-user-per-account by design — no teams, sharing, or multi-tenancy.
- Built to run locally via Docker Compose, not to be deployed to a managed cloud platform.

---

## Running & building on this yourself

Want to clone this and get it working — or extend it? Here's the full path from zero.

### Step 1 — Check you can run it

Habimo runs a local LLM, so the hardware floor is real:

- [ ] **Docker Desktop 4.x+** installed and running (`docker compose version` prints v2.x)
- [ ] **~8 GB free RAM** — `llama3.2` needs roughly 4 GB resident while answering
- [ ] **~6 GB free disk** — container images plus model weights
- [ ] Ports **3000**, **8000**, **8001**, **11434** free

On Windows, make sure Docker Desktop is using the WSL 2 backend and that WSL has enough memory allocated (Settings → Resources).

### Step 2 — Clone and configure

```bash
git clone <your-repo-url>
cd habimo
cp .env.example .env
```

Open `.env` and replace `SECRET_KEY` with a real value:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

That single variable is the only thing you *must* change. Everything else has working defaults for local use.

### Step 3 — First launch

```bash
docker compose up --build
```

Leave it running and watch the logs. On the first run Ollama downloads both models — this is the slow part (5–15 minutes depending on your connection). You'll know it's finished when the `ollama` logs print:

```
All models ready. Keeping container alive...
```

### Step 4 — Verify it actually works

```bash
docker compose ps          # postgres, chromadb, ollama should read "healthy"
curl http://localhost:8000/health    # {"status":"ok"}
```

Then walk the happy path in the browser:

1. Open http://localhost:3000 → you'll be redirected to `/login`
2. Register an account, log in
3. Go to **Documents**, upload a small text-based PDF or TXT, wait for the badge to flip **Pending → Indexed**
4. Go to **Chat**, toggle **Use Documents** on, and ask something only that document could answer
5. Watch the response stream in with a `[Source: ...]` citation

If step 5 works, every layer of the stack — auth, storage, embeddings, vector search, and streaming inference — is functioning.

### Step 5 — Development workflow

The containers run **production builds**, so code changes need a rebuild:

```bash
# after backend changes
docker compose up -d --build backend

# after frontend changes
docker compose up -d --build frontend
```

For faster frontend iteration, run Next.js on the host against the Dockerized backend — you get hot reload, and CORS already permits `localhost:3000`:

```bash
cd frontend
cp .env.local.example .env.local     # NEXT_PUBLIC_API_URL=http://localhost:8000
npm install
npm run dev
```

Useful commands while developing:

```bash
docker compose logs -f backend                       # tail API logs
docker compose exec backend pytest tests/ -v         # run the test suite
docker compose exec postgres psql -U habimo -d habimo   # open a SQL shell
docker compose restart backend                       # restart without rebuilding
```

> Tests are **integration tests** — they need the Postgres container up, so run them via `docker compose exec`, not on your host.

### Step 6 — Database changes

Migrations run automatically on backend startup (`alembic upgrade head` in `start.sh`), so you never apply them by hand. To create one after editing a model:

```bash
docker compose exec backend alembic revision --autogenerate -m "Add tags to todos"
docker compose restart backend    # applies it
```

Always read the generated migration before committing — autogenerate is good, not infallible.

### Step 7 — Adding a feature

The codebase follows one consistent path end to end. To add a new resource, touch these in order:

| # | Layer | File |
|---|---|---|
| 1 | ORM model | `backend/app/models/<thing>.py` |
| 2 | Migration | `alembic revision --autogenerate` |
| 3 | Pydantic schemas | `backend/app/schemas/<thing>.py` |
| 4 | Business logic | `backend/app/services/<thing>_service.py` |
| 5 | Routes | `backend/app/routers/<thing>.py` → register in `main.py` |
| 6 | Tests | `backend/tests/test_<thing>.py` |
| 7 | TS types | `frontend/src/types/index.ts` |
| 8 | Data hook | `frontend/src/hooks/use<Thing>.ts` (SWR) |
| 9 | UI | `frontend/src/components/<thing>/` + a page under `app/(app)/` |

Two conventions worth keeping if you extend it: **routers stay thin** (validate → delegate → return), and **services own their transactions** (commit inside the service, never in a router).

### Ideas for taking it further

- Add OCR (Tesseract) so scanned PDFs become searchable
- Swap the chat model — any Ollama model works via `OLLAMA_CHAT_MODEL`
- Show retrieved chunks in the UI so answers are auditable
- Add hybrid search (BM25 + vectors) for better retrieval on keyword-heavy queries
- Export a chat session to Markdown

---

<div align="center">

**Built with FastAPI, Next.js, PostgreSQL, ChromaDB, and Ollama.**

</div>
