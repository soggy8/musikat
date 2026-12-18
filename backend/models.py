"""Request and response bodies of the HTTP API."""

from typing import Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

# Request models
class SearchRequest(BaseModel):
    query: str = Field(..., max_length=300)
    limit: Optional[int] = Field(20, ge=1, le=100)
    provider: Optional[str] = None  # "deezer" | "spotify"

    @field_validator("query")
    @classmethod
    def _query_not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Enter something to search for")
        return v


class SettingsRequest(BaseModel):
    download_source: Optional[str] = Field(None, max_length=20)  # soulseek | youtube | soundcloud


class WantedItem(BaseModel):
    track_id: str = Field(..., max_length=100)
    provider: str = Field(..., max_length=20)


class WantedRetryRequest(BaseModel):
    """Songs to try again now; none means all of them."""
    items: List[WantedItem] = Field(default_factory=list, max_length=500)


class SoulseekPick(BaseModel):
    """A file from GET /api/sources/soulseek/{track_id}."""
    username: str = Field(..., min_length=1, max_length=100)
    filename: str = Field(..., min_length=1, max_length=1000)
    size: int = Field(..., gt=0, le=4_000_000_000)


class SoundCloudPick(BaseModel):
    """A track from GET /api/sources/soundcloud/{track_id}."""
    url: str = Field(..., max_length=500)
    title: Optional[str] = Field(None, max_length=300)
    uploader: Optional[str] = Field(None, max_length=200)


class DownloadRequest(BaseModel):
    track_id: str
    location: Optional[str] = "local"  # 'local' or 'navidrome'
    video_id: Optional[str] = None  # YouTube video ID if user selected a specific candidate
    format: Optional[str] = None  # Audio format (mp3, m4a, opus, ogg, flac)
    quality: Optional[str] = None  # Audio quality/bitrate (e.g., "128", "192", "256", "320")
    provider: Optional[str] = None  # "deezer" | "spotify"
    max_retries: Optional[int] = 0  # Extra attempts if YouTube download fails (0–5)
    navidrome_library: Optional[str] = None  # Absolute path; must match server config (see GET /api/navidrome/libraries)
    source: Optional[str] = None  # "auto" (default) | "soulseek" | "youtube" | "soundcloud"
    # A file chosen in the source picker; only that one is downloaded
    soulseek_file: Optional[SoulseekPick] = None
    soundcloud_track: Optional[SoundCloudPick] = None


class AlbumDownloadRequest(BaseModel):
    album_id: str
    location: Optional[str] = "local"  # 'local' or 'navidrome'
    format: Optional[str] = None  # Audio format (mp3, m4a, opus, ogg, flac)
    quality: Optional[str] = None  # Audio quality/bitrate (e.g., "128", "192", "256", "320")
    provider: Optional[str] = None  # "deezer" | "spotify"
    max_retries: Optional[int] = 0  # Extra attempts per track if YouTube download fails (0–5)
    navidrome_library: Optional[str] = None
    source: Optional[str] = None


class ReverseLookupRequest(BaseModel):
    url: str
    provider: Optional[str] = None  # "deezer" | "spotify"


class ReverseDownloadRequest(BaseModel):
    youtube_url: str
    location: Optional[str] = "local"  # 'local' or 'navidrome'
    spotify_track_id: Optional[str] = None  # Catalog track id (Spotify or Deezer depending on provider)
    metadata: Optional[Dict] = None
    provider: Optional[str] = None  # "deezer" | "spotify"
    navidrome_library: Optional[str] = None
    # Don't download if the song is already in the library (the job completes with stage "skipped")
    skip_if_exists: Optional[bool] = False


# Response models
class TrackResponse(BaseModel):
    id: str
    name: str
    artist: str
    artists: List[str]
    album: str
    duration_ms: int
    external_url: str
    preview_url: Optional[str]
    album_art: Optional[str]
    release_date: str


class PlaylistDownloadRequest(BaseModel):
    playlist_id: str
    provider: Optional[str] = None  # "deezer" | "spotify"
    location: Optional[str] = "local"  # 'local' or 'navidrome'
    format: Optional[str] = None
    quality: Optional[str] = None
    max_retries: Optional[int] = 0
    navidrome_library: Optional[str] = None
    source: Optional[str] = None
    make_playlist: Optional[bool] = False  # also write a playlist file into the library


class SubscriptionRequest(BaseModel):
    """Follow an artist or keep a playlist/song list in sync. ref: artist or playlist id,
    a ListenBrainz playlist link, a user name, or "user|Weekly Jams" for listenbrainz_series."""
    kind: str
    ref: str = Field(..., min_length=1, max_length=300)
    provider: Optional[str] = None
    navidrome_library: Optional[str] = None
    format: Optional[str] = None
    quality: Optional[str] = None
    max_retries: Optional[int] = 0
    source: Optional[str] = None
    # Playlists and song lists: also keep a playlist file in the library (PLAYLIST_FILES)
    playlist_file: Optional[bool] = True


class UpgradeRequest(BaseModel):
    """Files to replace with FLAC: paths relative to the Navidrome library."""
    paths: List[str] = Field(..., min_length=1, max_length=500)
    navidrome_library: Optional[str] = None


class ImportRequest(BaseModel):
    """A song list to match to the catalog. kind: csv, m3u (text holds the file),
    listenbrainz_playlist (value is a link), listenbrainz_loved, listenbrainz_top,
    lastfm_loved, lastfm_top (value is a user name)."""
    kind: str
    text: Optional[str] = Field(None, max_length=2_000_000)
    value: Optional[str] = Field(None, max_length=300)
    name: Optional[str] = Field(None, max_length=200)  # file name, used as the list's name
    provider: Optional[str] = None


class ImportDownloadRequest(BaseModel):
    track_ids: List[str] = Field(..., max_length=1000)
    location: Optional[str] = "local"
    format: Optional[str] = None
    quality: Optional[str] = None
    max_retries: Optional[int] = 0
    navidrome_library: Optional[str] = None
    source: Optional[str] = None
    make_playlist: Optional[bool] = False  # also write a playlist file into the library


class ArtistDownloadRequest(BaseModel):
    artist_id: str
    location: Optional[str] = "local"  # 'local' or 'navidrome'
    format: Optional[str] = None
    quality: Optional[str] = None
    provider: Optional[str] = None  # "deezer" | "spotify"
    max_retries: Optional[int] = 0
    navidrome_library: Optional[str] = None
    source: Optional[str] = None  # "auto" | "soulseek" | "youtube"


class TrackExistsItem(BaseModel):
    """Track metadata the client already has from search, so the server needn't fetch it again."""
    id: str
    name: Optional[str] = None
    artist: Optional[str] = None
    album: Optional[str] = None


class TracksExistsRequest(BaseModel):
    tracks: List[TrackExistsItem] = Field(..., max_length=100)
    location: Optional[str] = "local"  # 'local' or 'navidrome'
    provider: Optional[str] = None  # "deezer" | "spotify"
    navidrome_library: Optional[str] = None


class LinkResolveRequest(BaseModel):
    url: str


class AuthRequest(BaseModel):
    username: str = ""
    password: str = ""
