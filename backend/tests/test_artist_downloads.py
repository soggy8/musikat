"""Artist pages, "download all albums" and the batch "already in library" checks."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app as app_module
import downloads
from utils import library_index
from utils.job_store import upsert_job

ALBUMS = {
    "a1": {"id": "a1", "name": "First", "artist": "Band", "artists": ["Band"],
           "tracks": [{"id": "art-t1", "name": "Old Song", "artist": "Band", "album": "First"},
                      {"id": "art-t2", "name": "New Song", "artist": "Band", "album": "First"}]},
    "a2": {"id": "a2", "name": "Second", "artist": "Band", "artists": ["Band"],
           "tracks": [{"id": "art-t3", "name": "Busy Song", "artist": "Band", "album": "Second"}]},
}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module.config, "NAVIDROME_MUSIC_PATHS_LIST", [str(tmp_path)])
    monkeypatch.setattr(app_module.deezer_service, "get_artist_details", lambda aid: {
        "id": aid, "name": "Band", "albums": [{"id": "a1"}, {"id": "a2"}]})
    monkeypatch.setattr(app_module.deezer_service, "get_album_details", lambda aid: ALBUMS.get(aid))
    queued = []
    monkeypatch.setattr(downloads, "submit_download", lambda fn, track_id, *a: queued.append(track_id))
    # Already in the library under another naming scheme and format
    song = tmp_path / "Band" / "Misc" / "Band - Old Song (Remastered 2011).flac"
    song.parent.mkdir(parents=True)
    song.write_bytes(b"x")
    library_index.scan_library()
    upsert_job("art-t3", status="processing", message="", stage="downloading")
    yield TestClient(app_module.app), queued, tmp_path
    # Jobs live in the shared jobs.db: finish them so the next test starts clean
    for job_id in ("art-t1", "art-t2", "art-t3", "album:a1", "album:a2"):
        upsert_job(job_id, status="completed", message="", stage="done")


def test_artist_download_queues_only_missing_tracks(setup):
    client, queued, _ = setup
    r = client.post("/api/download/artist", json={"artist_id": "9", "location": "navidrome"})
    assert r.status_code == 200, r.text
    data = r.json()
    assert queued == ["art-t2"]
    assert data["total_queued"] == 1
    assert "1 already in library" in data["message"] and "1 still downloading" in data["message"]
    assert [a["album_id"] for a in data["albums"]] == ["a1"]


def test_artist_download_to_the_browser_is_refused(setup):
    client, queued, _ = setup
    r = client.post("/api/download/artist", json={"artist_id": "9", "location": "local"})
    assert r.status_code == 400
    assert queued == []


def test_batch_exists_uses_the_library_index(setup):
    client, _, _ = setup
    r = client.post("/api/tracks/exists", json={"location": "navidrome", "tracks": [
        {"id": "art-t1", "name": "Old Song", "artist": "Band"},
        {"id": "art-t2", "name": "New Song", "artist": "Band"},
        {"id": "x", "name": "Old Song (Live)", "artist": "Band"},
    ]})
    assert r.json()["results"] == {"art-t1": True, "art-t2": False, "x": False}
    r = client.post("/api/tracks/exists", json={"location": "local", "tracks": [{"id": "art-t1", "name": "Old Song", "artist": "Band"}]})
    assert r.json()["results"] == {"art-t1": False}


def test_album_exists_counts_tracks_in_library(setup):
    client, _, _ = setup
    data = client.get("/api/album/a1/exists", params={"location": "navidrome"}).json()
    assert data == {"album_id": "a1", "total": 2, "have": 1, "exists": False, "track_ids": ["art-t1"]}


def test_album_download_skips_tracks_in_library(setup):
    client, queued, _ = setup
    r = client.post("/api/download/album", json={"album_id": "a1", "location": "navidrome"})
    assert r.status_code == 200, r.text
    assert queued == ["art-t2"] and r.json()["skipped_tracks"] == 1


def test_deleted_file_no_longer_counts(setup):
    client, _, root = setup
    (root / "Band" / "Misc" / "Band - Old Song (Remastered 2011).flac").unlink()
    r = client.post("/api/tracks/exists", json={"location": "navidrome", "tracks": [{"id": "art-t1", "name": "Old Song", "artist": "Band"}]})
    assert r.json()["results"] == {"art-t1": False}
