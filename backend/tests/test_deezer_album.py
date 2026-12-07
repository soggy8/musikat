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


def test_album_tracks_keep_disc_and_position(monkeypatch) -> None:
    def tr(i, disc, pos):
        return {**_track(i), "disk_number": disc, "track_position": pos}

    def fake_get(path, params=None):
        if path == "/album/3":
            return {"id": 3, "title": "Double", "nb_tracks": 30, "artist": {"name": "Artist"},
                    "tracks": {"data": [_track(i) for i in range(25)]}}
        if path == "/album/3/tracks":
            return {"data": [tr(i, 1 + i // 15, 1 + i % 15) for i in range(30)]}
        raise AssertionError(path)

    monkeypatch.setattr(deezer, "_get", fake_get)
    tracks = deezer.DeezerService().get_album_details("3")["tracks"]
    assert (tracks[15]["disc_number"], tracks[15]["track_number"]) == (2, 1)


def test_track_details_use_album_artist_and_genre(monkeypatch) -> None:
    def fake_get(path, params=None):
        if path == "/track/9":
            return {"id": 9, "title": "Song", "duration": 200, "artist": {"name": "Guest"},
                    "album": {"id": 4, "title": "Comp"}, "track_position": 7, "disk_number": 2,
                    "isrc": "X1"}
        if path == "/album/4":
            return {"id": 4, "artist": {"name": "Various Artists"}, "nb_tracks": 20,
                    "genres": {"data": [{"name": "Pop"}]}, "release_date": "2019-01-02"}
        raise AssertionError(path)

    monkeypatch.setattr(deezer, "_get", fake_get)
    t = deezer.DeezerService().get_track_details("9")
    assert t["album_artist"] == "Various Artists"
    assert (t["disc_number"], t["track_number"], t["total_tracks"]) == (2, 7, 20)
    assert (t["genre"], t["isrc"]) == ("Pop", "X1")


def test_quota_error_is_retried(monkeypatch) -> None:
    class R:
        def __init__(self, body):
            self.status_code, self._body = 200, body

        def raise_for_status(self):
            pass

        def json(self):
            return self._body

    replies = [R({"error": {"code": 4, "message": "Quota limit exceeded"}}), R({"id": 5})]
    monkeypatch.setattr(deezer.requests, "get", lambda *a, **k: replies.pop(0))
    monkeypatch.setattr(deezer.time, "sleep", lambda s: None)
    assert deezer._get("/track/5") == {"id": 5}


def test_album_lookups_are_cached(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(deezer, "_get", lambda path, params=None: calls.append(path) or {"id": 1})
    deezer._get_album("1")
    deezer._get_album("1")
    assert calls == ["/album/1"]
