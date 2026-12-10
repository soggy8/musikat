"""Downloading a file chosen in the source picker, and the checks on what is sent."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app as app_module
import downloads
from services import clients
from utils.job_store import get_job

TRACK = {"id": "sp1", "name": "Song", "artist": "Band", "artists": ["Band"], "album": "Album",
         "album_artist": "Band", "duration_ms": 200_000}
client = TestClient(app_module.app)


class Soulseek:
    def __init__(self, ok=True):
        self.ok, self.picked, self.searched = ok, [], 0

    def download_one(self, cand, dest_base, progress=None):
        self.picked.append(cand)
        if not self.ok:
            return {"success": False, "error": "the peer did not accept the download"}
        Path(dest_base + ".flac").write_bytes(b"flac")
        return {"success": True, "file_path": dest_base + ".flac", "format": "flac", "username": cand["username"]}

    def search_and_download(self, *a, **k):
        self.searched += 1
        return {"success": False, "error": "should not search"}


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module.config, "NAVIDROME_MUSIC_PATHS_LIST", [str(tmp_path)])
    monkeypatch.setattr(app_module.deezer_service, "get_track_details", lambda tid: dict(TRACK, id=tid))
    monkeypatch.setattr(clients.metadata_service, "apply_metadata", lambda *a, **k: True)
    monkeypatch.setattr(clients.navidrome_service, "finalize_track", lambda p: {"success": True})
    return tmp_path


PICK = {"source": "soulseek", "username": "bob", "filename": "music\\Band\\Album\\01 Song.flac",
        "size": 30_000_000, "extension": "flac"}


def test_a_picked_soulseek_file_is_downloaded_as_is(library, monkeypatch):
    slsk = Soulseek()
    monkeypatch.setattr(downloads, "soulseek_service", slsk)
    monkeypatch.setattr(app_module.youtube_service, "search_and_download",
                        lambda *a: pytest.fail("a picked file must not fall back to YouTube"))
    downloads.download_and_process("sp1", "navidrome", None, "m4a", None, "deezer", 0, str(library), "auto", PICK)
    job = get_job("sp1")
    assert job["status"] == "completed", job["message"]
    assert "from Soulseek, FLAC, bob" in job["message"]
    assert (library / "Band" / "Album" / "Song.flac").exists()
    assert slsk.picked == [PICK] and slsk.searched == 0


def test_a_failed_pick_does_not_fall_back(library, monkeypatch):
    monkeypatch.setattr(downloads, "soulseek_service", Soulseek(ok=False))
    monkeypatch.setattr(app_module.youtube_service, "search_and_download",
                        lambda *a: pytest.fail("a picked file must not fall back to YouTube"))
    downloads.download_and_process("sp2", "navidrome", None, "m4a", None, "deezer", 0, str(library), "auto", PICK)
    job = get_job("sp2")
    assert job["status"] == "error"
    assert job["message"] == "Soulseek: the peer did not accept the download"


def body(**extra):
    return {"track_id": "sp9", "location": "local", **extra}


SLSK_FILE = {"username": "bob", "filename": "music\\Band\\01 Song.flac", "size": 1000}
SC_TRACK = {"url": "https://api.soundcloud.com/tracks/123"}


@pytest.mark.parametrize("extra,status,detail", [
    ({"soulseek_file": SLSK_FILE}, 400, "Soulseek is not set up"),
    ({"soundcloud_track": SC_TRACK, "video_id": "aaaaaaaaaaa"}, 400, "Pick one file"),
])
def test_picks_are_checked(extra, status, detail, monkeypatch):
    monkeypatch.setattr(app_module.config, "SOULSEEK_ENABLED", False)
    monkeypatch.setattr(app_module.config, "SOUNDCLOUD_ENABLED", True)
    r = client.post("/api/download", json=body(**extra))
    assert r.status_code == status and detail in r.json()["detail"]


@pytest.mark.parametrize("filename", ["music\\Band\\cover.jpg", "music\\Band\\setup.exe", "noextension"])
def test_only_audio_files_can_be_picked_from_soulseek(filename, monkeypatch):
    monkeypatch.setattr(app_module.config, "SOULSEEK_ENABLED", True)
    r = client.post("/api/download", json=body(soulseek_file=dict(SLSK_FILE, filename=filename)))
    assert r.status_code == 400 and "not an audio file" in r.json()["detail"]


@pytest.mark.parametrize("url", ["https://evil.example/soundcloud.com/x", "http://soundcloud.com/a/b",
                                 "https://soundcloud.com.evil.example/a", "file:///etc/passwd"])
def test_only_soundcloud_links_can_be_picked(url, monkeypatch):
    monkeypatch.setattr(app_module.config, "SOUNDCLOUD_ENABLED", True)
    r = client.post("/api/download", json=body(soundcloud_track={"url": url}))
    assert r.status_code == 400 and "Not a SoundCloud track link" in r.json()["detail"]


def test_source_list_rejects_unknown_or_missing_sources(monkeypatch):
    assert client.get("/api/sources/bandcamp/sp1").status_code == 404
    monkeypatch.setattr(app_module.config, "SOULSEEK_ENABLED", False)
    r = client.get("/api/sources/soulseek/sp1")
    assert r.status_code == 400 and "not set up" in r.json()["detail"]
