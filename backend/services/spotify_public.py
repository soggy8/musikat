"""Spotify songs, albums and playlists without the Web API.

Since 2026 the Web API needs Premium on the developer app's owner and gives
Development Mode apps only the playlists that owner made, so Musikat falls back
to this when the API refuses. SpotifyScraper reads Spotify's public embed page
(which lists only the first 100 songs of a playlist) and, with the anonymous
token on that page, the web player's own API for the rest. That API is not
Spotify's public one: it can change without notice, and when it does
SpotifyScraper quietly returns only what the embed page had. Musikat turns that
into SpotifyChanged instead of downloading part of a playlist.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from typing import Dict, List, Optional

from services.errors import CatalogUnavailable

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0"
ALBUM_CACHE_SIZE = 256

CHANGED = (
    "Spotify changed how its web player lists songs, so Musikat can't read this {kind} "
    "without Spotify's API right now. Update Musikat (or the spotifyscraper package), "
    "or use a Deezer link instead."
)


class SpotifyChanged(CatalogUnavailable):
    """Spotify's pages no longer have the shape SpotifyScraper expects."""


class _Warnings(logging.Handler):
    """Collects spotify_scraper's warnings from one thread: they are how it says
    it fell back to the embed page or stopped paging early."""

    def __init__(self):
        super().__init__(logging.WARNING)
        self.thread = threading.get_ident()
        self.messages: List[str] = []

    def emit(self, record):
        if record.thread == self.thread:
            self.messages.append(record.getMessage())


_lock = threading.Lock()
_client = None
_albums: "OrderedDict[str, object]" = OrderedDict()
_albums_lock = threading.Lock()


def _get_client():
    global _client
    if _client is None:
        from spotify_scraper import RateLimit, SpotifyClient
        from spotify_scraper.http.ratelimit import PARTNER_API_HOST

        _client = SpotifyClient(
            user_agent=USER_AGENT,
            timeout=15.0,
            # Unthrottled by default; a few requests a second is plenty for paging
            host_rate_limits={PARTNER_API_HOST: RateLimit(per_second=4.0, burst=4)},
        )
    return _client


def _fetch(kind: str, method: str, item_id: str, **kwargs):
    """Call SpotifyClient.<method>. None if Spotify has no such item; raises
    CatalogUnavailable (SpotifyChanged when the pages changed) otherwise."""
    from spotify_scraper import errors

    logger = logging.getLogger("spotify_scraper")
    seen = _Warnings()
    logger.addHandler(seen)
    try:
        with _lock:
            result = getattr(_get_client(), method)(item_id, **kwargs)
    except (errors.NotFoundError, errors.URLError):
        return None
    except (errors.ParsingError, errors.TokenError) as e:
        raise SpotifyChanged(CHANGED.format(kind=kind)) from e
    except errors.RateLimitedError as e:
        raise CatalogUnavailable("Spotify is limiting requests right now. Try again in a few minutes.") from e
    except errors.NetworkError as e:
        raise CatalogUnavailable(f"Spotify's public pages are not reachable: {e}") from e
    except errors.SpotifyScraperError as e:
        raise CatalogUnavailable(f"Spotify's public pages could not be read: {e}") from e
    finally:
        logger.removeHandler(seen)
    if seen.messages:
        # Only part of the songs (or none of the album and track data) came back
        print(f"Spotify public pages, {kind} {item_id}: {'; '.join(seen.messages)}")
        if kind != "song":
            raise SpotifyChanged(CHANGED.format(kind=kind))
    return result


def _art(images) -> Optional[str]:
    images = list(images or ())
    if not images:
        return None
    return max(images, key=lambda i: i.width or 0).url


def _date(value) -> str:
    return value.date().isoformat() if value else ""


def _artist_names(artists) -> List[str]:
    return [a.name for a in artists or () if a.name]


def _track(t, album_name: str = "", album_id: str = "", art: Optional[str] = None, release_date: str = "") -> Dict:
    names = _artist_names(t.artists)
    album = t.album
    return {
        "id": t.id,
        "name": t.name,
        "artists": names,
        "artist": ", ".join(names),
        "album": album.name if album else album_name,
        "album_id": album.id if album else album_id,
        "duration_ms": t.duration_ms or 0,
        "external_url": f"https://open.spotify.com/track/{t.id}",
        "preview_url": t.preview_url,
        "album_art": _art(t.images) or _art(album.images if album else ()) or art,
        "release_date": _date(t.release_date) or release_date,
    }


def _album(album_id: str):
    """Albums are cached: every song of an album being downloaded asks for it."""
    with _albums_lock:
        if album_id in _albums:
            _albums.move_to_end(album_id)
            return _albums[album_id]
    album = _fetch("album", "get_album", album_id)
    if album is not None:
        with _albums_lock:
            _albums[album_id] = album
            while len(_albums) > ALBUM_CACHE_SIZE:
                _albums.popitem(last=False)
    return album


def get_album_details(album_id: str) -> Optional[Dict]:
    album = _album(album_id)
    if album is None:
        return None
    names = _artist_names(album.artists)
    art, released = _art(album.images), _date(album.release_date)
    tracks = []
    for t in album.tracks:
        if not t.id:
            continue
        entry = _track(t, album.name, album.id, art, released)
        entry["track_number"] = t.track_number or len(tracks) + 1
        entry["disc_number"] = 1
        tracks.append(entry)
    return {
        "id": album.id,
        "name": album.name,
        "artist": ", ".join(names),
        "artists": names,
        "release_date": released,
        "total_tracks": album.total_tracks or len(tracks),
        "album_art": art,
        "external_url": f"https://open.spotify.com/album/{album.id}",
        "tracks": tracks,
    }


def get_playlist_details(playlist_id: str) -> Optional[Dict]:
    pl = _fetch("playlist", "get_playlist", playlist_id, max_tracks=None)
    if pl is None:
        return None
    # Episodes and songs no longer on Spotify are left out by SpotifyScraper
    tracks = [_track(entry.track) for entry in pl.tracks if entry.track and entry.track.id]
    return {
        "id": pl.id,
        "name": pl.name or "Playlist",
        "artist": pl.owner.name if pl.owner else "",
        "release_date": "",
        "total_tracks": len(tracks),
        "album_art": _art(pl.images),
        "external_url": f"https://open.spotify.com/playlist/{pl.id}",
        "tracks": tracks,
    }


def get_track_details(track_id: str) -> Optional[Dict]:
    t = _fetch("song", "get_track", track_id)
    if t is None or not t.id:
        return None
    out = _track(t)
    out.update({"track_number": t.track_number or 1, "disc_number": 1, "total_tracks": 0, "isrc": "",
                "album_artists": out["artists"][:1], "album_artist": out["artists"][0] if out["artists"] else ""})
    if t.album and t.album.id:
        try:
            album = _album(t.album.id)
        except CatalogUnavailable as e:  # the song can still be tagged without it
            print(f"Spotify public pages: album of {track_id} not read: {e}")
            album = None
        if album is not None:
            names = _artist_names(album.artists)
            if names:
                out["album_artists"], out["album_artist"] = names, ", ".join(names)
            out["total_tracks"] = album.total_tracks or len(album.tracks)
            out["release_date"] = out["release_date"] or _date(album.release_date)
            out["album_art"] = out["album_art"] or _art(album.images)
    return out


def clear_cache() -> None:
    with _albums_lock:
        _albums.clear()
