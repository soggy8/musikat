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
    assert client.get("/api/health").json() == {"status": "healthy"}  # no library paths without login
    assert "navidrome_libraries" in client.get("/api/health", auth=("me", "s3cret")).json()
    assert client.get("/").status_code == 401


def test_installable_as_an_app(client: TestClient, monkeypatch) -> None:
    import config

    monkeypatch.setattr(config, "AUTH_PASSWORD", "s3cret")
    # Browsers fetch the manifest and icons without the login
    r = client.get("/manifest.webmanifest")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/manifest+json")
    manifest = r.json()
    assert manifest["start_url"] == "./" and manifest["display"] == "standalone"
    for icon in manifest["icons"]:
        assert client.get("/" + icon["src"]).status_code == 200
    assert client.get("/static/styles.css").status_code == 401  # only the icons are public
    assert client.get("/static/icons/../styles.css").status_code == 401


def test_requeue_clears_previous_run():
    from utils.job_store import get_job, upsert_job

    upsert_job("rq", status="error", message="boom", error="boom", download_url="api/x", file_path="/tmp/x")
    upsert_job("rq", status="queued", message="again")
    job = get_job("rq")
    assert job["error"] is None and job["download_url"] is None and job["file_path"] is None
    upsert_job("rq", status="processing", message="go", file_path="/tmp/y")
    upsert_job("rq", status="processing", message="still")
    assert get_job("rq")["file_path"] == "/tmp/y"


def test_batch_status_counts_only_this_run(client: TestClient) -> None:
    from utils.job_store import upsert_job

    upsert_job("old-track", status="completed", message="", album_id="b1")
    upsert_job("t1", status="completed", message="", album_id="b1")
    upsert_job("t2", status="processing", message="", album_id="b1")
    upsert_job("playlist:b1", status="queued", message="", album_id="b1",
               payload={"album_name": "P", "track_ids": ["t1", "t2"]})
    data = client.get("/api/download/album/status/b1").json()
    assert (data["total_tracks"], data["completed_tracks"], data["status"]) == (2, 1, "downloading")
    assert data["current_track"] == "t2"


@pytest.mark.parametrize("body", [{"query": "   "}, {"query": ""}, {"query": "x", "limit": 0}, {"query": "x" * 301}])
def test_search_rejects_bad_input(client: TestClient, body) -> None:
    assert client.post("/api/search", json=body).status_code == 422
def test_search_artists_invalid_provider(client: TestClient) -> None:
    r = client.post(
        "/api/search/artists",
        json={"query": "test", "provider": "not-a-provider"},
    )
    assert r.status_code == 400
    assert "provider" in r.json()["detail"].lower()


def test_get_artist_invalid_provider(client: TestClient) -> None:
    r = client.get("/api/artist/1", params={"provider": "not-a-provider"})
    assert r.status_code == 400


def test_album_exists_invalid_provider(client: TestClient) -> None:
    r = client.get("/api/album/1/exists", params={"provider": "not-a-provider"})
    assert r.status_code == 400
