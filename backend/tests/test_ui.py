"""The web page in a real browser, against a real server with a fake catalog and YouTube.

Needs Playwright (pip install playwright && playwright install chromium); skipped otherwise.
CI runs these in their own job.
"""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import pytest

playwright_api = pytest.importorskip("playwright.sync_api")

import uvicorn  # noqa: E402

import app as app_module  # noqa: E402
import subscriptions  # noqa: E402
from services import clients  # noqa: E402

pytestmark = pytest.mark.ui


def _track(id_, name, artist="Pixies", album="Doolittle", album_id="ui-al1"):
    return {"id": id_, "name": name, "artist": artist, "artists": [artist], "album": album, "album_id": album_id,
            "duration_ms": 211_000, "album_art": None, "preview_url": None, "release_date": "1989-04-17", "isrc": "", "external_url": "",
            "track_number": 1, "disc_number": 1}


TRACKS = [_track("ui-t1", "Hey"), _track("ui-t2", "Debaser"), _track("ui-t3", "Wave of Mutilation")]
ALBUM = {"id": "ui-al1", "name": "Doolittle", "artist": "Pixies", "artists": ["Pixies"], "album_art": None,
         "release_date": "1989-04-17", "total_tracks": 3, "tracks": TRACKS}
ARTIST = {"id": "1001", "name": "Pixies", "artist_art": None,
          "albums": [{k: ALBUM[k] for k in ("id", "name", "artist", "album_art", "release_date", "total_tracks")}]}
PLAYLIST = {"id": "pl1", "name": "Indie mix", "artist": "Someone", "album_art": None, "release_date": "",
            "total_tracks": 2, "tracks": TRACKS[:2]}


class FakeCatalog:
    def search_tracks(self, query, limit=20):
        q = query.lower()
        return [t for t in TRACKS if any(w in (t["name"] + " " + t["artist"]).lower() for w in q.split())][:limit]

    def search_albums(self, query, limit=20):
        return ARTIST["albums"] if "pixies" in query.lower() or "doolittle" in query.lower() else []

    def search_artists(self, query, limit=20):
        return [{"id": "1001", "name": "Pixies", "artist_art": None}] if "pixies" in query.lower() else []

    def get_track_details(self, track_id):
        return next((dict(t) for t in TRACKS if t["id"] == track_id), None)

    def get_album_details(self, album_id):
        return dict(ALBUM) if album_id == "ui-al1" else None

    def get_artist_details(self, artist_id):
        return dict(ARTIST) if artist_id == "1001" else None

    def get_playlist_details(self, playlist_id):
        return dict(PLAYLIST) if playlist_id == "pl1" else None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    library = tmp_path_factory.mktemp("library")
    catalog = FakeCatalog()
    for name in ("search_tracks", "search_albums", "search_artists", "get_track_details",
                 "get_album_details", "get_artist_details", "get_playlist_details"):
        mp.setattr(app_module.deezer_service, name, getattr(catalog, name))
    mp.setattr(app_module.config, "NAVIDROME_MUSIC_PATHS_LIST", [str(library)])
    mp.setattr(clients.navidrome_service, "finalize_track", lambda p: {"success": True})

    def fake_youtube(name, artist, download_path, track_info, video_id, fmt, quality):
        path = f"{Path(download_path).with_suffix('')}.{fmt}"
        Path(path).write_bytes(b"\0" * 2048)
        return {"success": True, "file_path": path, "match_title": name}

    mp.setattr(app_module.youtube_service, "search_and_download", fake_youtube)
    mp.setattr(clients.metadata_service, "apply_metadata", lambda *a, **k: True)

    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(app_module.app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield {"url": f"http://127.0.0.1:{port}/", "library": library}
    srv.should_exit = True
    thread.join(timeout=5)
    mp.undo()


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def page(browser, server):
    context = browser.new_context(viewport={"width": 1280, "height": 900}, accept_downloads=True)
    pg = context.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.goto(server["url"])
    pg.wait_for_function("typeof handleSearch === 'function'")
    yield pg
    context.close()
    assert errors == [], f"JavaScript errors: {errors}"


def use_library(page):
    page.click("#tabSettings")
    page.wait_for_function("document.querySelectorAll('#downloadLocation option').length > 1")
    value = page.eval_on_selector_all("#downloadLocation option", "o => o.map(x => x.value).find(v => v !== 'local')")
    page.select_option("#downloadLocation", value)
    page.click("#tabSearch")


def use_browser_downloads(page):
    page.click("#tabSettings")
    page.wait_for_function("document.querySelectorAll('#downloadLocation option').length > 1")
    page.select_option("#downloadLocation", "local")
    page.click("#tabSearch")


def search(page, text):
    page.fill("#searchInput", text)
    page.press("#searchInput", "Enter")


def test_tabs_switch_panels(page):
    for tab, panel in (("#tabFollowing", "#panelFollowing"), ("#tabImport", "#panelImport"),
                       ("#tabSettings", "#panelSettings"), ("#tabSearch", "#panelSearch")):
        page.click(tab)
        assert page.is_visible(panel)
        assert page.get_attribute(tab, "aria-selected") == "true"
        assert page.eval_on_selector_all(".tab-panel:not(.hidden)", "els => els.length") == 1


def test_search_and_download_a_song_to_the_browser(page):
    use_browser_downloads(page)
    search(page, "hey")
    page.wait_for_selector(".track-card")
    assert page.text_content(".track-card .track-name").strip() == "Hey"
    page.hover(".track-card")  # the download button shows on hover
    with page.expect_download() as download:
        page.click(".track-card [data-download-track='ui-t1']")
    assert download.value.suggested_filename.endswith((".m4a", ".mp3", ".opus", ".ogg", ".flac"))
    page.wait_for_selector(".status-item:has-text('Download started')", timeout=15000)


def test_album_into_the_library(page, server):
    use_library(page)
    page.click("#searchAlbums")
    search(page, "doolittle")
    page.wait_for_selector(".album-card")
    page.click(".album-card")
    page.wait_for_selector("#albumModal:not(.hidden) #albumTracksList .album-track, #albumModal:not(.hidden) [data-download-track]")
    page.click("#downloadAlbumBtn")
    expected = server["library"] / "Pixies" / "Doolittle"
    for _ in range(100):
        if expected.is_dir() and len(list(expected.iterdir())) == 3:
            break
        time.sleep(0.1)
    assert sorted(p.stem for p in expected.iterdir()) == ["Debaser", "Hey", "Wave of Mutilation"]


def test_follow_an_artist(page):
    for sub in subscriptions.list_all():  # left by other test files
        subscriptions.delete(sub["id"])
    use_library(page)
    page.click("#searchArtists")
    search(page, "pixies")
    page.click("#artistsList .artist-card")
    button = page.wait_for_selector("#artistHeader .follow-btn")
    assert button.text_content().strip() == "Follow"
    button.click()
    page.wait_for_function("document.querySelector('#artistHeader .follow-btn').textContent.trim() === 'Following'")
    page.click("#tabFollowing")
    page.wait_for_selector(".following-item:has-text('Pixies')")
    page.click(".following-item:has-text('Pixies') [data-sub-remove]")
    page.wait_for_selector(".following-empty")
    assert subscriptions.list_all() == []


def test_import_a_csv(page, tmp_path):
    csv = tmp_path / "mix.csv"
    csv.write_text("Artist,Title\nPixies,Hey\nNobody,Nothing at all\n")
    page.click("#tabImport")
    page.set_input_files("#importFile", str(csv))
    page.click("#importBtn")
    page.wait_for_selector("#importResults:not(.hidden)")
    assert "Found 1 of 2" in page.text_content("#importStatus")
    assert page.text_content("#importDownloadBtn").strip() == "Download 1 song"


def test_a_shared_link_opens(page, server):
    page.goto(server["url"] + "?text=" + "Listen%20https%3A%2F%2Fwww.deezer.com%2Fartist%2F1001")
    page.wait_for_selector("#artistHeader:not(.hidden)")
    assert page.text_content(".artist-header-name").strip() == "Pixies"
    assert page.evaluate("location.search") == ""


def test_upgrade_needs_soulseek(page):
    page.click("#tabSettings")
    page.wait_for_timeout(300)
    assert not page.is_visible("#upgradeRow")
