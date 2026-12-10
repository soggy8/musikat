"""Imported song lists and their catalog matches, kept in jobs.db so a restart
doesn't lose them (matching that was cut off resumes on the next start)."""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

from utils.job_store import _db

KEEP_DAYS = 30
KEEP_MAX = 50


def _now_ms() -> int:
    return int(time.time() * 1000)


def init_import_db() -> None:
    conn = _db()
    with conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS import_lists (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            provider TEXT NOT NULL,
            status TEXT NOT NULL,
            done INTEGER NOT NULL DEFAULT 0,
            total INTEGER NOT NULL,
            error TEXT,
            songs_json TEXT NOT NULL,
            matches_json TEXT NOT NULL DEFAULT '[]',
            created_at_ms INTEGER NOT NULL,
            updated_at_ms INTEGER NOT NULL
        )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_import_lists_created ON import_lists(created_at_ms)")


def create_import(import_id: str, name: str, provider: str, songs: List[Dict]) -> Dict[str, Any]:
    now = _now_ms()
    conn = _db()
    with conn:
        conn.execute(
            "INSERT INTO import_lists (id, name, provider, status, done, total, songs_json, created_at_ms, updated_at_ms) "
            "VALUES (?, ?, ?, 'matching', 0, ?, ?, ?, ?)",
            (import_id, name, provider, len(songs), json.dumps(songs), now, now),
        )
        # Keep the newest KEEP_MAX, and none older than KEEP_DAYS
        conn.execute(
            "DELETE FROM import_lists WHERE created_at_ms < ? OR id NOT IN "
            "(SELECT id FROM import_lists ORDER BY created_at_ms DESC LIMIT ?)",
            (now - KEEP_DAYS * 86400 * 1000, KEEP_MAX),
        )
    return get_import(import_id)


def save_progress(import_id: str, matches: List[Dict], status: str = "matching", error: Optional[str] = None) -> None:
    conn = _db()
    with conn:
        conn.execute(
            "UPDATE import_lists SET status = ?, done = ?, matches_json = ?, error = ?, updated_at_ms = ? WHERE id = ?",
            (status, len(matches), json.dumps(matches), error, _now_ms(), import_id),
        )


def _row(row) -> Dict[str, Any]:
    d = dict(row)
    d["songs"] = json.loads(d.pop("songs_json") or "[]")
    d["matches"] = json.loads(d.pop("matches_json") or "[]")
    return d


def get_import(import_id: str) -> Optional[Dict[str, Any]]:
    row = _db().execute("SELECT * FROM import_lists WHERE id = ?", (import_id,)).fetchone()
    return _row(row) if row else None


def list_imports(limit: int = 10) -> List[Dict[str, Any]]:
    """Newest first, without the song lists."""
    rows = _db().execute(
        "SELECT id, name, provider, status, done, total, error, created_at_ms FROM import_lists "
        "ORDER BY created_at_ms DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


def unfinished_imports() -> List[Dict[str, Any]]:
    rows = _db().execute("SELECT * FROM import_lists WHERE status = 'matching'").fetchall()
    return [_row(r) for r in rows]
