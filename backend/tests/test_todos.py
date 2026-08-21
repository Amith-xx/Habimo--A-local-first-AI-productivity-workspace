"""
Integration tests for Phase 5: Todo endpoints.
Requires the PostgreSQL container to be running.
Run: docker compose exec backend pytest tests/ -v
"""

import uuid

import pytest
from fastapi.testclient import TestClient

AUTH = "/api/v1/auth"
TODOS = "/api/v1/todos"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def unique_user() -> dict:
    uid = uuid.uuid4().hex[:10]
    return {
        "email": f"todo_{uid}@example.com",
        "username": f"todo_{uid}",
        "password": "TestPass123!",
    }


def auth_header(client: TestClient, user: dict | None = None) -> dict[str, str]:
    """Register, log in, return Authorization header dict."""
    if user is None:
        user = unique_user()
    client.post(f"{AUTH}/register", json=user)
    resp = client.post(f"{AUTH}/login", json={"email": user["email"], "password": user["password"]})
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def create_todo(client: TestClient, headers: dict, **overrides) -> dict:
    payload = {"title": "Buy milk", "priority": "medium"} | overrides
    resp = client.post(f"{TODOS}/", json=payload, headers=headers)
    assert resp.status_code == 201
    return resp.json()


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------

class TestCreateTodo:
    def test_create_returns_201_with_body(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = client.post(
            f"{TODOS}/",
            json={"title": "Read a book", "priority": "low"},
            headers=headers,
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["title"] == "Read a book"
        assert body["priority"] == "low"
        assert body["is_completed"] is False
        assert "id" in body

    def test_create_with_all_fields(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = client.post(
            f"{TODOS}/",
            json={"title": "Doctor appointment", "description": "Annual check-up",
                  "due_date": "2026-12-01", "priority": "high"},
            headers=headers,
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["description"] == "Annual check-up"
        assert body["due_date"] == "2026-12-01"
        assert body["priority"] == "high"

    def test_create_requires_auth(self, client: TestClient) -> None:
        resp = client.post(f"{TODOS}/", json={"title": "No auth"})
        assert resp.status_code == 401

    def test_create_empty_title_returns_422(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = client.post(f"{TODOS}/", json={"title": ""}, headers=headers)
        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# List
# ---------------------------------------------------------------------------

class TestListTodos:
    def test_list_returns_all_user_todos(self, client: TestClient) -> None:
        headers = auth_header(client)
        create_todo(client, headers, title="Todo A")
        create_todo(client, headers, title="Todo B")
        resp = client.get(f"{TODOS}/", headers=headers)
        assert resp.status_code == 200
        titles = [t["title"] for t in resp.json()]
        assert "Todo A" in titles
        assert "Todo B" in titles

    def test_list_empty_for_new_user(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = client.get(f"{TODOS}/", headers=headers)
        assert resp.status_code == 200
        assert resp.json() == []

    def test_list_filter_by_completed(self, client: TestClient) -> None:
        headers = auth_header(client)
        todo = create_todo(client, headers, title="Will complete")
        client.patch(f"{TODOS}/{todo['id']}/complete", headers=headers)
        create_todo(client, headers, title="Stays incomplete")

        done = client.get(f"{TODOS}/", params={"completed": "true"}, headers=headers)
        assert all(t["is_completed"] for t in done.json())

        pending = client.get(f"{TODOS}/", params={"completed": "false"}, headers=headers)
        assert all(not t["is_completed"] for t in pending.json())

    def test_list_filter_by_priority(self, client: TestClient) -> None:
        headers = auth_header(client)
        create_todo(client, headers, title="High priority task", priority="high")
        create_todo(client, headers, title="Low priority task", priority="low")

        high = client.get(f"{TODOS}/", params={"priority": "high"}, headers=headers)
        assert all(t["priority"] == "high" for t in high.json())

    def test_list_isolated_between_users(self, client: TestClient) -> None:
        h1 = auth_header(client)
        h2 = auth_header(client)
        create_todo(client, h1, title="User1 todo")

        resp = client.get(f"{TODOS}/", headers=h2)
        assert resp.status_code == 200
        assert resp.json() == []


# ---------------------------------------------------------------------------
# Get single
# ---------------------------------------------------------------------------

class TestGetTodo:
    def test_get_returns_todo(self, client: TestClient) -> None:
        headers = auth_header(client)
        created = create_todo(client, headers, title="Specific todo")
        resp = client.get(f"{TODOS}/{created['id']}", headers=headers)
        assert resp.status_code == 200
        assert resp.json()["id"] == created["id"]

    def test_get_wrong_user_returns_404(self, client: TestClient) -> None:
        h1 = auth_header(client)
        h2 = auth_header(client)
        todo = create_todo(client, h1, title="User1 private todo")
        resp = client.get(f"{TODOS}/{todo['id']}", headers=h2)
        assert resp.status_code == 404

    def test_get_nonexistent_returns_404(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = client.get(f"{TODOS}/{uuid.uuid4()}", headers=headers)
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Update
# ---------------------------------------------------------------------------

class TestUpdateTodo:
    def test_update_title(self, client: TestClient) -> None:
        headers = auth_header(client)
        todo = create_todo(client, headers, title="Old title")
        resp = client.patch(
            f"{TODOS}/{todo['id']}",
            json={"title": "New title"},
            headers=headers,
        )
        assert resp.status_code == 200
        assert resp.json()["title"] == "New title"

    def test_update_multiple_fields(self, client: TestClient) -> None:
        headers = auth_header(client)
        todo = create_todo(client, headers, title="Original")
        resp = client.patch(
            f"{TODOS}/{todo['id']}",
            json={"title": "Updated", "priority": "high", "description": "Added desc"},
            headers=headers,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["title"] == "Updated"
        assert body["priority"] == "high"
        assert body["description"] == "Added desc"

    def test_update_wrong_user_returns_404(self, client: TestClient) -> None:
        h1 = auth_header(client)
        h2 = auth_header(client)
        todo = create_todo(client, h1)
        resp = client.patch(f"{TODOS}/{todo['id']}", json={"title": "Stolen"}, headers=h2)
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Toggle complete
# ---------------------------------------------------------------------------

class TestToggleComplete:
    def test_toggle_marks_complete(self, client: TestClient) -> None:
        headers = auth_header(client)
        todo = create_todo(client, headers)
        assert todo["is_completed"] is False

        resp = client.patch(f"{TODOS}/{todo['id']}/complete", headers=headers)
        assert resp.status_code == 200
        assert resp.json()["is_completed"] is True

    def test_toggle_twice_returns_to_incomplete(self, client: TestClient) -> None:
        headers = auth_header(client)
        todo = create_todo(client, headers)
        client.patch(f"{TODOS}/{todo['id']}/complete", headers=headers)
        resp = client.patch(f"{TODOS}/{todo['id']}/complete", headers=headers)
        assert resp.status_code == 200
        assert resp.json()["is_completed"] is False

    def test_toggle_wrong_user_returns_404(self, client: TestClient) -> None:
        h1 = auth_header(client)
        h2 = auth_header(client)
        todo = create_todo(client, h1)
        resp = client.patch(f"{TODOS}/{todo['id']}/complete", headers=h2)
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------

class TestDeleteTodo:
    def test_delete_returns_204(self, client: TestClient) -> None:
        headers = auth_header(client)
        todo = create_todo(client, headers)
        resp = client.delete(f"{TODOS}/{todo['id']}", headers=headers)
        assert resp.status_code == 204

    def test_delete_removes_todo(self, client: TestClient) -> None:
        headers = auth_header(client)
        todo = create_todo(client, headers)
        client.delete(f"{TODOS}/{todo['id']}", headers=headers)
        resp = client.get(f"{TODOS}/{todo['id']}", headers=headers)
        assert resp.status_code == 404

    def test_delete_wrong_user_returns_404(self, client: TestClient) -> None:
        h1 = auth_header(client)
        h2 = auth_header(client)
        todo = create_todo(client, h1)
        resp = client.delete(f"{TODOS}/{todo['id']}", headers=h2)
        assert resp.status_code == 404

    def test_delete_nonexistent_returns_404(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = client.delete(f"{TODOS}/{uuid.uuid4()}", headers=headers)
        assert resp.status_code == 404
