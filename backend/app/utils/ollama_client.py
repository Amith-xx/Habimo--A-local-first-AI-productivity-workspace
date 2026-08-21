"""
Thin async HTTP client for the Ollama API.
All network calls use httpx.AsyncClient so they don't block the event loop.
"""
import json
from typing import AsyncGenerator

import httpx
from fastapi import HTTPException, status

from app.config import settings

_TIMEOUT = httpx.Timeout(connect=10.0, read=300.0, write=30.0, pool=10.0)

# Generation options applied to every chat request.
# num_predict caps response length (~400 tokens ≈ 300 words) for concise output
# and faster responses on CPU.  num_ctx=4096 halves the KV-cache allocation,
# reducing memory bandwidth and improving throughput on CPU inference.
_CHAT_OPTIONS: dict = {
    "temperature": 0.3,
    "num_ctx": 4096,
    "num_predict": 400,
}


async def get_embedding(text: str) -> list[float]:
    """
    Embed `text` using the configured embed model.
    Returns the embedding vector as a list of floats.
    Raises HTTP 503 if Ollama is unreachable.
    """
    url = f"{settings.OLLAMA_BASE_URL}/api/embeddings"
    payload = {"model": settings.OLLAMA_EMBED_MODEL, "prompt": text}

    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            return resp.json()["embedding"]
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Ollama embedding error: {exc.response.status_code}",
        )
    except httpx.RequestError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Ollama service is unreachable",
        )


async def stream_chat(messages: list[dict]) -> AsyncGenerator[str, None]:
    """
    Stream a chat completion from Ollama.
    Yields each content token as a plain string.
    Raises HTTP 503 if Ollama is unreachable.
    """
    url = f"{settings.OLLAMA_BASE_URL}/api/chat"
    payload = {
        "model": settings.OLLAMA_CHAT_MODEL,
        "messages": messages,
        "stream": True,
        "options": _CHAT_OPTIONS,
    }

    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            async with client.stream("POST", url, json=payload) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    try:
                        chunk = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    token = chunk.get("message", {}).get("content", "")
                    if token:
                        yield token
                    if chunk.get("done"):
                        break
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Ollama chat error: {exc.response.status_code}",
        )
    except httpx.RequestError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Ollama service is unreachable",
        )
