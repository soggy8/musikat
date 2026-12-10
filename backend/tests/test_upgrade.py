"""Upgrade to FLAC: tags and cover carry over, wrong files are refused, the old file goes."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mutagen.flac import FLAC
from mutagen.id3 import APIC, ID3, TALB, TIT2, TPE1, TPE2, TRCK, USLT
from mutagen.mp4 import MP4, MP4Cover

import app as app_module
import upgrade
from services import clients
from utils import library_index
from utils.job_store import get_job, init_jobs_db

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


def make_audio(path: Path, seconds: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    codec = {".mp3": ["-c:a", "libmp3lame"], ".m4a": ["-c:a", "aac"], ".flac": ["-c:a", "flac"]}[path.suffix]
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=duration={seconds}", *codec, str(path)],
                   check=True)
    return path


def make_mp3(path: Path, seconds: float = 3) -> Path:
    make_audio(path, seconds)
    tags = ID3()
    tags.add(TIT2(text="Hey"))
    tags.add(TPE1(text="Pixies"))
    tags.add(TPE2(text="Pixies"))
    tags.add(TALB(text="Doolittle"))
    tags.add(TRCK(text="5/15"))
    tags.add(USLT(lang="eng", desc="", text="Hey, been trying to meet you"))
    tags.add(APIC(mime="image/png", type=3, desc="", data=PNG))
    tags.save(str(path))
    return path


class FakeSoulseek:
    def __init__(self, seconds=3, fail=None):
        self.seconds, self.fail, self.calls = seconds, fail, []

    def search_and_download(self, track_info, dest_base, progress=lambda p, m: None, formats=None):
        self.calls.append((track_info, formats))
        if self.fail:
            return {"success": False, "error": self.fail}
        path = make_audio(Path(dest_base + ".flac"), self.seconds)
        f = FLAC(str(path))
        f["title"], f["comment"] = "hey (uploader's tag)", "ripped by someone"
        f.save()
        return {"success": True, "file_path": str(path), "username": "peer1"}


@pytest.fixture
def library(tmp_path, monkeypatch):
    init_jobs_db()
    library_index.init_library_index_db()
    monkeypatch.setattr(app_module.config, "NAVIDROME_MUSIC_PATHS_LIST", [str(tmp_path)])
    monkeypatch.setattr(upgrade.navidrome_service, "finalize_track", lambda p: {"success": True})
    return tmp_path


def test_upgrade_replaces_the_file_and_keeps_its_tags(library):
    old = make_mp3(library / "Pixies" / "Doolittle" / "05 Hey.mp3")
    library_index.upsert_file(str(old), root=str(library))
    soulseek = FakeSoulseek()
    upgrade.upgrade_file("upgrade:t1", str(old), soulseek)

    job = get_job("upgrade:t1")
    assert job["status"] == "completed", job["message"]
    new = old.with_suffix(".flac")
    assert not old.exists() and new.exists()
    assert job["file_path"] == str(new) and "peer1" in job["message"]
    assert soulseek.calls[0][1] == ["flac"]
    assert soulseek.calls[0][0]["name"] == "Hey" and soulseek.calls[0][0]["artist"] == "Pixies"

    flac = FLAC(str(new))
    assert flac["title"] == ["Hey"] and flac["album"] == ["Doolittle"] and flac["albumartist"] == ["Pixies"]
    assert flac["tracknumber"] == ["5"] and flac["tracktotal"] == ["15"]
    assert flac["lyrics"] == ["Hey, been trying to meet you"]
    assert "comment" not in flac  # the uploader's tags are gone
    assert flac.pictures[0].data == PNG and flac.pictures[0].mime == "image/png"
    assert library_index.lossy_files(str(library))["total"] == 0
    assert not list((Path(app_module.config.DOWNLOAD_DIR) / "temp").glob("upgrade-t1*"))


def test_m4a_cover_and_tags_carry_over(library):
    old = make_audio(library / "A" / "B" / "song.m4a", 3)
    tags = MP4(str(old))
    tags["\xa9nam"], tags["\xa9ART"], tags["\xa9alb"] = "Song", "Artist", "Album"
    tags["trkn"] = [(2, 9)]
    tags["covr"] = [MP4Cover(PNG, imageformat=MP4Cover.FORMAT_PNG)]
    tags.save()
    upgrade.upgrade_file("upgrade:t2", str(old), FakeSoulseek())
    flac = FLAC(str(old.with_suffix(".flac")))
    assert flac["title"] == ["Song"] and flac["tracknumber"] == ["2"] and flac["tracktotal"] == ["9"]
    assert flac.pictures[0].mime == "image/png"


def test_a_flac_of_the_wrong_length_is_refused(library):
    old = make_mp3(library / "x" / "Hey.mp3", seconds=3)
    upgrade.upgrade_file("upgrade:t3", str(old), FakeSoulseek(seconds=12))
    job = get_job("upgrade:t3")
    assert job["status"] == "error" and "12 s long" in job["message"]
    assert old.exists() and not old.with_suffix(".flac").exists()
    assert not list((Path(app_module.config.DOWNLOAD_DIR) / "temp").glob("upgrade-t3*"))


def test_nothing_found_keeps_the_file(library):
    old = make_mp3(library / "y" / "Hey.mp3")
    upgrade.upgrade_file("upgrade:t4", str(old), FakeSoulseek(fail="no matching file on Soulseek"))
    assert get_job("upgrade:t4")["message"] == "Soulseek: no matching file on Soulseek"
    assert old.exists()


def test_api_lists_and_queues_only_lossy_files_in_the_library(library, monkeypatch):
    mp3 = make_mp3(library / "Pixies" / "Doolittle" / "05 Hey.mp3")
    flac = make_audio(library / "Pixies" / "Doolittle" / "06 Silver.flac", 3)
    for f in (mp3, flac):
        library_index.upsert_file(str(f), root=str(library))
    client = TestClient(app_module.app)

    monkeypatch.setattr(clients, "soulseek_service", None)
    listed = client.get("/api/upgrade/files").json()
    assert listed["total"] == 1 and listed["soulseek_enabled"] is False
    assert listed["files"][0]["path"] == "Pixies/Doolittle/05 Hey.mp3"
    assert client.get("/api/upgrade/files?q=doolittle").json()["total"] == 1
    assert client.get("/api/upgrade/files?q=beatles").json()["total"] == 0
    assert client.post("/api/upgrade", json={"paths": ["Pixies/Doolittle/05 Hey.mp3"]}).status_code == 400

    soulseek = FakeSoulseek()
    monkeypatch.setattr(clients, "soulseek_service", soulseek)
    monkeypatch.setattr(app_module, "submit_download", lambda fn, *args: fn(*args))
    r = client.post("/api/upgrade", json={"paths": [
        "Pixies/Doolittle/05 Hey.mp3", "Pixies/Doolittle/06 Silver.flac", "../../etc/passwd",
    ]})
    assert r.status_code == 200, r.text
    assert [q["path"] for q in r.json()["queued"]] == ["Pixies/Doolittle/05 Hey.mp3"]
    assert get_job(r.json()["queued"][0]["job_id"])["status"] == "completed"
    assert client.post("/api/upgrade", json={"paths": ["../../etc/passwd"]}).status_code == 400
