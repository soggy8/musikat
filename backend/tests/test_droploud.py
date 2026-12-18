"""Droploud remixes and edits in the source picker. No network: requests.get is faked."""

from __future__ import annotations

import pytest
import requests
from fastapi.testclient import TestClient

import app as app_module
from services import droploud
from services.droploud import DroploudService

TRACK = {"id": "sp1", "name": "Blinding Lights - Remastered", "artist": "The Weeknd",
         "artists": ["The Weeknd"], "album": "After Hours", "album_artist": "The Weeknd",
         "duration_ms": 200_000}


def dl(id_, title, downloads=10, display="DJ X", genre="House"):
    return {"id": id_, "title": title, "display_name": display, "username": display.lower(),
            "genre": genre, "download_count": downloads, "cover_url": f"https://img.example/{id_}.png",
            "soundcloud_url": f"https://soundcloud.com/x/{id_}", "free_download": True}


class FakeGet:
    """Answers each search from a {query: tracks} table and records the calls."""

    def __init__(self, answers, fail=False):
        self.answers, self.fail, self.calls = answers, fail, []

    def __call__(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
        if self.fail:
            raise requests.ConnectionError("no route to droploud")
        tracks = self.answers.get(params["q"], [])

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {"tracks": tracks, "artists": [], "tracksHasMore": False, "artistsHasMore": False}

        return Response()


def test_search_sends_the_public_request(monkeypatch):
    fake = FakeGet({})
    monkeypatch.setattr(droploud.requests, "get", fake)
    DroploudService().search("the weeknd blinding lights", limit=5)
    call = fake.calls[0]
    assert call["url"] == "https://api.droploud.com/api/search"
    assert call["params"] == {"q": "the weeknd blinding lights", "limit": 5}
    assert call["headers"]["Origin"] == "https://droploud.com"
    assert "Mozilla" in call["headers"]["User-Agent"]
    assert call["timeout"] == 10


def test_search_raises_on_errors(monkeypatch):
    monkeypatch.setattr(droploud.requests, "get", FakeGet({}, fail=True))
    with pytest.raises(requests.ConnectionError):
        DroploudService().search("x")


def test_find_filters_ranks_and_maps_fields(monkeypatch):
    answers = {
        "The Weeknd Blinding Lights": [
            dl("a", "The Weeknd - Blinding Lights (DJ X Remix)", downloads=5),
            dl("b", "The Weeknd - Blinding Lights (Club Edit)", downloads=50),
            dl("c", "Blinding Lights", downloads=500, display="Plain"),
            dl("d", "Some Other Song (Remix)", downloads=900),
        ],
        "Blinding Lights": [
            dl("e", "Blinding Lights (Bootleg)", downloads=1),
            dl("a", "The Weeknd - Blinding Lights (DJ X Remix)", downloads=5),  # same id, merged
        ],
    }
    monkeypatch.setattr(droploud.requests, "get", FakeGet(answers))
    found = DroploudService().find(TRACK)

    assert [c["id"] for c in found] == ["b", "a", "e", "c"]  # remix-like first (50, 5, 1 downloads), then the rest
    assert "d" not in [c["id"] for c in found]  # unrelated title
    assert found[0] == {
        "id": "b",
        "title": "The Weeknd - Blinding Lights (Club Edit)",
        "artist": "DJ X",
        "genre": "House",
        "cover_url": "https://img.example/b.png",
        "url": "https://droploud.com/track/b",
        "soundcloud_url": "https://soundcloud.com/x/b",
        "downloads": 50,
    }


def test_find_searches_by_artist_and_title_then_title(monkeypatch):
    fake = FakeGet({})
    monkeypatch.setattr(droploud.requests, "get", fake)
    assert DroploudService().find(TRACK) == []
    queries = [c["params"]["q"] for c in fake.calls]
    assert queries == ["The Weeknd Blinding Lights", "Blinding Lights"]  # " - Remastered" removed


def test_find_needs_every_main_title_word(monkeypatch):
    answers = {"The Weeknd Blinding Lights": [dl("x", "Blinding Remix")]}
    monkeypatch.setattr(droploud.requests, "get", FakeGet(answers))
    assert DroploudService().find(TRACK) == []


def test_find_ignores_accents_and_case(monkeypatch):
    track = dict(TRACK, name="Café Mañana", artist="Zoë", artists=["Zoë"])
    answers = {"Zoë Café Mañana": [dl("q", "ZOE - CAFE MANANA (Edit)")]}
    monkeypatch.setattr(droploud.requests, "get", FakeGet(answers))
    assert [c["id"] for c in DroploudService().find(track)] == ["q"]


def test_find_raises_when_droploud_is_down(monkeypatch):
    monkeypatch.setattr(droploud.requests, "get", FakeGet({}, fail=True))
    with pytest.raises(requests.ConnectionError):
        DroploudService().find(TRACK)


client = TestClient(app_module.app)


def test_source_picker_lists_droploud_candidates(monkeypatch):
    monkeypatch.setattr(app_module.deezer_service, "get_track_details", lambda tid: dict(TRACK, id=tid))
    answers = {"The Weeknd Blinding Lights": [dl("a", "The Weeknd - Blinding Lights (Edit)")]}
    monkeypatch.setattr(droploud.requests, "get", FakeGet(answers))
    monkeypatch.setattr(app_module.clients, "droploud_service", DroploudService())

    r = client.get("/api/sources/droploud/sp1")
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "droploud"
    assert body["track"]["name"] == "Blinding Lights - Remastered"
    assert [c["id"] for c in body["candidates"]] == ["a"]
    assert body["candidates"][0]["url"] == "https://droploud.com/track/a"


def test_source_picker_maps_droploud_failures_to_502(monkeypatch):
    monkeypatch.setattr(app_module.deezer_service, "get_track_details", lambda tid: dict(TRACK, id=tid))
    monkeypatch.setattr(droploud.requests, "get", FakeGet({}, fail=True))
    monkeypatch.setattr(app_module.clients, "droploud_service", DroploudService())
    r = client.get("/api/sources/droploud/sp1")
    assert r.status_code == 502 and "Could not search Droploud" in r.json()["detail"]


def test_droploud_works_without_any_config(monkeypatch):
    # Droploud is not a download source: no SOULSEEK/SOUNDCLOUD setting is needed to list it
    monkeypatch.setattr(app_module.config, "SOULSEEK_ENABLED", False)
    monkeypatch.setattr(app_module.config, "SOUNDCLOUD_ENABLED", False)
    monkeypatch.setattr(app_module.deezer_service, "get_track_details", lambda tid: dict(TRACK, id=tid))
    monkeypatch.setattr(droploud.requests, "get", FakeGet({}))
    monkeypatch.setattr(app_module.clients, "droploud_service", DroploudService())
    assert client.get("/api/sources/droploud/sp1").status_code == 200
