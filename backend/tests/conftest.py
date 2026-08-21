"""
Shared test fixtures.

Tests are integration tests — they require the PostgreSQL container to be
running. Run them inside Docker:

    docker compose exec backend pytest tests/ -v

Design note: `client` is session-scoped so all tests share one event loop and
one asyncpg connection pool (avoiding the "Future attached to a different loop"
error that occurs when each test creates its own TestClient/event loop).
Test isolation is achieved by:
  - unique_user() generating a UUID-based email/username per test
  - clear_cookies() autouse fixture wiping the cookie jar before each test
"""

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="session")
def client() -> TestClient:
    """One TestClient for the whole test session — one event loop, one pool."""
    with TestClient(app, raise_server_exceptions=True) as c:
        yield c


@pytest.fixture(autouse=True)
def clear_cookies(client: TestClient) -> None:
    """Wipe the cookie jar before every test to prevent refresh-token leakage."""
    client.cookies.clear()
