"""Lyrics from LRCLIB (https://lrclib.net): free, no API key, often time-synced."""
from typing import Dict, Optional

import requests

import config

API = "https://lrclib.net/api"
HEADERS = {"User-Agent": "Musikat (https://github.com/soggy8/musikat)"}
# LRCLIB's own matching tolerance for /api/get is about 2 s; allow a little more on search.
MAX_DURATION_DIFF_SEC = 5


def _first_artist(track_info: Dict) -> str:
    artists = track_info.get("artists")
    if isinstance(artists, list) and artists:
        return str(artists[0])
    return str(track_info.get("artist") or "").replace(";", ",").split(",")[0].strip()


def _pick(record: Optional[Dict]) -> Optional[str]:
    """Synced (LRC) lyrics when available, otherwise plain text. None for instrumentals."""
    if not record or record.get("instrumental"):
        return None
    return record.get("syncedLyrics") or record.get("plainLyrics") or None


def fetch_lyrics(track_info: Dict) -> Optional[str]:
    """Best-effort lookup; returns None on any miss or error (downloads never fail on lyrics)."""
    if not config.LYRICS_ENABLED:
        return None
    title = track_info.get("name")
    artist = _first_artist(track_info)
    if not title or not artist:
        return None
    duration = round((track_info.get("duration_ms") or 0) / 1000)
    try:
        params = {"track_name": title, "artist_name": artist}
        if track_info.get("album"):
            params["album_name"] = track_info["album"]
        if duration:
            params["duration"] = duration
        r = requests.get(f"{API}/get", params=params, headers=HEADERS, timeout=10)
        if r.status_code == 200:
            found = _pick(r.json())
            if found:
                return found

        r = requests.get(
            f"{API}/search",
            params={"track_name": title, "artist_name": artist},
            headers=HEADERS,
            timeout=10,
        )
        if r.status_code != 200:
            return None
        for rec in r.json() or []:
            if duration and abs((rec.get("duration") or 0) - duration) > MAX_DURATION_DIFF_SEC:
                continue
            found = _pick(rec)
            if found:
                return found
    except Exception as e:
        print(f"Lyrics lookup failed for {artist} - {title}: {e}")
    return None
