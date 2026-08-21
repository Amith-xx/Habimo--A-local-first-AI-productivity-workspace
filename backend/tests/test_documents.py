"""
Integration tests for Phase 6: Document endpoints (file ops, no RAG).
Requires the PostgreSQL container to be running.
Run: docker compose exec backend pytest tests/ -v
"""

import uuid

import pytest
from fastapi.testclient import TestClient

AUTH = "/api/v1/auth"
DOCS = "/api/v1/documents"

# ---------------------------------------------------------------------------
# Sample file payloads  (filename, content, content_type)
# ---------------------------------------------------------------------------

TXT_FILE = ("test.txt", b"Hello, this is a test document.", "text/plain")
PDF_FAKE = ("test.pdf", b"%PDF-1.4 fake pdf content", "application/pdf")
BAD_EXT_FILE = ("malware.exe", b"binary", "application/octet-stream")
NO_EXT_FILE = ("noextension", b"data", "text/plain")
# 21 MB — exceeds the 20 MB limit
TOO_LARGE_FILE = ("big.txt", b"x" * (21 * 1024 * 1024), "text/plain")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def unique_user() -> dict:
    uid = uuid.uuid4().hex[:10]
    return {
        "email": f"doc_{uid}@example.com",
        "username": f"doc_{uid}",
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


def upload(client: TestClient, headers: dict, file_tuple=TXT_FILE) -> dict:
    resp = client.post(f"{DOCS}/upload", files={"file": file_tuple}, headers=headers)
    return resp


# ---------------------------------------------------------------------------
# Upload
# ---------------------------------------------------------------------------

class TestUpload:
    def test_upload_txt_returns_201(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = upload(client, headers)
        assert resp.status_code == 201
        body = resp.json()
        assert body["original_name"] == "test.txt"
        assert body["file_type"] == "txt"
        assert body["is_indexed"] is False
        assert body["file_url"].endswith(".txt")
        assert "id" in body

    def test_upload_pdf_returns_201(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = upload(client, headers, PDF_FAKE)
        assert resp.status_code == 201
        assert resp.json()["file_type"] == "pdf"

    def test_upload_bad_extension_returns_400(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = upload(client, headers, BAD_EXT_FILE)
        assert resp.status_code == 400
        assert "allowed" in resp.json()["detail"].lower()

    def test_upload_no_extension_returns_400(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = upload(client, headers, NO_EXT_FILE)
        assert resp.status_code == 400

    def test_upload_too_large_returns_400(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = upload(client, headers, TOO_LARGE_FILE)
        assert resp.status_code == 400
        assert "size" in resp.json()["detail"].lower()

    def test_upload_requires_auth(self, client: TestClient) -> None:
        resp = client.post(f"{DOCS}/upload", files={"file": TXT_FILE})
        assert resp.status_code == 401

    def test_upload_chroma_collection_set(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = upload(client, headers)
        body = resp.json()
        assert body["chroma_collection"].startswith("user_")
        assert body["chroma_collection"].endswith("_docs")

    def test_upload_file_url_is_accessible_path(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = upload(client, headers)
        url = resp.json()["file_url"]
        assert url.startswith("http://")
        assert "/uploads/docs/" in url


# ---------------------------------------------------------------------------
# List
# ---------------------------------------------------------------------------

class TestListDocuments:
    def test_list_returns_uploaded_documents(self, client: TestClient) -> None:
        headers = auth_header(client)
        upload(client, headers)
        upload(client, headers, PDF_FAKE)
        resp = client.get(f"{DOCS}/", headers=headers)
        assert resp.status_code == 200
        assert len(resp.json()) >= 2

    def test_list_empty_for_new_user(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = client.get(f"{DOCS}/", headers=headers)
        assert resp.status_code == 200
        assert resp.json() == []

    def test_list_isolated_between_users(self, client: TestClient) -> None:
        h1 = auth_header(client)
        h2 = auth_header(client)
        upload(client, h1)
        resp = client.get(f"{DOCS}/", headers=h2)
        assert resp.status_code == 200
        assert resp.json() == []

    def test_list_requires_auth(self, client: TestClient) -> None:
        resp = client.get(f"{DOCS}/")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Get single
# ---------------------------------------------------------------------------

class TestGetDocument:
    def test_get_returns_document(self, client: TestClient) -> None:
        headers = auth_header(client)
        doc = upload(client, headers).json()
        resp = client.get(f"{DOCS}/{doc['id']}", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["id"] == doc["id"]
        assert body["is_indexed"] is False
        assert "file_url" in body

    def test_get_wrong_user_returns_404(self, client: TestClient) -> None:
        h1 = auth_header(client)
        h2 = auth_header(client)
        doc = upload(client, h1).json()
        resp = client.get(f"{DOCS}/{doc['id']}", headers=h2)
        assert resp.status_code == 404

    def test_get_nonexistent_returns_404(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = client.get(f"{DOCS}/{uuid.uuid4()}", headers=headers)
        assert resp.status_code == 404

    def test_get_requires_auth(self, client: TestClient) -> None:
        resp = client.get(f"{DOCS}/{uuid.uuid4()}")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------

class TestDeleteDocument:
    def test_delete_returns_204(self, client: TestClient) -> None:
        headers = auth_header(client)
        doc = upload(client, headers).json()
        resp = client.delete(f"{DOCS}/{doc['id']}", headers=headers)
        assert resp.status_code == 204

    def test_delete_removes_from_list(self, client: TestClient) -> None:
        headers = auth_header(client)
        doc = upload(client, headers).json()
        client.delete(f"{DOCS}/{doc['id']}", headers=headers)
        resp = client.get(f"{DOCS}/{doc['id']}", headers=headers)
        assert resp.status_code == 404

    def test_delete_wrong_user_returns_404(self, client: TestClient) -> None:
        h1 = auth_header(client)
        h2 = auth_header(client)
        doc = upload(client, h1).json()
        resp = client.delete(f"{DOCS}/{doc['id']}", headers=h2)
        assert resp.status_code == 404
        # Verify original user still has the document
        assert client.get(f"{DOCS}/{doc['id']}", headers=h1).status_code == 200

    def test_delete_nonexistent_returns_404(self, client: TestClient) -> None:
        headers = auth_header(client)
        resp = client.delete(f"{DOCS}/{uuid.uuid4()}", headers=headers)
        assert resp.status_code == 404

    def test_delete_requires_auth(self, client: TestClient) -> None:
        resp = client.delete(f"{DOCS}/{uuid.uuid4()}")
        assert resp.status_code == 401
