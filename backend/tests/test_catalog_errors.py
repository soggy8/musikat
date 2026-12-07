"""A catalog outage is reported as such, not as "not found"."""

from __future__ import annotations

import pytest
import requests
from fastapi.testclient import TestClient
from spotipy.exceptions import SpotifyException

import app as app_module
from services import deezer
from services.errors import CatalogUnavailable
from utils.job_store import get_job


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(deezer.time, "sleep", lambda s: None)


def test_deezer_unknown_track_is_none(monkeypatch):
    monkeypatch.setattr(deezer.requests, "get", lambda *a, **k: FakeResponse(
        body={"error": {"type": "DataException", "message": "no data", "code": 800}}))
    assert deezer.DeezerService().get_track_details("1") is None


def test_deezer_down_raises(monkeypatch):
    def down(*a, **k):
        raise requests.ConnectionError("boom")
    monkeypatch.setattr(deezer.requests, "get", down)
    with pytest.raises(CatalogUnavailable, match="not reachable"):
        deezer.DeezerService().get_track_details("1")


def test_deezer_quota_exhausted_raises(monkeypatch):
    monkeypatch.setattr(deezer.requests, "get", lambda *a, **k: FakeResponse(
        body={"error": {"type": "Exception", "message": "Quota limit exceeded", "code": 4}}))
    with pytest.raises(CatalogUnavailable, match="request limit"):
        deezer.DeezerService().get_album_details("1")


def test_deezer_invalid_search_is_empty(monkeypatch):
    monkeypatch.setattr(deezer.requests, "get", lambda *a, **k: FakeResponse(
        body={"error": {"type": "Exception", "message": "Invalid query", "code": 600}}))
    assert deezer.DeezerService().search_tracks("x") == []


def spotify_with(exc):
    from services.spotify import SpotifyService

    svc = SpotifyService.__new__(SpotifyService)

    class Client:
        def track(self, *a, **k):
            raise exc

    svc.client = Client()
    return svc


def test_spotify_refusal_shows_the_reason():
    svc = spotify_with(SpotifyException(
        403, -1, "https://api.spotify.com/v1/tracks/x:\n Active premium subscription required for the owner of the app."))
    with pytest.raises(CatalogUnavailable, match="Spotify refused the request: Active premium subscription required"):
        svc.get_track_details("x")


def test_spotify_unknown_track_is_none():
    assert spotify_with(SpotifyException(404, -1, "not found")).get_track_details("x") is None


def test_api_answers_502_with_the_reason(monkeypatch):
    def down(album_id):
        raise CatalogUnavailable("Deezer is not reachable (connection failed or timed out)")
    monkeypatch.setattr(app_module.deezer_service, "get_album_details", down)
    r = TestClient(app_module.app).get("/api/album/1?provider=deezer")
    assert r.status_code == 502
    assert r.json()["detail"].startswith("Deezer is not reachable")


def test_worker_reports_the_outage(monkeypatch):
    def down(track_id):
        raise CatalogUnavailable("Deezer is not reachable (connection failed or timed out)")
    monkeypatch.setattr(app_module.deezer_service, "get_track_details", down)
    app_module.download_and_process("ce1", "local", None, "m4a", None, "deezer", 0, None)
    job = get_job("ce1")
    assert job["status"] == "error" and job["message"].startswith("Deezer is not reachable")
