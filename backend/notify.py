"""Notifications: new music from followed artists and synced playlists, failed downloads.

NOTIFY_URLS is a list of addresses, separated by commas or spaces:
- ntfy:      https://ntfy.sh/your-topic (or your own ntfy server)
- Gotify:    https://gotify.example/message?token=APP_TOKEN
- Discord:   https://discord.com/api/webhooks/ID/TOKEN
- Slack:     https://hooks.slack.com/services/...
- any other: json+https://example/hook gets {"title", "message", "event"} as JSON;
             a plain https address gets the text, as ntfy does.
NOTIFY_ON picks the events: new_music, failed, fallback (default all).
"fallback": a song wasn't found on the source chosen in Settings and came from another.
Failed and fallback songs are collected for a minute, so an album is one message.
"""

from __future__ import annotations

import base64
import threading
from typing import List, Optional
from urllib.parse import urlparse

import requests

import config

EVENTS = ("new_music", "failed", "fallback")
FAILED_BATCH_SEC = 60
MAX_LISTED = 10

def enabled(event: str) -> bool:
    return bool(config.NOTIFY_URLS) and event in config.NOTIFY_ON


def _header(text: str) -> str:
    """Raw header bytes would be read as UTF-8 by ntfy but sent as Latin-1, so
    anything beyond ASCII goes RFC 2047-encoded, which ntfy decodes."""
    try:
        text.encode("ascii")
        return text
    except UnicodeEncodeError:
        return "=?UTF-8?B?" + base64.b64encode(text.encode("utf-8")).decode("ascii") + "?="


def _post(url: str, title: str, message: str, event: str) -> None:
    as_json = url.startswith("json+")
    if as_json:
        url = url[len("json+"):]
    parsed = urlparse(url)
    host, path = (parsed.hostname or "").lower(), parsed.path
    if as_json:
        kwargs = {"json": {"title": title, "message": message, "event": event}}
    elif host in ("discord.com", "discordapp.com") and "/api/webhooks/" in path:
        kwargs = {"json": {"username": "Musikat", "content": f"**{title}**\n{message}"[:2000]}}
    elif host == "hooks.slack.com":
        kwargs = {"json": {"text": f"*{title}*\n{message}"}}
    elif path.rstrip("/").endswith("/message") and "token=" in (parsed.query or ""):
        kwargs = {"json": {"title": title, "message": message, "priority": 5}}  # Gotify
    else:  # ntfy, or any endpoint that takes text
        kwargs = {"data": message.encode("utf-8"), "headers": {"Title": _header(title), "Tags": "musical_note"}}
    try:
        r = requests.post(url, timeout=10, **kwargs)
        if r.status_code >= 400:
            print(f"Notification to {host} failed: HTTP {r.status_code}")
    except requests.RequestException as e:
        # Never print the address: webhook URLs carry their secret
        print(f"Notification to {host} failed: {type(e).__name__}")


def send(title: str, message: str, event: str) -> None:
    """Send to every NOTIFY_URLS address, in the background."""
    if not enabled(event):
        return
    for url in config.NOTIFY_URLS:
        threading.Thread(target=_post, args=(url, title, message, event), daemon=True,
                         name="notify").start()


def new_music(name: str, summary: str) -> None:
    send(f"New music: {name}", summary, "new_music")


class _Batch:
    """Songs collected for BATCH_SEC, then sent as one message."""

    def __init__(self, event: str, one: str, many: str):
        self.event, self.one, self.many = event, one, many
        self.items: List[str] = []
        self.lock = threading.Lock()
        self.timer: Optional[threading.Timer] = None

    def add(self, line: str) -> None:
        if not enabled(self.event):
            return
        with self.lock:
            self.items.append(line)
            if self.timer is None:
                self.timer = threading.Timer(FAILED_BATCH_SEC, self.flush)
                self.timer.daemon = True
                self.timer.start()

    def flush(self) -> None:
        with self.lock:
            items, self.items = self.items, []
            self.timer = None
        if not items:
            return
        title = self.one if len(items) == 1 else self.many.format(n=len(items))
        message = "\n".join(items[:MAX_LISTED]) + (f"\n…and {len(items) - MAX_LISTED} more"
                                                   if len(items) > MAX_LISTED else "")
        send(title, message, self.event)


_failed = _Batch("failed", "Download failed", "{n} downloads failed")
_fallback = _Batch("fallback", "Downloaded from another source", "{n} songs came from another source")


def download_failed(label: str, reason: str) -> None:
    """Collect a failed download; they are sent together after FAILED_BATCH_SEC."""
    _failed.add(f"{label}: {reason}" if label else reason)


def flush_failed() -> None:
    _failed.flush()


def came_from_elsewhere(song: str, wanted: str, used: str, reason: str) -> None:
    """A song wasn't found on the chosen source; another one was used."""
    _fallback.add(f"{song}: from {used}, not {wanted}" + (f" ({reason})" if reason else ""))


def flush_fallback() -> None:
    _fallback.flush()
