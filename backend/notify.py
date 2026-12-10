"""Notifications: new music from followed artists and synced playlists, failed downloads.

NOTIFY_URLS is a list of addresses, separated by commas or spaces:
- ntfy:      https://ntfy.sh/your-topic (or your own ntfy server)
- Gotify:    https://gotify.example/message?token=APP_TOKEN
- Discord:   https://discord.com/api/webhooks/ID/TOKEN
- Slack:     https://hooks.slack.com/services/...
- any other: json+https://example/hook gets {"title", "message", "event"} as JSON;
             a plain https address gets the text, as ntfy does.
NOTIFY_ON picks the events: new_music, failed (default both).
Failed downloads are collected for a minute, so a failed album is one message.
"""

from __future__ import annotations

import base64
import threading
from typing import List, Optional
from urllib.parse import urlparse

import requests

import config

EVENTS = ("new_music", "failed")
FAILED_BATCH_SEC = 60
MAX_LISTED = 10

_failed: List[str] = []
_failed_lock = threading.Lock()
_flush_timer: Optional[threading.Timer] = None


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


def download_failed(label: str, reason: str) -> None:
    """Collect a failed download; they are sent together after FAILED_BATCH_SEC."""
    global _flush_timer
    if not enabled("failed"):
        return
    with _failed_lock:
        _failed.append(f"{label}: {reason}" if label else reason)
        if _flush_timer is None:
            _flush_timer = threading.Timer(FAILED_BATCH_SEC, flush_failed)
            _flush_timer.daemon = True
            _flush_timer.start()


def flush_failed() -> None:
    global _flush_timer
    with _failed_lock:
        items, _failed[:] = list(_failed), []
        _flush_timer = None
    if not items:
        return
    if len(items) == 1:
        title, message = "Download failed", items[0]
    else:
        title = f"{len(items)} downloads failed"
        message = "\n".join(items[:MAX_LISTED]) + (f"\n…and {len(items) - MAX_LISTED} more" if len(items) > MAX_LISTED else "")
    send(title, message, "failed")
