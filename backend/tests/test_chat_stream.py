"""
Integration tests for the streaming endpoint:
  POST /api/v1/chat/sessions/{id}/stream

Split into two classes:
  - TestStreamPermissions  (no Ollama calls — milliseconds each)
  - TestStreamIntegration  (call live Ollama inside Docker — ~20-40 s each on CPU)

Run: docker compose exec backend pytest tests/test_chat_stream.py -v
"""
import uuid

import pytest
from fastapi.testclient import TestClient

AUTH = "/api/v1/auth"
CHAT = "/api/v1/chat"

# Short prompt used in every integration test so Ollama returns quickly.
_SHORT_PROMPT = "Reply with exactly one word: ok"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def unique_user() -> dict:
    uid = uuid.uuid4().hex[:10]
    return {
        "email": f"stream_{uid}@example.com",
        "username": f"stream_{uid}",
        "password": "TestPass123!",
    }


def auth_header(client: TestClient, user: dict | None = None) -> dict[str, str]:
    if user is None:
        user = unique_user()
    client.post(f"{AUTH}/register", json=user)
    resp = client.post(
        f"{AUTH}/login",
        json={"email": user["email"], "password": user["password"]},
    )
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def create_session(client: TestClient, headers: dict, title: str = "Stream Test") -> dict:
    resp = client.post(f"{CHAT}/sessions", json={"title": title}, headers=headers)
    assert resp.status_code == 201
    return resp.json()


def parse_sse_data(body: str) -> list[str]:
    """Extract data: values from a raw SSE response body. Skips comment lines."""
    values = []
    for line in body.splitlines():
        if line.startswith("data: "):
            values.append(line[len("data: "):])
    return values


def do_stream(
    client: TestClient,
    session_id: str,
    headers: dict,
    message: str = _SHORT_PROMPT,
    use_rag: bool = False,
    document_ids: list[str] | None = None,
) -> tuple[int, list[str]]:
    """POST to the stream endpoint. Returns (status_code, list_of_data_values)."""
    payload: dict = {"message": message, "use_rag": use_rag}
    if document_ids is not None:
        payload["document_ids"] = document_ids
    resp = client.post(
        f"{CHAT}/sessions/{session_id}/stream",
        json=payload,
        headers=headers,
    )
    if resp.status_code != 200:
        return resp.status_code, []
    return resp.status_code, parse_sse_data(resp.text)


def get_messages(client: TestClient, session_id: str, headers: dict) -> list[dict]:
    resp = client.get(f"{CHAT}/sessions/{session_id}/messages", headers=headers)
    assert resp.status_code == 200
    return resp.json()


def get_session(client: TestClient, session_id: str, headers: dict) -> dict:
    sessions = client.get(f"{CHAT}/sessions", headers=headers).json()
    return next(s for s in sessions if s["id"] == session_id)


# ---------------------------------------------------------------------------
# Permission / auth tests  (no Ollama calls)
# ---------------------------------------------------------------------------

class TestStreamPermissions:
    def test_stream_requires_auth(self, client: TestClient) -> None:
        resp = client.post(
            f"{CHAT}/sessions/{uuid.uuid4()}/stream",
            json={"message": "hi", "use_rag": False},
        )
        assert resp.status_code == 401

    def test_stream_nonexistent_session_returns_404(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = client.post(
            f"{CHAT}/sessions/{uuid.uuid4()}/stream",
            json={"message": "hi", "use_rag": False},
            headers=headers,
        )
        assert resp.status_code == 404

    def test_stream_wrong_user_session_returns_404(self, client: TestClient) -> None:
        h1 = auth_header(client)
        h2 = auth_header(client)
        session = create_session(client, h1)
        resp = client.post(
            f"{CHAT}/sessions/{session['id']}/stream",
            json={"message": "hi", "use_rag": False},
            headers=h2,
        )
        assert resp.status_code == 404

    def test_stream_empty_message_returns_422(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers)
        resp = client.post(
            f"{CHAT}/sessions/{session['id']}/stream",
            json={"message": "", "use_rag": False},
            headers=headers,
        )
        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Streaming integration tests  (require live Ollama inside Docker)
# ---------------------------------------------------------------------------

class TestStreamIntegration:
    def test_stream_returns_200(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers)
        status_code, _ = do_stream(client, session["id"], headers)
        assert status_code == 200

    def test_stream_body_is_nonempty(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers)
        _, data_values = do_stream(client, session["id"], headers)
        assert len(data_values) > 0

    def test_stream_ends_with_done(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers)
        _, data_values = do_stream(client, session["id"], headers)
        assert data_values[-1] == "[DONE]"

    def test_stream_yields_content_tokens_before_done(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers)
        _, data_values = do_stream(client, session["id"], headers)
        content_tokens = [v for v in data_values if v != "[DONE]"]
        assert len(content_tokens) > 0
        assert all(isinstance(t, str) and len(t) > 0 for t in content_tokens)

    def test_stream_does_not_contain_error(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers)
        _, data_values = do_stream(client, session["id"], headers)
        assert "[ERROR]" not in data_values

    def test_stream_saves_user_message(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers)
        do_stream(client, session["id"], headers, message="What colour is the sky?")
        msgs = get_messages(client, session["id"], headers)
        user_msgs = [m for m in msgs if m["role"] == "user"]
        assert len(user_msgs) == 1
        assert user_msgs[0]["content"] == "What colour is the sky?"

    def test_stream_saves_assistant_message(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers)
        do_stream(client, session["id"], headers)
        msgs = get_messages(client, session["id"], headers)
        assistant_msgs = [m for m in msgs if m["role"] == "assistant"]
        assert len(assistant_msgs) == 1
        assert len(assistant_msgs[0]["content"]) > 0

    def test_stream_persists_exactly_two_messages_per_turn(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers)
        do_stream(client, session["id"], headers)
        msgs = get_messages(client, session["id"], headers)
        assert len(msgs) == 2

    def test_stream_messages_ordered_user_then_assistant(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers)
        do_stream(client, session["id"], headers)
        msgs = get_messages(client, session["id"], headers)
        assert msgs[0]["role"] == "user"
        assert msgs[1]["role"] == "assistant"

    def test_stream_auto_titles_session_on_first_message(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers, title="New Chat")
        assert session["title"] == "New Chat"
        do_stream(client, session["id"], headers, message="My auto title message here")
        updated = get_session(client, session["id"], headers)
        assert updated["title"] == "My auto title message here"

    def test_stream_second_message_does_not_overwrite_title(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers)
        do_stream(client, session["id"], headers, message="First sets the title")
        do_stream(client, session["id"], headers, message="Second should not change title")
        updated = get_session(client, session["id"], headers)
        assert updated["title"] == "First sets the title"

    def test_stream_history_grows_with_each_turn(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers)
        do_stream(client, session["id"], headers)
        do_stream(client, session["id"], headers)
        msgs = get_messages(client, session["id"], headers)
        assert len(msgs) == 4  # 2 turns × (user + assistant)

    def test_stream_messages_ordered_chronologically(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers)
        do_stream(client, session["id"], headers, message="Turn one")
        do_stream(client, session["id"], headers, message="Turn two")
        msgs = get_messages(client, session["id"], headers)
        roles = [m["role"] for m in msgs]
        assert roles == ["user", "assistant", "user", "assistant"]

    def test_stream_rag_false_succeeds(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers)
        status_code, data_values = do_stream(
            client, session["id"], headers, use_rag=False
        )
        assert status_code == 200
        assert "[DONE]" in data_values

    def test_stream_rag_true_no_documents_falls_back_to_plain_chat(
        self, client: TestClient
    ) -> None:
        """With no uploaded documents, RAG should return empty context and still respond."""
        headers = auth_header(client)
        session = create_session(client, headers)
        status_code, data_values = do_stream(
            client, session["id"], headers, use_rag=True
        )
        assert status_code == 200
        assert "[DONE]" in data_values
        assert "[ERROR]" not in data_values

    def test_stream_rag_true_with_empty_document_ids_succeeds(
        self, client: TestClient
    ) -> None:
        headers = auth_header(client)
        session = create_session(client, headers)
        status_code, data_values = do_stream(
            client, session["id"], headers, use_rag=True, document_ids=[]
        )
        assert status_code == 200
        assert "[DONE]" in data_values

    def test_stream_assembled_tokens_match_saved_content(self, client: TestClient) -> None:
        """The assistant message in DB should equal the concatenation of all streamed tokens."""
        headers = auth_header(client)
        session = create_session(client, headers)
        _, data_values = do_stream(client, session["id"], headers)
        streamed_content = "".join(v for v in data_values if v != "[DONE]")
        msgs = get_messages(client, session["id"], headers)
        saved_content = next(m["content"] for m in msgs if m["role"] == "assistant")
        assert saved_content == streamed_content
