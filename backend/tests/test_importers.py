"""Importing song lists: file parsing, ListenBrainz/Last.fm readers, catalog matching and the API."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

import app as app_module
from services import importers


def titles(songs):
    return [(s["artist"], s["title"]) for s in songs]


# ============ files ============

def test_exportify_csv():
    text = ('\ufeff"Track URI","Track Name","Artist Name(s)","Album Name","Duration (ms)"\n'
            '"spotify:track:1","Midnight City","M83","Hurry Up, We\'re Dreaming","243960"\n'
            '"spotify:track:2","Ghost Town","Kanye West;PARTYNEXTDOOR","ye","271000"\n')
    songs = importers.parse_csv(text)
    assert titles(songs) == [("M83", "Midnight City"), ("Kanye West", "Ghost Town")]
    assert songs[0]["album"] == "Hurry Up, We're Dreaming" and songs[0]["duration_ms"] == 243960


def test_semicolon_csv_with_other_column_names():
    songs = importers.parse_csv("Title;Artist;Album;Length\nTeardrop;Massive Attack;Mezzanine;5:29\n")
    assert titles(songs) == [("Massive Attack", "Teardrop")]
    assert songs[0]["duration_ms"] == 329_000


def test_csv_without_a_header():
    assert titles(importers.parse_csv("Daft Punk,One More Time\nAir - La Femme d'Argent\n")) == [
        ("Daft Punk", "One More Time"), ("Air", "La Femme d'Argent"),
    ]


def test_empty_csv_is_refused():
    with pytest.raises(importers.ImportFailed):
        importers.parse_csv("  \n")


def test_m3u_with_extinf_and_plain_paths():
    text = ("#EXTM3U\n"
            "#EXTINF:243,M83 - Midnight City\n"
            "/music/M83/Hurry Up/01 Midnight City.flac\n"
            "/music/Massive Attack/Mezzanine/03 Teardrop.mp3\n"
            "C:\\Music\\Air - La Femme d'Argent.m4a\n"
            "https://example.com/stream\n")
    songs = importers.parse_m3u(text)
    assert titles(songs[:3]) == [("M83", "Midnight City"), ("Massive Attack", "Teardrop"), ("Air", "La Femme d'Argent")]
    assert songs[0]["duration_ms"] == 243_000
    assert songs[1]["album"] == "Mezzanine"


def test_m3u_without_songs_is_refused():
    with pytest.raises(importers.ImportFailed):
        importers.parse_m3u("#EXTM3U\n# just a comment\n")


# ============ ListenBrainz and Last.fm ============

class FakeResponse:
    def __init__(self, data, status=200):
        self._data, self.status_code = data, status

    def json(self):
        return self._data


@pytest.fixture
def web(monkeypatch):
    """Answers requests.get from a {(url-suffix, page/offset): json} table and records the calls."""
    calls, answers = [], {}

    def get(url, params=None, timeout=None, headers=None):
        calls.append((url, dict(params or {})))
        for (suffix, key), data in answers.items():
            if url.endswith(suffix) and (key is None or key == (params or {}).get("page", (params or {}).get("offset"))):
                return data if isinstance(data, FakeResponse) else FakeResponse(data)
        return FakeResponse({"error": 404, "message": "Not found"}, 404)

    monkeypatch.setattr(importers.requests, "get", get)
    return answers, calls


def test_listenbrainz_playlist(web):
    answers, calls = web
    mbid = "8357d30f-beac-4639-bdf3-b969d3a5c424"
    answers[(f"/playlist/{mbid}", None)] = {"playlist": {"title": "Daily Jams", "track": [
        {"title": "Indoor Kid", "creator": "Sløtface", "album": "AWAKE/ASLEEP", "duration": 170000},
    ]}}
    result = importers.listenbrainz_playlist(f"https://listenbrainz.org/playlist/{mbid}/")
    assert result["name"] == "Daily Jams"
    assert result["songs"] == [{"title": "Indoor Kid", "artist": "Sløtface", "album": "AWAKE/ASLEEP", "duration_ms": 170000}]


def test_listenbrainz_bad_link():
    with pytest.raises(importers.ImportFailed, match="playlist link"):
        importers.listenbrainz_playlist("https://example.com/nothing")


def test_listenbrainz_loved_pages_through(web):
    answers, calls = web
    item = {"track_metadata": {"track_name": "Song", "artist_name": "Band", "release_name": "LP"}}
    answers[("/feedback/user/rob/get-feedback", 0)] = {"feedback": [item] * 100}
    answers[("/feedback/user/rob/get-feedback", 100)] = {"feedback": [item] * 3}
    result = importers.listenbrainz_loved("https://listenbrainz.org/user/rob/")
    assert len(result["songs"]) == 103
    assert [c[1]["offset"] for c in calls] == [0, 100]


def test_listenbrainz_unknown_user(web):
    with pytest.raises(importers.ImportFailed, match="No ListenBrainz user"):
        importers.listenbrainz_top("nobody")


def test_lastfm_needs_a_key(monkeypatch):
    monkeypatch.setattr(importers.config, "LASTFM_API_KEY", "")
    with pytest.raises(importers.ImportFailed, match="LASTFM_API_KEY"):
        importers.lastfm_loved("rj")


def test_lastfm_loved_and_top(web, monkeypatch):
    monkeypatch.setattr(importers.config, "LASTFM_API_KEY", "k")
    answers, calls = web
    answers[("/2.0/", 1)] = {"lovedtracks": {"track": [{"name": "Hey", "artist": {"name": "Pixies"}}],
                                            "@attr": {"totalPages": "2"}}}
    answers[("/2.0/", 2)] = {"lovedtracks": {"track": {"name": "Debaser", "artist": {"name": "Pixies"}},
                                            "@attr": {"totalPages": "2"}}}
    assert titles(importers.lastfm_loved("rj")["songs"]) == [("Pixies", "Hey"), ("Pixies", "Debaser")]
    assert calls[0][1]["method"] == "user.getlovedtracks" and calls[0][1]["api_key"] == "k"

    answers.clear()
    answers[("/2.0/", 1)] = {"toptracks": {"track": [{"name": "Hey", "duration": "211", "artist": {"#text": "Pixies"}}]}}
    songs = importers.lastfm_top("rj")["songs"]
    assert titles(songs) == [("Pixies", "Hey")] and songs[0]["duration_ms"] == 211_000


def test_lastfm_error_is_shown(web, monkeypatch):
    monkeypatch.setattr(importers.config, "LASTFM_API_KEY", "k")
    answers, _ = web
    answers[("/2.0/", 1)] = {"error": 6, "message": "User not found"}
    with pytest.raises(importers.ImportFailed, match="User not found"):
        importers.lastfm_top("nobody")


# ============ matching ============

def track(id_, name, artist, album="", duration_ms=200_000):
    return {"id": id_, "name": name, "artist": artist, "artists": [artist], "album": album, "duration_ms": duration_ms}


def test_best_match_ignores_labels_and_needs_the_artist():
    song = {"title": "Midnight City", "artist": "M83", "album": "", "duration_ms": None}
    results = [
        track("cover", "Midnight City", "Some Cover Band"),
        track("remix", "Midnight City (Eric Prydz Remix)", "M83"),
        track("real", "Midnight City - 2011 Remaster", "M83"),
    ]
    assert importers.best_match(song, results)["id"] == "real"
    assert importers.best_match(dict(song, title="Wait"), results) is None


def test_best_match_prefers_the_album_and_length():
    song = {"title": "Teardrop", "artist": "Massive Attack", "album": "Mezzanine", "duration_ms": 329_000}
    results = [
        track("live", "Teardrop", "Massive Attack", "Live at Somewhere", 400_000),
        track("lp", "Teardrop", "Massive Attack", "Mezzanine", 330_000),
    ]
    assert importers.best_match(song, results)["id"] == "lp"


def test_match_tracks_tries_the_title_alone():
    queries = []

    def search(query, limit):
        queries.append(query)
        return [track("t1", "Hey", "Pixies")] if query == "Hey" else []

    out = importers.match_tracks([{"title": "Hey", "artist": "Pixies", "album": "", "duration_ms": None}], search)
    assert out[0]["track"]["id"] == "t1"
    assert queries == ["Pixies Hey", "Hey"]


# ============ API ============

@pytest.fixture
def client(monkeypatch):
    catalog = {"Pixies Hey": [track("dz1", "Hey", "Pixies")], "Pixies Debaser": [track("dz2", "Debaser", "Pixies")]}
    monkeypatch.setattr(app_module.deezer_service, "search_tracks", lambda q, limit=20: catalog.get(q, []))
    return TestClient(app_module.app)


def wait_done(client, import_id):
    for _ in range(100):
        body = client.get(f"/api/import/{import_id}").json()
        if body["status"] != "matching":
            return body
        time.sleep(0.02)
    raise AssertionError("import did not finish")


def test_import_then_download(client, monkeypatch):
    r = client.post("/api/import", json={"kind": "csv", "name": "mix.csv",
                                         "text": "Artist,Title\nPixies,Hey\nPixies,Debaser\nNobody,Nothing\n"})
    assert r.status_code == 200, r.text
    assert r.json()["total"] == 3
    body = wait_done(client, r.json()["import_id"])
    assert body["status"] == "done" and body["name"] == "mix.csv"
    assert [m["track"] and m["track"]["id"] for m in body["matches"]] == ["dz1", "dz2", None]

    queued = {}

    def fake_queue(batch_id, title, artist, tracks, provider, *rest, **kw):
        queued.update(batch_id=batch_id, title=title, ids=[t["id"] for t in tracks], kind=kw.get("kind"))
        return {"queued": len(tracks)}

    monkeypatch.setattr(app_module, "queue_track_batch", fake_queue)
    r = client.post(f"/api/import/{body['id']}/download", json={"track_ids": ["dz2", "not-in-list"]})
    assert r.status_code == 200, r.text
    assert queued == {"batch_id": f"import-{body['id']}", "title": "mix.csv", "ids": ["dz2"], "kind": "playlist"}


def test_import_errors(client):
    assert client.post("/api/import", json={"kind": "spotify-zip"}).status_code == 400
    r = client.post("/api/import", json={"kind": "m3u", "text": "#EXTM3U\n"})
    assert r.status_code == 400 and "No songs" in r.json()["detail"]
    assert client.get("/api/import/missing").status_code == 404


def test_import_sources(client, monkeypatch):
    monkeypatch.setattr(app_module.config, "LASTFM_API_KEY", "")
    assert client.get("/api/import-sources").json() == {"lastfm": False}


def test_release_labels_are_ignored_but_other_versions_are_not():
    song = {"title": "Alchemy", "artist": "Above & Beyond feat. Zoë Johnston", "album": "", "duration_ms": None}
    assert importers.best_match(song, [track("om", "Alchemy (Original Mix)", "Above & Beyond")])["id"] == "om"
    single = {"title": "Turkish Bath (single version)", "artist": "Don Ellis", "album": "", "duration_ms": None}
    assert importers.best_match(single, [track("tb", "Turkish Bath", "Don Ellis")])["id"] == "tb"
    demo = {"title": "Gouge Away (demo)", "artist": "Pixies", "album": "", "duration_ms": None}
    assert importers.best_match(demo, [track("x", "Gouge Away (Demo 1)", "Pixies"), track("y", "Gouge Away", "Pixies")]) is None


def test_match_tracks_retries_with_the_main_artist():
    queries = []

    def search(query, limit):
        queries.append(query)
        return [track("ab", "Alchemy (Original Mix)", "Above & Beyond")] if query == "Above Alchemy" else []

    song = {"title": "Alchemy", "artist": "Above feat. Zoë Johnston", "album": "", "duration_ms": None}
    assert importers.match_tracks([song], search)[0]["track"]["id"] == "ab"
    assert queries == ["Above feat. Zoë Johnston Alchemy", "Above Alchemy"]


def test_imports_survive_a_restart_and_resume(client):
    from utils import import_store

    songs = [{"title": "Hey", "artist": "Pixies", "album": "", "duration_ms": None},
             {"title": "Debaser", "artist": "Pixies", "album": "", "duration_ms": None}]
    job = import_store.create_import("resume1", "Saved list", "deezer", songs)
    # As if the server stopped after matching the first song
    import_store.save_progress("resume1", [{"song": songs[0], "track": track("dz1", "Hey", "Pixies")}])
    app_module.resume_imports()
    body = wait_done(client, job["id"])
    assert [m["track"]["id"] for m in body["matches"]] == ["dz1", "dz2"]
    assert any(i["id"] == "resume1" for i in client.get("/api/imports").json()["imports"])


def test_listenbrainz_series_takes_the_newest(web):
    answers, _ = web
    new, old = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
    answers[("/user/rob/playlists/createdfor", None)] = {"playlists": [
        {"playlist": {"title": "Daily Jams for rob, 2026-12-10", "identifier": f"https://listenbrainz.org/playlist/{old}"}},
        {"playlist": {"title": "Weekly Jams for rob, week of 2026-12-07", "identifier": f"https://listenbrainz.org/playlist/{new}"}},
    ]}
    answers[(f"/playlist/{new}", None)] = {"playlist": {"title": "x", "track": [{"title": "Hey", "creator": "Pixies"}]}}
    result = importers.listenbrainz_series("rob", "Weekly Jams")
    assert result["name"] == "rob's Weekly Jams (ListenBrainz)"
    assert titles(result["songs"]) == [("Pixies", "Hey")]
    with pytest.raises(importers.ImportFailed, match="no Weekly Exploration"):
        importers.listenbrainz_series("rob", "Weekly Exploration")
