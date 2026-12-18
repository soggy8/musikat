"""Droploud remixes and edits of a song, from its public search (no login).

Search only: downloading from Droploud needs an account and is not built yet,
so Droploud is not in preferences.SOURCES and the picker only links to its track pages.
"""

from __future__ import annotations

from typing import Dict, List

import requests

from services.soulseek import _words, clean_title
from utils.file_handler import primary_album_artist, track_artists

SEARCH_URL = "https://api.droploud.com/api/search"
TRACK_URL = "https://droploud.com/track/{id}"
TIMEOUT_SEC = 10
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Origin": "https://droploud.com",
    "Accept": "application/json",
}
DEFAULT_LIMIT = 20
# Titles with these words are the remixes and edits the picker is for; they are listed first
REMIX_WORDS = {"remix", "edit", "bootleg", "mashup", "flip", "vip", "rework", "transition"}


class DroploudService:
    def search(self, query: str, limit: int = DEFAULT_LIMIT) -> List[Dict]:
        """Raw track dicts from Droploud's search. Raises on any network or HTTP error."""
        r = requests.get(SEARCH_URL, params={"q": query, "limit": limit}, headers=HEADERS, timeout=TIMEOUT_SEC)
        r.raise_for_status()
        return list((r.json() or {}).get("tracks") or [])

    def find(self, track_info: Dict) -> List[Dict]:
        """Remixes and edits of the song on Droploud, remix-like titles first, then most downloaded."""
        artist = (track_artists(track_info) or [primary_album_artist(track_info)])[0]
        title = clean_title(track_info.get("name", ""))
        want_title = set(_words(title))

        merged: Dict[str, Dict] = {}
        for query in (f"{artist} {title}", title):
            for track in self.search(query.strip()):
                if track.get("id") is not None:
                    merged.setdefault(str(track["id"]), track)

        # Every main title word must be in the track title, as on SoundCloud
        matches = [t for t in merged.values()
                   if want_title and want_title <= set(_words(t.get("title")))]
        matches.sort(key=lambda t: (
            not (set(_words(t.get("title"))) & REMIX_WORDS),
            -int(t.get("download_count") or 0),
        ))
        return [self._candidate(t) for t in matches]

    @staticmethod
    def _candidate(track: Dict) -> Dict:
        tid = str(track.get("id"))
        return {
            "id": tid,
            "title": track.get("title") or "",
            "artist": track.get("display_name") or track.get("username") or "",
            "genre": track.get("genre") or "",
            "cover_url": track.get("cover_url") or "",
            "url": TRACK_URL.format(id=tid),
            "soundcloud_url": track.get("soundcloud_url") or "",
            "downloads": int(track.get("download_count") or 0),
        }
