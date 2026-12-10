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
import downloads  # noqa: E402
import subscriptions  # noqa: E402
from utils import library_index  # noqa: E402
from services import clients  # noqa: E402

pytestmark = pytest.mark.ui


def _track(id_, name, artist="Pixies", album="Doolittle", album_id="ui-al1"):
    return {"id": id_, "name": name, "artist": artist, "artists": [artist], "album": album, "album_id": album_id,
            "duration_ms": 211_000, "album_art": None, "preview_url": None, "release_date": "1989-04-17", "isrc": "", "external_url": "",
            "track_number": 1, "disc_number": 1}


TRACKS = [_track("ui-t1", "Hey"), _track("ui-t2", "Debaser"), _track("ui-t3", "Wave of Mutilation")]
ALBUM = {"id": "ui-al1", "name": "Doolittle", "artist": "Pixies", "artists": ["Pixies"], "album_art": None,
         "release_date": "1989-04-17", "total_tracks": 3, "tracks": TRACKS}
# Not on the album, so still missing from the library when the picker tests run
SINGLES = [_track("ui-t4", "Gigantic", album="Surfer Rosa", album_id="ui-al2"),
           _track("ui-t5", "Where Is My Mind", album="Surfer Rosa", album_id="ui-al2"),
           _track("ui-t6", "Cactus", album="Surfer Rosa", album_id="ui-al2"),
           _track("ui-t7", "Bone Machine", album="Surfer Rosa", album_id="ui-al2"),
           _track("ui-t8", "Vamos", album="Surfer Rosa", album_id="ui-al2")]
FAIL_ONCE = {"Bone Machine"}  # its first download fails
ARTIST = {"id": "1001", "name": "Pixies", "artist_art": None,
          "albums": [{k: ALBUM[k] for k in ("id", "name", "artist", "album_art", "release_date", "total_tracks")}]}
PLAYLIST = {"id": "9001", "name": "Indie mix", "artist": "Someone", "album_art": None, "release_date": "",
            "total_tracks": 2, "tracks": TRACKS[:2]}


class FakeCatalog:
    def search_tracks(self, query, limit=20):
        q = query.lower()
        return [t for t in TRACKS + SINGLES
                if any(w in (t["name"] + " " + t["artist"]).lower() for w in q.split())][:limit]

    def search_albums(self, query, limit=20):
        return ARTIST["albums"] if "pixies" in query.lower() or "doolittle" in query.lower() else []

    def search_artists(self, query, limit=20):
        return [{"id": "1001", "name": "Pixies", "artist_art": None}] if "pixies" in query.lower() else []

    def get_track_details(self, track_id):
        return next((dict(t) for t in TRACKS + SINGLES if t["id"] == track_id), None)

    def get_album_details(self, album_id):
        return dict(ALBUM) if album_id == "ui-al1" else None

    def get_artist_details(self, artist_id):
        return dict(ARTIST) if artist_id == "1001" else None

    def get_playlist_details(self, playlist_id):
        return dict(PLAYLIST) if playlist_id == "9001" else None


def _staged(base, ext):
    path = f"{Path(base).with_suffix('')}.{ext}"
    Path(path).write_bytes(b"\0" * 2048)
    return path


class FakeSoulseek:
    """Two FLACs for every song; automatic downloads find nothing (so they fall back)."""

    def __init__(self):
        self.searched, self.picked = [], []

    def find(self, track_info, formats=None):
        name = track_info["name"]
        return [
            {"username": "alice", "filename": f"music\\Pixies\\Surfer Rosa\\01 {name}.flac", "size": 31_000_000,
             "extension": "flac", "length": 211, "bit_depth": 16, "sample_rate": 44100, "free_slot": True,
             "queue": 0, "speed": 900_000},
            {"username": "bob", "filename": f"hires\\Pixies - {name}.flac", "size": 92_000_000, "extension": "flac",
             "length": 212, "bit_depth": 24, "sample_rate": 96000, "free_slot": False, "queue": 4, "speed": 0},
        ]

    def download_one(self, cand, dest_base, progress=None):
        self.picked.append(cand)
        return {"success": True, "file_path": _staged(dest_base, "flac"), "format": "flac",
                "username": cand["username"]}

    def search_and_download(self, track_info, dest_base, progress=None, formats=None):
        self.searched.append(track_info["name"])
        return {"success": False, "error": "no matching file on Soulseek"}


class FakeSoundCloud:
    def __init__(self):
        self.picked = []

    def find(self, track_info):
        return [{"url": "https://api.soundcloud.com/tracks/123", "page_url": "https://soundcloud.com/pixies/song",
                 "title": track_info["name"], "uploader": "Pixies", "score": 0.91, "duration": 211}]

    def download_one(self, c, track_info, output_path, output_format, audio_quality=None):
        self.picked.append(c)
        return {"success": True, "file_path": _staged(output_path, output_format), "match_title": c["title"],
                "url": c["url"]}

    def search_and_download(self, *a, **k):
        return {"success": False, "error": "no matching track on SoundCloud"}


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
        if name in FAIL_ONCE:
            FAIL_ONCE.discard(name)
            return {"success": False, "error": "Sign in to confirm you're not a bot"}
        path = f"{Path(download_path).with_suffix('')}.{fmt}"
        Path(path).write_bytes(b"\0" * 2048)
        return {"success": True, "file_path": path, "match_title": name}

    mp.setattr(app_module.youtube_service, "search_and_download", fake_youtube)
    mp.setattr(app_module.youtube_service, "search_candidates", lambda name, artist, info=None, num_results=5: {
        "candidates": [
            {"video_id": "aaaaaaaaaaa", "title": f"{artist} - {name} (Official Audio)", "channel": artist,
             "duration": 211, "score": 0.93, "url": "https://music.youtube.com/watch?v=aaaaaaaaaaa"},
            {"video_id": "bbbbbbbbbbb", "title": f"{name} (live)", "channel": "fan", "duration": 260,
             "score": 0.41, "url": "https://www.youtube.com/watch?v=bbbbbbbbbbb"},
        ],
        "needs_confirmation": False, "best_score": 0.93,
    })
    mp.setattr(clients.metadata_service, "apply_metadata", lambda *a, **k: True)
    soulseek, soundcloud = FakeSoulseek(), FakeSoundCloud()
    mp.setattr(app_module.config, "SOULSEEK_ENABLED", True)
    mp.setattr(app_module.config, "SOUNDCLOUD_ENABLED", True)
    for module in (clients, downloads):
        mp.setattr(module, "soulseek_service", soulseek)
        mp.setattr(module, "soundcloud_service", soundcloud)

    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(app_module.app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield {"url": f"http://127.0.0.1:{port}/", "library": library, "soulseek": soulseek, "soundcloud": soundcloud}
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


def test_search_and_download_a_song_to_the_browser(page, server):
    use_browser_downloads(page)
    search(page, "hey")
    page.wait_for_selector(".track-card")
    assert page.text_content(".track-card .track-name").strip() == "Hey"
    page.hover(".track-card")  # the download button shows on hover
    with page.expect_download() as download:
        page.click(".track-card [data-download-track='ui-t1']")
    assert download.value.suggested_filename.endswith((".m4a", ".mp3", ".opus", ".ogg", ".flac"))
    page.wait_for_selector(".status-item:has-text('Download started')", timeout=15000)
    # "Best available" looks on Soulseek first, also for a single song
    assert "Hey" in server["soulseek"].searched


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


def test_upgrade_shows_with_soulseek(page):
    page.click("#tabSettings")
    page.wait_for_selector("#upgradeRow:not(.hidden)")


def wait_for_file(path, timeout=10):
    for _ in range(int(timeout * 10)):
        if path.exists():
            return True
        time.sleep(0.1)
    return False


def open_picker(page, track_id, query):
    use_library(page)
    search(page, query)
    card = f".track-card[data-track-id='{track_id}']"
    page.wait_for_selector(card)
    page.hover(card)
    page.click(f"{card} [data-pick-source]")
    page.wait_for_selector("#sourceModal:not(.hidden)")


def test_pick_a_soulseek_file(page, server):
    open_picker(page, "ui-t4", "gigantic")
    page.wait_for_selector(".source-tab.active:has-text('Soulseek (2)')", timeout=10000)
    rows = page.locator("#sourceResults .candidate-card")
    assert "FLAC 16-bit/44.1 kHz" in rows.nth(0).inner_text()
    second = rows.nth(1).inner_text()
    assert "FLAC 24-bit/96 kHz" in second and "queue 4" in second and "bob" in second
    rows.nth(1).locator("button").click()
    assert page.is_hidden("#sourceModal")
    assert wait_for_file(server["library"] / "Pixies" / "Surfer Rosa" / "Gigantic.flac")
    assert server["soulseek"].picked[-1]["username"] == "bob"
    assert server["soulseek"].picked[-1]["filename"].endswith("Pixies - Gigantic.flac")


def test_pick_a_soundcloud_track(page, server):
    open_picker(page, "ui-t5", "mind")
    page.click("[data-source-tab='soundcloud']")
    page.wait_for_selector("#sourceResults .candidate-card")
    link = page.get_attribute("#sourceResults .candidate-external", "href")
    assert link == "https://soundcloud.com/pixies/song"
    page.click("#sourceResults .candidate-select")
    library = server["library"] / "Pixies" / "Surfer Rosa"
    for _ in range(100):
        if any(p.stem == "Where Is My Mind" for p in library.glob("*")):
            break
        time.sleep(0.1)
    assert any(p.stem == "Where Is My Mind" for p in library.glob("*"))
    assert server["soundcloud"].picked[-1]["url"] == "https://api.soundcloud.com/tracks/123"


def test_youtube_tab_and_closing_the_picker(page):
    open_picker(page, "ui-t6", "cactus")
    page.click("[data-source-tab='youtube']")
    page.wait_for_selector("#sourceResults .candidate-card")
    text = page.inner_text("#sourceResults")
    assert "93% match" in text and "41% match" in text and "(+49s)" in text  # the live version is longer
    page.keyboard.press("Escape")
    assert page.is_hidden("#sourceModal")


def test_a_playlist_downloaded_into_the_library_becomes_a_playlist_file(page, server):
    library = server["library"]
    for t in PLAYLIST["tracks"]:  # in the library and indexed, as tagged downloads would be
        path = library / "Pixies" / "Doolittle" / f"{t['name']}.flac"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\0" * 64)
        library_index._upsert_row(str(path), str(library), "Pixies", "Doolittle", t["name"], ".flac", 64, 0.0)
    use_library(page)
    page.click("#tabSettings")
    assert page.is_checked("#makePlaylists")
    page.click("#tabSearch")
    search(page, "https://www.deezer.com/playlist/9001")
    page.wait_for_selector("#albumModal:not(.hidden)")
    page.click("#downloadAlbumBtn")
    page.wait_for_selector(".toast:has-text('Playlists/Indie mix.m3u')")
    lines = (library / "Playlists" / "Indie mix.m3u").read_text(encoding="utf-8").splitlines()
    assert lines[:2] == ["#EXTM3U", "#PLAYLIST:Indie mix"]
    assert [x for x in lines if not x.startswith("#")] == ["../Pixies/Doolittle/Hey.flac", "../Pixies/Doolittle/Debaser.flac"]


def test_a_failed_download_is_listed_and_can_be_tried_again(page, server):
    use_library(page)
    search(page, "bone machine")
    card = ".track-card[data-track-id='ui-t7']"
    page.wait_for_selector(card)
    page.hover(card)
    page.click(f"{card} [data-download-track]")
    page.wait_for_selector(".status-item:has-text('not a bot')", timeout=15000)
    page.click("#tabFollowing")
    item = "#wantedList [data-wanted-id='ui-t7']"
    page.wait_for_selector(item)
    assert "Pixies - Bone Machine" in page.inner_text(item)
    assert "next try in 6 h" in page.inner_text(item)
    page.click(f"{item} [data-wanted-retry]")
    folder = server["library"] / "Pixies" / "Surfer Rosa"
    for _ in range(100):
        if any(p.stem == "Bone Machine" for p in folder.glob("*")):
            break
        time.sleep(0.1)
    assert any(p.stem == "Bone Machine" for p in folder.glob("*"))
    page.wait_for_selector(item, state="detached", timeout=10000)  # done, so off the list


def test_the_download_source_is_saved_and_a_fallback_is_shown(page, server):
    page.click("#tabSettings")
    page.wait_for_selector("#downloadSourceRow:not(.hidden)")
    assert page.eval_on_selector_all("#downloadSource option", "o => o.map(x => x.value)") == \
        ["soulseek", "youtube", "soundcloud"]
    assert page.input_value("#downloadSource") == "soulseek"
    try:
        page.select_option("#downloadSource", "youtube")
        page.wait_for_selector(".toast:has-text('Downloads now come from YouTube first')")
        page.reload()  # saved on the server, not in this browser
        page.wait_for_function("typeof handleSearch === 'function'")
        page.click("#tabSettings")
        page.wait_for_selector("#downloadSourceRow:not(.hidden)")
        assert page.input_value("#downloadSource") == "youtube"
        assert page.evaluate("fetch('api/settings').then(r => r.json())")["download_source"] == "youtube"
        page.select_option("#downloadSource", "soulseek")
        page.wait_for_selector(".toast:has-text('Downloads now come from Soulseek first')")
    finally:
        page.evaluate("""fetch('api/settings', {method: 'PUT', headers: {'Content-Type': 'application/json'},
                         body: JSON.stringify({download_source: 'soulseek'})})""")

    # Soulseek has nothing for this one, so it comes from YouTube, and the page says so
    use_library(page)
    search(page, "vamos")
    card = ".track-card[data-track-id='ui-t8']"
    page.wait_for_selector(card)
    page.hover(card)
    page.click(f"{card} [data-download-track]")
    page.wait_for_selector(".toast:has-text('Pixies - Vamos: not on Soulseek, downloaded from YouTube')",
                           timeout=15000)
    assert page.is_visible(".status-item:has-text('from YouTube; Soulseek:')")
