"""File names from catalog data or user input must never escape the target folders."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app as app_module
import downloads
from services.navidrome import NavidromeService
from utils.file_handler import primary_album_artist, sanitize_filename, track_artists
from utils.job_store import upsert_job


@pytest.mark.parametrize("raw", ["..", ".", "../..", " .. ", "a/../..", "\x00\n"])
def test_sanitize_never_returns_a_parent_reference(raw):
    out = sanitize_filename(raw)
    assert out not in ("", ".", "..") and "/" not in out and "\\" not in out


def test_sanitize_truncates_long_names_on_character_boundary():
    out = sanitize_filename("ł" * 300)
    assert len(out.encode()) <= 200
    out.encode().decode()  # still valid UTF-8


def test_navidrome_target_stays_inside_library(tmp_path):
    svc = NavidromeService()
    evil = {"name": "../../escape", "artist": "..", "album_artist": "..", "album": ".."}
    target = svc.get_target_path(evil, "m4a", str(tmp_path))
    assert Path(os.path.realpath(target)).is_relative_to(tmp_path.resolve())


def test_comma_in_artist_name_is_not_split():
    info = {"artist": "Tyler, The Creator", "artists": ["Tyler, The Creator"],
            "album_artist": "Tyler, The Creator", "album_artists": ["Tyler, The Creator"]}
    assert track_artists(info) == ["Tyler, The Creator"]
    assert primary_album_artist(info) == "Tyler, The Creator"


@pytest.fixture(scope="module")
def client():
    return TestClient(app_module.app)


@pytest.mark.parametrize("fmt", ["../../etc/x", "exe", "mp3/../../a"])
def test_download_rejects_unknown_format(client, fmt):
    r = client.post("/api/download", json={"track_id": "1", "format": fmt})
    assert r.status_code == 400


def test_download_rejects_bad_quality(client):
    r = client.post("/api/download", json={"track_id": "1", "format": "mp3", "quality": "-af evil"})
    assert r.status_code == 400


def test_file_endpoint_never_serves_or_deletes_library_files(client, tmp_path):
    library_file = tmp_path / "Contemporary" / "song.m4a"
    library_file.parent.mkdir()
    library_file.write_bytes(b"x")
    upsert_job("lib-job", status="completed", message="done", file_path=str(library_file),
               download_url="api/download/file/lib-job?filename=song.m4a")
    r = client.get("/api/download/file/lib-job", params={"filename": "song.m4a"})
    assert r.status_code == 404
    assert library_file.exists()


def test_file_endpoint_serves_staged_download(client, monkeypatch):
    import config

    monkeypatch.setattr(app_module, "schedule_temp_cleanup", lambda *a: None)
    temp = Path(config.DOWNLOAD_DIR) / "temp"
    temp.mkdir(parents=True, exist_ok=True)
    f = temp / "Artist - Song.m4a"
    f.write_bytes(b"audio")
    upsert_job("tmp-job", status="completed", message="done", file_path=str(f),
               download_url="api/download/file/tmp-job?filename=Artist%20-%20Song.m4a")
    r = client.get("/api/download/file/tmp-job", params={"filename": "Artist - Song.m4a"})
    assert r.status_code == 200 and r.content == b"audio"


def test_copy_into_library_numbers_same_named_tracks(tmp_path):
    info = {"name": "Intro", "artist": "A", "album": "B"}
    names = []
    for i in range(2):
        src = tmp_path / f"stage{i}" / "A - Intro.m4a"
        src.parent.mkdir()
        src.write_bytes(b"x")
        names.append(downloads.copy_into_library(str(src), info, str(tmp_path / "lib")).name)
        assert not src.exists() and not src.parent.exists()
    assert names == ["Intro.m4a", "Intro (1).m4a"]
    assert not list((tmp_path / "lib").rglob(".*.part"))


@pytest.mark.parametrize("url", ["https://evil.example/x.mp4", "file:///etc/passwd", "http://169.254.169.254/",
                                 "https://youtube.com.evil.example/watch?v=abcdefghijk"])
def test_reverse_flow_only_accepts_youtube(client, url):
    assert client.post("/api/reverse/youtube", json={"url": url}).status_code == 400
    assert client.post("/api/reverse/download", json={"youtube_url": url, "metadata": {"name": "a", "artist": "b"}}).status_code == 400


def test_youtube_urls_and_ids_pass_validation():
    for ok in ("https://www.youtube.com/watch?v=abcdefghijk", "https://youtu.be/abcdefghijk",
               "https://music.youtube.com/watch?v=abcdefghijk", "abcdefghijk"):
        assert app_module.require_youtube_url(ok)


def test_download_rejects_bad_video_id(client):
    r = client.post("/api/download", json={"track_id": "1", "format": "m4a", "video_id": "x&list=evil"})
    assert r.status_code == 400


def test_scan_error_does_not_leak_the_auth_token(monkeypatch):
    import requests

    from services.navidrome import NavidromeService

    svc = NavidromeService()
    svc.api_url, svc.username, svc.password = "https://nd.example", "me", "secret"

    def fail(url, params=None, timeout=None):
        raise requests.ConnectionError(f"Max retries exceeded with url: /rest/startScan.view?t={params['t']}&s={params['s']}")

    monkeypatch.setattr("services.navidrome.requests.get", fail)
    result = svc.finalize_track("/music/a.m4a")
    assert result["success"] is False
    assert "could not connect" in result["error"]
    assert "t=" not in result["error"] and "s=" not in result["error"]
