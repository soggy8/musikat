"""The download source saved in Settings, and falling back to another source."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import app as app_module
import config
import notify
import preferences
from utils.job_store import _db, get_batch_aggregate, get_job, upsert_job


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    preferences.init_preferences_db()
    _db().execute("DELETE FROM app_settings")
    _db().commit()
    monkeypatch.setattr(config, "SOULSEEK_ENABLED", True)
    monkeypatch.setattr(config, "SOUNDCLOUD_ENABLED", True)
    monkeypatch.setattr(config, "DOWNLOAD_SOURCE", "")
    yield
    _db().execute("DELETE FROM app_settings")
    _db().commit()


def test_order_follows_the_saved_source(monkeypatch):
    assert preferences.source_order() == ["soulseek", "youtube", "soundcloud"]  # default: Soulseek first
    monkeypatch.setattr(config, "DOWNLOAD_SOURCE", "soundcloud")
    assert preferences.source_order() == ["soundcloud", "soulseek", "youtube"]
    preferences.set_download_source("youtube")  # saved beats the env default
    assert preferences.source_order() == ["youtube", "soulseek", "soundcloud"]
    assert preferences.source_order("soundcloud") == ["soundcloud", "soulseek", "youtube"]  # one request
    # Only what is set up is tried
    assert preferences.source_order(available=["youtube", "soundcloud"]) == ["youtube", "soundcloud"]
    monkeypatch.setattr(config, "SOULSEEK_ENABLED", False)
    preferences.set_download_source("soundcloud")
    monkeypatch.setattr(config, "SOUNDCLOUD_ENABLED", False)
    assert preferences.get_download_source() == "youtube"  # saved one turned off since


def test_settings_api():
    client = TestClient(app_module.app)
    r = client.get("/api/settings").json()
    assert r["download_source"] == "soulseek"
    assert [s["id"] for s in r["sources"]] == ["soulseek", "youtube", "soundcloud"]
    assert client.put("/api/settings", json={"download_source": "soundcloud"}).json()["download_source"] == "soundcloud"
    assert client.get("/api/settings").json()["download_source"] == "soundcloud"
    for bad in ("ftp", "auto"):
        assert client.put("/api/settings", json={"download_source": bad}).status_code == 400
    config.SOUNDCLOUD_ENABLED = False  # restored by monkeypatch
    r = client.put("/api/settings", json={"download_source": "soundcloud"})
    assert r.status_code == 400 and "SoundCloud is turned off" in r.json()["detail"]


def test_fallback_is_reported_and_cleared_when_queued_again():
    moved = {"song": "Band - Song", "wanted": "soulseek", "used": "youtube", "reason": "Soulseek: no match"}
    upsert_job("p1", status="completed", message="done", fallback=moved)
    upsert_job("p2", status="completed", message="done")
    client = TestClient(app_module.app)
    assert client.get("/api/download/status/p1").json()["fallback"] == moved
    assert client.get("/api/download/status/p2").json()["fallback"] is None
    assert get_batch_aggregate(["p1", "p2"])["fallbacks"] == [moved]
    upsert_job("p1", status="queued", message="again")
    assert get_job("p1")["fallback"] is None


def test_follows_do_not_keep_a_source(monkeypatch):
    import subscriptions
    monkeypatch.setattr(app_module.deezer_service, "get_artist_details",
                        lambda a: {"id": a, "name": "Band", "artist_art": None, "albums": []})
    monkeypatch.setattr(subscriptions, "check_in_background", lambda *a, **k: None)
    r = TestClient(app_module.app).post("/api/subscriptions", json={
        "kind": "artist", "ref": "77", "provider": "deezer", "source": "youtube"})
    assert r.status_code == 200, r.text
    sub = r.json()["subscription"]
    try:
        assert "source" not in sub["options"]
    finally:
        TestClient(app_module.app).delete(f"/api/subscriptions/{sub['id']}")


def test_fallbacks_are_sent_together(monkeypatch):
    sent = []
    monkeypatch.setattr(config, "NOTIFY_URLS", ["json+https://home.example/hook"])
    monkeypatch.setattr(config, "NOTIFY_ON", {"fallback"})
    monkeypatch.setattr(notify, "send", lambda title, message, event: sent.append((title, message, event)))
    monkeypatch.setattr(notify.threading, "Timer", lambda sec, fn: type("T", (), {"start": lambda s: None,
                                                                                   "daemon": True})())
    notify.came_from_elsewhere("Band - One", "Soulseek", "YouTube", "Soulseek: no matching file on Soulseek")
    notify.came_from_elsewhere("Band - Two", "Soulseek", "SoundCloud", "")
    notify.flush_fallback()
    assert sent == [("2 songs came from another source",
                     "Band - One: from YouTube, not Soulseek (Soulseek: no matching file on Soulseek)\n"
                     "Band - Two: from SoundCloud, not Soulseek", "fallback")]
    monkeypatch.setattr(config, "NOTIFY_ON", {"failed"})
    notify.came_from_elsewhere("Band - Three", "Soulseek", "YouTube", "")
    notify.flush_fallback()
    assert len(sent) == 1  # turned off
