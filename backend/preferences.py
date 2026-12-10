"""Settings saved on the server, so they also apply to automatic downloads
(followed artists, synced playlists, failed downloads tried again).

download_source: the source tried first. When a song isn't found there, the other
sources set up on this server are tried in the order Soulseek, YouTube, SoundCloud,
and the job records which one was used instead.
"""

from __future__ import annotations

from typing import List, Optional

import config
from utils.job_store import _db

SOURCES = ("soulseek", "youtube", "soundcloud")
LABELS = {"soulseek": "Soulseek", "youtube": "YouTube", "soundcloud": "SoundCloud"}


def init_preferences_db() -> None:
    conn = _db()
    with conn:
        conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")


def available_sources() -> List[str]:
    """Sources set up on this server, in fallback order."""
    return [s for s in SOURCES if s == "youtube"
            or (s == "soulseek" and config.SOULSEEK_ENABLED)
            or (s == "soundcloud" and config.SOUNDCLOUD_ENABLED)]


def saved_source() -> Optional[str]:
    row = _db().execute("SELECT value FROM app_settings WHERE key = 'download_source'").fetchone()
    return row["value"] if row else None


def get_download_source() -> str:
    """The saved source, or the default when none is saved or it is no longer set up."""
    return source_order()[0]


def set_download_source(source: str) -> None:
    if source not in available_sources():
        raise ValueError(source)
    conn = _db()
    with conn:
        conn.execute("INSERT INTO app_settings (key, value) VALUES ('download_source', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (source,))


def source_order(preferred: Optional[str] = None, available: Optional[List[str]] = None) -> List[str]:
    """Sources to try for one song: the preferred one (or the saved one), then the rest."""
    available = available_sources() if available is None else available
    first = next((s for s in (preferred, saved_source(), config.DOWNLOAD_SOURCE) if s in available), available[0])
    return [first] + [s for s in available if s != first]
