"""Spotify album paging and market setting."""

from __future__ import annotations

import config
from services.spotify import SpotifyService


def _item(i):
    return {"id": f"t{i}", "name": f"T{i}", "artists": [{"name": "A"}], "duration_ms": 1, "track_number": i + 1,
            "disc_number": 1, "external_urls": {"spotify": ""}}


def _svc(album, pages):
    svc = SpotifyService.__new__(SpotifyService)
    svc._call = lambda fn, *a, **k: fn(*a, **k)

    class Client:
        def album(self, album_id):
            return album

        def album_tracks(self, album_id, limit, offset):
            return pages[offset]

        def search(self, **kwargs):
            Client.last_search = kwargs
            return {"tracks": {"items": [], "next": None}}

    svc.client = Client()
    return svc


def test_album_pages_with_removed_tracks_keep_offsets():
    first = [_item(i) for i in range(49)] + [None]  # one removed track on page 1
    album = {"id": "a", "name": "Al", "artists": [{"name": "A"}], "images": [], "external_urls": {"spotify": ""},
             "tracks": {"items": first, "next": "x"}}
    second = {"items": [_item(i) for i in range(50, 60)], "next": None}
    details = _svc(album, {50: second}).get_album_details("a")
    assert len(details["tracks"]) == 59
    assert details["tracks"][-1]["id"] == "t59"


def test_search_has_no_market_unless_configured(monkeypatch):
    svc = _svc({}, {})
    monkeypatch.setattr(config, "SPOTIFY_MARKET", "")
    svc.search_tracks("x", 5)
    assert "market" not in type(svc.client).last_search
    monkeypatch.setattr(config, "SPOTIFY_MARKET", "DE")
    svc.search_tracks("x", 5)
    assert type(svc.client).last_search["market"] == "DE"
