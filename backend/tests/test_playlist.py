"""Playlist import: link parsing, preview and queueing (no network)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import app as app_module

PLAYLIST = {
    "id": "77",
    "name": "Road trip",
    "artist": "someone",
    "release_date": "",
    "total_tracks": 3,
    "album_art": None,
    "external_url": "",
    "tracks": [
        {"id": "pl-1", "name": "A", "artist": "X", "artists": ["X"], "album": "Al", "duration_ms": 1000},
        {"id": "pl-2", "name": "B", "artist": "Y", "artists": ["Y"], "album": "Bl", "duration_ms": 1000},
        {"id": "pl-1", "name": "A", "artist": "X", "artists": ["X"], "album": "Al", "duration_ms": 1000},
    ],
}


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://www.deezer.com/fr/playlist/123?utm=x", ("deezer", "playlist", "123")),
        ("https://deezer.com/album/42", ("deezer", "album", "42")),
        ("https://open.spotify.com/playlist/37i9dQZF1DX?si=abc", ("spotify", "playlist", "37i9dQZF1DX")),
        ("https://open.spotify.com/intl-pt/album/4aawyAB9", ("spotify", "album", "4aawyAB9")),
        ("spotify:playlist:abc123", ("spotify", "playlist", "abc123")),
    ],
)
def test_parse_catalog_url(url, expected):
    p = app_module.parse_catalog_url(url)
    assert (p["provider"], p["type"], p["id"]) == expected


@pytest.mark.parametrize("url", ["https://youtube.com/watch?v=x", "https://evil.example/deezer.com/playlist/1", "hello"])
def test_parse_catalog_url_rejects(url):
    assert app_module.parse_catalog_url(url) is None


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(app_module.deezer_service, "get_playlist_details", lambda pid: dict(PLAYLIST) if pid == "77" else None)
    queued = []
    monkeypatch.setattr(app_module, "download_album_track", lambda *a, **k: queued.append(a))
    c = TestClient(app_module.app)
    c.queued = queued
    return c


def test_resolve_playlist_link(client):
    r = client.post("/api/link/resolve", json={"url": "https://www.deezer.com/en/playlist/77"})
    assert r.status_code == 200
    data = r.json()
    assert (data["type"], data["provider"], data["name"]) == ("playlist", "deezer", "Road trip")


def test_resolve_rejects_other_links(client):
    assert client.post("/api/link/resolve", json={"url": "https://example.com/x"}).status_code == 400


def test_download_playlist_queues_each_track_once(client):
    r = client.post("/api/download/playlist", json={"playlist_id": "77", "provider": "deezer"})
    assert r.status_code == 200, r.text
    assert r.json()["queued_track_ids"] == ["pl-1", "pl-2"]
    assert [a[0] for a in client.queued] == ["pl-1", "pl-2"]
    assert all(a[2] == "deezer-77" for a in client.queued)  # grouped under one batch id


def test_unknown_playlist_404(client):
    assert client.post("/api/download/playlist", json={"playlist_id": "nope", "provider": "deezer"}).status_code == 404
