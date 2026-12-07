"""HTTP smoke tests for the FastAPI app (no external catalog calls)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client() -> TestClient:
    from app import app

    return TestClient(app)


def test_health(client: TestClient) -> None:
    r = client.get("/api/health")
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "healthy"
    assert "default_metadata_provider" in data
    assert "navidrome_path" in data


def test_formats(client: TestClient) -> None:
    r = client.get("/api/formats")
    assert r.status_code == 200
    data = r.json()
    assert "formats" in data
    assert "qualities" in data
    values = {f["value"] for f in data["formats"]}
    assert "mp3" in values and "flac" in values


def test_metadata_providers(client: TestClient) -> None:
    r = client.get("/api/metadata/providers")
    assert r.status_code == 200
    data = r.json()
    assert data["default"] in ("deezer", "spotify")
    ids = {p["id"] for p in data["providers"]}
    assert "deezer" in ids and "spotify" in ids


def test_root_returns_html(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers.get("content-type", "")


def test_search_invalid_provider(client: TestClient) -> None:
    r = client.post(
        "/api/search",
        json={"query": "test", "provider": "not-a-provider"},
    )
    assert r.status_code == 400
    assert "provider" in r.json()["detail"].lower()


def test_login_required_when_password_set(client: TestClient, monkeypatch) -> None:
    import config

    monkeypatch.setattr(config, "AUTH_USERNAME", "me")
    monkeypatch.setattr(config, "AUTH_PASSWORD", "s3cret")

    r = client.get("/api/formats")
    assert r.status_code == 401
    assert r.headers["www-authenticate"].startswith("Basic")
    assert client.get("/api/formats", auth=("me", "wrong")).status_code == 401
    assert client.get("/api/formats", auth=("other", "s3cret")).status_code == 401
    assert client.get("/api/formats", auth=("me", "s3cret")).status_code == 200
    assert client.get("/api/formats", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    assert client.get("/api/health").status_code == 200
    assert client.get("/").status_code == 401
