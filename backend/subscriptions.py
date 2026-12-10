"""Things Musikat keeps checking for new music: followed artists and synced playlists.

Each subscription remembers what it has already seen (album ids, track ids or
"artist|title" keys) and downloads only what is new into a Navidrome library:

- artist: albums and singles released after you followed (a new album appears
  on Deezer/Spotify -> it is downloaded). Older releases are left alone; use
  "Download all albums" for those.
- playlist: a Deezer or Spotify playlist; songs added to it are downloaded.
- listenbrainz_playlist, listenbrainz_series ("Weekly Jams"…), listenbrainz_loved,
  lastfm_loved: song lists matched to the catalog, like the Import tab.

The first check of a playlist or list downloads all of it; later checks only
what was added. Checks run every SUBSCRIPTION_CHECK_HOURS and on demand.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

import config
import notify
import playlist_files
from downloads import plan_track_batch, skip_summary
from services import importers
from utils.job_store import _db
from validation import resolve_navidrome_library_path_optional

KINDS = ("artist", "playlist", "listenbrainz_playlist", "listenbrainz_series", "listenbrainz_loved", "lastfm_loved")
LIST_KINDS = {
    "listenbrainz_playlist": lambda ref: importers.listenbrainz_playlist(ref),
    "listenbrainz_series": lambda ref: importers.listenbrainz_series(*ref.split("|", 1)),
    "listenbrainz_loved": lambda ref: importers.listenbrainz_loved(ref),
    "lastfm_loved": lambda ref: importers.lastfm_loved(ref),
}
# A release this much older than the follow date is a back-catalog addition, not new music
NEW_RELEASE_GRACE_DAYS = 30
ARTIST_ALBUMS_PER_CHECK = 10
POLL_SEC = 600

_check_lock = threading.Lock()


def _now_ms() -> int:
    return int(time.time() * 1000)


def init_subscriptions_db() -> None:
    conn = _db()
    with conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS subscriptions (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            provider TEXT NOT NULL,
            ref TEXT NOT NULL,
            name TEXT NOT NULL,
            art TEXT,
            options_json TEXT NOT NULL,
            known_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'idle',
            last_result TEXT,
            last_checked_ms INTEGER,
            created_at_ms INTEGER NOT NULL,
            UNIQUE (kind, provider, ref)
        )
        """)
        # A check cut off by a restart
        conn.execute("UPDATE subscriptions SET status = 'idle' WHERE status = 'checking'")


def _row(row) -> Dict[str, Any]:
    d = dict(row)
    d["options"] = json.loads(d.pop("options_json") or "{}")
    d["known"] = json.loads(d.pop("known_json") or "[]")
    return d


def get(sub_id: str) -> Optional[Dict[str, Any]]:
    row = _db().execute("SELECT * FROM subscriptions WHERE id = ?", (sub_id,)).fetchone()
    return _row(row) if row else None


def find(kind: str, provider: str, ref: str) -> Optional[Dict[str, Any]]:
    row = _db().execute(
        "SELECT * FROM subscriptions WHERE kind = ? AND provider = ? AND ref = ?", (kind, provider, ref)
    ).fetchone()
    return _row(row) if row else None


def list_all() -> List[Dict[str, Any]]:
    rows = _db().execute("SELECT * FROM subscriptions ORDER BY created_at_ms DESC").fetchall()
    out = []
    for r in rows:
        d = _row(r)
        d["known_count"] = len(d.pop("known"))
        out.append(d)
    return out


def create(kind: str, provider: str, ref: str, name: str, art: Optional[str],
           options: Dict[str, Any], known: Optional[List[str]] = None) -> Dict[str, Any]:
    sub_id = secrets.token_hex(6)
    conn = _db()
    with conn:
        conn.execute(
            "INSERT INTO subscriptions (id, kind, provider, ref, name, art, options_json, known_json, created_at_ms) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (sub_id, kind, provider, ref, name[:200], art, json.dumps(options), json.dumps(known or []), _now_ms()),
        )
    return get(sub_id)


def delete(sub_id: str) -> bool:
    conn = _db()
    with conn:
        return conn.execute("DELETE FROM subscriptions WHERE id = ?", (sub_id,)).rowcount > 0


def _set(sub_id: str, **fields: Any) -> None:
    if "known" in fields:
        fields["known_json"] = json.dumps(fields.pop("known"))
    cols = ", ".join(f"{k} = ?" for k in fields)
    conn = _db()
    with conn:
        conn.execute(f"UPDATE subscriptions SET {cols} WHERE id = ?", (*fields.values(), sub_id))


def song_key(song: Dict) -> str:
    return f"{(song.get('artist') or '').strip().casefold()}|{(song.get('title') or '').strip().casefold()}"


# ============ checking ============

def _queue(sub: Dict, batch_id: str, title: str, artist: str, tracks: List[Dict], kind: str,
           album_artist: Optional[str] = None) -> Dict:
    o = sub["options"]
    navidrome_path = resolve_navidrome_library_path_optional(o.get("navidrome_library"))
    return plan_track_batch(
        batch_id, title, artist, tracks, sub["provider"], "navidrome", o["format"], o.get("quality"),
        int(o.get("max_retries") or 0), navidrome_path, kind=kind, album_artist=album_artist,
        source="auto",  # the source saved in Settings at the time of the download
    )


def _released_after(release_date: str, follow_ms: int) -> bool:
    """True when the release is new enough to count as new music (unknown dates count)."""
    try:
        released = datetime.strptime(release_date[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return True
    followed = datetime.fromtimestamp(follow_ms / 1000, tz=timezone.utc)
    return released >= followed - timedelta(days=NEW_RELEASE_GRACE_DAYS)


def _check_artist(sub: Dict, svc) -> Dict:
    artist = svc.get_artist_details(sub["ref"])
    if not artist:
        raise LookupError("the artist is no longer in the catalog")
    known = set(sub["known"])
    queued = skipped_library = albums = 0
    for alb in artist.get("albums") or []:
        album_id = str(alb.get("id") or "")
        if not album_id or album_id in known:
            continue
        if not _released_after(alb.get("release_date") or "", sub["created_at_ms"]):
            known.add(album_id)
            continue
        if albums >= ARTIST_ALBUMS_PER_CHECK:
            break  # the rest next time
        album = svc.get_album_details(album_id)
        if not album or not album.get("tracks"):
            known.add(album_id)
            continue
        result = _queue(sub, album_id, album["name"], album["artist"], album["tracks"], "album",
                        album_artist=(album.get("artists") or [album["artist"]])[0])
        if result["already_running"]:
            continue
        known.add(album_id)
        albums += 1
        queued += len(result["queued"])
        skipped_library += result["skipped_library"]
    msg = f"{albums} new release(s), {queued} song(s) queued" if albums else "No new releases"
    if skipped_library:
        msg += f" ({skip_summary(skipped_library, 0)})"
    return {"known": sorted(known), "queued": queued, "message": msg}


def _queue_tracks(sub: Dict, tracks: List[Dict], seen: List[str], known: set) -> Dict:
    if not tracks:
        known.update(seen)
        return {"known": sorted(known), "queued": 0, "message": "Nothing new"}
    result = _queue(sub, f"sync-{sub['id']}", sub["name"], "", tracks, "playlist")
    if result["already_running"]:
        return {"known": sorted(known), "queued": 0, "message": "The last sync is still downloading"}
    known.update(seen)
    queued = len(result["queued"])
    msg = f"{queued} new song(s) queued" if queued else "Nothing new to download"
    skipped = skip_summary(result["skipped_library"], result["skipped_inflight"])
    if skipped:
        msg += f" ({skipped})"
    return {"known": sorted(known), "queued": queued, "message": msg}


def _check_playlist(sub: Dict, svc) -> Dict:
    playlist = svc.get_playlist_details(sub["ref"])
    if not playlist:
        raise LookupError("the playlist is gone or private")
    known = set(sub["known"])
    new = [t for t in playlist.get("tracks") or [] if str(t.get("id")) not in known]
    result = _queue_tracks(sub, new, [str(t["id"]) for t in new], known)
    result["songs"] = playlist_files.songs_from_tracks(playlist.get("tracks") or [])
    return result


def _check_list(sub: Dict, svc) -> Dict:
    listing = LIST_KINDS[sub["kind"]](sub["ref"])
    known = set(sub["known"])
    new_songs = [s for s in listing["songs"] if song_key(s) not in known]
    matches = importers.match_tracks(new_songs, svc.search_tracks) if new_songs else []
    tracks, ids = [], set()
    for m in matches:
        t = m["track"]
        if t and str(t["id"]) not in ids:
            ids.add(str(t["id"]))
            tracks.append(t)
    # Songs not in the catalog are not searched again on every check
    result = _queue_tracks(sub, tracks, [song_key(s) for s in new_songs], known)
    missing = len(new_songs) - sum(1 for m in matches if m["track"])
    if missing:
        result["message"] += f"; {missing} not found in the catalog"
    # The whole current list, in its order (a Weekly Jams file shows this week's songs)
    result["songs"] = [playlist_files.song(s.get("artist"), s.get("title"), s.get("album"), s.get("duration_ms"))
                       for s in listing["songs"]]
    return result


def check(sub_id: str, get_service: Callable[[str], Any]) -> Optional[Dict]:
    """Look for new music now. Returns the updated subscription."""
    with _check_lock:
        sub = get(sub_id)
        if not sub:
            return None
        _set(sub_id, status="checking")
        try:
            svc = get_service(sub["provider"])
            if sub["kind"] == "artist":
                result = _check_artist(sub, svc)
            elif sub["kind"] == "playlist":
                result = _check_playlist(sub, svc)
            else:
                result = _check_list(sub, svc)
            _set(sub_id, status="idle", known=result["known"], last_result=result["message"],
                 last_checked_ms=_now_ms())
            if result.get("songs") is not None and sub["options"].get("playlist_file", True):
                _save_playlist_file(sub, result["songs"])
            if result.get("queued"):
                notify.new_music(sub["name"], result["message"])
        except Exception as e:
            detail = getattr(e, "detail", None) or str(e) or type(e).__name__
            print(f"Subscription check failed for {sub['name']}: {detail}")
            _set(sub_id, status="idle", last_result=f"Check failed: {detail}", last_checked_ms=_now_ms())
            notify.download_failed(f"Checking {sub['name']}", str(detail))
    return get(sub_id)


def _save_playlist_file(sub: Dict, songs: List[Dict]) -> None:
    try:
        root = resolve_navidrome_library_path_optional(sub["options"].get("navidrome_library"))
        playlist_files.save(f"sub-{sub['id']}", sub["name"], root, songs)
    except Exception as e:
        print(f"Playlist file for {sub['name']}: {e}")


def check_in_background(sub_id: str, get_service: Callable[[str], Any]) -> None:
    _set(sub_id, status="checking")
    threading.Thread(target=check, args=(sub_id, get_service), daemon=True, name=f"sub-{sub_id}").start()


def due(now_ms: Optional[int] = None) -> List[str]:
    hours = config.SUBSCRIPTION_CHECK_HOURS
    if hours <= 0:
        return []
    cutoff = (now_ms or _now_ms()) - int(hours * 3600 * 1000)
    rows = _db().execute(
        "SELECT id FROM subscriptions WHERE status = 'idle' AND (last_checked_ms IS NULL OR last_checked_ms < ?) "
        "ORDER BY COALESCE(last_checked_ms, 0)",
        (cutoff,),
    ).fetchall()
    return [r["id"] for r in rows]


def start_background(get_service: Callable[[str], Any]) -> None:
    if config.SUBSCRIPTION_CHECK_HOURS <= 0:
        print("Subscription checks are off (SUBSCRIPTION_CHECK_HOURS=0)")
        return

    def runner() -> None:
        time.sleep(60)  # let startup finish first
        while True:
            for sub_id in due():
                check(sub_id, get_service)
            time.sleep(POLL_SEC)

    threading.Thread(target=runner, daemon=True, name="subscriptions").start()
