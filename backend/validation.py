"""Checks for values that arrive in requests. Each raises HTTPException(400) on bad input.

Formats become file extensions and ffmpeg codecs, library paths become write
locations, and URLs are fetched by yt-dlp, so all of them are allow-listed here.
"""

import os
import re
from pathlib import Path
from typing import Dict, Optional
from urllib.parse import urlparse

import requests
from fastapi import HTTPException

import config

ALLOWED_METADATA_PROVIDERS = frozenset({"deezer", "spotify", "apple"})


# The format becomes a file extension and an ffmpeg codec, so only known values are allowed.
ALLOWED_FORMATS = ("m4a", "mp3", "opus", "ogg", "flac")


DEFAULT_FORMAT = config.OUTPUT_FORMAT.lower() if config.OUTPUT_FORMAT.lower() in ALLOWED_FORMATS else "m4a"


def resolve_format(raw: Optional[str]) -> str:
    fmt = (raw or DEFAULT_FORMAT).strip().lower()
    if fmt not in ALLOWED_FORMATS:
        raise HTTPException(status_code=400, detail=f"Unsupported format. Use one of: {', '.join(ALLOWED_FORMATS)}")
    return fmt


def resolve_quality(raw: Optional[str]) -> Optional[str]:
    """A bitrate in kbps (32-320), "lossless", "original", or None for the default."""
    if raw is None or str(raw).strip() == "":
        return None
    q = str(raw).strip().lower()
    if q in ("lossless", "original") or (q.isdigit() and 32 <= int(q) <= 320):
        return q
    raise HTTPException(status_code=400, detail="Unsupported quality. Use a bitrate from 32 to 320, or 'lossless'.")


# Where downloads come from. "auto": the source saved in Settings (preferences.py);
# a named source is tried first for that request. Either way, when a song isn't
# found there, the other sources set up are tried and the job says which was used.
ALLOWED_SOURCES = ("auto", "soulseek", "youtube", "soundcloud")


def resolve_source(raw: Optional[str]) -> str:
    source = (raw or "auto").strip().lower()
    if source not in ALLOWED_SOURCES:
        raise HTTPException(status_code=400, detail=f"Unsupported source. Use one of: {', '.join(ALLOWED_SOURCES)}")
    if source == "soulseek" and not config.SOULSEEK_ENABLED:
        raise HTTPException(status_code=400, detail="Soulseek is not set up on this server (see SLSKD_URL).")
    if source == "soundcloud" and not config.SOUNDCLOUD_ENABLED:
        raise HTTPException(status_code=400, detail="SoundCloud is turned off on this server (SOUNDCLOUD_ENABLED).")
    return source


YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}


VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def require_youtube_url(url: str) -> str:
    """yt-dlp downloads from 1000+ sites; only let YouTube links (or bare video ids) through."""
    url = (url or "").strip()
    if VIDEO_ID_RE.match(url):
        return url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or (parsed.hostname or "").lower() not in YOUTUBE_HOSTS:
        raise HTTPException(status_code=400, detail="Only YouTube and YouTube Music links are supported.")
    return url


def is_within(path: str, directory: str) -> bool:
    """True if path is directory or inside it (after resolving symlinks and '..')."""
    try:
        Path(os.path.realpath(path)).relative_to(os.path.realpath(directory))
        return True
    except ValueError:
        return False


# Extra download attempts after the first failure (each failure waits before retrying).
MAX_DOWNLOAD_RETRIES_CAP = 5


def clamp_download_retries(n: Optional[int]) -> int:
    try:
        v = int(n) if n is not None else 0
    except (TypeError, ValueError):
        v = 0
    return max(0, min(v, MAX_DOWNLOAD_RETRIES_CAP))


def resolve_metadata_provider(raw: Optional[str]) -> str:
    p = (raw or config.DEFAULT_METADATA_PROVIDER or "deezer").lower().strip()
    if p not in ALLOWED_METADATA_PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid metadata provider. Use one of: {', '.join(sorted(ALLOWED_METADATA_PROVIDERS))}",
        )
    return p


def resolve_navidrome_library_path_optional(raw: Optional[str]) -> str:
    """Return a configured Navidrome music root. Defaults to the first library."""
    if not raw or not str(raw).strip():
        return config.NAVIDROME_MUSIC_PATHS_LIST[0]
    norm = os.path.normpath(os.path.abspath(os.path.expanduser(str(raw).strip())))
    allowed_norms = {os.path.normpath(p) for p in config.NAVIDROME_MUSIC_PATHS_LIST}
    if norm not in allowed_norms:
        raise HTTPException(
            status_code=400,
            detail="Invalid Navidrome library path. Use a path from GET /api/navidrome/libraries.",
        )
    for p in config.NAVIDROME_MUSIC_PATHS_LIST:
        if os.path.normpath(p) == norm:
            return p
    return config.NAVIDROME_MUSIC_PATHS_LIST[0]


# Hosts whose short links redirect to a full catalog URL. Only these are followed.
_SHORT_LINK_HOSTS = {"link.deezer.com", "deezer.page.link", "spotify.link", "spotify.app.link"}


def parse_catalog_url(url: str) -> Optional[Dict[str, str]]:
    """Deezer/Spotify/Apple Music album, playlist, track or artist link -> {provider, type, id}; None if not one."""
    url = (url or "").strip()
    m = re.match(r"^spotify:(album|playlist|track|artist):([A-Za-z0-9]+)$", url)
    if m:
        return {"provider": "spotify", "type": m.group(1), "id": m.group(2)}
    m = re.match(
        r"^https?://open\.spotify\.com/(?:intl-[a-z-]+/)?(?:user/[^/]+/)?(album|playlist|track|artist)/([A-Za-z0-9]+)",
        url,
    )
    if m:
        return {"provider": "spotify", "type": m.group(1), "id": m.group(2)}
    m = re.match(r"^https?://(?:www\.)?deezer\.com/(?:[a-z]{2}(?:-[a-z]{2})?/)?(album|playlist|track|artist)/(\d+)", url)
    if m:
        return {"provider": "deezer", "type": m.group(1), "id": m.group(2)}
    # music.apple.com/us/album/name/123?i=456 is song 456 on album 123
    m = re.match(r"^https?://(?:music|itunes)\.apple\.com/(?:[a-z]{2}/)?(album|song|artist)/(?:[^/?#]+/)?(\d+)(?:\?(.*))?", url)
    if m:
        kind, item_id = m.group(1), m.group(2)
        song = re.search(r"(?:^|&)i=(\d+)", m.group(3) or "")
        if kind == "album" and song:
            return {"provider": "apple", "type": "track", "id": song.group(1)}
        return {"provider": "apple", "type": "track" if kind == "song" else kind, "id": item_id}
    return None


def expand_short_link(url: str) -> str:
    m = re.match(r"^https?://([^/]+)/", url.strip() + "/")
    if not m or m.group(1).lower() not in _SHORT_LINK_HOSTS:
        return url
    try:
        r = requests.get(url.strip(), allow_redirects=True, timeout=10, stream=True)
        r.close()
        return r.url
    except Exception as e:
        print(f"Could not expand short link {url}: {e}")
        return url


SOUNDCLOUD_URL_RE = re.compile(r"^https://(api\.|www\.|m\.)?soundcloud\.com/[^\s<>\"']{1,400}$")
PICKABLE_SOULSEEK_FORMATS = ("flac", "mp3", "m4a", "ogg", "opus")


def resolve_pick(soulseek_file, soundcloud_track, video_id: Optional[str]) -> Optional[dict]:
    """A file chosen in the source picker, checked; None when nothing was picked."""
    picked = [x for x in (soulseek_file, soundcloud_track, video_id) if x]
    if len(picked) > 1:
        raise HTTPException(status_code=400, detail="Pick one file: a Soulseek file, a SoundCloud track or a YouTube video.")
    if soulseek_file:
        if not config.SOULSEEK_ENABLED:
            raise HTTPException(status_code=400, detail="Soulseek is not set up on this server (see SLSKD_URL).")
        name = soulseek_file.filename.replace("\\", "/").rsplit("/", 1)[-1]
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext not in PICKABLE_SOULSEEK_FORMATS or "\0" in soulseek_file.filename:
            raise HTTPException(status_code=400, detail="That Soulseek file is not an audio file Musikat can use.")
        return {"source": "soulseek", "username": soulseek_file.username, "filename": soulseek_file.filename,
                "size": soulseek_file.size, "extension": ext}
    if soundcloud_track:
        if not config.SOUNDCLOUD_ENABLED:
            raise HTTPException(status_code=400, detail="SoundCloud is turned off on this server (SOUNDCLOUD_ENABLED).")
        if not SOUNDCLOUD_URL_RE.match(soundcloud_track.url):
            raise HTTPException(status_code=400, detail="Not a SoundCloud track link.")
        return {"source": "soundcloud", "url": soundcloud_track.url, "title": soundcloud_track.title or "",
                "uploader": soundcloud_track.uploader or ""}
    return None
