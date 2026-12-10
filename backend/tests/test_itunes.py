"""Apple Music catalog (iTunes Search API), with Apple's answers faked."""

from __future__ import annotations

import pytest

from services import itunes
from services.errors import CatalogUnavailable
from validation import parse_catalog_url

ART = "https://is1-ssl.mzstatic.com/image/thumb/Music/v4/aa/cover.jpg/100x100bb.jpg"


def song(track_id, name, number, disc=1, **extra):
    return {"wrapperType": "track", "kind": "song", "trackId": track_id, "trackName": name, "artistName": "M83",
            "collectionId": 77, "collectionName": "Hurry Up - EP", "trackNumber": number, "discNumber": disc,
            "trackCount": 3, "trackTimeMillis": 240_000, "releaseDate": "2011-08-16T07:00:00Z",
            "primaryGenreName": "Electronic", "artworkUrl100": ART,
            "trackViewUrl": "https://music.apple.com/us/album/x/77?i=1&uo=4", **extra}


ALBUM = {"wrapperType": "collection", "collectionId": 77, "collectionName": "Hurry Up - EP", "artistName": "M83",
         "trackCount": 3, "releaseDate": "2011-08-16T07:00:00Z", "artworkUrl100": ART}


class Resp:
    def __init__(self, status, results=None):
        self.status_code, self._results = status, results or []

    def json(self):
        return {"resultCount": len(self._results), "results": self._results}


@pytest.fixture
def apple(monkeypatch):
    itunes.clear_cache()
    itunes._sent.clear()
    calls = []
    answers = {}

    def get(url, params=None, timeout=None, headers=None):
        calls.append((url, dict(params)))
        assert "github.com/soggy8/musikat" in headers["User-Agent"]
        status, results = answers.get(params.get("id") or params.get("entity"), (200, []))
        return Resp(status, results)

    monkeypatch.setattr(itunes.requests, "get", get)
    return calls, answers


def test_song_details(apple):
    calls, answers = apple
    answers["5"] = (200, [song(5, "Midnight City", 2, collectionArtistName="Various Artists")])
    t = itunes.ITunesService().get_track_details("5")
    assert t["name"] == "Midnight City" and t["artist"] == "M83" and t["album_artist"] == "Various Artists"
    assert t["album"] == "Hurry Up"  # " - EP" is Apple's label, not the album's name
    assert (t["track_number"], t["disc_number"], t["total_tracks"]) == (2, 1, 3)
    assert t["album_art"].endswith("/1000x1000bb.jpg")
    assert t["release_date"] == "2011-08-16" and t["genre"] == "Electronic"
    assert t["external_url"] == "https://music.apple.com/us/album/x/77?i=1"
    assert calls[0][1]["country"] == "us"


def test_album_tracks_in_disc_order(apple):
    _, answers = apple
    answers["77"] = (200, [ALBUM, song(3, "C", 1, disc=2), song(2, "B", 2), song(1, "A", 1)])
    album = itunes.ITunesService().get_album_details("77")
    assert [t["name"] for t in album["tracks"]] == ["A", "B", "C"]
    assert album["name"] == "Hurry Up" and album["total_tracks"] == 3
    assert {t["album_artist"] for t in album["tracks"]} == {"M83"}


def test_bad_ids_are_not_sent(apple):
    calls, _ = apple
    svc = itunes.ITunesService()
    assert svc.get_track_details("abc") is None and svc.get_album_details("1;2") is None
    assert svc.get_playlist_details("1") is None
    assert calls == []


def test_answers_are_cached(apple):
    calls, answers = apple
    answers["5"] = (200, [song(5, "Midnight City", 2)])
    svc = itunes.ITunesService()
    svc.get_track_details("5")
    svc.get_track_details("5")
    assert len(calls) == 1


@pytest.mark.parametrize("status", [403, 429])
def test_apple_refusing_is_reported_as_busy(apple, status):
    _, answers = apple
    answers["song"] = (status, [])
    with pytest.raises(CatalogUnavailable, match="busy"):
        itunes.ITunesService().search_tracks("anything")


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    slept = []

    def sleep(sec):
        slept.append(sec)
        now[0] += sec

    monkeypatch.setattr(itunes.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(itunes.time, "sleep", sleep)
    return now, slept


def test_waits_briefly_for_a_free_slot(apple, clock):
    now, slept = clock
    svc = itunes.ITunesService()
    for i in range(20):  # one every 2 s
        svc.search_tracks(f"query {i}")
        now[0] += 2
    assert not slept
    now[0] += 15  # the oldest request was 55 s ago
    svc.search_tracks("one more")
    assert len(slept) == 1 and 5 <= slept[0] < 6


def test_gives_up_when_the_next_slot_is_far_off(apple, clock):
    calls, _ = apple
    svc = itunes.ITunesService()
    for i in range(20):  # all at once
        svc.search_tracks(f"query {i}")
    with pytest.raises(CatalogUnavailable, match="busy"):
        svc.search_tracks("one more")
    assert len(calls) == 20


@pytest.mark.parametrize("url,expected", [
    ("https://music.apple.com/us/album/midnight-city/1674216738?i=1674217008", ("track", "1674217008")),
    ("https://music.apple.com/gb/album/hurry-up-were-dreaming/1674216738", ("album", "1674216738")),
    ("https://music.apple.com/us/song/midnight-city/1674217008", ("track", "1674217008")),
    ("https://music.apple.com/us/artist/m83/46086389", ("artist", "46086389")),
    ("https://itunes.apple.com/us/album/x/123?i=456&uo=4", ("track", "456")),
])
def test_apple_music_links(url, expected):
    parsed = parse_catalog_url(url)
    assert parsed["provider"] == "apple" and (parsed["type"], parsed["id"]) == expected


def test_apple_playlist_links_are_not_catalog_links():
    assert parse_catalog_url("https://music.apple.com/us/playlist/todays-hits/pl.f4d106fed2bd41149aaacabb233eb5eb") is None
