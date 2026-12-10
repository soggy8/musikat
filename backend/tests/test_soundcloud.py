"""SoundCloud fallback: which uploads are accepted, previews, and the source order."""

from __future__ import annotations

from pathlib import Path

import pytest

import app as app_module
import downloads
from services import clients
from services import soundcloud as sc
from utils.job_store import get_job

TRACK = {"id": "sc1", "name": "Midnight City", "artist": "M83", "artists": ["M83"], "album": "Hurry Up",
         "album_artist": "M83", "duration_ms": 243_000}


def entry(title, uploader="M83", duration=243, url=None):
    return {"title": title, "uploader": uploader, "duration": duration,
            "url": url or f"https://soundcloud.com/x/{abs(hash(title))}"}


@pytest.fixture
def service():
    return sc.SoundCloudService(app_module.youtube_service)


def test_only_the_same_recording_is_accepted(service):
    found = service.candidates(TRACK, [
        entry("Midnight City (Cover)", uploader="Someone"),
        entry("Midnight City (Live at Coachella)"),
        entry("M83 - Midnight City (Eric Prydz Remix)"),
        entry("Midnight City", duration=300),          # a different edit
        entry("Midnight City", uploader="Other Band"),  # same title, other artist
        entry("M83 - Midnight City", uploader="Mute Records", url="https://soundcloud.com/mute/midnight-city"),
    ])
    assert [c["url"] for c in found] == ["https://soundcloud.com/mute/midnight-city"]


def test_variant_words_in_the_catalog_title_are_allowed(service):
    live = dict(TRACK, name="Midnight City (Live)")
    assert service.candidates(live, [entry("M83 - Midnight City (Live)")])


def test_a_paid_track_preview_is_skipped(service, tmp_path, monkeypatch):
    monkeypatch.setattr(service, "_search", lambda q: [
        entry("M83 - Midnight City", url="https://soundcloud.com/a/preview"),
        entry("Midnight City", url="https://soundcloud.com/b/full"),
    ])
    lengths = {"https://soundcloud.com/a/preview": 30.0, "https://soundcloud.com/b/full": 243.4}
    files = {}

    def download(url, path, fmt, quality):
        out = f"{path}.{len(files)}.m4a"
        Path(out).write_bytes(b"audio")
        files[out] = lengths[url]
        return {"success": True, "file_path": out}

    monkeypatch.setattr(service.yt, "download_url", download)
    monkeypatch.setattr(sc, "_audio_length", lambda p: files[p])
    monkeypatch.setattr(sc, "_defragment_m4a", lambda p: None)
    result = service.search_and_download(TRACK, str(tmp_path / "song"), "m4a")
    assert result["success"]
    assert files[result["file_path"]] == 243.4
    assert len(list(tmp_path.iterdir())) == 1  # the preview was deleted


def test_only_previews_gives_a_clear_error(service, tmp_path, monkeypatch):
    monkeypatch.setattr(service, "_search", lambda q: [entry("M83 - Midnight City")])

    def download(url, path, fmt, quality):
        Path(path).write_bytes(b"audio")
        return {"success": True, "file_path": path}

    monkeypatch.setattr(service.yt, "download_url", download)
    monkeypatch.setattr(sc, "_audio_length", lambda p: 30.0)
    monkeypatch.setattr(sc, "_defragment_m4a", lambda p: None)
    result = service.search_and_download(TRACK, str(tmp_path / "song"), "m4a")
    assert result == {"success": False, "error": "only a short preview is free on SoundCloud"}


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module.config, "NAVIDROME_MUSIC_PATHS_LIST", [str(tmp_path)])
    monkeypatch.setattr(app_module.deezer_service, "get_track_details", lambda tid: dict(TRACK, id=tid))
    monkeypatch.setattr(clients.metadata_service, "apply_metadata", lambda *a, **k: True)
    monkeypatch.setattr(clients.navidrome_service, "finalize_track", lambda p: {"success": True})
    monkeypatch.setattr(downloads, "soulseek_service", None)
    calls = []
    monkeypatch.setattr(app_module.youtube_service, "search_and_download",
                        lambda *a: calls.append("youtube") or {"success": False, "error": "Video unavailable"})
    service = sc.SoundCloudService(app_module.youtube_service)

    def sc_download(info, path, fmt, quality=None, progress=None):
        calls.append("soundcloud")
        Path(path).write_bytes(b"audio")
        return {"success": True, "file_path": path, "match_title": "M83 - Midnight City (Mute Records)"}

    monkeypatch.setattr(service, "search_and_download", sc_download)
    monkeypatch.setattr(downloads, "soundcloud_service", service)
    return tmp_path, calls


def test_soundcloud_is_used_when_youtube_fails(pipeline):
    library, calls = pipeline
    downloads.download_and_process("sc-a", "navidrome", None, "m4a", None, "deezer", 0, str(library))
    job = get_job("sc-a")
    assert job["status"] == "completed", job["message"]
    assert calls == ["youtube", "soundcloud"]
    assert "from SoundCloud" in job["message"] and "YouTube: Video unavailable" in job["message"]
    assert Path(job["file_path"]) == library / "M83" / "Hurry Up" / "Midnight City.m4a"


def test_youtube_first_falls_back_to_soundcloud(pipeline):
    library, calls = pipeline
    downloads.download_and_process("sc-b", "navidrome", None, "m4a", None, "deezer", 0, str(library), "youtube")
    job = get_job("sc-b")
    assert job["status"] == "completed" and calls == ["youtube", "soundcloud"]
    assert job["fallback"]["wanted"] == "youtube" and job["fallback"]["used"] == "soundcloud"


def test_soundcloud_only_skips_youtube(pipeline):
    library, calls = pipeline
    downloads.download_and_process("sc-c", "navidrome", None, "m4a", None, "deezer", 0, str(library), "soundcloud")
    assert get_job("sc-c")["status"] == "completed"
    assert calls == ["soundcloud"]


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="needs ffmpeg")
def test_fragmented_m4a_is_rewritten_with_its_length(tmp_path):
    import subprocess

    import mutagen

    path = str(tmp_path / "frag.m4a")
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=3", "-c:a", "aac",
                    "-movflags", "frag_keyframe+empty_moov", path], check=True)
    assert not mutagen.File(path).info.length  # like SoundCloud's stream copy
    sc._defragment_m4a(path)
    assert abs(mutagen.File(path).info.length - 3) < 0.2
    assert abs(sc._audio_length(path) - 3) < 0.2
