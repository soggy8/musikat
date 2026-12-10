"""Failed downloads into the library, tried again later on their own.

Most failures pass: YouTube blocks a server for a while, Soulseek peers come
online, a catalog has a hiccup. A song whose download into a Navidrome library
failed is tried again after RETRY_FAILED_HOURS, then 4 and 16 times that, up to
RETRY_FAILED_TIMES tries; after that it stays listed until removed or retried by
hand. Browser downloads aren't kept: they need the page open to be saved.
"""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Callable, Dict, List, Optional

import config
from utils.job_store import _db, get_job

POLL_SEC = 600
BACKOFF_FACTOR = 4
MAX_LISTED = 500


def _now_ms() -> int:
    return int(time.time() * 1000)


def init_wanted_db() -> None:
    conn = _db()
    with conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS wanted (
            track_id TEXT NOT NULL,
            provider TEXT NOT NULL,
            name TEXT NOT NULL,
            options_json TEXT NOT NULL,
            attempts INTEGER NOT NULL,
            last_error TEXT,
            next_try_ms INTEGER,
            created_at_ms INTEGER NOT NULL,
            updated_at_ms INTEGER NOT NULL,
            PRIMARY KEY (track_id, provider)
        )
        """)


def enabled() -> bool:
    return config.RETRY_FAILED_TIMES > 0


def _next_try(attempts: int, now: int) -> Optional[int]:
    if attempts > config.RETRY_FAILED_TIMES:
        return None  # gave up
    hours = config.RETRY_FAILED_HOURS * BACKOFF_FACTOR ** (attempts - 1)
    return now + int(hours * 3600 * 1000)


def record_failure(track_id: str, provider: str, name: str, options: Dict[str, Any], error: str) -> None:
    """A download into the library failed (again)."""
    if not enabled():
        return
    now = _now_ms()
    conn = _db()
    with conn:
        row = conn.execute("SELECT attempts FROM wanted WHERE track_id = ? AND provider = ?",
                           (track_id, provider)).fetchone()
        attempts = (row["attempts"] if row else 0) + 1
        conn.execute(
            "INSERT INTO wanted (track_id, provider, name, options_json, attempts, last_error, next_try_ms, "
            "created_at_ms, updated_at_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(track_id, provider) DO UPDATE SET name = excluded.name, options_json = excluded.options_json, "
            "attempts = excluded.attempts, last_error = excluded.last_error, next_try_ms = excluded.next_try_ms, "
            "updated_at_ms = excluded.updated_at_ms",
            (track_id, provider, name[:300], json.dumps(options), attempts, (error or "")[:500],
             _next_try(attempts, now), now, now),
        )


def resolved(track_id: str, provider: str) -> None:
    """The song made it into the library."""
    conn = _db()
    with conn:
        conn.execute("DELETE FROM wanted WHERE track_id = ? AND provider = ?", (track_id, provider))


def remove(track_id: str, provider: str) -> bool:
    conn = _db()
    with conn:
        return conn.execute("DELETE FROM wanted WHERE track_id = ? AND provider = ?",
                            (track_id, provider)).rowcount > 0


def _row(r) -> Dict[str, Any]:
    d = dict(r)
    d["options"] = json.loads(d.pop("options_json") or "{}")
    return d


def list_all() -> List[Dict[str, Any]]:
    rows = _db().execute("SELECT * FROM wanted ORDER BY updated_at_ms DESC LIMIT ?", (MAX_LISTED,)).fetchall()
    out = []
    for r in rows:
        d = _row(r)
        job = get_job(d["track_id"]) or {}
        d["running"] = job.get("status") in ("queued", "processing")
        out.append(d)
    return out


def due(now_ms: Optional[int] = None) -> List[Dict[str, Any]]:
    rows = _db().execute(
        "SELECT * FROM wanted WHERE next_try_ms IS NOT NULL AND next_try_ms <= ? ORDER BY next_try_ms",
        (now_ms or _now_ms(),),
    ).fetchall()
    return [_row(r) for r in rows]


def retry(items: List[Dict[str, Any]], start: Callable[[Dict[str, Any]], None]) -> int:
    """Start downloads for these songs (skipping ones already running). Returns how many."""
    started = 0
    for item in items:
        job = get_job(item["track_id"]) or {}
        if job.get("status") in ("queued", "processing"):
            continue
        start(item)
        started += 1
    return started


def get(track_id: str, provider: str) -> Optional[Dict[str, Any]]:
    r = _db().execute("SELECT * FROM wanted WHERE track_id = ? AND provider = ?", (track_id, provider)).fetchone()
    return _row(r) if r else None


def start_background(start: Callable[[Dict[str, Any]], None]) -> None:
    if not enabled():
        return

    def runner() -> None:
        while True:
            time.sleep(POLL_SEC)
            try:
                retry(due(), start)
            except Exception as e:
                print(f"Retrying failed downloads: {e}")

    threading.Thread(target=runner, daemon=True, name="wanted").start()
