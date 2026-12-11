"""Spotify songs, albums and playlists from Spotify's public pages (SpotifyScraper)
when the Web API refuses, as it does without Premium on the app owner."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import pytest
from spotify_scraper import errors
from spotify_scraper.models.album import Album
from spotify_scraper.models.common import AlbumRef, ArtistRef, Image, UserRef
from spotify_scraper.models.playlist import Playlist, PlaylistTrack
from spotify_scraper.models.track import Track
from spotipy.exceptions import SpotifyException

from services import spotify_public
from services.errors import CatalogUnavailable
from services.spotify import SpotifyService

REAL_FETCH = spotify_public._fetch  # conftest replaces it with an offline stub per test
COVER = (Image(url="small", width=64, height=64), Image(url="big", width=640, height=640))
ALBUM_REF = AlbumRef(id="alb", uri="spotify:album:alb", name="Little Queen", images=COVER)


def track(i, album=ALBUM_REF):
    return Track(id=f"t{i}", uri=f"spotify:track:t{i}", name=f"Song {i}", duration_ms=1000 + i, explicit=False,
                 playable=True, preview_url=None, artists=(ArtistRef(name="Heart"), ArtistRef(name="Guest")),
                 images=(), release_date=None, album=album, track_number=i + 1)


ALBUM = Album(id="alb", uri="spotify:album:alb", name="Little Queen", album_type="ALBUM", images=COVER,
              release_date=datetime(1977, 5, 14, tzinfo=timezone.utc), artists=(ArtistRef(name="Heart"),),
              total_tracks=10, tracks=tuple(track(i, album=None) for i in range(10)))


class FakeClient:
    """Stands in for spotify_scraper.SpotifyClient."""

    def __init__(self, warn=None, raises=None):
        self.warn, self.raises, self.calls = warn, raises, []

    def _answer(self, method, value):
        self.calls.append((method, value))
        if self.warn:
            logging.getLogger("spotify_scraper").warning(self.warn)
        if self.raises:
            raise self.raises

    def get_playlist(self, value, max_tracks=100):
        self._answer("get_playlist", value)
        assert max_tracks is None  # all of them, not the library's default 100
        # 350 songs; one entry is an episode the library already dropped to no track
        tracks = tuple(PlaylistTrack(track=track(i)) for i in range(350))
        return Playlist(id=value, uri=f"spotify:playlist:{value}", name="Big one", owner=UserRef(name="someone"),
                        images=COVER, total_tracks=351, tracks=tracks)

    def get_album(self, value):
        self._answer("get_album", value)
        return ALBUM

    def get_track(self, value):
        self._answer("get_track", value)
        return track(3)


@pytest.fixture
def pages(monkeypatch):
    monkeypatch.setattr(spotify_public, "_fetch", REAL_FETCH)

    def use(client):
        monkeypatch.setattr(spotify_public, "_get_client", lambda: client)
        return client

    return use


def test_playlist_has_every_song(pages):
    pages(FakeClient())
    pl = spotify_public.get_playlist_details("pl1")
    assert pl["name"] == "Big one" and pl["artist"] == "someone" and pl["album_art"] == "big"
    assert len(pl["tracks"]) == pl["total_tracks"] == 350
    first = pl["tracks"][0]
    assert first["id"] == "t0" and first["artist"] == "Heart, Guest" and first["artists"] == ["Heart", "Guest"]
    assert first["album"] == "Little Queen" and first["album_id"] == "alb" and first["album_art"] == "big"
    assert first["external_url"] == "https://open.spotify.com/track/t0"


def test_album_details(pages):
    pages(FakeClient())
    album = spotify_public.get_album_details("alb")
    assert album["artist"] == "Heart" and album["release_date"] == "1977-05-14" and album["total_tracks"] == 10
    assert [t["track_number"] for t in album["tracks"]] == list(range(1, 11))
    assert album["tracks"][0]["album"] == "Little Queen" and album["tracks"][0]["album_art"] == "big"


def test_song_details_take_the_album_artist_from_its_album(pages):
    client = pages(FakeClient())
    song = spotify_public.get_track_details("t3")
    assert song["album_artist"] == "Heart" and song["artist"] == "Heart, Guest"
    assert song["track_number"] == 4 and song["total_tracks"] == 10 and song["release_date"] == "1977-05-14"
    spotify_public.get_track_details("t3")
    assert client.calls.count(("get_album", "alb")) == 1  # cached for the album's other songs


def test_only_part_of_a_playlist_is_an_error_not_a_short_download(pages):
    pages(FakeClient(warn="Tier-1 playlist fetch degraded to embed page: unknown hash"))
    with pytest.raises(spotify_public.SpotifyChanged, match="Spotify changed how its web player lists songs"):
        spotify_public.get_playlist_details("pl1")


def test_changed_pages_give_a_clear_error(pages):
    pages(FakeClient(raises=errors.ParsingError("no __NEXT_DATA__")))
    with pytest.raises(spotify_public.SpotifyChanged, match="can't read this album"):
        spotify_public.get_album_details("alb")


def test_unknown_or_private_is_none(pages):
    pages(FakeClient(raises=errors.NotFoundError("gone")))
    assert spotify_public.get_playlist_details("private") is None


def test_rate_limited_says_so(pages):
    pages(FakeClient(raises=errors.RateLimitedError("429", retry_after=60)))
    with pytest.raises(CatalogUnavailable, match="limiting requests"):
        spotify_public.get_playlist_details("pl1")


# --- SpotifyService: the API first, the public pages when it refuses ---

PREMIUM = SpotifyException(403, -1, "https://api.spotify.com/v1/x:\n Active premium subscription required for the owner of the app.")


class Api:
    def __init__(self, error=None, playlist=None):
        self.error, self.playlist_answer, self.calls = error, playlist, 0

    def _answer(self, value):
        self.calls += 1
        if self.error:
            raise self.error
        return value

    def playlist(self, playlist_id):
        return self._answer(self.playlist_answer)

    def track(self, track_id):
        return self._answer(None)


def service(api):
    svc = SpotifyService.__new__(SpotifyService)
    svc.client = api
    return svc


@pytest.fixture
def public(monkeypatch):
    seen = []
    monkeypatch.setattr(spotify_public, "get_playlist_details",
                        lambda pid: seen.append(pid) or {"id": pid, "tracks": [{"id": "t"}]})
    monkeypatch.setattr(spotify_public, "get_track_details", lambda tid: seen.append(tid) or {"id": tid})
    return seen


def test_premium_refusal_uses_the_public_pages_and_rests_the_api(public):
    api = Api(error=PREMIUM)
    svc = service(api)
    assert svc.get_playlist_details("pl1")["tracks"] == [{"id": "t"}]
    assert svc.get_track_details("s1") == {"id": "s1"}
    assert api.calls == 1 and public == ["pl1", "s1"]  # the API isn't asked again for a while


def test_withheld_playlist_uses_the_public_pages(public):
    # Development Mode apps get playlists of other users without their songs
    svc = service(Api(playlist={"id": "pl2", "name": "Theirs"}))
    assert svc.get_playlist_details("pl2")["id"] == "pl2" and public == ["pl2"]
    assert svc._api_usable()  # that's about this playlist, not the API


def test_playlist_the_api_cant_see_uses_the_public_pages(public):
    # Spotify's own playlists answer 404 to apps
    assert service(Api(error=SpotifyException(404, -1, "not found"))).get_playlist_details("37i9dQ")["id"] == "37i9dQ"


def test_both_failing_gives_both_reasons(monkeypatch):
    def changed(pid):
        raise spotify_public.SpotifyChanged("Spotify changed how its web player lists songs")

    monkeypatch.setattr(spotify_public, "get_playlist_details", changed)
    with pytest.raises(spotify_public.SpotifyChanged, match="web player lists songs.*Active premium"):
        service(Api(error=PREMIUM)).get_playlist_details("pl1")
