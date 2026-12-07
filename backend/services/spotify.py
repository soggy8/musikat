import spotipy
from spotipy.oauth2 import SpotifyClientCredentials
from typing import List, Dict, Optional
import sys
import os
import time

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config

# Since February 2026, Spotify rejects search requests from Development Mode apps
# with limit > 10 ("Invalid limit"). Larger result sets must be paged with offset.
SEARCH_PAGE_SIZE = 10
SEARCH_MAX_RESULTS = 50


class SpotifyService:
    def __init__(self):
        if not config.SPOTIFY_CLIENT_ID or not config.SPOTIFY_CLIENT_SECRET:
            raise ValueError(
                "Spotify credentials not configured. Set SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET"
            )
        self._init_client()

    def _init_client(self):
        """Initialize or reinitialize the Spotify client (used on startup and after stale connections)."""
        client_credentials_manager = SpotifyClientCredentials(
            client_id=config.SPOTIFY_CLIENT_ID,
            client_secret=config.SPOTIFY_CLIENT_SECRET,
            requests_timeout=15,
        )
        self.client = spotipy.Spotify(
            client_credentials_manager=client_credentials_manager,
            requests_timeout=15,
            retries=3,
        )

    def _call(self, func, *args, **kwargs):
        """Call a Spotify API function, reinitializing the client on connection/timeout errors."""
        try:
            return func(*args, **kwargs)
        except Exception as e:
            msg = str(e).lower()
            if not any(k in msg for k in ('timeout', 'timed out', 'connection', 'remotedisconnected', 'broken pipe')):
                raise
            print(f"Spotify connection error, reinitializing client: {e}")
            self._init_client()
            for attempt in range(3):
                try:
                    return func(*args, **kwargs)
                except Exception as retry_e:
                    retry_msg = str(retry_e).lower()
                    if attempt < 2 and any(k in retry_msg for k in ('timeout', 'timed out', 'connection')):
                        print(f"Retry {attempt + 1} failed, waiting before next attempt: {retry_e}")
                        time.sleep(2 ** attempt)
                        continue
                    raise

    def _search_items(self, query: str, search_type: str, limit: int) -> List[Dict]:
        """Run a search, paging in chunks Spotify accepts, until `limit` items are collected."""
        key = f"{search_type}s"
        limit = max(1, min(int(limit or 20), SEARCH_MAX_RESULTS))
        items: List[Dict] = []
        offset = 0
        while len(items) < limit:
            page_size = min(SEARCH_PAGE_SIZE, limit - len(items))
            results = self._call(
                self.client.search, q=query, type=search_type,
                limit=page_size, offset=offset, market='MX',
            )
            page = results[key]
            batch = page.get("items") or []
            # Spotify occasionally returns null entries in search results
            items.extend(item for item in batch if item)
            if len(batch) < page_size or not page.get("next"):
                break
            offset += page_size
        return items[:limit]

    def search_tracks(self, query: str, limit: int = 20) -> List[Dict]:
        """Search for tracks on Spotify"""
        try:
            tracks = []
            for item in self._search_items(query, 'track', limit):
                tracks.append({
                    "id": item["id"],
                    "name": item["name"],
                    "artists": [artist["name"] for artist in item["artists"]],
                    "artist": ", ".join([artist["name"] for artist in item["artists"]]),
                    "album": item["album"]["name"],
                    "album_id": item["album"]["id"],
                    "duration_ms": item["duration_ms"],
                    "external_url": item["external_urls"]["spotify"],
                    "preview_url": item.get("preview_url"),
                    "album_art": item["album"]["images"][0]["url"] if item["album"]["images"] else None,
                    "release_date": item["album"].get("release_date", ""),
                })
            return tracks
        except Exception as e:
            print(f"Spotify search error: {e}")
            raise

    def get_track_details(self, track_id: str) -> Optional[Dict]:
        try:
            track = self._call(self.client.track, track_id)
            return {
                "id": track["id"],
                "name": track["name"],
                "artists": [artist["name"] for artist in track["artists"]],
                "artist": ", ".join([artist["name"] for artist in track["artists"]]),
                "album_artists": [album_artist["name"] for album_artist in track["album"]["artists"]],
                "album_artist": ", ".join([album_artist["name"] for album_artist in track["album"]["artists"]]),
                "album": track["album"]["name"],
                "album_id": track["album"]["id"],
                "duration_ms": track["duration_ms"],
                "external_url": track["external_urls"]["spotify"],
                "preview_url": track.get("preview_url"),
                "track_number": track.get("track_number", 1),
                "disc_number": track.get("disc_number", 1),
                "total_tracks": track["album"].get("total_tracks", 0),
                "isrc": (track.get("external_ids") or {}).get("isrc", ""),
                "album_art": track["album"]["images"][0]["url"] if track["album"]["images"] else None,
                "release_date": track["album"].get("release_date", ""),
            }
        except Exception as e:
            print(f"Error fetching track details: {e}")
            return None

    def search_albums(self, query: str, limit: int = 20) -> List[Dict]:
        """Search for albums on Spotify"""
        try:
            albums = []
            for item in self._search_items(query, 'album', limit):
                albums.append({
                    "id": item["id"],
                    "name": item["name"],
                    "artist": ", ".join([artist["name"] for artist in item["artists"]]),
                    "artists": [artist["name"] for artist in item["artists"]],
                    "release_date": item.get("release_date", ""),
                    "total_tracks": item.get("total_tracks", 0),
                    "album_art": item["images"][0]["url"] if item["images"] else None,
                    "external_url": item["external_urls"]["spotify"],
                })
            return albums
        except Exception as e:
            print(f"Spotify album search error: {e}")
            raise

    def get_album_details(self, album_id: str) -> Optional[Dict]:
        try:
            album = self._call(self.client.album, album_id)

            # Get all tracks from the album (handle pagination for albums with >50 tracks)
            tracks = []
            for item in album["tracks"]["items"]:
                tracks.append({
                    "id": item["id"],
                    "name": item["name"],
                    "artists": [artist["name"] for artist in item["artists"]],
                    "artist": ", ".join([artist["name"] for artist in item["artists"]]),
                    "album": album["name"],
                    "album_id": album["id"],
                    "duration_ms": item["duration_ms"],
                    "track_number": item["track_number"],
                    "disc_number": item.get("disc_number", 1),
                    "external_url": item["external_urls"]["spotify"],
                    "preview_url": item.get("preview_url"),
                    "album_art": album["images"][0]["url"] if album["images"] else None,
                    "release_date": album.get("release_date", ""),
                })
            offset = len(tracks)
            if album["tracks"].get("next"):
                while True:
                    next_page = self._call(self.client.album_tracks, album_id, limit=50, offset=offset)
                    if not next_page["items"]:
                        break
                    for item in next_page["items"]:
                        tracks.append({
                            "id": item["id"],
                            "name": item["name"],
                            "artists": [artist["name"] for artist in item["artists"]],
                            "artist": ", ".join([artist["name"] for artist in item["artists"]]),
                            "album": album["name"],
                            "album_id": album["id"],
                            "duration_ms": item["duration_ms"],
                            "track_number": item["track_number"],
                            "disc_number": item.get("disc_number", 1),
                    "disc_number": item.get("disc_number", 1),
                            "external_url": item["external_urls"]["spotify"],
                            "preview_url": item.get("preview_url"),
                            "album_art": album["images"][0]["url"] if album["images"] else None,
                            "release_date": album.get("release_date", ""),
                        })
                    if not next_page.get("next"):
                        break
                    offset += 50
                    if offset >= 1000:
                        print(f"Warning: Stopped pagination at 1000 tracks for album {album_id}")
                        break

            return {
                "id": album["id"],
                "name": album["name"],
                "artist": ", ".join([artist["name"] for artist in album["artists"]]),
                "artists": [artist["name"] for artist in album["artists"]],
                "release_date": album.get("release_date", ""),
                "total_tracks": album.get("total_tracks", 0),
                "album_art": album["images"][0]["url"] if album["images"] else None,
                "external_url": album["external_urls"]["spotify"],
                "tracks": tracks,
            }
        except Exception as e:
            print(f"Error fetching album details: {e}")
            return None

    def get_playlist_details(self, playlist_id: str) -> Optional[Dict]:
        """Public playlist with all its tracks. Spotify's own editorial and algorithmic
        playlists are not available to API apps, so those return None."""
        try:
            pl = self._call(
                self.client.playlist, playlist_id,
                fields="id,name,owner(display_name),images,external_urls",
            )
            tracks: List[Dict] = []
            offset = 0
            while offset < 2000:
                page = self._call(self.client.playlist_items, playlist_id,
                                  limit=50, offset=offset, additional_types=("track",))
                for entry in page.get("items") or []:
                    item = (entry or {}).get("track")
                    # Skip episodes, local files and tracks removed from Spotify
                    if not item or item.get("type") != "track" or not item.get("id") or item.get("is_local"):
                        continue
                    album = item.get("album") or {}
                    images = album.get("images") or []
                    tracks.append({
                        "id": item["id"],
                        "name": item["name"],
                        "artists": [a["name"] for a in item["artists"]],
                        "artist": ", ".join(a["name"] for a in item["artists"]),
                        "album": album.get("name", ""),
                        "album_id": album.get("id", ""),
                        "duration_ms": item.get("duration_ms", 0),
                        "external_url": (item.get("external_urls") or {}).get("spotify", ""),
                        "preview_url": item.get("preview_url"),
                        "album_art": images[0]["url"] if images else None,
                        "release_date": album.get("release_date", ""),
                    })
                if not page.get("next"):
                    break
                offset += 50
            images = pl.get("images") or []
            return {
                "id": pl["id"],
                "name": pl.get("name", "Playlist"),
                "artist": (pl.get("owner") or {}).get("display_name", ""),
                "release_date": "",
                "total_tracks": len(tracks),
                "album_art": images[0]["url"] if images else None,
                "external_url": (pl.get("external_urls") or {}).get("spotify", ""),
                "tracks": tracks,
            }
        except Exception as e:
            print(f"Error fetching Spotify playlist: {e}")
            return None

    def get_track_by_isrc(self, isrc: str) -> Optional[Dict]:
        """Exact catalog track for an ISRC, or None."""
        try:
            items = self._search_items(f"isrc:{isrc}", "track", 1)
        except Exception:
            return None
        return {"id": items[0]["id"]} if items else None
