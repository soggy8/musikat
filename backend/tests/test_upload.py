"""POST /api/upload: hand-downloaded files go through tagging and the normal last step.
_deliver and apply_metadata are replaced, so no real library files move and nothing
goes to the network."""

from __future__ import annotations

import json
import shutil
import wave
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import downloads
import uploads
from services.clients import metadata_service
from utils.job_store import get_job


@pytest.fixture(scope="module")
def client() -> TestClient:
    from app import app

    return TestClient(app)


@pytest.fixture
def spies(monkeypatch):
    """Runs the background step inline and records what would be delivered."""
    s = SimpleNamespace(delivered=[], tagged=[])

    monkeypatch.setattr(downloads, "submit_download", lambda fn, *args: fn(*args))

    def fake_deliver(job_id, file_path, track_info, location, navidrome_library_path,
                     note="", record=None, fallback=None):
        s.delivered.append(SimpleNamespace(
            job_id=job_id, file_path=file_path, track_info=track_info, location=location,
            navidrome_library_path=navidrome_library_path, note=note, record=record,
        ))

    def fake_apply(file_path, track_info, replace=False):
        s.tagged.append(SimpleNamespace(file_path=file_path, replace=replace))
        return True

    monkeypatch.setattr(downloads, "_deliver", fake_deliver)
    monkeypatch.setattr(metadata_service, "apply_metadata", fake_apply)
    return s


def test_mp3_with_meta_is_tagged_and_delivered(client: TestClient, spies) -> None:
    meta = {
        "name": "Song (Remix)",
        "artist": "Artist A; Artist B",
        "genre": "House",
        "cover_url": "https://pub-abc.r2.dev/covers/cover.jpg",
        "source": "droploud",
        "source_url": "https://droploud.example.com/track/123",
    }
    r = client.post(
        "/api/upload",
        files={"file": ("download (3).mp3", b"ID3 fake mp3 bytes", "audio/mpeg")},
        data={"meta": json.dumps(meta), "location": "local"},
    )

    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    assert job_id.startswith("upload-")
    assert len(spies.delivered) == 1
    delivered = spies.delivered[0]
    assert delivered.job_id == job_id
    assert delivered.file_path.endswith(".mp3")
    assert delivered.location == "local"
    assert delivered.navidrome_library_path is None
    assert delivered.record is None  # not a catalog track, so nothing is recorded as downloaded

    track = delivered.track_info
    assert track["id"] == job_id
    assert track["name"] == "Song (Remix)"
    assert track["artist"] == "Artist A; Artist B"
    assert track["artists"] == ["Artist A", "Artist B"]
    assert track["album"] == "Droploud"
    assert track["genre"] == "House"
    assert track["album_art"] == "https://pub-abc.r2.dev/covers/cover.jpg"
    assert track["external_url"] == "https://droploud.example.com/track/123"
    assert track["comment"] == "https://droploud.example.com/track/123"

    assert spies.tagged[0].replace is True
    assert spies.tagged[0].file_path == delivered.file_path
    assert "added from Droploud" in delivered.note
    assert get_job(job_id)["status"] == "processing"  # _deliver (replaced) is what completes it


def test_navidrome_location_uses_the_library_root(client: TestClient, spies) -> None:
    import config

    r = client.post(
        "/api/upload",
        files={"file": ("Some Band - Some Song.flac", b"fLaC fake", "audio/flac")},
        data={"location": "navidrome"},
    )

    assert r.status_code == 200, r.text
    assert spies.delivered[0].location == "navidrome"
    assert spies.delivered[0].navidrome_library_path == config.NAVIDROME_MUSIC_PATHS_LIST[0]


def test_bad_extension_is_rejected(client: TestClient, spies) -> None:
    r = client.post("/api/upload", files={"file": ("notes.txt", b"hello", "text/plain")})

    assert r.status_code == 400
    assert "Unsupported file type" in r.json()["detail"]
    assert spies.delivered == []


def test_missing_meta_takes_artist_and_title_from_the_file_name(client: TestClient, spies) -> None:
    r = client.post("/api/upload", files={"file": ("Daft Punk - One More Time.mp3", b"ID3 fake", "audio/mpeg")})

    assert r.status_code == 200, r.text
    track = spies.delivered[0].track_info
    assert track["name"] == "One More Time"
    assert track["artist"] == "Daft Punk"
    assert track["album"] == "Uploads"  # no source given, so not Droploud
    assert track["album_art"] is None


def test_missing_meta_reads_title_and_artist_from_the_file_tags(client: TestClient, spies, tmp_path) -> None:
    from mutagen.id3 import ID3, TIT2, TPE1

    # Silent MPEG-1 Layer III frames (417 bytes each): mutagen needs real audio to read an MP3
    path = tmp_path / "tagged.mp3"
    path.write_bytes((b"\xff\xfb\x90\x64" + bytes(413)) * 4)
    tags = ID3()
    tags.add(TIT2(encoding=3, text="Tag Title"))
    tags.add(TPE1(encoding=3, text="Tag Artist"))
    tags.save(str(path))

    r = client.post("/api/upload", files={"file": ("untitled.mp3", path.read_bytes(), "audio/mpeg")})

    assert r.status_code == 200, r.text
    track = spies.delivered[0].track_info
    assert track["name"] == "Tag Title"
    assert track["artist"] == "Tag Artist"


def test_invalid_meta_is_rejected(client: TestClient, spies) -> None:
    r = client.post("/api/upload", files={"file": ("a.mp3", b"x", "audio/mpeg")}, data={"meta": "{not json"})
    assert r.status_code == 400
    assert "valid JSON" in r.json()["detail"]

    r = client.post("/api/upload", files={"file": ("a.mp3", b"x", "audio/mpeg")},
                    data={"meta": json.dumps({"source": "elsewhere"})})
    assert r.status_code == 400
    assert "droploud" in r.json()["detail"]

    r = client.post("/api/upload", files={"file": ("a.mp3", b"x", "audio/mpeg")},
                    data={"meta": json.dumps({"source_url": "javascript:alert(1)"})})
    assert r.status_code == 400
    assert spies.delivered == []


def test_empty_and_oversized_files_are_rejected(client: TestClient, spies, monkeypatch) -> None:
    r = client.post("/api/upload", files={"file": ("empty.mp3", b"", "audio/mpeg")})
    assert r.status_code == 400
    assert "empty" in r.json()["detail"]

    monkeypatch.setattr(uploads, "MAX_UPLOAD_BYTES", 10)
    r = client.post("/api/upload", files={"file": ("big.mp3", b"0123456789ABCDEF", "audio/mpeg")})
    assert r.status_code == 400
    assert "larger than 500 MB" in r.json()["detail"]
    assert spies.delivered == []


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
def test_wav_is_converted_to_flac_before_delivery(client: TestClient, spies, tmp_path) -> None:
    wav_path = tmp_path / "silence.wav"
    with wave.open(str(wav_path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * 800)

    r = client.post(
        "/api/upload",
        files={"file": ("Live Set.wav", wav_path.read_bytes(), "audio/wav")},
        data={"meta": json.dumps({"name": "Live Set", "artist": "Local DJ"})},
    )

    assert r.status_code == 200, r.text
    delivered = spies.delivered[0]
    assert delivered.file_path.endswith(".flac")
    assert delivered.track_info["name"] == "Live Set"
    assert spies.tagged[0].file_path == delivered.file_path


def test_cover_from_other_hosts_is_dropped():
    """The server fetches the cover and Musikat has no login: only Droploud/SoundCloud image hosts."""
    import uploads
    meta = uploads._parse_meta('{"name": "x", "source": "droploud", "cover_url": "http://192.168.0.1/admin"}')
    assert meta["cover_url"] == ""
    meta = uploads._parse_meta('{"name": "x", "source": "droploud", "cover_url": "https://evil.example.com/a.jpg"}')
    assert meta["cover_url"] == ""
    meta = uploads._parse_meta('{"name": "x", "source": "droploud", "cover_url": "https://pub-a3c8.r2.dev/covers/a.jpg"}')
    assert meta["cover_url"] == "https://pub-a3c8.r2.dev/covers/a.jpg"
