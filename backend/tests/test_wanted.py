"""Failed downloads into the library are tried again later."""

from __future__ import annotations

from pathlib import Path

import pytest

import app as app_module
import config
import downloads
import wanted
from services import clients
from utils.job_store import get_job, upsert_job


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    wanted.init_wanted_db()
    for w in wanted.list_all():
        wanted.remove(w["track_id"], w["provider"])
    monkeypatch.setattr(config, "RETRY_FAILED_TIMES", 3)
    monkeypatch.setattr(config, "RETRY_FAILED_HOURS", 6)


H = 3600 * 1000


def test_tries_get_further_apart_then_stop(monkeypatch):
    now = [1_000_000_000_000]
    monkeypatch.setattr(wanted, "_now_ms", lambda: now[0])
    gaps = []
    for _ in range(4):
        wanted.record_failure("w1", "deezer", "Band - Song", {"format": "m4a"}, "Video unavailable")
        w = wanted.get("w1", "deezer")
        gaps.append(None if w["next_try_ms"] is None else (w["next_try_ms"] - now[0]) // H)
    assert gaps == [6, 24, 96, None]  # gave up after 3 tries, still listed
    assert wanted.list_all()[0]["attempts"] == 4


def test_only_due_songs_are_tried_and_not_twice(monkeypatch):
    now = [1_000_000_000_000]
    monkeypatch.setattr(wanted, "_now_ms", lambda: now[0])
    wanted.record_failure("w2", "deezer", "A", {}, "x")
    wanted.record_failure("w3", "deezer", "B", {}, "x")
    assert wanted.due(now[0]) == []
    started = []
    later = now[0] + 7 * H
    assert wanted.retry(wanted.due(later), started.append) == 2
    upsert_job("w2", status="queued", message="", progress=0)
    assert wanted.retry(wanted.due(later), started.append) == 1  # w2 is already running
    assert [s["track_id"] for s in started] == ["w2", "w3", "w3"]


def test_turned_off(monkeypatch):
    monkeypatch.setattr(config, "RETRY_FAILED_TIMES", 0)
    wanted.record_failure("w4", "deezer", "A", {}, "x")
    assert wanted.list_all() == []


TRACK = {"id": "w5", "name": "Song", "artist": "Band", "artists": ["Band"], "album": "Album",
         "album_artist": "Band", "duration_ms": 1000}


def test_a_failed_library_download_is_kept_and_cleared_by_a_later_success(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module.config, "NAVIDROME_MUSIC_PATHS_LIST", [str(tmp_path)])
    monkeypatch.setattr(app_module.deezer_service, "get_track_details", lambda tid: dict(TRACK, id=tid))
    monkeypatch.setattr(clients.metadata_service, "apply_metadata", lambda *a, **k: True)
    monkeypatch.setattr(clients.navidrome_service, "finalize_track", lambda p: {"success": True})
    monkeypatch.setattr(downloads, "soulseek_service", None)
    monkeypatch.setattr(downloads, "soundcloud_service", None)
    ok = {"now": False}

    def youtube(name, artist, path, info, video_id, fmt, quality):
        if not ok["now"]:
            return {"success": False, "error": "Sign in to confirm you're not a bot"}
        Path(path).write_bytes(b"audio")
        return {"success": True, "file_path": path}

    monkeypatch.setattr(app_module.youtube_service, "search_and_download", youtube)
    run = lambda: downloads._run_logged(downloads.download_and_process, "w5", "navidrome", "aaaaaaaaaaa", "m4a",  # noqa: E731
                                        "192", "deezer", 0, str(tmp_path), "youtube")
    run()
    w = wanted.get("w5", "deezer")
    assert w["name"] == "Band - Song" and "not a bot" in w["last_error"]
    assert w["options"] == {"format": "m4a", "quality": "192", "max_retries": 0,
                            "navidrome_library": str(tmp_path)}

    # Tried again the way the server does it: no video id (the match is looked up afresh),
    # and the source saved in Settings now rather than the one asked for then
    started = []
    monkeypatch.setattr(app_module, "submit_download", lambda fn, *args: started.append(args) or fn(*args))
    ok["now"] = True
    app_module._start_wanted(w)
    assert started[0][2] is None and started[0][-1] == "auto"
    assert get_job("w5")["status"] == "completed"
    assert wanted.get("w5", "deezer") is None


def test_browser_downloads_and_picked_files_are_not_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module.deezer_service, "get_track_details", lambda tid: dict(TRACK, id=tid))
    monkeypatch.setattr(downloads, "soulseek_service", None)
    monkeypatch.setattr(downloads, "soundcloud_service", None)
    monkeypatch.setattr(app_module.youtube_service, "search_and_download",
                        lambda *a: {"success": False, "error": "nope"})
    downloads._run_logged(downloads.download_and_process, "w6", "local", None, "m4a", None, "deezer", 0, None)
    assert wanted.list_all() == []
