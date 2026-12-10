"""Soulseek downloads through slskd: result matching, and the whole job against a
local server that answers like slskd's REST API (v0, as in slskd 0.26)."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

import pytest
from fastapi.testclient import TestClient
from mutagen.flac import FLAC

import app as app_module
import config
import downloads
from services import clients, soulseek
from services.soulseek import SoulseekService, rank_candidates, search_text
from utils.job_store import get_job

TRACK = {"id": "s1", "name": "Don't Stop Me Now - 2011 Remaster", "artist": "Queen", "artists": ["Queen"],
         "album": "Jazz", "album_artist": "Queen", "duration_ms": 209_000, "track_number": 12}


def file_entry(path, size=30_000_000, length=209, ext=None, bitrate=None):
    f = {"filename": path, "size": size, "length": length, "code": 1, "isLocked": False,
         "extension": ext if ext is not None else Path(path.replace("\\", "/")).suffix.lstrip(".")}
    if bitrate:
        f["bitRate"] = bitrate
    return f


def response(user, files, free=True, queue=0, speed=1_000_000):
    return {"username": user, "files": files, "fileCount": len(files), "hasFreeUploadSlot": free,
            "queueLength": queue, "uploadSpeed": speed, "lockedFiles": [], "lockedFileCount": 0, "token": 1}


# --- matching -------------------------------------------------------------

def test_search_text_drops_remaster_suffix_and_apostrophes():
    assert search_text(TRACK) == "queen dont stop me now"


def test_ranking_rejects_wrong_songs_and_prefers_flac_from_a_free_peer():
    responses = [
        response("live", [file_entry(r"Music\Queen\Live Killers\Don't Stop Me Now (Live).flac")]),
        response("other", [file_entry(r"Music\Queen\Jazz\01 Mustapha.flac")]),
        response("lowmp3", [file_entry(r"Queen\Jazz\12 Don't Stop Me Now.mp3", bitrate=192)]),
        response("long", [file_entry(r"Queen\Jazz\12 Don't Stop Me Now.flac", length=260)]),
        response("mp3", [file_entry(r"Queen\Jazz\12 Don't Stop Me Now.mp3", bitrate=320)]),
        response("busy", [file_entry(r"Queen\Jazz\12 Don't Stop Me Now.flac")], free=False, queue=40),
        response("good", [file_entry(r"Queen\Jazz (2011 Remaster)\12 - Don’t Stop Me Now.flac"),
                          file_entry(r"Queen\Jazz\12 - Don't Stop Me Now (copy).flac")]),
    ]
    ranked = rank_candidates(responses, TRACK, ["flac", "mp3"])
    assert [c["username"] for c in ranked] == ["good", "busy", "mp3"]
    assert ranked[0]["extension"] == "flac"


def test_ranking_keeps_non_latin_titles():
    track = {"name": "光", "artist": "宇多田ヒカル", "artists": ["宇多田ヒカル"], "album": "Deep River",
             "duration_ms": 0}
    ranked = rank_candidates([response("u", [file_entry("宇多田ヒカル\\Deep River\\03 光.flac")])], track, ["flac"])
    assert [c["username"] for c in ranked] == ["u"]


# --- fake slskd -------------------------------------------------------------

@pytest.fixture(scope="module")
def flac_bytes(tmp_path_factory):
    if shutil.which("ffmpeg") is None:
        pytest.skip("needs ffmpeg")
    p = tmp_path_factory.mktemp("src") / "a.flac"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                    "-t", "0.2", "-c:a", "flac", "-metadata", "album=Wrong Release",
                    "-metadata", "comment=ripped by someone", str(p)], check=True)
    return p.read_bytes()


class FakeSlskd:
    """Holds what the server knows; peers maps username -> how its transfer ends."""

    def __init__(self, downloads_dir: Path, responses, peers):
        self.downloads_dir, self.responses, self.peers = downloads_dir, responses, peers
        self.files: dict[str, bytes] = {}
        self.searches, self.transfers, self.deleted = {}, {}, []
        self.busy_once = True
        self.search_texts = []

    def handler(fake):
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, status, body=None):
                data = json.dumps(body).encode() if body is not None else b""
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def route(self):
                if self.headers.get("X-API-Key") != "key":
                    self.reply(401)
                    return None
                u = urlparse(self.path)
                return [unquote(p) for p in u.path.split("/")[3:]], u.query  # drop "", "api", "v0"

            def do_POST(self):
                parts, _ = self.route() or (None, None)
                if parts is None:
                    return
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"null")
                if fake.busy_once:  # slskd: "Only one concurrent operation is permitted"
                    fake.busy_once = False
                    return self.reply(429, "Only one concurrent operation is permitted.")
                if parts == ["searches"]:
                    fake.search_texts.append(body["searchText"])
                    fake.searches[body["id"]] = 0
                    return self.reply(200, {"id": body["id"], "searchText": body["searchText"], "state": "InProgress"})
                if parts[:2] == ["transfers", "downloads"]:
                    user = parts[2]
                    tid = str(uuid.uuid4())
                    fake.transfers[tid] = {"user": user, "file": body[0], "polls": 0}
                    return self.reply(201, {"enqueued": [{"id": tid, "username": user, **body[0],
                                                          "state": "Queued, Locally"}], "failed": []})
                self.reply(404)

            def do_GET(self):
                parts, _ = self.route() or (None, None)
                if parts is None:
                    return
                if parts[0] == "searches" and len(parts) == 2:
                    fake.searches[parts[1]] += 1
                    state = "Completed, TimedOut" if fake.searches[parts[1]] > 1 else "InProgress"
                    return self.reply(200, {"id": parts[1], "state": state, "responseCount": len(fake.responses)})
                if parts[0] == "searches" and parts[2:] == ["responses"]:
                    return self.reply(200, fake.responses)
                if parts[:2] == ["transfers", "downloads"] and len(parts) == 4:
                    t = fake.transfers[parts[3]]
                    t["polls"] += 1
                    outcome = fake.peers[t["user"]]
                    state, pct = ("Queued, Remotely", 0) if t["polls"] == 1 else ("InProgress", 50)
                    if t["polls"] >= 3 and outcome != "stuck":
                        state, pct = ("Completed, Succeeded", 100) if outcome == "ok" else ("Completed, Rejected", 0)
                        if outcome == "ok" and "written" not in t:
                            t["written"] = True
                            parts_remote = t["file"]["filename"].split("\\")
                            dest = fake.downloads_dir.joinpath(*parts_remote[-2:])
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            dest.write_bytes(fake.files[t["file"]["filename"]])
                    if outcome == "stuck":
                        state, pct = "Queued, Remotely", 0
                    return self.reply(200, {"id": parts[3], "username": t["user"], "state": state,
                                            "percentComplete": pct, "bytesTransferred": 0,
                                            "size": t["file"]["size"], "filename": t["file"]["filename"]})
                self.reply(404)

            def do_DELETE(self):
                parts, query = self.route() or (None, None)
                if parts is None:
                    return
                fake.deleted.append(("/".join(parts), query))
                self.reply(204)

        return H


@pytest.fixture
def slskd(tmp_path, monkeypatch, flac_bytes):
    """Returns a function(responses, peers) that starts the fake and switches the app to it."""
    servers = []
    lib = tmp_path / "library"
    dl = tmp_path / "slskd-downloads"
    dl.mkdir()
    monkeypatch.setattr(config, "NAVIDROME_MUSIC_PATHS_LIST", [str(lib)])
    monkeypatch.setattr(config, "SOULSEEK_FORMATS", ["flac", "mp3"])
    monkeypatch.setattr(config, "SOULSEEK_STALL_TIMEOUT_SEC", 0.3)
    monkeypatch.setattr(soulseek, "POLL_SEC", 0.01)
    monkeypatch.setattr(soulseek, "MIN_FILE_BYTES", 0)
    monkeypatch.setattr(app_module.deezer_service, "get_track_details", lambda tid: dict(TRACK, id=tid))
    monkeypatch.setattr(clients.navidrome_service, "finalize_track", lambda p: {"success": True})
    monkeypatch.setattr("services.metadata.fetch_lyrics", lambda info: None)

    def start(responses, peers):
        fake = FakeSlskd(dl, responses, peers)
        for r in responses:
            for f in r["files"]:
                fake.files[f["filename"]] = flac_bytes
                f["size"] = len(flac_bytes)
        server = ThreadingHTTPServer(("127.0.0.1", 0), fake.handler())
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        svc = SoulseekService(f"http://127.0.0.1:{server.server_port}", "key", str(dl))
        monkeypatch.setattr(downloads, "soulseek_service", svc)
        return fake, lib, dl

    yield start
    for s in servers:
        s.shutdown()


GOOD = r"music\Queen\Jazz\12 - Don't Stop Me Now.flac"


def test_flac_from_soulseek_lands_in_library_with_our_tags(slskd, monkeypatch):
    fake, lib, dl = slskd(
        [response("rejects", [file_entry(GOOD.replace("Jazz", "Jazz (CD1)"))]),
         response("slow", [file_entry(GOOD.replace("music", "share"))], free=False, queue=5)],
        {"rejects": "Completed, Rejected", "slow": "ok"},
    )
    monkeypatch.setattr(app_module.youtube_service, "search_and_download",
                        lambda *a: pytest.fail("YouTube must not be used"))
    app_module.download_and_process("s1", "navidrome", None, "m4a", None, "deezer", 0, str(lib))

    job = get_job("s1")
    assert job["status"] == "completed", job["message"]
    assert "from Soulseek, FLAC" in job["message"]
    target = lib / "Queen" / "Jazz" / "Don't Stop Me Now - 2011 Remaster.flac"
    assert Path(job["file_path"]) == target
    tags = FLAC(target)
    assert tags["album"] == ["Jazz"] and tags["title"] == ["Don't Stop Me Now - 2011 Remaster"]
    assert "comment" not in tags  # the uploader's tags are gone
    assert fake.search_texts == ["queen dont stop me now"]
    assert not any(dl.rglob("*.flac"))  # taken out of slskd's folder
    # the failed transfer was removed, the finished one cleaned up, the search deleted
    assert sum(1 for path, q in fake.deleted if path.startswith("transfers") and q == "remove=true") == 2
    assert any(path.startswith("searches/") for path, _ in fake.deleted)


def test_falls_back_to_youtube_when_soulseek_has_nothing(slskd, monkeypatch):
    _, lib, _ = slskd([response("x", [file_entry(r"Queen\Jazz\Mustapha.flac")])], {"x": "ok"})

    def youtube(name, artist, path, info, video_id, fmt, quality):
        Path(path).write_bytes(b"audio")
        return {"success": True, "file_path": path}

    monkeypatch.setattr(app_module.youtube_service, "search_and_download", youtube)
    monkeypatch.setattr(clients.metadata_service, "apply_metadata", lambda *a, **k: True)
    app_module.download_and_process("s2", "navidrome", None, "m4a", None, "deezer", 0, str(lib))
    job = get_job("s2")
    assert job["status"] == "completed"
    assert "from YouTube; Soulseek: no matching file on Soulseek" in job["message"]
    assert Path(job["file_path"]).suffix == ".m4a"


def test_soulseek_first_falls_back_and_says_so(slskd, monkeypatch):
    _, lib, _ = slskd([response("stuck", [file_entry(GOOD)])], {"stuck": "stuck"})
    told = []
    monkeypatch.setattr(downloads.notify, "came_from_elsewhere", lambda *a: told.append(a))

    def youtube(name, artist, path, *a):
        Path(path).write_bytes(b"audio")
        return {"success": True, "file_path": path}

    monkeypatch.setattr(app_module.youtube_service, "search_and_download", youtube)
    app_module.download_and_process("s3", "navidrome", None, "m4a", None, "deezer", 0, str(lib), "soulseek")
    job = get_job("s3")
    assert job["status"] == "completed"
    assert "from YouTube; Soulseek: stuck in the peer's queue" in job["message"]
    assert job["fallback"] == {"song": "Queen - Don't Stop Me Now - 2011 Remaster", "wanted": "soulseek",
                               "used": "youtube", "reason": "Soulseek: stuck in the peer's queue"}
    assert told == [("Queen - Don't Stop Me Now - 2011 Remaster", "Soulseek", "YouTube",
                     "Soulseek: stuck in the peer's queue")]


def test_existing_flac_counts_as_already_downloaded(slskd):
    _, lib, _ = slskd([], {})
    album = lib / "Queen" / "Jazz"
    album.mkdir(parents=True)
    (album / "Don't Stop Me Now - 2011 Remaster.flac").write_bytes(b"x")
    assert downloads.physical_track_file_exists(TRACK, "navidrome", "m4a", str(lib))


def test_api_rejects_soulseek_source_when_not_set_up(monkeypatch):
    monkeypatch.setattr(config, "SOULSEEK_ENABLED", False)
    r = TestClient(app_module.app).post("/api/download", json={"track_id": "1", "source": "soulseek"})
    assert r.status_code == 400
    assert "Soulseek is not set up" in r.json()["detail"]
    r = TestClient(app_module.app).post("/api/download", json={"track_id": "1", "source": "ftp"})
    assert r.status_code == 400
