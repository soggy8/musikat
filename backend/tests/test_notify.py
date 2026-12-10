"""Notifications to ntfy, Gotify, Discord, Slack and JSON webhooks."""

from __future__ import annotations

import base64

import pytest

import config
import notify


@pytest.fixture
def sent(monkeypatch):
    calls = []

    class Resp:
        status_code = 200

    def post(url, timeout=None, **kwargs):
        calls.append((url, kwargs))
        return Resp()

    monkeypatch.setattr(notify.requests, "post", post)

    class Inline:  # run the sending thread right away
        def __init__(self, target, args, **kw):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

    monkeypatch.setattr(notify.threading, "Thread", Inline)
    monkeypatch.setattr(config, "NOTIFY_ON", {"new_music", "failed"})
    return calls


def use(monkeypatch, *urls):
    monkeypatch.setattr(config, "NOTIFY_URLS", list(urls))


def test_each_service_gets_its_own_format(sent, monkeypatch):
    use(monkeypatch, "https://ntfy.sh/my-music", "https://gotify.example/message?token=abc",
        "https://discord.com/api/webhooks/1/xyz", "https://hooks.slack.com/services/T/B/C",
        "json+https://home.example/hook")
    notify.new_music("Björk", "1 new release(s), 12 song(s) queued")
    by_url = dict(sent)
    ntfy = by_url["https://ntfy.sh/my-music"]
    assert ntfy["data"] == "1 new release(s), 12 song(s) queued".encode()
    assert ntfy["headers"]["Title"] == "=?UTF-8?B?" + base64.b64encode("New music: Björk".encode()).decode() + "?="
    assert by_url["https://gotify.example/message?token=abc"]["json"]["title"] == "New music: Björk"
    assert by_url["https://discord.com/api/webhooks/1/xyz"]["json"]["content"].startswith("**New music: Björk**")
    assert by_url["https://hooks.slack.com/services/T/B/C"]["json"]["text"].startswith("*New music: Björk*")
    assert by_url["https://home.example/hook"]["json"] == {
        "title": "New music: Björk", "message": "1 new release(s), 12 song(s) queued", "event": "new_music"}


def test_failures_are_sent_together(sent, monkeypatch):
    use(monkeypatch, "json+https://home.example/hook")
    monkeypatch.setattr(notify.threading, "Timer", lambda sec, fn: type("T", (), {"start": lambda s: None,
                                                                                   "daemon": True})())
    for i in range(12):
        notify.download_failed(f"Band - Song {i}", "no match")
    assert sent == []
    notify.flush_failed()
    body = sent[0][1]["json"]
    assert body["title"] == "12 downloads failed" and body["event"] == "failed"
    assert body["message"].splitlines()[0] == "Band - Song 0: no match"
    assert body["message"].endswith("…and 2 more")
    notify.flush_failed()
    assert len(sent) == 1  # nothing left to send


def test_events_can_be_turned_off(sent, monkeypatch):
    use(monkeypatch, "https://ntfy.sh/x")
    monkeypatch.setattr(config, "NOTIFY_ON", {"failed"})
    notify.new_music("Band", "1 new song(s) queued")
    assert sent == []
    monkeypatch.setattr(config, "NOTIFY_URLS", [])
    notify.download_failed("Band - Song", "no match")
    notify.flush_failed()
    assert sent == []


def test_errors_never_print_the_address(monkeypatch, capsys):
    use(monkeypatch, "https://discord.com/api/webhooks/1/SECRET")
    monkeypatch.setattr(config, "NOTIFY_ON", {"new_music"})

    def boom(url, **kw):
        raise notify.requests.ConnectionError(f"failed to reach {url}")

    monkeypatch.setattr(notify.requests, "post", boom)
    notify._post("https://discord.com/api/webhooks/1/SECRET", "t", "m", "new_music")
    out = capsys.readouterr().out
    assert "discord.com" in out and "SECRET" not in out


def test_a_failed_download_is_reported(monkeypatch, tmp_path):
    import app as app_module
    import downloads
    reported = []
    monkeypatch.setattr(notify, "download_failed", lambda label, reason: reported.append((label, reason)))
    monkeypatch.setattr(app_module.config, "NAVIDROME_MUSIC_PATHS_LIST", [str(tmp_path)])
    monkeypatch.setattr(app_module.deezer_service, "get_track_details",
                        lambda tid: {"id": tid, "name": "Song", "artist": "Band", "artists": ["Band"], "album": "A",
                                     "duration_ms": 1000})
    monkeypatch.setattr(downloads, "soulseek_service", None)
    monkeypatch.setattr(downloads, "soundcloud_service", None)
    monkeypatch.setattr(app_module.youtube_service, "search_and_download",
                        lambda *a: {"success": False, "error": "Video unavailable"})
    downloads._run_logged(downloads.download_and_process, "nf1", "navidrome", None, "m4a", None, "deezer", 0,
                          str(tmp_path))
    assert reported == [("Band - Song", "Download failed: Video unavailable")]
    assert "nf1" not in downloads._job_labels
