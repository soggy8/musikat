"""MusicBrainz recording ID for a song, found by its ISRC.

Only the recording ID is written to files. Navidrome sends it with ListenBrainz
scrobbles and uses it to recognise the song; album and artist IDs are left out
on purpose, because Navidrome groups by them, and files tagged with them next to
older untagged files of the same album or artist would be split in two.
MusicBrainz allows one request per second per client, which is kept here.
"""

from __future__ import annotations

import threading
import time
from typing import Dict, List, Optional

import requests

from utils.library_index import normalize_text

API = "https://musicbrainz.org/ws/2"
USER_AGENT = "Musikat/1.4 ( https://github.com/soggy8/musikat )"
MIN_INTERVAL_SEC = 1.1
DURATION_TOLERANCE_MS = 5000

_lock = threading.Lock()
_last_request = 0.0
_cache: Dict[str, Optional[str]] = {}


def _get(url: str, params: dict) -> Optional[dict]:
    global _last_request
    for attempt in range(2):
        with _lock:
            wait = _last_request + MIN_INTERVAL_SEC - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            _last_request = time.monotonic()
        try:
            r = requests.get(url, params=params, timeout=10, headers={"User-Agent": USER_AGENT})
        except requests.RequestException as e:
            print(f"MusicBrainz not reachable: {type(e).__name__}")
            return None
        if r.status_code == 503 and attempt == 0:  # "busy": its rate limit
            time.sleep(1.5)
            continue
        if r.status_code == 404:
            return {}
        if r.status_code != 200:
            print(f"MusicBrainz answered HTTP {r.status_code}")
            return None
        try:
            return r.json()
        except ValueError:
            return None
    return None


def pick_recording(recordings: List[dict], title: str, artists: List[str], duration_ms: int) -> Optional[str]:
    """The recording that is this song: same title (labels like "Remastered" aside),
    a shared artist, and a length within 5 s; the closest length wins."""
    want_title = normalize_text(title)
    want_artists = {normalize_text(a) for a in artists if a}
    best, best_diff = None, None
    for rec in recordings or []:
        if normalize_text(rec.get("title")) != want_title:
            continue
        credited = {normalize_text(c.get("name") or (c.get("artist") or {}).get("name"))
                    for c in rec.get("artist-credit") or []}
        if want_artists and credited and not (want_artists & credited):
            continue
        length = rec.get("length")
        diff = abs(length - duration_ms) if (length and duration_ms) else 0
        if length and duration_ms and diff > DURATION_TOLERANCE_MS:
            continue
        if best_diff is None or diff < best_diff:
            best, best_diff = rec.get("id"), diff
    return best


def recording_id(isrc: str, title: str, artists: List[str], duration_ms: int = 0) -> Optional[str]:
    isrc = (isrc or "").strip().upper()
    if not isrc:
        return None
    if isrc in _cache:
        return _cache[isrc]
    data = _get(f"{API}/isrc/{isrc}", {"fmt": "json", "inc": "artist-credits"})
    if data is None:
        return None  # not cached: MusicBrainz may answer next time
    mbid = pick_recording(data.get("recordings") or [], title, artists, duration_ms)
    _cache[isrc] = mbid
    return mbid
