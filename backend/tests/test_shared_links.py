"""Song and artist links (shared from a phone) and the share target."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import app as app_module
from validation import parse_catalog_url


@pytest.fixture
def client():
    return TestClient(app_module.app)


@pytest.mark.parametrize("url,expected", [
    ("https://open.spotify.com/track/1eyzqe2QqGZUmfcPZtrIyt?si=abc", ("spotify", "track", "1eyzqe2QqGZUmfcPZtrIyt")),
    ("https://open.spotify.com/intl-de/artist/63MQldklfxkjYDoUE4Tppz", ("spotify", "artist", "63MQldklfxkjYDoUE4Tppz")),
    ("spotify:track:1eyzqe2QqGZUmfcPZtrIyt", ("spotify", "track", "1eyzqe2QqGZUmfcPZtrIyt")),
    ("https://www.deezer.com/fr/track/3135556", ("deezer", "track", "3135556")),
    ("https://www.deezer.com/artist/27", ("deezer", "artist", "27")),
    ("https://www.deezer.com/album/302127", ("deezer", "album", "302127")),
])
def test_parse_song_and_artist_links(url, expected):
    p = parse_catalog_url(url)
    assert (p["provider"], p["type"], p["id"]) == expected


def test_deezer_song_link_opens_the_song(client, monkeypatch):
    monkeypatch.setattr(app_module.deezer_service, "get_track_details",
                        lambda tid: {"id": tid, "name": "One More Time", "artist": "Daft Punk"})
    r = client.post("/api/link/resolve", json={"url": "https://www.deezer.com/track/3135556"})
    assert r.status_code == 200, r.text
    assert r.json() == {"type": "track", "provider": "deezer",
                        "track": {"id": "3135556", "name": "One More Time", "artist": "Daft Punk"}}


def test_artist_link_opens_the_artist(client):
    r = client.post("/api/link/resolve", json={"url": "https://www.deezer.com/artist/27"})
    assert r.json() == {"type": "artist", "provider": "deezer", "id": "27"}


def test_spotify_song_without_spotify_becomes_a_search(client, monkeypatch):
    from services import clients

    monkeypatch.setattr(clients, "metadata_service_for", lambda p: None if p == "spotify" else app_module.deezer_service)
    monkeypatch.setattr(app_module, "metadata_service_for", clients.metadata_service_for)
    page = ('<meta property="og:title" content="Midnight City">'
            '<meta property="og:description" content="M83 · Hurry Up, We&#x27;re Dreaming · Song · 2011">')

    class Page:
        status_code, text = 200, page

    monkeypatch.setattr(app_module.requests, "get", lambda url, **kw: Page())
    r = client.post("/api/link/resolve", json={"url": "https://open.spotify.com/track/1eyzqe2QqGZUmfcPZtrIyt"})
    assert r.json() == {"type": "search", "query": "M83 Midnight City", "search_type": "tracks"}

    Page.text = '<meta property="og:title" content="M83"><meta property="og:description" content="Artist · 17M">'
    r = client.post("/api/link/resolve", json={"url": "https://open.spotify.com/artist/63MQldklfxkjYDoUE4Tppz"})
    assert r.json() == {"type": "search", "query": "M83", "search_type": "artists"}

    Page.status_code = 404
    r = client.post("/api/link/resolve", json={"url": "https://open.spotify.com/track/x1"})
    assert r.status_code == 400


def test_manifest_has_a_share_target(client):
    target = client.get("/manifest.webmanifest").json()["share_target"]
    assert target["method"] == "GET" and set(target["params"].values()) == {"title", "text", "url"}
