"""Followed artists and synced playlists: only new music is downloaded."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

import app as app_module
import playlist_files
import subscriptions
from utils.job_store import init_jobs_db

TODAY = time.strftime("%Y-%m-%d")


def track(id_, name="Song", artist="Band"):
    return {"id": id_, "name": name, "artist": artist, "artists": [artist], "album": "", "duration_ms": 200_000}


class FakeCatalog:
    def __init__(self):
        self.albums = [{"id": "a1", "name": "Old LP", "release_date": "2001-01-01"}]
        self.playlist = [track("p1"), track("p2")]
        self.fail = None

    def get_artist_details(self, artist_id):
        if self.fail:
            raise RuntimeError(self.fail)
        return {"id": artist_id, "name": "Band", "artist_art": "art.jpg", "albums": list(self.albums)}

    def get_album_details(self, album_id):
        return {"id": album_id, "name": f"Album {album_id}", "artist": "Band", "artists": ["Band"],
                "tracks": [track(f"{album_id}-1"), track(f"{album_id}-2")]}

    def get_playlist_details(self, playlist_id):
        return {"id": playlist_id, "name": "Mix", "album_art": None, "tracks": list(self.playlist)}

    def search_tracks(self, query, limit=20):
        return [track("s-hey", "Hey", "Pixies")] if query == "Pixies Hey" else []


@pytest.fixture
def env(monkeypatch):
    init_jobs_db()
    subscriptions.init_subscriptions_db()
    for s in subscriptions.list_all():
        subscriptions.delete(s["id"])
    catalog = FakeCatalog()
    queued = []
    state = {"running": False}

    def plan(batch_id, title, artist, tracks, provider, location, fmt, quality, retries, path, kind="album", **kw):
        if state["running"]:
            return {"queued": [], "skipped_library": 0, "skipped_inflight": len(tracks), "already_running": True}
        queued.append((batch_id, kind, [t["id"] for t in tracks], path))
        return {"queued": tracks, "skipped_library": 0, "skipped_inflight": 0, "already_running": False}

    monkeypatch.setattr(subscriptions, "plan_track_batch", plan)
    monkeypatch.setattr(app_module, "get_metadata_service", lambda provider: catalog)
    # Checks run synchronously in tests
    monkeypatch.setattr(subscriptions, "check_in_background",
                        lambda sub_id, get_service: subscriptions.check(sub_id, get_service))
    saved, forgotten = {}, []
    monkeypatch.setattr(playlist_files, "save", lambda key, name, root, songs: saved.__setitem__(key, (name, songs)))
    monkeypatch.setattr(playlist_files, "forget", forgotten.append)
    catalog.saved, catalog.forgotten = saved, forgotten
    return catalog, queued, state


def follow(client, **body):
    r = client.post("/api/subscriptions", json={"provider": "deezer", **body})
    assert r.status_code == 200, r.text
    return r.json()


def sub_state(sub_id):
    return subscriptions.get(sub_id)


def check(sub_id):
    return subscriptions.check(sub_id, lambda p: app_module.get_metadata_service(p))


def test_following_an_artist_downloads_only_new_releases(env):
    catalog, queued, _ = env
    client = TestClient(app_module.app)
    sub = follow(client, kind="artist", ref="42")["subscription"]
    assert queued == []  # the existing album is not downloaded
    assert sub_state(sub["id"])["last_result"] == "No new releases"

    catalog.albums += [
        {"id": "a2", "name": "New LP", "release_date": TODAY},
        {"id": "a3", "name": "Reissue of a 1999 record", "release_date": "1999-05-01"},
    ]
    after = check(sub["id"])
    assert [(b, k, ids) for b, k, ids, _ in queued] == [("a2", "album", ["a2-1", "a2-2"])]
    assert after["last_result"].startswith("1 new release(s), 2 song(s) queued")
    assert {"a1", "a2", "a3"} <= set(after["known"])

    check(sub["id"])
    assert len(queued) == 1  # nothing twice


def test_a_release_still_downloading_is_tried_again(env):
    catalog, queued, state = env
    client = TestClient(app_module.app)
    sub = follow(client, kind="artist", ref="43")["subscription"]
    catalog.albums.append({"id": "b2", "name": "New", "release_date": ""})
    state["running"] = True
    assert "b2" not in check(sub["id"])["known"]
    state["running"] = False
    assert "b2" in check(sub["id"])["known"]
    assert queued[-1][0] == "b2"


def test_playlist_sync_downloads_everything_then_only_additions(env):
    catalog, queued, _ = env
    client = TestClient(app_module.app)
    sub = follow(client, kind="playlist", ref="pl9")["subscription"]
    assert queued[0][:3] == (f"sync-{sub['id']}", "playlist", ["p1", "p2"])
    catalog.playlist.append(track("p3"))
    check(sub["id"])
    assert queued[-1][2] == ["p3"]
    assert check(sub["id"])["last_result"] == "Nothing new"


def test_song_list_sync_matches_new_songs_once(env, monkeypatch):
    _, queued, _ = env
    songs = [{"title": "Hey", "artist": "Pixies", "album": "", "duration_ms": None},
             {"title": "Zzz", "artist": "Nobody", "album": "", "duration_ms": None}]
    monkeypatch.setitem(subscriptions.LIST_KINDS, "listenbrainz_loved", lambda ref: {"name": f"{ref}'s loved", "songs": songs})
    searched = []
    catalog = app_module.get_metadata_service("deezer")
    original = catalog.search_tracks
    monkeypatch.setattr(catalog, "search_tracks", lambda q, limit=20: searched.append(q) or original(q, limit))
    client = TestClient(app_module.app)
    sub = follow(client, kind="listenbrainz_loved", ref="rob")["subscription"]
    assert sub["name"] == "rob's loved"
    assert queued[0][2] == ["s-hey"]
    assert "1 not found in the catalog" in sub_state(sub["id"])["last_result"]
    n = len(searched)
    check(sub["id"])
    assert len(searched) == n  # neither song is searched again


def test_api_duplicates_errors_and_delete(env):
    catalog, _, _ = env
    client = TestClient(app_module.app)
    first = follow(client, kind="artist", ref="44")
    again = follow(client, kind="artist", ref="44")
    assert again["already"] and again["subscription"]["id"] == first["subscription"]["id"]
    assert client.post("/api/subscriptions", json={"kind": "album", "ref": "1"}).status_code == 400
    bad_lib = client.post("/api/subscriptions", json={"kind": "artist", "ref": "45", "navidrome_library": "/etc"})
    assert bad_lib.status_code == 400
    listed = client.get("/api/subscriptions").json()["subscriptions"]
    assert [s["name"] for s in listed] == ["Band"] and listed[0]["known_count"] == 1

    catalog.fail = "Deezer is down"
    sub_id = first["subscription"]["id"]
    assert client.post(f"/api/subscriptions/{sub_id}/check").status_code == 200
    assert sub_state(sub_id)["last_result"] == "Check failed: Deezer is down"
    assert client.delete(f"/api/subscriptions/{sub_id}").json() == {"deleted": True}
    assert client.delete(f"/api/subscriptions/{sub_id}").status_code == 404


def test_due_respects_the_interval(env, monkeypatch):
    client = TestClient(app_module.app)
    sub_id = follow(client, kind="artist", ref="46")["subscription"]["id"]
    monkeypatch.setattr(subscriptions.config, "SUBSCRIPTION_CHECK_HOURS", 6)
    assert sub_id not in subscriptions.due()
    assert sub_id in subscriptions.due(now_ms=int(time.time() * 1000) + 7 * 3600 * 1000)
    monkeypatch.setattr(subscriptions.config, "SUBSCRIPTION_CHECK_HOURS", 0)
    assert subscriptions.due(now_ms=int(time.time() * 1000) + 7 * 3600 * 1000) == []


def test_synced_lists_keep_a_playlist_file(env, monkeypatch):
    catalog, _, _ = env
    client = TestClient(app_module.app)
    sub = follow(client, kind="playlist", ref="pl7")["subscription"]
    name, songs = catalog.saved[f"sub-{sub['id']}"]
    assert name == "Mix" and [x["title"] for x in songs] == ["Song", "Song"]
    catalog.playlist.append(track("p3", "Third"))
    check(sub["id"])
    assert [x["title"] for x in catalog.saved[f"sub-{sub['id']}"][1]] == ["Song", "Song", "Third"]

    songs = [{"title": "Hey", "artist": "Pixies", "album": "Doolittle", "duration_ms": 211_000}]
    monkeypatch.setitem(subscriptions.LIST_KINDS, "lastfm_loved", lambda ref: {"name": "Loved", "songs": songs})
    lst = follow(client, kind="lastfm_loved", ref="kim")["subscription"]
    assert catalog.saved[f"sub-{lst['id']}"][1] == [
        {"artist": "Pixies", "title": "Hey", "album": "Doolittle", "duration_ms": 211_000}]

    client.delete(f"/api/subscriptions/{sub['id']}")
    assert catalog.forgotten == [f"sub-{sub['id']}"]


def test_no_playlist_file_for_artists_or_when_turned_off(env):
    catalog, _, _ = env
    client = TestClient(app_module.app)
    follow(client, kind="artist", ref="44")
    off = follow(client, kind="playlist", ref="pl8", playlist_file=False)["subscription"]
    assert catalog.saved == {}
    assert off["options"]["playlist_file"] is False
