import spotipy
from spotipy.cache_handler import MemoryCacheHandler
from spotipy.exceptions import SpotifyException
from spotipy.oauth2 import SpotifyClientCredentials
from typing import List, Dict, Optional
import sys
import os
import time

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
from services.errors import CatalogUnavailable, NotFound
from services import spotify_public

PLAYLIST_WITHHELD = (
    "Spotify only lets this app read the songs of playlists made (or co-edited) by the "
    "Spotify account that owns the app. Use a Deezer link for this playlist instead."
)

# Since February 2026, Spotify rejects search requests from Development Mode apps
# with limit > 10 ("Invalid limit"). Larger result sets must be paged with offset.
SEARCH_PAGE_SIZE = 10
SEARCH_MAX_RESULTS = 50

# After the API refuses for want of Premium, songs, albums and playlists are read
# from Spotify's public pages without asking the API again for this long
API_BLOCK_SECONDS = 600


class SpotifyService:
    _api_blocked_until = 0.0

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
            # Keep the access token in memory; the default writes a .cache file into
            # whatever directory the server runs in (and fails in a read-only one).
            cache_handler=MemoryCacheHandler(),
        )
        self.client = spotipy.Spotify(
            client_credentials_manager=client_credentials_manager,
            requests_timeout=15,
            retries=3,
        )

    def _call(self, func, *args, **kwargs):
        """Call a Spotify API function. Raises NotFound for unknown ids and
        CatalogUnavailable (with Spotify's reason) when Spotify refuses or is down."""
        try:
            return self._call_retrying(func, *args, **kwargs)
        except SpotifyException as e:
            if e.http_status in (400, 404):  # 400: malformed id
                raise NotFound(str(e)) from e
            reason = (e.msg or "").split(":", 2)[-1].strip() or f"HTTP {e.http_status}"
            raise CatalogUnavailable(f"Spotify refused the request: {reason}") from e
        except (NotFound, CatalogUnavailable):
            raise
        except Exception as e:
            raise CatalogUnavailable(f"Spotify is not reachable: {type(e).__name__}") from e

    def _call_retrying(self, func, *args, **kwargs):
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
            kwargs = {"market": config.SPOTIFY_MARKET} if config.SPOTIFY_MARKET else {}
            results = self._call(
                self.client.search, q=query, type=search_type,
                limit=page_size, offset=offset, **kwargs,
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
        except NotFound:  # Spotify answers a malformed query with 400
            return []

    def _api_usable(self) -> bool:
        return time.monotonic() >= self._api_blocked_until

    def _with_public_fallback(self, kind: str, api_fn, public_fn, item_id: str, on_missing: bool = False):
        """api_fn(item_id), or the same from Spotify's public pages when the API
        refuses (or, with on_missing, finds nothing: it can't see Spotify's own
        playlists). Without Premium on the app owner, the API refuses everything."""
        api_error: Optional[CatalogUnavailable] = None
        if self._api_usable():
            try:
                result = api_fn(item_id)
                if result is not None or not on_missing:
                    return result
            except CatalogUnavailable as e:
                api_error = e
                if "premium" in str(e).lower():
                    SpotifyService._api_blocked_until = time.monotonic() + API_BLOCK_SECONDS
        try:
            result = public_fn(item_id)
        except CatalogUnavailable as e:
            if api_error:
                raise type(e)(f"{e} ({api_error})") from e
            raise
        return result

    def get_track_details(self, track_id: str) -> Optional[Dict]:
        return self._with_public_fallback("song", self._api_track_details, spotify_public.get_track_details, track_id)

    def get_album_details(self, album_id: str) -> Optional[Dict]:
        return self._with_public_fallback("album", self._api_album_details, spotify_public.get_album_details, album_id)

    def get_playlist_details(self, playlist_id: str) -> Optional[Dict]:
        """Playlist with all its tracks, from the API when it allows it and from
        Spotify's public pages otherwise (also for Spotify's own playlists, which
        the API doesn't show apps). None if it doesn't exist or is private."""
        return self._with_public_fallback("playlist", self._api_playlist_details,
                                          spotify_public.get_playlist_details, playlist_id, on_missing=True)

    def _api_track_details(self, track_id: str) -> Optional[Dict]:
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
        except NotFound:
            return None
        except CatalogUnavailable:
            raise
        except Exception as e:  # unexpected data
            print(f"Error fetching track details: {e}")
            return None

    @staticmethod
    def _album_from_api(item: dict) -> Optional[Dict]:
        if not item or not item.get("id"):
            return None
        images = item.get("images") or []
        artists = item.get("artists") or []
        return {
            "id": item["id"],
            "name": item.get("name", "Unknown"),
            "artist": ", ".join([artist["name"] for artist in artists]),
            "artists": [artist["name"] for artist in artists],
            "release_date": item.get("release_date", ""),
            "total_tracks": item.get("total_tracks", 0),
            "album_art": images[0]["url"] if images else None,
            "external_url": (item.get("external_urls") or {}).get("spotify", ""),
        }

    @staticmethod
    def _artist_from_api(item: dict) -> Optional[Dict]:
        if not item or not item.get("id"):
            return None
        images = item.get("images") or []
        return {
            "id": item["id"],
            "name": item.get("name", "Unknown"),
            "artist_art": images[0]["url"] if images else None,
            "total_albums": 0,
            "external_url": (item.get("external_urls") or {}).get("spotify", ""),
        }

    def search_albums(self, query: str, limit: int = 20) -> List[Dict]:
        """Search for albums on Spotify"""
        try:
            albums = [self._album_from_api(item) for item in self._search_items(query, 'album', limit)]
            return [a for a in albums if a]
        except NotFound:  # Spotify answers a malformed query with 400
            return []

    def search_artists(self, query: str, limit: int = 20) -> List[Dict]:
        try:
            artists = [self._artist_from_api(item) for item in self._search_items(query, 'artist', limit)]
            return [a for a in artists if a]
        except NotFound:
            return []

    def get_artist_details(self, artist_id: str) -> Optional[Dict]:
        """Artist with its albums and singles (up to 200)."""
        try:
            out = self._artist_from_api(self._call(self.client.artist, artist_id))
        except NotFound:
            return None
        if not out:
            return None
        albums: List[Dict] = []
        kwargs = {"country": config.SPOTIFY_MARKET} if config.SPOTIFY_MARKET else {}
        offset = 0
        try:
            while offset < 200:
                page = self._call(self.client.artist_albums, artist_id, album_type="album,single",
                                  limit=SEARCH_PAGE_SIZE, offset=offset, **kwargs)
                items = page.get("items") or []
                albums.extend(a for a in (self._album_from_api(i) for i in items) if a)
                if not page.get("next") or not items:
                    break
                offset += len(items)
        except Exception as e:  # still show the artist
            print(f"Error fetching artist albums: {e}")
        out["albums"] = albums
        out["total_albums"] = len(albums)
        return out

    def _api_album_details(self, album_id: str) -> Optional[Dict]:
        try:
            album = self._call(self.client.album, album_id)

            def album_track(item: Dict) -> Dict:
                return {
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
                }

            page = album["tracks"]
            raw = list(page.get("items") or [])
            while page.get("next") and len(raw) < 1000:
                page = self._call(self.client.album_tracks, album_id, limit=50, offset=len(raw))
                if not page.get("items"):
                    break
                raw.extend(page["items"])
            # Tracks removed from Spotify come back as null or without an id
            tracks = [album_track(item) for item in raw if item and item.get("id")]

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
        except NotFound:
            return None
        except CatalogUnavailable:
            raise
        except Exception as e:  # unexpected data
            print(f"Error fetching album details: {e}")
            return None

    def _api_playlist_details(self, playlist_id: str) -> Optional[Dict]:
        """Playlist with all its tracks from the Web API. Spotify's own editorial
        and algorithmic playlists are not available to API apps, so those return None.

        Since February 2026 Spotify gives Development Mode apps the songs of a
        playlist only if the app's owner made it or collaborates on it; for other
        playlists the songs are left out (or the request is refused), and this
        raises CatalogUnavailable explaining that.
        """
        try:
            pl = self._call(self.client.playlist, playlist_id)
            # Old responses list songs under "tracks", new ones under "items"; with
            # neither, Spotify withheld them.
            if not isinstance(pl.get("items"), dict) and not isinstance(pl.get("tracks"), dict):
                raise CatalogUnavailable(PLAYLIST_WITHHELD)
            tracks: List[Dict] = []
            offset = 0
            while offset < 2000:
                try:
                    page = self._call(self.client.playlist_items, playlist_id,
                                      limit=50, offset=offset, additional_types=("track",))
                except CatalogUnavailable as e:
                    if getattr(e.__cause__, "http_status", None) == 403:
                        raise CatalogUnavailable(PLAYLIST_WITHHELD) from e
                    raise
                for entry in page.get("items") or []:
                    entry = entry or {}
                    # "track" was renamed "item" in February 2026; the old key may
                    # still be sent, possibly as a plain true
                    item = next((v for v in (entry.get("item"), entry.get("track")) if isinstance(v, dict)), None)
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
        except NotFound:
            return None
        except CatalogUnavailable:
            raise
        except Exception as e:  # unexpected data
            print(f"Error fetching Spotify playlist: {e}")
            return None

    def get_track_by_isrc(self, isrc: str) -> Optional[Dict]:
        """Exact catalog track for an ISRC, or None."""
        try:
            items = self._search_items(f"isrc:{isrc}", "track", 1)
        except NotFound:
            return None
        return {"id": items[0]["id"]} if items else None
