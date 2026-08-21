"""
Integration tests for chat session endpoints (CRUD only).

The streaming endpoint is NOT tested here — it requires a running Ollama
container.  All other endpoints only need PostgreSQL.

Run: docker compose exec backend pytest tests/ -v
"""
import uuid

import pytest
from fastapi.testclient import TestClient

AUTH = "/api/v1/auth"
CHAT = "/api/v1/chat"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def unique_user() -> dict:
    uid = uuid.uuid4().hex[:10]
    return {
        "email": f"chat_{uid}@example.com",
        "username": f"chat_{uid}",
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


def create_session(
    client: TestClient,
    headers: dict,
    title: str = "Test Session",
) -> dict:
    resp = client.post(f"{CHAT}/sessions", json={"title": title}, headers=headers)
    assert resp.status_code == 201
    return resp.json()


# ---------------------------------------------------------------------------
# Create session
# ---------------------------------------------------------------------------

class TestCreateSession:
    def test_create_returns_201_with_body(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = client.post(
            f"{CHAT}/sessions",
            json={"title": "My First Chat"},
            headers=headers,
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["title"] == "My First Chat"
        assert "id" in body
        assert "created_at" in body
        assert "updated_at" in body

    def test_create_requires_auth(self, client: TestClient) -> None:
        resp = client.post(f"{CHAT}/sessions", json={"title": "No Auth"})
        assert resp.status_code == 401

    def test_create_multiple_sessions(self, client: TestClient) -> None:
        headers = auth_header(client)
        s1 = create_session(client, headers, "Session A")
        s2 = create_session(client, headers, "Session B")
        assert s1["id"] != s2["id"]


# ---------------------------------------------------------------------------
# List sessions
# ---------------------------------------------------------------------------

class TestListSessions:
    def test_list_returns_created_sessions(self, client: TestClient) -> None:
        headers = auth_header(client)
        create_session(client, headers, "Alpha")
        create_session(client, headers, "Beta")
        resp = client.get(f"{CHAT}/sessions", headers=headers)
        assert resp.status_code == 200
        titles = [s["title"] for s in resp.json()]
        assert "Alpha" in titles
        assert "Beta" in titles

    def test_list_empty_for_new_user(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = client.get(f"{CHAT}/sessions", headers=headers)
        assert resp.status_code == 200
        assert resp.json() == []

    def test_list_isolated_between_users(self, client: TestClient) -> None:
        h1 = auth_header(client)
        h2 = auth_header(client)
        create_session(client, h1, "User1 Private Session")
        resp = client.get(f"{CHAT}/sessions", headers=h2)
        assert resp.status_code == 200
        assert resp.json() == []

    def test_list_requires_auth(self, client: TestClient) -> None:
        resp = client.get(f"{CHAT}/sessions")
        assert resp.status_code == 401

    def test_list_ordered_by_updated_at_desc(self, client: TestClient) -> None:
        headers = auth_header(client)
        s1 = create_session(client, headers, "Older")
        s2 = create_session(client, headers, "Newer")
        resp = client.get(f"{CHAT}/sessions", headers=headers)
        assert resp.status_code == 200
        ids = [s["id"] for s in resp.json()]
        # Newer session should appear first (desc order)
        assert ids.index(s2["id"]) < ids.index(s1["id"])


# ---------------------------------------------------------------------------
# Rename session
# ---------------------------------------------------------------------------

class TestRenameSession:
    def test_rename_returns_200_and_updated_title(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers, "Old Title")
        resp = client.patch(
            f"{CHAT}/sessions/{session['id']}",
            json={"title": "New Title"},
            headers=headers,
        )
        assert resp.status_code == 200
        assert resp.json()["title"] == "New Title"

    def test_rename_wrong_user_returns_404(self, client: TestClient) -> None:
        h1 = auth_header(client)
        h2 = auth_header(client)
        session = create_session(client, h1, "User1 Session")
        resp = client.patch(
            f"{CHAT}/sessions/{session['id']}",
            json={"title": "Hijacked"},
            headers=h2,
        )
        assert resp.status_code == 404

    def test_rename_nonexistent_returns_404(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = client.patch(
            f"{CHAT}/sessions/{uuid.uuid4()}",
            json={"title": "Ghost"},
            headers=headers,
        )
        assert resp.status_code == 404

    def test_rename_requires_auth(self, client: TestClient) -> None:
        resp = client.patch(
            f"{CHAT}/sessions/{uuid.uuid4()}",
            json={"title": "x"},
        )
        assert resp.status_code == 401

    def test_rename_preserves_id(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers, "Original")
        resp = client.patch(
            f"{CHAT}/sessions/{session['id']}",
            json={"title": "Renamed"},
            headers=headers,
        )
        assert resp.json()["id"] == session["id"]


# ---------------------------------------------------------------------------
# Delete session
# ---------------------------------------------------------------------------

class TestDeleteSession:
    def test_delete_returns_204(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers)
        resp = client.delete(f"{CHAT}/sessions/{session['id']}", headers=headers)
        assert resp.status_code == 204

    def test_deleted_session_absent_from_list(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers, "To Delete")
        client.delete(f"{CHAT}/sessions/{session['id']}", headers=headers)
        resp = client.get(f"{CHAT}/sessions", headers=headers)
        ids = [s["id"] for s in resp.json()]
        assert session["id"] not in ids

    def test_delete_wrong_user_returns_404(self, client: TestClient) -> None:
        h1 = auth_header(client)
        h2 = auth_header(client)
        session = create_session(client, h1, "User1 Session")
        resp = client.delete(f"{CHAT}/sessions/{session['id']}", headers=h2)
        assert resp.status_code == 404
        # Original user's session should still exist
        assert any(
            s["id"] == session["id"]
            for s in client.get(f"{CHAT}/sessions", headers=h1).json()
        )

    def test_delete_nonexistent_returns_404(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = client.delete(f"{CHAT}/sessions/{uuid.uuid4()}", headers=headers)
        assert resp.status_code == 404

    def test_delete_requires_auth(self, client: TestClient) -> None:
        resp = client.delete(f"{CHAT}/sessions/{uuid.uuid4()}")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Get messages
# ---------------------------------------------------------------------------

class TestGetMessages:
    def test_new_session_has_empty_message_list(self, client: TestClient) -> None:
        headers = auth_header(client)
        session = create_session(client, headers)
        resp = client.get(
            f"{CHAT}/sessions/{session['id']}/messages",
            headers=headers,
        )
        assert resp.status_code == 200
        assert resp.json() == []

    def test_get_messages_wrong_user_returns_404(self, client: TestClient) -> None:
        h1 = auth_header(client)
        h2 = auth_header(client)
        session = create_session(client, h1)
        resp = client.get(
            f"{CHAT}/sessions/{session['id']}/messages",
            headers=h2,
        )
        assert resp.status_code == 404

    def test_get_messages_nonexistent_session_returns_404(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = client.get(
            f"{CHAT}/sessions/{uuid.uuid4()}/messages",
            headers=headers,
        )
        assert resp.status_code == 404

    def test_get_messages_requires_auth(self, client: TestClient) -> None:
        resp = client.get(f"{CHAT}/sessions/{uuid.uuid4()}/messages")
        assert resp.status_code == 401
