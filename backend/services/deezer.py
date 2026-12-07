"""Deezer public API — no API key required for catalog search."""
import requests
from typing import List, Dict, Optional
import sys
import os

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BASE = "https://api.deezer.com"


def _get(path: str, params: Optional[dict] = None) -> dict:
    url = f"{BASE}{path}" if path.startswith("/") else f"{BASE}/{path}"
    r = requests.get(url, params=params or {}, timeout=15)
    r.raise_for_status()
    data = r.json()
    if isinstance(data, dict) and data.get("error"):
        err = data["error"]
        raise RuntimeError(err.get("message", str(err)))
    return data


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


def _get_album_tracks(album_id: str) -> List[Dict]:
    """All tracks of an album, following Deezer's pagination."""
    tracks: List[Dict] = []
    data = _get(f"/album/{album_id}/tracks", {"limit": 100})
    while True:
        tracks.extend(_track_from_api(t) for t in data.get("data") or [])
        next_url = data.get("next")
        if not next_url or len(tracks) >= 1000:
            break
        r = requests.get(next_url, timeout=15)
        r.raise_for_status()
        data = r.json()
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
        r = requests.get(next_url, timeout=15)
        r.raise_for_status()
        data = r.json()
    return items[:cap]


class DeezerService:
    def search_tracks(self, query: str, limit: int = 20) -> List[Dict]:
        limit = max(1, min(int(limit), 100))
        data = _get("/search/track", {"q": query, "limit": limit})
        items = data.get("data") or []
        return [_track_from_api(t) for t in items]

    def get_track_details(self, track_id: str) -> Optional[Dict]:
        try:
            t = _get(f"/track/{track_id}")
        except Exception as e:
            print(f"Deezer track lookup error: {e}")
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
                album = _get(f"/album/{album_id}")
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
        limit = max(1, min(int(limit), 100))
        data = _get("/search/album", {"q": query, "limit": limit})
        items = data.get("data") or []
        albums = []
        for a in items:
            artist = a.get("artist") or {}
            artists = [artist["name"]] if artist.get("name") else []
            cover = a.get("cover_xl") or a.get("cover_big") or a.get("cover_medium")
            albums.append({
                "id": str(a.get("id", "")),
                "name": a.get("title", "Unknown"),
                "artist": artist.get("name", "Unknown"),
                "artists": artists,
                "release_date": (a.get("release_date") or "")[:10],
                "total_tracks": int(a.get("nb_tracks") or 0),
                "album_art": cover,
                "external_url": a.get("link", ""),
            })
        return albums

    def get_album_details(self, album_id: str) -> Optional[Dict]:
        try:
            album = _get(f"/album/{album_id}")
        except Exception as e:
            print(f"Deezer album lookup error: {e}")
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
            except Exception as e:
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
        except Exception as e:
            print(f"Deezer playlist lookup error: {e}")
            return None
        if not pl or not pl.get("id"):
            return None
        try:
            raw = _get_all_pages(f"/playlist/{playlist_id}/tracks")
        except Exception as e:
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
