"""Deezer public API — no API key required for catalog search."""
import threading
import time
from typing import Dict, List, Optional

import requests

from services.errors import CatalogUnavailable, NotFound

BASE = "https://api.deezer.com"
# Deezer allows about 50 requests per 5 seconds and answers "Quota limit exceeded"
# (error code 4, HTTP 200) beyond that.
QUOTA_ERROR_CODE = 4
MAX_ATTEMPTS = 4


def _request_json(url: str, params: Optional[dict] = None) -> dict:
    """GET a Deezer API URL, waiting and retrying when rate limited or briefly down.

    Raises NotFound when Deezer has no such item (or the id is malformed) and
    CatalogUnavailable when Deezer can't be reached or keeps refusing.
    """
    for attempt in range(MAX_ATTEMPTS):
        last = attempt == MAX_ATTEMPTS - 1
        try:
            r = requests.get(url, params=params or {}, timeout=15)
        except (requests.ConnectionError, requests.Timeout) as e:
            if last:
                raise CatalogUnavailable("Deezer is not reachable (connection failed or timed out)") from e
            time.sleep(1 + attempt)
            continue
        if (r.status_code == 429 or r.status_code >= 500) and not last:
            time.sleep(2 + attempt * 2)
            continue
        if r.status_code == 404:
            raise NotFound(url)
        if r.status_code != 200:
            raise CatalogUnavailable(f"Deezer answered HTTP {r.status_code}")
        try:
            data = r.json()
        except ValueError as e:
            raise CatalogUnavailable("Deezer sent an unexpected response") from e
        if isinstance(data, dict) and data.get("error"):
            err = data["error"]
            if err.get("code") == QUOTA_ERROR_CODE:
                if not last:
                    time.sleep(2 + attempt * 2)
                    continue
                raise CatalogUnavailable("Deezer's request limit was reached; try again in a minute")
            # 800 "no data", 600 "invalid query" (malformed id) and the like
            raise NotFound(err.get("message", str(err)))
        return data
    raise CatalogUnavailable("Deezer request failed")


def _search(path: str, query: str, limit: int) -> List[dict]:
    try:
        data = _get(path, {"q": query, "limit": max(1, min(int(limit), 100))})
    except NotFound:  # Deezer answers odd queries with "invalid query"
        return []
    return data.get("data") or []


def _get(path: str, params: Optional[dict] = None) -> dict:
    url = f"{BASE}{path}" if path.startswith("/") else f"{BASE}/{path}"
    return _request_json(url, params)


# Album lookups repeat a lot (every track of an album, every search result's
# "already downloaded" check), and album data barely changes.
_ALBUM_TTL_SEC = 3600
_album_cache: Dict[str, tuple] = {}
_album_cache_lock = threading.Lock()


def _get_album(album_id: str) -> dict:
    now = time.monotonic()
    with _album_cache_lock:
        hit = _album_cache.get(album_id)
        if hit and now - hit[0] < _ALBUM_TTL_SEC:
            return hit[1]
    data = _get(f"/album/{album_id}")
    with _album_cache_lock:
        if len(_album_cache) > 1000:
            _album_cache.clear()
        _album_cache[album_id] = (now, data)
    return data


def clear_cache() -> None:
    with _album_cache_lock:
        _album_cache.clear()
        _tracks_cache.clear()


def _track_from_api(t: dict) -> Dict:
    artist = t.get("artist") or {}
    album = t.get("album") or {}
    artists = [artist["name"]] if artist.get("name") else []
    dur = int(t.get("duration") or 0) * 1000
    cover = album.get("cover_xl") or album.get("cover_big") or album.get("cover_medium")
    return {
        "id": str(t.get("id", "")),
        "name": t.get("title", "Unknown"),
        "artists": artists,
        "artist": artist.get("name", "Unknown"),
        "album": album.get("title", "Unknown"),
        "album_id": str(album.get("id", "")),
        "duration_ms": dur,
        "external_url": t.get("link", ""),
        "preview_url": t.get("preview"),
        "album_art": cover,
        "release_date": (t.get("release_date") or "")[:10],
        "isrc": t.get("isrc") or "",
        # Only /track/{id} and /album/{id}/tracks carry these; elsewhere they are absent.
        "track_position": int(t.get("track_position") or 0),
        "disc_number": int(t.get("disk_number") or 0),
    }


def _album_from_api(a: dict, artist_fallback: Optional[str] = None) -> Dict:
    artist = a.get("artist") or {}
    artist_name = artist.get("name") or artist_fallback or "Unknown"
    artists = [artist_name] if artist_name != "Unknown" else []
    cover = a.get("cover_xl") or a.get("cover_big") or a.get("cover_medium")
    return {
        "id": str(a.get("id", "")),
        "name": a.get("title", "Unknown"),
        "artist": artist_name,
        "artists": artists,
        "release_date": (a.get("release_date") or "")[:10],
        "total_tracks": int(a.get("nb_tracks") or 0),
        "album_art": cover,
        "external_url": a.get("link", ""),
    }


def _artist_from_api(a: dict) -> Dict:
    picture = a.get("picture_xl") or a.get("picture_big") or a.get("picture_medium")
    return {
        "id": str(a.get("id", "")),
        "name": a.get("name", "Unknown"),
        "artist_art": picture,
        "total_albums": int(a.get("nb_album") or 0),
        "external_url": a.get("link", ""),
    }


_tracks_cache: Dict[str, tuple] = {}


def _get_album_tracks(album_id: str) -> List[Dict]:
    """All tracks of an album, following Deezer's pagination (cached like albums)."""
    now = time.monotonic()
    with _album_cache_lock:
        hit = _tracks_cache.get(album_id)
        if hit and now - hit[0] < _ALBUM_TTL_SEC:
            return [dict(t) for t in hit[1]]
    tracks = _fetch_album_tracks(album_id)
    with _album_cache_lock:
        if len(_tracks_cache) > 1000:
            _tracks_cache.clear()
        _tracks_cache[album_id] = (now, tracks)
    return [dict(t) for t in tracks]


def _fetch_album_tracks(album_id: str) -> List[Dict]:
    tracks: List[Dict] = []
    data = _get(f"/album/{album_id}/tracks", {"limit": 100})
    while True:
        tracks.extend(_track_from_api(t) for t in data.get("data") or [])
        next_url = data.get("next")
        if not next_url or len(tracks) >= 1000:
            break
        data = _request_json(next_url)
    return tracks


def _get_all_pages(path: str, cap: int = 2000) -> List[Dict]:
    """Raw items of a paged Deezer list endpoint, following "next" links."""
    items: List[Dict] = []
    data = _get(path, {"limit": 100})
    while True:
        items.extend(data.get("data") or [])
        next_url = data.get("next")
        if not next_url or len(items) >= cap:
            break
        data = _request_json(next_url)
    return items[:cap]


class DeezerService:
    def search_tracks(self, query: str, limit: int = 20) -> List[Dict]:
        return [_track_from_api(t) for t in _search("/search/track", query, limit)]

    def get_track_details(self, track_id: str) -> Optional[Dict]:
        try:
            t = _get(f"/track/{track_id}")
        except NotFound:
            return None
        if not t or not t.get("id"):
            return None
        out = _track_from_api(t)
        out["album_artist"] = out["artist"]
        out["album_artists"] = list(out["artists"])
        out["track_number"] = out["track_position"] or 1
        out["disc_number"] = out["disc_number"] or 1
        # The track endpoint has no album artist, genre or track count. Without the
        # album artist, a compilation or a track with a featured lead artist lands
        # in its own folder and Navidrome splits the album.
        album_id = out.get("album_id")
        if album_id:
            try:
                album = _get_album(album_id)
            except Exception as e:
                print(f"Deezer album lookup error: {e}")
                album = None
            if album:
                album_artist = (album.get("artist") or {}).get("name")
                if album_artist:
                    out["album_artist"] = album_artist
                    out["album_artists"] = [album_artist]
                genres = [g.get("name") for g in (album.get("genres") or {}).get("data") or [] if g.get("name")]
                if genres:
                    out["genre"] = genres[0]
                if album.get("nb_tracks"):
                    out["total_tracks"] = int(album["nb_tracks"])
                if album.get("release_date"):
                    out["release_date"] = album["release_date"][:10]
        return out

    def search_albums(self, query: str, limit: int = 20) -> List[Dict]:
        return [_album_from_api(a) for a in _search("/search/album", query, limit)]

    def search_artists(self, query: str, limit: int = 20) -> List[Dict]:
        return [_artist_from_api(a) for a in _search("/search/artist", query, limit)]

    def get_artist_details(self, artist_id: str) -> Optional[Dict]:
        try:
            artist = _get(f"/artist/{artist_id}")
        except NotFound:
            return None
        if not artist or not artist.get("id"):
            return None
        name = artist.get("name", "Unknown")
        albums = [_album_from_api(a, artist_fallback=name) for a in _get_all_pages(f"/artist/{artist_id}/albums", cap=200)]
        out = _artist_from_api(artist)
        out["albums"] = albums
        if not out["total_albums"]:
            out["total_albums"] = len(albums)
        return out

    def get_album_details(self, album_id: str) -> Optional[Dict]:
        try:
            album = _get_album(album_id)
        except NotFound:
            return None
        if not album or not album.get("id"):
            return None
        artist = album.get("artist") or {}
        artists = [artist["name"]] if artist.get("name") else []
        cover = album.get("cover_xl") or album.get("cover_big") or album.get("cover_medium")
        release_date = (album.get("release_date") or "")[:10]

        # /album/{id} embeds at most 25 tracks and gives no "next" link, so larger
        # albums must be read from /album/{id}/tracks, which pages properly.
        embedded = (album.get("tracks") or {}).get("data") or []
        tracks = [_track_from_api(t) for t in embedded]
        nb_tracks = int(album.get("nb_tracks") or 0)
        if nb_tracks > len(embedded):
            try:
                full = _get_album_tracks(album_id)
                if len(full) >= len(tracks):
                    tracks = full
            except NotFound as e:
                # A failed lookup (CatalogUnavailable) is raised instead: falling back
                # would quietly download only the first 25 tracks.
                print(f"Deezer album tracks lookup error: {e}")

        for i, tr in enumerate(tracks, start=1):
            tr["track_number"] = tr.get("track_position") or i
            tr["disc_number"] = tr.get("disc_number") or 1
            tr["album"] = album.get("title", tr.get("album", "Unknown"))
            tr["album_id"] = str(album.get("id", ""))
            tr["album_art"] = cover
            tr["release_date"] = release_date

        return {
            "id": str(album["id"]),
            "name": album.get("title", "Unknown"),
            "artist": artist.get("name", "Unknown"),
            "artists": artists,
            "release_date": release_date,
            "total_tracks": len(tracks),
            "album_art": cover,
            "external_url": album.get("link", ""),
            "tracks": tracks,
        }

    def get_playlist_details(self, playlist_id: str) -> Optional[Dict]:
        try:
            pl = _get(f"/playlist/{playlist_id}")
        except NotFound:
            return None
        if not pl or not pl.get("id"):
            return None
        try:
            raw = _get_all_pages(f"/playlist/{playlist_id}/tracks")
        except NotFound as e:
            print(f"Deezer playlist tracks lookup error: {e}")
            raw = (pl.get("tracks") or {}).get("data") or []
        # Tracks removed from Deezer stay in playlists with readable=false
        tracks = [_track_from_api(t) for t in raw if t.get("id") and t.get("readable", True)]
        return {
            "id": str(pl["id"]),
            "name": pl.get("title", "Playlist"),
            "artist": (pl.get("creator") or {}).get("name", ""),
            "release_date": "",
            "total_tracks": len(tracks),
            "album_art": pl.get("picture_xl") or pl.get("picture_big") or pl.get("picture_medium"),
            "external_url": pl.get("link", ""),
            "tracks": tracks,
        }

    def get_track_by_isrc(self, isrc: str) -> Optional[Dict]:
        """Exact catalog track for an ISRC, or None."""
        try:
            t = _get(f"/track/isrc:{isrc}")
        except NotFound:
            return None
        return _track_from_api(t) if t and t.get("id") else None
