"""The Spotify path end to end: real spotipy client and SpotifyService against a
local server that answers like the Spotify Web API (as of the February 2026
changes), through the HTTP API and the download worker. Only YouTube is faked."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

import app as app_module
import config
from services import clients
from utils.job_store import get_job


def artist(name):
    return {"id": name.lower().replace(" ", ""), "name": name, "type": "artist"}


def album_obj(tracks_page=None):
    a = {"id": "alb1", "name": "Flower Boy", "artists": [artist("Tyler, The Creator")],
         "release_date": "2017-07-21", "total_tracks": 3, "type": "album",
         "images": [{"url": "https://i.scdn.co/image/x", "width": 640, "height": 640}],
         "external_urls": {"spotify": "https://open.spotify.com/album/alb1"}}
    if tracks_page is not None:
        a["tracks"] = tracks_page
    return a


def track_obj(tid, name, n, artists=("Tyler, The Creator",)):
    return {"id": tid, "name": name, "type": "track", "artists": [artist(a) for a in artists],
            "album": album_obj(), "duration_ms": 200000, "track_number": n, "disc_number": 1,
            "external_ids": {"isrc": f"USQX9170{n:04d}"}, "is_local": False,
            "external_urls": {"spotify": f"https://open.spotify.com/track/{tid}"}, "preview_url": None}


TRACKS = {f"spt{i}": track_obj(f"spt{i}", name, i) for i, name in enumerate(["Foreword", "Where This Flower Blooms", "Sometimes..."], 1)}


class FakeSpotify(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):  # client-credentials token
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.reply(200, {"access_token": "tok", "token_type": "Bearer", "expires_in": 3600})

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        parts = u.path.strip("/").split("/")[1:]  # drop "v1"
        if self.headers.get("Authorization") != "Bearer tok":
            return self.reply(401, {"error": {"status": 401, "message": "No token provided"}})
        if parts == ["search"]:
            if int(q["limit"]) > 10:  # Development Mode limit since Feb 2026
                return self.reply(400, {"error": {"status": 400, "message": "Invalid limit"}})
            off, lim = int(q.get("offset", 0)), int(q["limit"])
            items = list(TRACKS.values())[off:off + lim]
            return self.reply(200, {"tracks": {"items": items, "next": None, "total": len(TRACKS)}})
        if parts[0] == "tracks":
            if parts[1] == "premium":
                return self.reply(403, {"error": {"status": 403, "message":
                                  "Active premium subscription required for the owner of the app."}})
            t = TRACKS.get(parts[1])
            return self.reply(200, t) if t else self.reply(404, {"error": {"status": 404, "message": "Not found"}})
        if parts[0] == "albums" and len(parts) == 2:
            simple = [{k: v for k, v in t.items() if k != "album"} for t in TRACKS.values()]
            return self.reply(200, album_obj({"items": simple[:2], "next": "more", "total": 3}))
        if parts[0] == "albums" and parts[2] == "tracks":
            simple = [{k: v for k, v in t.items() if k != "album"} for t in TRACKS.values()]
            # a removed track comes back as null
            return self.reply(200, {"items": simple[int(q["offset"]):] + [None], "next": None, "total": 3})
        if parts[0] == "playlists" and parts[1] == "mine" and len(parts) == 2:
            return self.reply(200, {"id": "mine", "name": "My mix", "owner": {"display_name": "me"}, "images": [],
                                    "external_urls": {}, "items": {"total": 2, "href": "x"}})
        if parts[0] == "playlists" and parts[1] == "mine" and parts[2] == "items":
            # New format: "item" holds the track, the old "track" key is just true
            return self.reply(200, {"items": [{"item": TRACKS["spt1"], "track": True}, {"item": TRACKS["spt3"], "track": True},
                                              {"item": {"type": "episode", "id": "ep"}}], "next": None})
        if parts[0] == "playlists" and parts[1] == "someone":
            # Not the app owner's playlist: metadata only, songs withheld
            return self.reply(200, {"id": "someone", "name": "Hits", "owner": {"display_name": "x"},
                                    "images": [], "external_urls": {}})
        return self.reply(404, {"error": {"status": 404, "message": "Not found"}})


@pytest.fixture
def spotify(monkeypatch, tmp_path):
    import spotipy
    from spotipy.oauth2 import SpotifyClientCredentials

    from services.spotify import SpotifyService

    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeSpotify)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(SpotifyClientCredentials, "OAUTH_TOKEN_URL", f"{base}/api/token")
    real_init = spotipy.Spotify.__init__

    def init(self, *a, **k):
        real_init(self, *a, **k)
        self.prefix = f"{base}/v1/"

    monkeypatch.setattr(spotipy.Spotify, "__init__", init)
    monkeypatch.setattr(config, "SPOTIFY_CLIENT_ID", "id")
    monkeypatch.setattr(config, "SPOTIFY_CLIENT_SECRET", "secret")
    svc = SpotifyService()
    for module in (clients, app_module):
        monkeypatch.setattr(module, "spotify_service", svc)
    monkeypatch.setattr(config, "NAVIDROME_MUSIC_PATHS_LIST", [str(tmp_path)])
    monkeypatch.setattr(clients.metadata_service, "apply_metadata", lambda *a: True)
    monkeypatch.setattr(clients.navidrome_service, "finalize_track", lambda p: {"success": True})

    def fake_download(name, artist_, path, info, video_id, fmt, quality):
        Path(path).write_bytes(b"audio")
        return {"success": True, "file_path": path}

    monkeypatch.setattr(clients.youtube_service, "search_and_download", fake_download)
    yield TestClient(app_module.app)
    server.shutdown()
    server.server_close()


def wait_for(job_id, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        job = get_job(job_id)
        if job and job["status"] in ("completed", "error"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish: {get_job(job_id)}")


def test_search_pages_in_tens(spotify):
    r = spotify.post("/api/search", json={"query": "tyler", "provider": "spotify", "limit": 3})
    assert r.status_code == 200
    assert [t["name"] for t in r.json()] == ["Foreword", "Where This Flower Blooms", "Sometimes..."]
    assert r.json()[0]["artists"] == ["Tyler, The Creator"]


def test_album_pages_and_drops_removed_tracks(spotify):
    r = spotify.get("/api/album/alb1?provider=spotify")
    assert r.status_code == 200
    assert [t["id"] for t in r.json()["tracks"]] == ["spt1", "spt2", "spt3"]


def test_download_lands_in_the_album_artist_folder(spotify, tmp_path):
    r = spotify.post("/api/download", json={"track_id": "spt2", "provider": "spotify", "location": "navidrome",
                                            "format": "m4a", "navidrome_library": str(tmp_path)})
    assert r.status_code == 200, r.text
    job = wait_for("spt2")
    assert job["status"] == "completed", job["message"]
    # "Tyler, The Creator" is one artist, not "Tyler"
    assert Path(job["file_path"]) == tmp_path / "Tyler, The Creator" / "Flower Boy" / "Where This Flower Blooms.m4a"


def test_own_playlist_reads_the_new_item_field(spotify):
    r = spotify.get("/api/playlist/mine?provider=spotify")
    assert r.status_code == 200
    assert [t["id"] for t in r.json()["tracks"]] == ["spt1", "spt3"]


def test_withheld_playlist_explains_why(spotify):
    r = spotify.get("/api/playlist/someone?provider=spotify")
    assert r.status_code == 502
    assert "Deezer link" in r.json()["detail"]


def test_premium_refusal_and_unknown_track(spotify, monkeypatch):
    from services import spotify_public

    # The API refuses and Spotify's public pages can't be read either (tests are offline)
    r = spotify.get("/api/track/premium?provider=spotify")
    assert r.status_code == 502 and "Active premium subscription required" in r.json()["detail"]
    # The public pages know no such song
    monkeypatch.setattr(spotify_public, "_fetch", lambda *a, **k: None)
    assert spotify.get("/api/track/nope?provider=spotify").status_code == 404
