"""Apple Music catalog through Apple's public iTunes Search API: no account or key.

Apple allows about 20 requests a minute per address, so answers are cached and a
refusal is reported as "busy" instead of retried in a loop. The API has no ISRCs
(so no MusicBrainz lookup for these songs), no artist pictures and no playlists.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Dict, List, Optional

import requests

import config
from services.errors import CatalogUnavailable

BASE = "https://itunes.apple.com"
USER_AGENT = "Musikat (https://github.com/soggy8/musikat)"
CACHE_TTL_SEC = 3600
CACHE_MAX = 500
RATE_PER_MIN = 20
MAX_WAIT_SEC = 20  # longer than this and the user is better told to try again
BUSY = "Apple Music's catalog is busy (it allows about 20 searches a minute); try again in a minute"

_cache: Dict[tuple, tuple] = {}
_cache_lock = threading.Lock()
_sent: List[float] = []  # times of the requests in the last minute
_rate_lock = threading.Lock()


def _take_turn() -> None:
    """Keep under Apple's limit: wait for a free slot, or give up when it is far off."""
    with _rate_lock:
        now = time.monotonic()
        while _sent and now - _sent[0] > 60:
            _sent.pop(0)
        if len(_sent) >= RATE_PER_MIN:
            wait = 60 - (now - _sent[0]) + 0.1
            if wait > MAX_WAIT_SEC:
                raise CatalogUnavailable(BUSY)
            time.sleep(wait)
            _sent.pop(0)
            now = time.monotonic()
        _sent.append(now)


def _get(path: str, params: Dict) -> List[Dict]:
    params = {**params, "country": config.ITUNES_COUNTRY}
    key = (path, tuple(sorted(params.items())))
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_TTL_SEC:
            return hit[1]
    _take_turn()
    try:
        r = requests.get(f"{BASE}{path}", params=params, timeout=15, headers={"User-Agent": USER_AGENT})
    except (requests.ConnectionError, requests.Timeout) as e:
        raise CatalogUnavailable("Apple Music is not reachable (connection failed or timed out)") from e
    if r.status_code in (403, 429):
        raise CatalogUnavailable(BUSY)
    if r.status_code != 200:
        raise CatalogUnavailable(f"Apple Music answered HTTP {r.status_code}")
    try:
        results = r.json().get("results") or []
    except ValueError as e:
        raise CatalogUnavailable("Apple Music sent an unexpected response") from e
    with _cache_lock:
        if len(_cache) >= CACHE_MAX:
            for k in sorted(_cache, key=lambda k: _cache[k][0])[: CACHE_MAX // 5]:
                del _cache[k]
        _cache[key] = (now, results)
    return results


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def _numeric(item_id: str) -> Optional[str]:
    item_id = str(item_id or "").strip()
    return item_id if item_id.isdigit() else None


def _art(url: Optional[str]) -> Optional[str]:
    """The 100 px cover link, asked for at 1000 px (Apple scales it on request)."""
    return re.sub(r"/\d+x\d+bb\.(jpg|png)$", r"/1000x1000bb.\1", url) if url else None


def _clean_album(name: str) -> str:
    """Apple adds " - Single" and " - EP" to release names."""
    return re.sub(r" - (Single|EP)$", "", name or "").strip() or name


def _track(t: Dict) -> Dict:
    artist = t.get("artistName") or "Unknown"
    album_artist = t.get("collectionArtistName") or artist
    return {
        "id": str(t.get("trackId", "")),
        "name": t.get("trackName") or "Unknown",
        "artist": artist,
        "artists": [artist] if artist != "Unknown" else [],
        "album": _clean_album(t.get("collectionName") or "Unknown"),
        "album_id": str(t.get("collectionId") or ""),
        "album_artist": album_artist,
        "album_artists": [album_artist],
        "duration_ms": int(t.get("trackTimeMillis") or 0),
        "external_url": (t.get("trackViewUrl") or "").split("&uo=")[0],
        "preview_url": t.get("previewUrl"),
        "album_art": _art(t.get("artworkUrl100")),
        "release_date": (t.get("releaseDate") or "")[:10],
        "isrc": "",
        "genre": t.get("primaryGenreName") or "",
        "track_number": int(t.get("trackNumber") or 1),
        "disc_number": int(t.get("discNumber") or 1),
        "total_tracks": int(t.get("trackCount") or 0),
    }


def _album(a: Dict) -> Dict:
    artist = a.get("artistName") or "Unknown"
    return {
        "id": str(a.get("collectionId", "")),
        "name": _clean_album(a.get("collectionName") or "Unknown"),
        "artist": artist,
        "artists": [artist] if artist != "Unknown" else [],
        "release_date": (a.get("releaseDate") or "")[:10],
        "total_tracks": int(a.get("trackCount") or 0),
        "album_art": _art(a.get("artworkUrl100")),
        "external_url": (a.get("collectionViewUrl") or "").split("?uo=")[0],
    }


def _artist(a: Dict) -> Dict:
    return {
        "id": str(a.get("artistId", "")),
        "name": a.get("artistName") or "Unknown",
        "artist_art": None,
        "total_albums": 0,
        "external_url": (a.get("artistLinkUrl") or a.get("artistViewUrl") or "").split("?uo=")[0],
    }


def _songs(results: List[Dict]) -> List[Dict]:
    return [r for r in results if r.get("wrapperType") == "track" and r.get("kind") == "song"]


class ITunesService:
    def search_tracks(self, query: str, limit: int = 20) -> List[Dict]:
        return [_track(t) for t in _songs(_get("/search", {"term": query, "entity": "song", "limit": limit}))]

    def search_albums(self, query: str, limit: int = 20) -> List[Dict]:
        results = _get("/search", {"term": query, "entity": "album", "limit": limit})
        return [_album(a) for a in results if a.get("wrapperType") == "collection"]

    def search_artists(self, query: str, limit: int = 20) -> List[Dict]:
        results = _get("/search", {"term": query, "entity": "musicArtist", "limit": limit})
        return [_artist(a) for a in results if a.get("wrapperType") == "artist"]

    def get_track_details(self, track_id: str) -> Optional[Dict]:
        if not _numeric(track_id):
            return None
        songs = _songs(_get("/lookup", {"id": track_id}))
        return _track(songs[0]) if songs else None

    def get_album_details(self, album_id: str) -> Optional[Dict]:
        if not _numeric(album_id):
            return None
        results = _get("/lookup", {"id": album_id, "entity": "song", "limit": 200})
        head = next((r for r in results if r.get("wrapperType") == "collection"), None)
        if not head:
            return None
        album = _album(head)
        tracks = [_track(t) for t in _songs(results)]
        tracks.sort(key=lambda t: (t["disc_number"], t["track_number"]))
        for t in tracks:
            t["album"] = album["name"]  # the same name on every track, as Navidrome groups by it
            t["album_art"] = album["album_art"] or t["album_art"]
            t["album_artist"] = album["artist"]
            t["album_artists"] = [album["artist"]]
        album["tracks"] = tracks
        album["total_tracks"] = len(tracks) or album["total_tracks"]
        return album

    def get_artist_details(self, artist_id: str) -> Optional[Dict]:
        if not _numeric(artist_id):
            return None
        results = _get("/lookup", {"id": artist_id, "entity": "album", "limit": 200})
        head = next((r for r in results if r.get("wrapperType") == "artist"), None)
        if not head:
            return None
        out = _artist(head)
        albums = [_album(a) for a in results if a.get("wrapperType") == "collection"]
        albums.sort(key=lambda a: a["release_date"], reverse=True)
        out["albums"] = albums
        out["total_albums"] = len(albums)
        return out

    def get_playlist_details(self, playlist_id: str) -> Optional[Dict]:
        return None  # Apple Music playlists need a paid developer account

    def get_track_by_isrc(self, isrc: str) -> Optional[Dict]:
        return None  # the iTunes Search API has no ISRCs
