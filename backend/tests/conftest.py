"""
Test isolation: set env before any `import config` / `import app`.

pytest_configure runs before test collection, so test modules that import `app`
see these values. dotenv does not override existing environment variables.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def pytest_configure(config) -> None:
    root = Path(tempfile.mkdtemp(prefix="musikat_pytest_"))
    (root / "downloads").mkdir(parents=True, exist_ok=True)
    (root / "navidrome").mkdir(parents=True, exist_ok=True)
    os.environ["DOWNLOAD_DIR"] = str(root / "downloads")
    os.environ["NAVIDROME_MUSIC_PATH"] = str(root / "navidrome")
    os.environ["NAVIDROME_SYNC_ENABLED"] = "false"
    os.environ["LYRICS_ENABLED"] = "false"  # no LRCLIB calls from tests
    os.environ["SOUNDCLOUD_ENABLED"] = "false"  # no SoundCloud searches when a fake YouTube fails
    os.environ["SUBSCRIPTION_CHECK_HOURS"] = "0"  # tests run checks themselves
    os.environ["MUSICBRAINZ_IDS"] = "false"  # no MusicBrainz calls from tests


import pytest


@pytest.fixture(autouse=True)
def _clear_catalog_caches():
    """Catalog responses are cached in-process; keep tests independent."""
    from services import deezer, spotify_public
    from services.spotify import SpotifyService

    deezer.clear_cache()
    spotify_public.clear_cache()
    SpotifyService._api_blocked_until = 0.0
    yield
    deezer.clear_cache()
    spotify_public.clear_cache()
    SpotifyService._api_blocked_until = 0.0


@pytest.fixture(autouse=True)
def _no_spotify_pages(monkeypatch):
    """No requests to Spotify's public pages from tests; tests that need them stub _fetch."""
    from services import spotify_public
    from services.errors import CatalogUnavailable

    def offline(kind, method, item_id, **kwargs):
        raise CatalogUnavailable("Spotify's public pages are not read in tests")

    monkeypatch.setattr(spotify_public, "_fetch", offline)
