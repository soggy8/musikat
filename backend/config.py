import os
import re
from pathlib import Path
from typing import List, Dict, Any
from dotenv import load_dotenv

# Paths in settings are relative to this folder (where start.sh runs the server),
# not to wherever the process happens to be started from.
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _path(value: str) -> str:
    p = Path(os.path.expanduser(value.strip()))
    return os.path.normpath(p if p.is_absolute() else BASE_DIR / p)


def _number(name: str, default: str, kind=int):
    raw = os.getenv(name, default).strip()
    try:
        return kind(raw)
    except ValueError:
        raise SystemExit(f"Setting {name} must be a number, got {raw!r}") from None

# Metadata provider: "deezer" (default, no API key), "apple" (Apple Music, no API key)
# or "spotify" (requires credentials)
_raw_provider = os.getenv("DEFAULT_METADATA_PROVIDER", "deezer").lower().strip()
DEFAULT_METADATA_PROVIDER = _raw_provider if _raw_provider in ("deezer", "spotify", "apple") else "deezer"
# Apple Music store country for searches (two letters, e.g. us, gb, de)
_itunes_country = os.getenv("ITUNES_COUNTRY", "us").strip().lower()
ITUNES_COUNTRY = _itunes_country if re.fullmatch(r"[a-z]{2}", _itunes_country) else "us"

# Spotify API (optional — only needed when using provider "spotify")
SPOTIFY_CLIENT_ID = os.getenv("SPOTIFY_CLIENT_ID", "")
SPOTIFY_CLIENT_SECRET = os.getenv("SPOTIFY_CLIENT_SECRET", "")
SPOTIFY_REDIRECT_URI = os.getenv("SPOTIFY_REDIRECT_URI", "http://localhost:8000/callback")
# Optional two-letter country code: only show tracks playable there. Empty = all markets.
SPOTIFY_MARKET = os.getenv("SPOTIFY_MARKET", "").strip().upper()

# Navidrome Configuration
# Multiple libraries: set NAVIDROME_MUSIC_PATHS to a comma- or newline-separated list of absolute paths.
# Optional NAVIDROME_MUSIC_LABELS: same order, comma/newline-separated labels (defaults to folder basename).
# If NAVIDROME_MUSIC_PATHS is unset, NAVIDROME_MUSIC_PATH (single path, default /music) is used.
def _parse_navidrome_paths() -> List[str]:
    raw = (os.getenv("NAVIDROME_MUSIC_PATHS") or "").strip()
    paths: List[str] = []
    if raw:
        for part in re.split(r"[\n,]", raw):
            p = part.strip()
            if not p:
                continue
            paths.append(_path(p))
    if not paths:
        single = (os.getenv("NAVIDROME_MUSIC_PATH") or "/music").strip()
        paths.append(_path(single))
    # Deduplicate while preserving order
    seen = set()
    out: List[str] = []
    for p in paths:
        np = os.path.normpath(p)
        if np not in seen:
            seen.add(np)
            out.append(p)
    return out


def _parse_navidrome_labels() -> List[str]:
    raw = (os.getenv("NAVIDROME_MUSIC_LABELS") or "").strip()
    if not raw:
        return []
    return [x.strip() for x in re.split(r"[\n,]", raw) if x.strip()]


NAVIDROME_MUSIC_PATHS_LIST = _parse_navidrome_paths()
NAVIDROME_MUSIC_PATH = NAVIDROME_MUSIC_PATHS_LIST[0]
_label_parts = _parse_navidrome_labels()


def navidrome_libraries_public() -> List[Dict[str, Any]]:
    """Configured Navidrome music roots for API/UI (path + short label)."""
    libs = []
    for i, path in enumerate(NAVIDROME_MUSIC_PATHS_LIST):
        if i < len(_label_parts):
            label = _label_parts[i]
        else:
            label = os.path.basename(path.rstrip(os.sep)) or path
        libs.append({"path": path, "label": label})
    return libs


NAVIDROME_API_URL = os.getenv("NAVIDROME_API_URL", "http://localhost:4533")
NAVIDROME_USERNAME = os.getenv("NAVIDROME_USERNAME", "")
NAVIDROME_PASSWORD = os.getenv("NAVIDROME_PASSWORD", "")
# Scan music folder periodically and match files to Deezer/Spotify — mark completed_track_downloads
_nav_sync = os.getenv("NAVIDROME_SYNC_ENABLED", "true").lower().strip()
NAVIDROME_SYNC_ENABLED = _nav_sync in ("1", "true", "yes", "on")
NAVIDROME_SYNC_INTERVAL_HOURS = _number("NAVIDROME_SYNC_INTERVAL_HOURS", "4", float)
NAVIDROME_SYNC_INITIAL_DELAY_SEC = _number("NAVIDROME_SYNC_INITIAL_DELAY_SEC", "120")
NAVIDROME_SYNC_API_DELAY_SEC = _number("NAVIDROME_SYNC_API_DELAY_SEC", "0.12", float)

# Library fingerprint index (fast fuzzy duplicate detection; no API calls)
LIBRARY_INDEX_REFRESH_MINUTES = _number("LIBRARY_INDEX_REFRESH_MINUTES", "10", float)

# Download Configuration
# Staging folder for downloads in progress and browser downloads, plus jobs.db
DOWNLOAD_DIR = _path(os.getenv("DOWNLOAD_DIR") or "downloads")
# m4a keeps YouTube's original AAC stream (no re-encode). Other formats are
# re-encoded from that lossy source at AUDIO_QUALITY kbps.
OUTPUT_FORMAT = os.getenv("OUTPUT_FORMAT", "m4a")
AUDIO_QUALITY = os.getenv("AUDIO_QUALITY", "192")
# Downloads running at the same time; the rest wait in a queue. YouTube throttles
# or blocks many parallel downloads, so keep this small.
MAX_CONCURRENT_DOWNLOADS = max(1, _number("MAX_CONCURRENT_DOWNLOADS", "2"))
# Seconds to keep browser temp files after first serve (stray duplicate GETs then get 200 instead of 404)
TEMP_FILE_CLEANUP_DELAY_SEC = _number("TEMP_FILE_CLEANUP_DELAY_SEC", "60")

# Embed lyrics from LRCLIB (synced when available) into downloaded files
LYRICS_ENABLED = os.getenv("LYRICS_ENABLED", "true").lower().strip() in ("1", "true", "yes", "on")

# Source tried first until it is changed in Settings: soulseek, youtube or soundcloud
# (default: Soulseek when it is set up, else YouTube). Others are tried when a song isn't found.
DOWNLOAD_SOURCE = os.getenv("DOWNLOAD_SOURCE", "").strip().lower()

# Failed downloads into the library are tried again after this many hours, then
# 4x and 16x that, up to RETRY_FAILED_TIMES tries (0 = never)
RETRY_FAILED_TIMES = max(0, int(_number("RETRY_FAILED_TIMES", "3")))
RETRY_FAILED_HOURS = max(0.1, _number("RETRY_FAILED_HOURS", "6", float))

# Notifications (see notify.py): addresses to send to, and which events
NOTIFY_URLS = [
    u for u in re.split(r"[\s,]+", os.getenv("NOTIFY_URLS", "").strip())
    if re.match(r"^(json\+)?https?://\S+$", u)
]
NOTIFY_ON = {
    e for e in (x.strip().lower() for x in os.getenv("NOTIFY_ON", "new_music,failed,fallback").split(","))
    if e in ("new_music", "failed", "fallback")
}

# Playlists written into the library as .m3u files, which Navidrome imports:
# synced playlists, and playlists or imports downloaded into the library
PLAYLIST_FILES_ENABLED = os.getenv("PLAYLIST_FILES", "true").lower().strip() in ("1", "true", "yes", "on")
_playlists_dir = (os.getenv("PLAYLISTS_DIR") or "Playlists").strip().strip("/\\")
PLAYLISTS_DIR = _playlists_dir if re.fullmatch(r"[^/\\]+", _playlists_dir) and _playlists_dir not in (".", "..") \
    else "Playlists"

# Extra tags: the MusicBrainz recording ID (looked up by ISRC, one request per
# second) and ReplayGain track gain (measured with ffmpeg)
MUSICBRAINZ_IDS_ENABLED = os.getenv("MUSICBRAINZ_IDS", "true").lower().strip() in ("1", "true", "yes", "on")
REPLAYGAIN_ENABLED = os.getenv("REPLAYGAIN", "true").lower().strip() in ("1", "true", "yes", "on")

# Followed artists and synced playlists are checked for new music this often (0 = only on demand)
SUBSCRIPTION_CHECK_HOURS = _number("SUBSCRIPTION_CHECK_HOURS", "6", float)

# Importing loved/top songs from Last.fm needs an API key (free at https://www.last.fm/api)
LASTFM_API_KEY = os.getenv("LASTFM_API_KEY", "").strip()

# YouTube Configuration
YOUTUBE_COOKIES_PATH = _path(os.getenv("YOUTUBE_COOKIES_PATH")) if os.getenv("YOUTUBE_COOKIES_PATH", "").strip() else ""  # Path to YouTube cookies file (Netscape format) for yt-dlp

# Soulseek through slskd (https://github.com/slskd/slskd), optional. When set up,
# downloads try Soulseek first (lossless files) and fall back to YouTube.
SLSKD_URL = os.getenv("SLSKD_URL", "").strip().rstrip("/")
SLSKD_API_KEY = os.getenv("SLSKD_API_KEY", "").strip()
# slskd's downloads folder as this app sees it (a shared Docker volume)
SLSKD_DOWNLOADS_DIR = _path(os.getenv("SLSKD_DOWNLOADS_DIR")) if os.getenv("SLSKD_DOWNLOADS_DIR", "").strip() else ""
# File types to take from Soulseek, most wanted first. Lossy files need 320 kbps.
SOULSEEK_FORMATS = [
    f for f in (x.strip().lower().lstrip(".") for x in os.getenv("SOULSEEK_FORMATS", "flac").split(","))
    if f in ("flac", "mp3", "m4a", "ogg", "opus")
] or ["flac"]
# Seconds slskd collects search results
SOULSEEK_SEARCH_TIMEOUT_SEC = max(5, _number("SOULSEEK_SEARCH_TIMEOUT_SEC", "15"))
# Give up on a peer whose transfer has not moved for this long (queued or stalled)
SOULSEEK_STALL_TIMEOUT_SEC = max(10, _number("SOULSEEK_STALL_TIMEOUT_SEC", "60"))
# Peers to try per track before falling back to YouTube
SOULSEEK_MAX_PEERS = max(1, _number("SOULSEEK_MAX_PEERS", "3"))
SOULSEEK_ENABLED = bool(SLSKD_URL and SLSKD_API_KEY and SLSKD_DOWNLOADS_DIR)
# SoundCloud (through yt-dlp, no account) when YouTube has no match or refuses
SOUNDCLOUD_ENABLED = os.getenv("SOUNDCLOUD_ENABLED", "true").lower().strip() in ("1", "true", "yes", "on")
if SLSKD_URL and not SOULSEEK_ENABLED:
    print("Soulseek is off: SLSKD_URL is set, but SLSKD_API_KEY or SLSKD_DOWNLOADS_DIR is missing")

# Optional login (HTTP Basic auth). When AUTH_PASSWORD is set, every page and API
# call except /api/health needs AUTH_USERNAME / AUTH_PASSWORD. API clients can send
# them as Basic auth, or the password alone as "Authorization: Bearer <password>".
AUTH_USERNAME = os.getenv("AUTH_USERNAME", "admin")
AUTH_PASSWORD = os.getenv("AUTH_PASSWORD", "")

# Optional user accounts (see accounts.py). Only the admin account may add music to
# the Navidrome library or change server state; everyone else downloads to the browser.
# The admin is created (or its password updated) from these at startup. Without them
# there is no admin, unless the whole site is locked with AUTH_PASSWORD (which counts as admin).
ADMIN_USERNAME = os.getenv("MUSIKAT_ADMIN_USERNAME", "").strip()
ADMIN_PASSWORD = os.getenv("MUSIKAT_ADMIN_PASSWORD", "")
ALLOW_SIGNUP = os.getenv("MUSIKAT_ALLOW_SIGNUP", "true").lower().strip() in ("1", "true", "yes", "on")

# API Configuration
API_HOST = os.getenv("API_HOST", "0.0.0.0")
API_PORT = _number("API_PORT", "8000")
CORS_ORIGINS = [o.strip() for o in os.getenv("CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",") if o.strip()]

# Create directories if they don't exist
Path(DOWNLOAD_DIR).mkdir(parents=True, exist_ok=True)
for _nav_root in NAVIDROME_MUSIC_PATHS_LIST:
    try:
        Path(_nav_root).mkdir(parents=True, exist_ok=True)
    except OSError as _e:
        # A missing or read-only library mount should not stop the app (local downloads still work)
        print(f"Warning: cannot create Navidrome library folder {_nav_root}: {_e}")

