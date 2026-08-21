import logging
import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from app.dependencies import get_current_user, get_db
from app.models.chat import ChatMessage
from app.models.user import User
from app.schemas.chat import (
    MessageResponse,
    SessionCreate,
    SessionResponse,
    SessionUpdate,
    StreamRequest,
)
from app.services import chat_service, rag_service
from app.utils import ollama_client

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/chat", tags=["chat"])

# Maximum number of messages sent to the model per request.
# Older messages are still stored in the database — only the prompt payload
# is capped. 20 messages = 10 full conversation turns, which fits comfortably
# within the 8 192-token context window alongside the system prompt and RAG chunks.
_HISTORY_WINDOW: int = 20


# ---------------------------------------------------------------------------
# Pure helpers (module-level so they can be unit-tested independently)
# ---------------------------------------------------------------------------

def _build_rag_query(current_message: str, prior_user_messages: list[str]) -> str:
    """
    Build a richer retrieval query by prepending the last two prior user
    messages to the current message.

    Follow-up questions like "Can you elaborate on that?" embed poorly on their
    own because they carry no topical content.  Including recent context gives
    the embedding model enough signal to retrieve relevant chunks even for
    vague follow-ups.

    prior_user_messages should be all user-role messages from history BEFORE
    the current message (i.e. history[:-1] filtered to role == "user").
    """
    # Take at most the last 2 prior user messages for context
    context_parts = prior_user_messages[-2:]
    if context_parts:
        return " ".join(context_parts + [current_message])
    return current_message


def _build_system_prompt(context_chunks: list[str]) -> str:
    """
    Return the system prompt for the current turn.

    When context_chunks is non-empty (RAG mode): inject the chunks and instruct
    the model to cite sources.  When empty (plain chat or threshold not met):
    return a clear persona prompt with formatting guidance.
    """
    if context_chunks:
        context_text = "\n\n".join(context_chunks)
        return (
            "You are Habimo, a concise AI assistant. "
            "Keep every response short and focused: 2-3 sentences for simple questions, "
            "a brief paragraph or short bullet list for complex ones. "
            "Never pad or repeat yourself. Use Markdown only when it genuinely helps "
            "(bullet list for steps, code block for code, bold for key terms). "
            "Avoid large headers unless the answer has multiple distinct sections.\n\n"
            "The following excerpts have been retrieved from the user's documents. "
            "Use them to answer the question. "
            "Cite the source filename when quoting directly.\n\n"
            f"Context:\n{context_text}\n\n"
            "If the context does not contain the answer, say so briefly and answer from general knowledge."
        )

    return (
        "You are Habimo, a concise AI assistant. "
        "Keep every response short and focused: 2-3 sentences for simple questions, "
        "a brief paragraph or short bullet list for complex ones. "
        "Never pad or repeat yourself. Use Markdown only when it genuinely helps "
        "(bullet list for steps, code block for code, bold for key terms). "
        "Avoid large headers unless the answer has multiple distinct sections. "
        "If unsure, say so rather than guessing."
    )


# ---------------------------------------------------------------------------
# Session CRUD
# ---------------------------------------------------------------------------

@router.post("/sessions", response_model=SessionResponse, status_code=status.HTTP_201_CREATED)
async def create_session(
    data: SessionCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> SessionResponse:
    session = await chat_service.create_session(db, current_user.id, data.title)
    return SessionResponse.model_validate(session)


@router.get("/sessions", response_model=list[SessionResponse])
async def list_sessions(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[SessionResponse]:
    sessions = await chat_service.list_sessions(db, current_user.id)
    return [SessionResponse.model_validate(s) for s in sessions]


@router.patch("/sessions/{session_id}", response_model=SessionResponse)
async def rename_session(
    session_id: uuid.UUID,
    data: SessionUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> SessionResponse:
    session = await chat_service.update_session(db, session_id, current_user.id, data.title)
    return SessionResponse.model_validate(session)


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_session(
    session_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> None:
    await chat_service.delete_session(db, session_id, current_user.id)


@router.get("/sessions/{session_id}/messages", response_model=list[MessageResponse])
async def get_messages(
    session_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[MessageResponse]:
    # Verify session ownership before returning messages
    await chat_service.get_session(db, session_id, current_user.id)
    messages = await chat_service.get_messages(db, session_id)
    return [MessageResponse.model_validate(m) for m in messages]


# ---------------------------------------------------------------------------
# Streaming endpoint
# ---------------------------------------------------------------------------

@router.post("/sessions/{session_id}/stream")
async def stream_message(
    session_id: uuid.UUID,
    request: StreamRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> EventSourceResponse:
    # Verify session ownership before opening the stream — after this point
    # we cannot return HTTP error codes, so all validation must happen here.
    await chat_service.get_session(db, session_id, current_user.id)

    async def generator():
        # 1. Persist the user message (auto-titles session on first message)
        await chat_service.save_message(db, session_id, "user", request.message)

        # 2. Fetch full conversation history — needed both for the retrieval
        #    query and for the windowed prompt.  history now includes the
        #    just-saved user message as its last entry.
        history: list[ChatMessage] = await chat_service.get_messages(db, session_id)

        # 3. Build a richer retrieval query using recent user messages as context.
        #    history[:-1] excludes the current user message (already captured in
        #    request.message); we filter to role=="user" to get prior user turns.
        prior_user_messages = [m.content for m in history[:-1] if m.role == "user"]
        rag_query = _build_rag_query(request.message, prior_user_messages)

        # 4. Optional RAG context retrieval — uses enriched query.
        #    document_ids restricts search to specific docs; None means all docs.
        #    Returns [] if no chunks pass the relevance threshold, which causes
        #    _build_system_prompt to fall back to plain chat mode automatically.
        context_chunks: list[str] = []
        if request.use_rag:
            context_chunks = await rag_service.query_documents(
                str(current_user.id),
                rag_query,
                document_ids=request.document_ids or None,
            )

        # 5. Apply history window — keep only the most recent N messages so we
        #    never overflow the model's context window.  Full history is still
        #    stored in the database and visible in the UI.
        windowed_history = history[-_HISTORY_WINDOW:]

        # 6. Build the Ollama message list
        system_content = _build_system_prompt(context_chunks)
        ollama_messages: list[dict] = [{"role": "system", "content": system_content}]
        for msg in windowed_history:
            ollama_messages.append({"role": msg.role, "content": msg.content})

        # 7. Stream tokens from Ollama
        assembled: list[str] = []
        try:
            async for token in ollama_client.stream_chat(ollama_messages):
                assembled.append(token)
                yield {"data": token}
        except Exception:
            logger.exception("Ollama streaming error for session %s", session_id)
            yield {"data": "[ERROR]"}
            return

        # 8. Persist the assembled assistant response BEFORE signalling done.
        #    The frontend calls mutate() on [DONE]; saving first ensures the
        #    message is already in the DB when that refetch hits the API.
        if assembled:
            await chat_service.save_message(
                db, session_id, "assistant", "".join(assembled)
            )

        # 9. Signal completion
        yield {"data": "[DONE]"}

    return EventSourceResponse(generator())
