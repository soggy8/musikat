"""The download worker end to end, with catalog and YouTube faked."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import app as app_module
from services import clients
from utils.job_store import get_job, has_completed_download
from validation import DEFAULT_FORMAT  # reverse downloads use the server default

TRACK = {"id": "p1", "name": "Song", "artist": "Band", "artists": ["Band"], "album": "Album",
         "album_artist": "Band", "duration_ms": 1000}


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module.config, "NAVIDROME_MUSIC_PATHS_LIST", [str(tmp_path)])
    monkeypatch.setattr(app_module.deezer_service, "get_track_details", lambda tid: dict(TRACK, id=tid))
    monkeypatch.setattr(clients.metadata_service, "apply_metadata", lambda *a: True)
    monkeypatch.setattr(clients.navidrome_service, "finalize_track", lambda p: {"success": True})
    return tmp_path


def fake_download(result_ok=True, low=False):
    def run(name, artist, path, info, video_id, fmt, quality):
        Path(path).with_suffix(".part").write_bytes(b"partial")
        if not result_ok:
            return {"success": False, "error": "Video unavailable"}
        Path(path).write_bytes(b"audio")
        return {"success": True, "file_path": path, "low_confidence": low, "match_title": "Song (Live)"}
    return run


def test_navidrome_download_lands_in_library(library, monkeypatch):
    monkeypatch.setattr(app_module.youtube_service, "search_and_download", fake_download(low=True))
    app_module.download_and_process("p1", "navidrome", None, "m4a", None, "deezer", 0, str(library))
    job = get_job("p1")
    assert job["status"] == "completed"
    assert "uncertain match" in job["message"]
    assert Path(job["file_path"]) == library / "Band" / "Album" / "Song.m4a"
    assert has_completed_download("p1", "deezer")


def test_failed_download_cleans_up_staging(library, monkeypatch):
    monkeypatch.setattr(app_module.youtube_service, "search_and_download", fake_download(result_ok=False))
    app_module.download_and_process("p2", "navidrome", None, "m4a", None, "deezer", 0, str(library))
    assert get_job("p2")["status"] == "error"
    assert not os.path.exists(os.path.join(app_module.config.DOWNLOAD_DIR, "temp", "p2"))


def test_track_already_in_library_is_skipped(library, monkeypatch):
    (library / "Band" / "Album").mkdir(parents=True)
    (library / "Band" / "Album" / "Song.m4a").write_bytes(b"x")
    monkeypatch.setattr(app_module.youtube_service, "search_and_download",
                        lambda *a: pytest.fail("should not download"))
    app_module.download_and_process("p3", "navidrome", None, "m4a", None, "deezer", 0, str(library))
    assert get_job("p3")["message"] == "Already in your library"


def test_browser_download_gets_a_link(library, monkeypatch):
    monkeypatch.setattr(app_module.youtube_service, "search_and_download", fake_download())
    app_module.download_and_process("p4", "local", None, "m4a", None, "deezer", 0, None)
    job = get_job("p4")
    assert job["status"] == "completed" and job["download_url"].startswith("api/download/file/p4?filename=")


def test_reverse_download_requires_metadata(monkeypatch):
    from fastapi.testclient import TestClient

    r = TestClient(app_module.app).post("/api/reverse/download",
                                        json={"youtube_url": "https://youtu.be/abcdefghijk", "metadata": {"name": "x"}})
    assert r.status_code == 400


def test_reverse_download_rejects_a_bad_date():
    from fastapi.testclient import TestClient

    r = TestClient(app_module.app).post("/api/reverse/download", json={
        "youtube_url": "https://youtu.be/abcdefghijk",
        "metadata": {"name": "x", "artist": "y", "release_date": "next tuesday"}})
    assert r.status_code == 400 and "Release date" in r.json()["detail"]


def test_failed_tagging_is_reported(library, monkeypatch):
    monkeypatch.setattr(app_module.youtube_service, "search_and_download", fake_download())
    monkeypatch.setattr(clients.metadata_service, "apply_metadata", lambda *a: False)
    app_module.download_and_process("p5", "navidrome", None, "m4a", None, "deezer", 0, str(library))
    job = get_job("p5")
    assert job["status"] == "completed" and "tags and cover could not be written" in job["message"]


def test_manual_artists_split_only_on_semicolons():
    from downloads import manual_track_info
    from utils.file_handler import primary_album_artist

    info = manual_track_info({"name": "September", "artist": "Earth, Wind & Fire; Guest",
                              "album_artist": "Earth, Wind & Fire"}, "yt-x", {})
    assert info["artists"] == ["Earth, Wind & Fire", "Guest"]
    assert primary_album_artist(info) == "Earth, Wind & Fire"


def test_reverse_download_can_skip_a_song_already_in_the_library(library, monkeypatch):
    album = library / "Band" / "Album"
    album.mkdir(parents=True)
    (album / f"Song.{DEFAULT_FORMAT}").write_bytes(b"x")
    monkeypatch.setattr(app_module.youtube_service, "extract_video_info",
                        lambda url: {"success": True, "video_id": "abcdefghijk", "duration": 1})
    monkeypatch.setattr(app_module.youtube_service, "download_by_video_id",
                        lambda *a: pytest.fail("should not download"))
    app_module.reverse_download_and_process(
        "yt-skip", "https://youtu.be/abcdefghijk", "navidrome", None,
        {"name": "Song", "artist": "Band", "album": "Album", "album_artist": "Band"}, "deezer", str(library), True)
    job = get_job("yt-skip")
    assert job["status"] == "completed" and job["stage"] == "skipped"


def test_reverse_download_overwrites_nothing_by_default(library, monkeypatch):
    album = library / "Band" / "Album"
    album.mkdir(parents=True)
    (album / f"Song.{DEFAULT_FORMAT}").write_bytes(b"old")
    monkeypatch.setattr(app_module.youtube_service, "extract_video_info",
                        lambda url: {"success": True, "video_id": "abcdefghijk", "duration": 1})

    def download(video_id, path, fmt):
        Path(path).write_bytes(b"new")
        return {"success": True, "file_path": path}

    monkeypatch.setattr(app_module.youtube_service, "download_by_video_id", download)
    app_module.reverse_download_and_process(
        "yt-again", "https://youtu.be/abcdefghijk", "navidrome", None,
        {"name": "Song", "artist": "Band", "album": "Album", "album_artist": "Band"}, "deezer", str(library))
    assert get_job("yt-again")["status"] == "completed"
    assert (album / f"Song.{DEFAULT_FORMAT}").read_bytes() == b"old"  # a second copy, not an overwrite
    assert (album / f"Song (1).{DEFAULT_FORMAT}").read_bytes() == b"new"
