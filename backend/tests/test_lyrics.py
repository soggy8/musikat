"""LRCLIB lookup: synced first, search fallback by duration, never raises."""

from __future__ import annotations

import config
import services.lyrics as lyrics

TRACK = {"name": "Song", "artists": ["Lead", "Guest"], "album": "A", "duration_ms": 200_000}


class Resp:
    def __init__(self, status, data):
        self.status_code, self._data = status, data

    def json(self):
        return self._data


def test_prefers_synced(monkeypatch):
    monkeypatch.setattr(config, "LYRICS_ENABLED", True)
    calls = []

    def fake_get(url, params=None, **kw):
        calls.append((url, params))
        return Resp(200, {"syncedLyrics": "[00:01.00] hi", "plainLyrics": "hi"})

    monkeypatch.setattr(lyrics.requests, "get", fake_get)
    assert lyrics.fetch_lyrics(TRACK) == "[00:01.00] hi"
    assert calls[0][1]["artist_name"] == "Lead" and calls[0][1]["duration"] == 200


def test_search_fallback_skips_wrong_duration(monkeypatch):
    monkeypatch.setattr(config, "LYRICS_ENABLED", True)

    def fake_get(url, params=None, **kw):
        if url.endswith("/get"):
            return Resp(404, {})
        return Resp(200, [{"duration": 260, "plainLyrics": "wrong"}, {"duration": 201, "plainLyrics": "right"}])

    monkeypatch.setattr(lyrics.requests, "get", fake_get)
    assert lyrics.fetch_lyrics(TRACK) == "right"


def test_errors_and_disabled_return_none(monkeypatch):
    monkeypatch.setattr(config, "LYRICS_ENABLED", True)

    def boom(*a, **kw):
        raise OSError("offline")

    monkeypatch.setattr(lyrics.requests, "get", boom)
    assert lyrics.fetch_lyrics(TRACK) is None
    monkeypatch.setattr(config, "LYRICS_ENABLED", False)
    assert lyrics.fetch_lyrics(TRACK) is None
