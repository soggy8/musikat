"""Playlists written into the music library as .m3u files.

Navidrome imports .m3u files it finds in the library (ND_AUTOIMPORTPLAYLISTS,
on by default) and re-reads them when they change; Jellyfin, Plex and mpd read
them too. Each playlist here is a list of songs (artist, title, album); a song
is written once a matching file is in the library index, so the playlist fills
up as its downloads finish. Files are in <library>/<PLAYLISTS_DIR>/<name>.m3u
with paths relative to the playlist file.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Dict, List, Optional

import config
from utils import library_index
from utils.file_handler import sanitize_filename
from utils.job_store import _db

LOSSLESS_FIRST = ("flac", "alac", "wav", "aiff", "m4a", "opus", "ogg", "mp3")
REFRESH_SEC = 300
BATCH_SEC = 10  # after a download lands, wait for the next ones of the same batch
MAX_SONGS = 5000

_write_lock = threading.Lock()
_wake = threading.Event()


def _now_ms() -> int:
    return int(time.time() * 1000)


def init_playlist_files_db() -> None:
    conn = _db()
    with conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS library_playlists (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            root TEXT NOT NULL,
            file TEXT NOT NULL,
            songs_json TEXT NOT NULL,
            found INTEGER NOT NULL DEFAULT 0,
            written_ms INTEGER,
            created_at_ms INTEGER NOT NULL
        )
        """)


def song(artist: Any, title: Any, album: Any = "", duration_ms: Any = 0) -> Dict[str, Any]:
    return {"artist": str(artist or ""), "title": str(title or ""), "album": str(album or ""),
            "duration_ms": int(duration_ms or 0)}


def songs_from_tracks(tracks: List[Dict]) -> List[Dict[str, Any]]:
    """Catalog tracks -> playlist songs."""
    return [song(t.get("artist"), t.get("name"), t.get("album"), t.get("duration_ms")) for t in tracks if t]


def _file_for(key: str, name: str, root: str) -> str:
    """<root>/<PLAYLISTS_DIR>/<name>.m3u, or <name> (2).m3u… when another playlist has that name."""
    folder = os.path.join(root, config.PLAYLISTS_DIR)
    stem = sanitize_filename(name, "Playlist")
    taken = {r["file"] for r in _db().execute("SELECT file FROM library_playlists WHERE id != ?", (key,))}
    path, n = os.path.join(folder, f"{stem}.m3u"), 2
    while path in taken:
        path, n = os.path.join(folder, f"{stem} ({n}).m3u"), n + 1
    return path


def get(key: str) -> Optional[Dict[str, Any]]:
    row = _db().execute("SELECT * FROM library_playlists WHERE id = ?", (key,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["songs"] = json.loads(d.pop("songs_json"))
    return d


def save(key: str, name: str, root: str, songs: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Create or replace a playlist and write its file now (with the songs already in the library)."""
    if not config.PLAYLIST_FILES_ENABLED or not root:
        return None
    songs = songs[:MAX_SONGS]
    existing = get(key)
    with _write_lock:
        file = existing["file"] if existing and existing["root"] == root else _file_for(key, name, root)
        conn = _db()
        with conn:
            conn.execute(
                "INSERT INTO library_playlists (id, name, root, file, songs_json, created_at_ms) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET name = excluded.name, root = excluded.root, file = excluded.file, "
                "songs_json = excluded.songs_json",
                (key, name[:200], root, file, json.dumps(songs), _now_ms()),
            )
    write(key)
    return get(key)


def forget(key: str) -> None:
    """Stop updating a playlist. Its file stays, so Navidrome keeps the playlist."""
    conn = _db()
    with conn:
        conn.execute("DELETE FROM library_playlists WHERE id = ?", (key,))


def _best_file(s: Dict[str, Any], root: str) -> Optional[str]:
    root_key = os.path.normpath(root)
    rows = [r for r in library_index.find_track(s["artist"], s["title"], s["album"], verify_on_disk=True)
            if r["root"] == root_key]
    if not rows:
        return None
    want_album = library_index.normalize_text(s["album"])

    def rank(r):
        ext = (r.get("ext") or "").lower().lstrip(".")
        return (
            r.get("_match") != "strong",
            bool(want_album) and r.get("n_album") != want_album,
            LOSSLESS_FIRST.index(ext) if ext in LOSSLESS_FIRST else len(LOSSLESS_FIRST),
        )

    return sorted(rows, key=rank)[0]["path"]


def _one_line(text: str) -> str:
    """Names come from other services; a line break would start a new entry."""
    return " ".join(str(text).split())


def render(name: str, file: str, root: str, songs: List[Dict[str, Any]]) -> tuple:
    """(m3u text, songs found)."""
    folder = os.path.dirname(file)
    lines = ["#EXTM3U", f"#PLAYLIST:{_one_line(name)}"]
    seen, found = set(), 0
    for s in songs:
        path = _best_file(s, root)
        if not path or path in seen:
            continue
        seen.add(path)
        found += 1
        seconds = round(s["duration_ms"] / 1000) if s.get("duration_ms") else -1
        label = f"{s['artist']} - {s['title']}" if s["artist"] else s["title"]
        lines.append(f"#EXTINF:{seconds},{_one_line(label)}")
        lines.append(os.path.relpath(path, folder).replace(os.sep, "/"))
    return "\n".join(lines) + "\n", found


def write(key: str) -> Optional[int]:
    """Write a playlist's file if its contents changed. Returns the songs found, or None."""
    p = get(key)
    if not p or not os.path.isdir(p["root"]):
        return None
    text, found = render(p["name"], p["file"], p["root"], p["songs"])
    with _write_lock:
        try:
            with open(p["file"], encoding="utf-8") as f:
                unchanged = f.read() == text
        except OSError:
            unchanged = False
        # An empty playlist isn't written until a song is there (Navidrome would show it empty)
        if not unchanged and found:
            os.makedirs(os.path.dirname(p["file"]), exist_ok=True)
            tmp = f"{p['file']}.part"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, p["file"])
        conn = _db()
        with conn:
            conn.execute("UPDATE library_playlists SET found = ?, written_ms = ? WHERE id = ?",
                         (found, _now_ms(), key))
    return found


def refresh_all() -> None:
    for row in _db().execute("SELECT id FROM library_playlists").fetchall():
        try:
            write(row["id"])
        except Exception as e:
            print(f"Playlist file {row['id']}: {e}")


def refresh_soon() -> None:
    """A file landed in (or left) the library: update the playlist files shortly."""
    _wake.set()


def start_background() -> None:
    """Add songs to the playlist files as their downloads land in the library
    (and every REFRESH_SEC, for files added to the library some other way)."""
    if not config.PLAYLIST_FILES_ENABLED:
        return

    def runner() -> None:
        while True:
            if _wake.wait(REFRESH_SEC):
                time.sleep(BATCH_SEC)
            _wake.clear()
            refresh_all()

    threading.Thread(target=runner, daemon=True, name="playlist-files").start()
