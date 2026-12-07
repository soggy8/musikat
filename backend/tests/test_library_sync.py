"""Library sync: exact ISRC matches, no guessing, unchanged files skipped."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from services.metadata import MetadataService
from utils import navidrome_library_sync as sync


def test_best_catalog_id_requires_title_and_artist():
    hits = [{"id": "1", "name": "Other Song", "artist": "Band"}, {"id": "2", "name": "Song", "artist": "Someone Else"}]
    assert sync._best_catalog_id(hits, "Band", "Song") is None
    hits.append({"id": "3", "name": "Song (Remastered)", "artist": "Band"})
    assert sync._best_catalog_id(hits, "Band", "Song") == "3"


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
@pytest.mark.parametrize("ext,codec", [("mp3", "libmp3lame"), ("m4a", "aac"), ("flac", "flac")])
def test_isrc_match_and_incremental_runs(tmp_path, monkeypatch, ext, codec):
    f = tmp_path / f"song.{ext}"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc", "-t", "0.2",
                    "-c:a", codec, str(f)], check=True)
    MetadataService().apply_metadata(str(f), {"name": "Song", "artist": "Band", "album": "A",
                                              "isrc": "USRC17607839", "lyrics": ""})
    assert sync.read_isrc(f) == "USRC17607839"

    class Catalog:
        calls = 0

        def get_track_by_isrc(self, isrc):
            Catalog.calls += 1
            return {"id": "isrc-hit"} if isrc == "USRC17607839" else None

        def search_tracks(self, *a, **k):
            raise AssertionError("ISRC match should not need a search")

    recorded = []
    monkeypatch.setattr(sync.config, "NAVIDROME_MUSIC_PATHS_LIST", [str(tmp_path)])
    monkeypatch.setattr(sync.config, "NAVIDROME_SYNC_API_DELAY_SEC", 0)
    monkeypatch.setattr(sync, "record_completed_download", lambda tid, p: recorded.append((tid, p)))
    synced = {}
    monkeypatch.setattr(sync, "get_synced_mtimes", lambda: dict(synced))
    monkeypatch.setattr(sync, "mark_file_synced", lambda p, m: synced.__setitem__(p, m))

    sync.run_navidrome_library_sync(Catalog(), None)
    sync.run_navidrome_library_sync(Catalog(), None)
    assert recorded == [("isrc-hit", "deezer")]
    assert Catalog.calls == 1  # second run skipped the unchanged file


def test_non_latin_titles_match():
    from utils.navidrome_library_sync import _best_catalog_id

    hits = [{"id": "1", "artist": "Тоше Проески", "name": "Бидини"},
            {"id": "2", "artist": "Тоше Проески", "name": "Жива рана"}]
    assert _best_catalog_id(hits, "Тоше Проески", "Жива рана") == "2"
    assert _best_catalog_id(hits, "Тоше Проески", "Друга песна") is None
    assert _best_catalog_id([{"id": "3", "artist": "米津玄師", "name": "Lemon"}], "米津玄師", "Lemon") == "3"
    assert _best_catalog_id([{"id": "4", "artist": "Beyoncé", "name": "Halo"}], "Beyonce", "Halo") == "4"
