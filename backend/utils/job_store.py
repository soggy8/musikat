import json
import os
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional

import config

JOBS_DB_PATH = os.path.join(config.DOWNLOAD_DIR, "jobs.db")


def _now_ms() -> int:
    return int(time.time() * 1000)


_local = threading.local()


def _db() -> sqlite3.Connection:
    """This thread's connection, opened once and reused.

    Every status poll and every download step writes here, from many threads.
    Opening and closing a connection each time can hang the whole process on
    SQLite 3.51.0 and 3.51.1 (a deadlock in their unix locking code), and is slow."""
    conn = getattr(_local, "conn", None)
    if conn is not None and _local.path == JOBS_DB_PATH:
        return conn
    if conn is not None:
        conn.close()
    conn = sqlite3.connect(JOBS_DB_PATH, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    _local.conn, _local.path = conn, JOBS_DB_PATH
    return conn


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, decl_sql: str) -> None:
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl_sql}")


def init_jobs_db() -> None:
    conn = _db()
    with conn:  # commits, or rolls back if a statement fails
        conn.execute("""
        CREATE TABLE IF NOT EXISTS download_jobs (
            job_id TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            stage TEXT,
            progress INTEGER,
            message TEXT,
            file_path TEXT,
            download_url TEXT,
            error TEXT,
            album_id TEXT,
            payload_json TEXT,
            created_at_ms INTEGER NOT NULL,
            updated_at_ms INTEGER NOT NULL
        )
        """)

        # If the table existed before album_id was added, migrate in-place.
        _ensure_column(conn, "download_jobs", "album_id", "TEXT")
        # Set when a song came from another source than the chosen one (JSON)
        _ensure_column(conn, "download_jobs", "fallback_json", "TEXT")

        conn.execute("CREATE INDEX IF NOT EXISTS idx_download_jobs_status ON download_jobs(status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_download_jobs_updated ON download_jobs(updated_at_ms)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_download_jobs_album_id ON download_jobs(album_id)")

        conn.execute("""
        CREATE TABLE IF NOT EXISTS completed_track_downloads (
            track_id TEXT NOT NULL,
            provider TEXT NOT NULL,
            completed_at_ms INTEGER NOT NULL,
            PRIMARY KEY (track_id, provider)
        )
        """)
        # Library sync: files already looked up (skipped until they change)
        conn.execute("""
        CREATE TABLE IF NOT EXISTS library_sync_files (
            path TEXT PRIMARY KEY,
            mtime_ns INTEGER NOT NULL
        )
        """)


def get_synced_mtimes() -> Dict[str, int]:
    conn = _db()
    return {r["path"]: r["mtime_ns"] for r in conn.execute("SELECT path, mtime_ns FROM library_sync_files")}


def mark_file_synced(path: str, mtime_ns: int) -> None:
    conn = _db()
    with conn:  # commits, or rolls back if a statement fails
        conn.execute(
            "INSERT INTO library_sync_files (path, mtime_ns) VALUES (?, ?) "
            "ON CONFLICT(path) DO UPDATE SET mtime_ns = excluded.mtime_ns",
            (path, mtime_ns),
        )


def reset_stale_inflight_jobs() -> int:
    """
    After a process restart, no BackgroundTasks are running. Rows still marked
    queued/processing would block new downloads (duplicate check). Mark them error.
    """
    now = _now_ms()
    msg = "Interrupted — server restarted. Retry the download."
    conn = _db()
    with conn:  # commits, or rolls back if a statement fails
        cur = conn.execute(
            """
            UPDATE download_jobs
            SET status = 'error',
                message = ?,
                stage = NULL,
                progress = 0,
                updated_at_ms = ?
            WHERE status IN ('queued', 'processing')
            """,
            (msg, now),
        )
        n = cur.rowcount or 0
    return n


def upsert_job(
    job_id: str,
    *,
    status: str,
    message: str,
    stage: Optional[str] = None,
    progress: Optional[int] = None,
    file_path: Optional[str] = None,
    download_url: Optional[str] = None,
    error: Optional[str] = None,
    album_id: Optional[str] = None,
    payload: Optional[Dict[str, Any]] = None,
    fallback: Optional[Dict[str, Any]] = None,
) -> None:
    now = _now_ms()
    # A new run of a job (status "queued") must not inherit the previous run's file,
    # download link, error or album; later updates keep what is already set.
    keep = "download_jobs.{0}" if status != "queued" else "NULL"
    conn = _db()
    with conn:  # commits, or rolls back if a statement fails
        conn.execute("""
        INSERT INTO download_jobs (
            job_id, status, stage, progress, message, file_path, download_url, error,
            album_id, payload_json, fallback_json, created_at_ms, updated_at_ms
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(job_id) DO UPDATE SET
            status=excluded.status,
            stage=COALESCE(excluded.stage, download_jobs.stage),
            progress=COALESCE(excluded.progress, download_jobs.progress),
            message=excluded.message,
            file_path=COALESCE(excluded.file_path, {file_path}),
            download_url=COALESCE(excluded.download_url, {download_url}),
            error=COALESCE(excluded.error, {error}),
            album_id=COALESCE(excluded.album_id, {album_id}),
            payload_json=COALESCE(excluded.payload_json, {payload_json}),
            fallback_json=COALESCE(excluded.fallback_json, {fallback_json}),
            updated_at_ms=excluded.updated_at_ms
        """.format(**{c: keep.format(c) for c in ("file_path", "download_url", "error", "album_id", "payload_json",
                                                    "fallback_json")}), (
            job_id, status, stage, progress, message, file_path, download_url, error,
            album_id,
            json.dumps(payload) if payload is not None else None,
            json.dumps(fallback) if fallback is not None else None,
            now, now
        ))


def record_completed_download(track_id: str, provider: str) -> None:
    """Mark a catalog track as already downloaded (survives temp file cleanup)."""
    now = _now_ms()
    conn = _db()
    with conn:  # commits, or rolls back if a statement fails
        conn.execute(
            """
            INSERT INTO completed_track_downloads (track_id, provider, completed_at_ms)
            VALUES (?, ?, ?)
            ON CONFLICT(track_id, provider) DO UPDATE SET completed_at_ms = excluded.completed_at_ms
            """,
            (track_id, provider, now),
        )


def has_completed_download(track_id: str, provider: str) -> bool:
    conn = _db()
    row = conn.execute(
        "SELECT 1 FROM completed_track_downloads WHERE track_id = ? AND provider = ?",
        (track_id, provider),
    ).fetchone()
    return row is not None


def get_job(job_id: str) -> Optional[Dict[str, Any]]:
    conn = _db()
    row = conn.execute(
        "SELECT * FROM download_jobs WHERE job_id = ?",
        (job_id,),
    ).fetchone()
    if not row:
        return None

    d = dict(row)
    payload_json = d.pop("payload_json", None)
    if payload_json:
        try:
            d["payload"] = json.loads(payload_json)
        except Exception:
            d["payload"] = None
    else:
        d["payload"] = None
    fallback_json = d.pop("fallback_json", None)
    d["fallback"] = json.loads(fallback_json) if fallback_json else None

    return d

def get_batch_aggregate(job_ids: List[str]) -> dict:
    """Progress of an album/playlist download, counted over the tracks queued in that run."""
    if not job_ids:
        return {"status": "completed", "total_tracks": 0, "completed_tracks": 0,
                "failed_tracks": 0, "current_track": None, "fallbacks": []}
    conn = _db()
    placeholders = ",".join("?" * len(job_ids))
    rows = conn.execute(
        f"SELECT job_id, status, fallback_json FROM download_jobs WHERE job_id IN ({placeholders}) "
        "ORDER BY updated_at_ms DESC",
        job_ids,
    ).fetchall()
    status_by_id = {r["job_id"]: r["status"] for r in rows}
    completed = sum(1 for j in job_ids if status_by_id.get(j) == "completed")
    failed = sum(1 for j in job_ids if status_by_id.get(j) == "error")
    current = next((r["job_id"] for r in rows if r["status"] == "processing"), None)
    total = len(job_ids)
    return {
        "status": "completed" if completed + failed >= total else "downloading",
        "total_tracks": total,
        "completed_tracks": completed,
        "failed_tracks": failed,
        "current_track": current,
        # Songs that came from another source than the chosen one
        "fallbacks": [json.loads(r["fallback_json"]) for r in rows
                      if r["status"] == "completed" and r["fallback_json"]],
    }


def prune_finished_jobs(max_age_days: float = 30) -> int:
    """Delete finished jobs older than max_age_days so the table does not grow forever.

    completed_track_downloads (the "already downloaded" record) is kept.
    """
    cutoff = _now_ms() - int(max_age_days * 86400 * 1000)
    conn = _db()
    with conn:  # commits, or rolls back if a statement fails
        cur = conn.execute(
            "DELETE FROM download_jobs WHERE status IN ('completed', 'error') AND updated_at_ms < ?",
            (cutoff,),
        )
    return cur.rowcount or 0
