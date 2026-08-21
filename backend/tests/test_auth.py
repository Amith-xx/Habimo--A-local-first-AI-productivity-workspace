"""
Integration tests for Phase 4: Authentication & User endpoints.

Requirements: PostgreSQL container must be reachable via DATABASE_URL.
Run from inside Docker: docker compose exec backend pytest tests/ -v
"""

import uuid

import pytest
from fastapi.testclient import TestClient

AUTH = "/api/v1/auth"
USERS = "/api/v1/users"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def unique_user() -> dict:
    """Generate unique credentials to avoid DB conflicts between test runs."""
    uid = uuid.uuid4().hex[:10]
    return {
        "email": f"test_{uid}@example.com",
        "username": f"user_{uid}",
        "password": "TestPass123!",
    }


def register_and_login(client: TestClient, user: dict | None = None) -> tuple[dict, str]:
    """Register a user, log in, return (user_body, access_token)."""
    if user is None:
        user = unique_user()
    client.post(f"{AUTH}/register", json=user)
    resp = client.post(f"{AUTH}/login", json={"email": user["email"], "password": user["password"]})
    return user, resp.json()["access_token"]


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

class TestRegister:
    def test_success_returns_201_and_user(self, client: TestClient) -> None:
        user = unique_user()
        resp = client.post(f"{AUTH}/register", json=user)
        assert resp.status_code == 201
        body = resp.json()
        assert body["email"] == user["email"]
        assert body["username"] == user["username"]
        assert "hashed_password" not in body
        assert "id" in body

    def test_duplicate_email_returns_409(self, client: TestClient) -> None:
        user = unique_user()
        client.post(f"{AUTH}/register", json=user)
        resp = client.post(f"{AUTH}/register", json=user)
        assert resp.status_code == 409

    def test_duplicate_username_returns_409(self, client: TestClient) -> None:
        user1 = unique_user()
        user2 = unique_user()
        user2["username"] = user1["username"]
        client.post(f"{AUTH}/register", json=user1)
        resp = client.post(f"{AUTH}/register", json=user2)
        assert resp.status_code == 409

    def test_short_password_returns_422(self, client: TestClient) -> None:
        user = unique_user()
        user["password"] = "short"
        resp = client.post(f"{AUTH}/register", json=user)
        assert resp.status_code == 422

    def test_invalid_email_returns_422(self, client: TestClient) -> None:
        user = unique_user()
        user["email"] = "not-an-email"
        resp = client.post(f"{AUTH}/register", json=user)
        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------------

class TestLogin:
    def test_success_returns_access_token_and_cookie(self, client: TestClient) -> None:
        user = unique_user()
        client.post(f"{AUTH}/register", json=user)
        resp = client.post(f"{AUTH}/login", json={"email": user["email"], "password": user["password"]})
        assert resp.status_code == 200
        body = resp.json()
        assert "access_token" in body
        assert body.get("token_type") == "bearer"
        assert "refresh_token" in resp.cookies

    def test_wrong_password_returns_401(self, client: TestClient) -> None:
        user = unique_user()
        client.post(f"{AUTH}/register", json=user)
        resp = client.post(f"{AUTH}/login", json={"email": user["email"], "password": "wrongpassword"})
        assert resp.status_code == 401

    def test_unknown_email_returns_401(self, client: TestClient) -> None:
        resp = client.post(f"{AUTH}/login", json={"email": "nobody@example.com", "password": "anypassword"})
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Protected route access
# ---------------------------------------------------------------------------

class TestProtectedRoute:
    def test_get_me_with_valid_token(self, client: TestClient) -> None:
        user, token = register_and_login(client)
        resp = client.get(f"{USERS}/me", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200
        assert resp.json()["email"] == user["email"]

    def test_get_me_without_token_returns_401(self, client: TestClient) -> None:
        resp = client.get(f"{USERS}/me")
        assert resp.status_code == 401

    def test_get_me_with_garbage_token_returns_401(self, client: TestClient) -> None:
        resp = client.get(f"{USERS}/me", headers={"Authorization": "Bearer notavalidtoken"})
        assert resp.status_code == 401

    def test_patch_me_updates_full_name(self, client: TestClient) -> None:
        user, token = register_and_login(client)
        resp = client.patch(
            f"{USERS}/me",
            json={"full_name": "Alice Tester"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status_code == 200
        assert resp.json()["full_name"] == "Alice Tester"

    def test_patch_me_duplicate_username_returns_409(self, client: TestClient) -> None:
        user1, token1 = register_and_login(client)
        user2, _ = register_and_login(client)
        resp = client.patch(
            f"{USERS}/me",
            json={"username": user2["username"]},
            headers={"Authorization": f"Bearer {token1}"},
        )
        assert resp.status_code == 409


# ---------------------------------------------------------------------------
# Refresh token flow
# ---------------------------------------------------------------------------

class TestRefreshToken:
    def test_refresh_issues_new_access_token(self, client: TestClient) -> None:
        user, _ = register_and_login(client)
        # Cookie is in the client jar from login; TestClient sends it automatically
        resp = client.post(f"{AUTH}/refresh")
        assert resp.status_code == 200
        assert "access_token" in resp.json()
        new_token = resp.json()["access_token"]

        # The new access token must work on a protected endpoint
        me = client.get(f"{USERS}/me", headers={"Authorization": f"Bearer {new_token}"})
        assert me.status_code == 200
        assert me.json()["email"] == user["email"]

    def test_refresh_rotates_cookie(self, client: TestClient) -> None:
        register_and_login(client)
        resp1 = client.post(f"{AUTH}/refresh")
        assert resp1.status_code == 200
        cookie_after_first = client.cookies.get("refresh_token")

        resp2 = client.post(f"{AUTH}/refresh")
        assert resp2.status_code == 200
        cookie_after_second = client.cookies.get("refresh_token")

        assert cookie_after_first != cookie_after_second

    def test_refresh_without_cookie_returns_401(self, client: TestClient) -> None:
        resp = client.post(f"{AUTH}/refresh")
        assert resp.status_code == 401

    def test_logout_then_refresh_returns_401(self, client: TestClient) -> None:
        _, token = register_and_login(client)
        client.post(f"{AUTH}/logout", headers={"Authorization": f"Bearer {token}"})
        # Cookie is cleared; subsequent refresh must fail
        resp = client.post(f"{AUTH}/refresh")
        assert resp.status_code == 401
