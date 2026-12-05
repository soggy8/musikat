"""Deezer album details must include every track, not just the 25 embedded ones."""

from __future__ import annotations

import services.deezer as deezer


def _track(i: int) -> dict:
    return {"id": i, "title": f"Track {i}", "duration": 200, "artist": {"name": "Artist"}}


def test_album_with_more_than_25_tracks(monkeypatch) -> None:
    def fake_get(path, params=None):
        if path == "/album/1":
            return {
                "id": 1,
                "title": "Big Album",
                "nb_tracks": 92,
                "artist": {"name": "Artist"},
                "tracks": {"data": [_track(i) for i in range(25)]},
            }
        if path == "/album/1/tracks":
            return {"data": [_track(i) for i in range(92)], "total": 92}
        raise AssertionError(path)

    monkeypatch.setattr(deezer, "_get", fake_get)
    album = deezer.DeezerService().get_album_details("1")
    assert album["total_tracks"] == 92
    assert [t["track_number"] for t in album["tracks"]] == list(range(1, 93))
    assert all(t["album"] == "Big Album" for t in album["tracks"])


def test_small_album_uses_embedded_tracks(monkeypatch) -> None:
    def fake_get(path, params=None):
        assert path == "/album/2", "should not fetch /tracks for small albums"
        return {
            "id": 2,
            "title": "Small",
            "nb_tracks": 3,
            "artist": {"name": "Artist"},
            "tracks": {"data": [_track(i) for i in range(3)]},
        }

    monkeypatch.setattr(deezer, "_get", fake_get)
    assert deezer.DeezerService().get_album_details("2")["total_tracks"] == 3
