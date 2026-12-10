"""Playlists written into the library as .m3u files."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import config
import playlist_files as pf
from utils import library_index


@pytest.fixture
def lib(tmp_path, monkeypatch):
    music = tmp_path / "music"
    music.mkdir()
    monkeypatch.setattr(config, "NAVIDROME_MUSIC_PATHS_LIST", [str(music)])
    monkeypatch.setattr(config, "PLAYLIST_FILES_ENABLED", True)
    monkeypatch.setattr(config, "PLAYLISTS_DIR", "Playlists")
    monkeypatch.setattr(library_index, "_DB_PATH", str(tmp_path / "index.db"))
    library_index.init_library_index_db()
    pf.init_playlist_files_db()
    for row in pf._db().execute("SELECT id FROM library_playlists").fetchall():
        pf.forget(row["id"])
    yield music


def add(music: Path, artist, album, title, ext="flac") -> Path:
    path = music / artist / album / f"{title}.{ext}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\0" * 64)
    library_index._upsert_row(str(path), os.path.normpath(str(music)), artist, album, title, f".{ext}", 64, 0.0)
    return path


SONGS = [pf.song("Pixies", "Hey", "Doolittle", 211_000), pf.song("Pixies", "Debaser", "Doolittle", 172_000),
         pf.song("M83", "Midnight City", "Hurry Up, We're Dreaming", 243_000)]


def test_songs_in_the_library_are_written_in_order(lib):
    add(lib, "M83", "Hurry Up, We're Dreaming", "Midnight City")
    add(lib, "Pixies", "Doolittle", "Hey")
    saved = pf.save("t1", "Mix / Vol: 1", str(lib), SONGS)
    assert saved["found"] == 2
    text = Path(saved["file"]).read_text(encoding="utf-8")
    assert Path(saved["file"]).parent == lib / "Playlists"
    assert text.splitlines() == [
        "#EXTM3U",
        "#PLAYLIST:Mix / Vol: 1",
        "#EXTINF:211,Pixies - Hey",
        "../Pixies/Doolittle/Hey.flac",
        "#EXTINF:243,M83 - Midnight City",
        "../M83/Hurry Up, We're Dreaming/Midnight City.flac",
    ]
    assert "/" not in Path(saved["file"]).name


def test_songs_are_added_as_they_land(lib):
    add(lib, "Pixies", "Doolittle", "Hey")
    saved = pf.save("t2", "Grows", str(lib), SONGS)
    add(lib, "Pixies", "Doolittle", "Debaser")
    assert pf.write("t2") == 2
    assert "Debaser.flac" in Path(saved["file"]).read_text(encoding="utf-8")


def test_an_unchanged_playlist_is_not_rewritten(lib):
    add(lib, "Pixies", "Doolittle", "Hey")
    file = Path(pf.save("t3", "Same", str(lib), SONGS)["file"])
    os.utime(file, (1, 1))
    pf.write("t3")
    assert file.stat().st_mtime == 1  # Navidrome re-imports a playlist when its file changes


def test_no_file_until_a_song_is_there(lib):
    saved = pf.save("t4", "Empty", str(lib), SONGS)
    assert saved["found"] == 0 and not Path(saved["file"]).exists()


def test_the_flac_wins_over_an_mp3_of_the_same_song(lib):
    add(lib, "Pixies", "Doolittle", "Hey", ext="mp3")
    add(lib, "Pixies", "Doolittle", "Hey", ext="flac")
    text = Path(pf.save("t5", "Best", str(lib), SONGS[:1])["file"]).read_text(encoding="utf-8")
    assert text.count("Hey.") == 1 and "Hey.flac" in text


def test_two_playlists_with_one_name_get_two_files(lib):
    add(lib, "Pixies", "Doolittle", "Hey")
    a = pf.save("t6", "Favourites", str(lib), SONGS)["file"]
    b = pf.save("t7", "Favourites", str(lib), SONGS)["file"]
    assert a != b and b.endswith("Favourites (2).m3u")
    assert pf.save("t6", "Favourites", str(lib), SONGS)["file"] == a  # keeps its own file


def test_forgetting_keeps_the_file(lib):
    add(lib, "Pixies", "Doolittle", "Hey")
    file = Path(pf.save("t8", "Kept", str(lib), SONGS)["file"])
    pf.forget("t8")
    assert file.exists() and pf.get("t8") is None


def test_switched_off(lib, monkeypatch):
    monkeypatch.setattr(config, "PLAYLIST_FILES_ENABLED", False)
    add(lib, "Pixies", "Doolittle", "Hey")
    assert pf.save("t9", "Off", str(lib), SONGS) is None
    assert not (lib / "Playlists").exists()


def test_files_in_another_library_are_left_out(lib, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    add(other, "Pixies", "Doolittle", "Hey")
    assert pf.save("t10", "Here only", str(lib), SONGS)["found"] == 0


def test_line_breaks_in_names_cannot_add_entries(lib):
    add(lib, "Pixies", "Doolittle", "Hey")
    songs = [dict(SONGS[0], artist="Pixies")]
    saved = pf.save("t11", "Mix\r\n../../../etc/passwd", str(lib), songs)
    lines = Path(saved["file"]).read_text(encoding="utf-8").splitlines()
    assert lines[1] == "#PLAYLIST:Mix ../../../etc/passwd"
    assert [x for x in lines if not x.startswith("#")] == ["../Pixies/Doolittle/Hey.flac"]
