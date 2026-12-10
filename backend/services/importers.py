"""Song lists from elsewhere: CSV and M3U files, ListenBrainz and Last.fm.

Each reader returns songs as {"title", "artist", "album", "duration_ms"}; they are
then matched to the Deezer or Spotify catalog (match_tracks) so they can be
downloaded like a playlist.
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
from pathlib import PurePosixPath, PureWindowsPath
from typing import Callable, Dict, List, Optional

import requests

import config
from services.errors import CatalogUnavailable, NotFound

MAX_TRACKS = 1000
LISTENBRAINZ_API = "https://api.listenbrainz.org/1"
LASTFM_API = "https://ws.audioscrobbler.com/2.0/"
USER_AGENT = "Musikat (https://github.com/soggy8/musikat)"


class ImportFailed(ValueError):
    """The list can't be read; the message is shown to the user."""


def _song(title: str, artist: str, album: str = "", duration_ms: Optional[int] = None) -> Optional[Dict]:
    title, artist = (title or "").strip(), (artist or "").strip()
    if not title:
        return None
    return {"title": title, "artist": artist, "album": (album or "").strip(), "duration_ms": duration_ms}


def _cap(songs: List[Optional[Dict]]) -> List[Dict]:
    return [s for s in songs if s][:MAX_TRACKS]


def _duration_ms(raw: str) -> Optional[int]:
    """"215000" (ms), "215" (s), "3:35" or "1:03:35"."""
    raw = (raw or "").strip()
    if not raw:
        return None
    if ":" in raw:
        try:
            seconds = 0
            for part in raw.split(":"):
                seconds = seconds * 60 + float(part)
            return int(seconds * 1000)
        except ValueError:
            return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return int(value if value > 10_000 else value * 1000) or None


# ============ CSV ============

# Column names used by Exportify, TuneMyMusic, Soundiiz, Spotify/Apple exports and spreadsheets
_COLUMNS = {
    "title": ("track name", "track", "title", "song", "song name", "name", "track title"),
    "artist": ("artist name(s)", "artist names", "artist name", "artists", "artist", "album artist"),
    "album": ("album name", "album", "release", "album title"),
    "duration": ("duration (ms)", "duration_ms", "duration", "length", "time"),
}


def _column(header: List[str], kind: str) -> Optional[int]:
    names = [h.strip().lower().lstrip("﻿") for h in header]
    for wanted in _COLUMNS[kind]:
        if wanted in names:
            return names.index(wanted)
    return None


def parse_csv(text: str) -> List[Dict]:
    text = text.lstrip("﻿")
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise ImportFailed("The file is empty.") from None
    try:
        dialect = csv.Sniffer().sniff("\n".join(lines[:20]), delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = list(csv.reader(io.StringIO("\n".join(lines)), dialect))
    header = rows[0]
    title_col, artist_col = _column(header, "title"), _column(header, "artist")
    if title_col is None:
        # No header: "Artist, Title" rows, or one "Artist - Title" per line
        return _cap([_from_plain_row(r) for r in rows])
    album_col, duration_col = _column(header, "album"), _column(header, "duration")

    def cell(row: List[str], col: Optional[int]) -> str:
        return row[col] if col is not None and col < len(row) else ""

    songs = []
    for row in rows[1:]:
        artist = cell(row, artist_col)
        # Exportify separates several artists with commas or semicolons; the first is enough
        artist = re.split(r"\s*[;]\s*", artist)[0] if ";" in artist else artist
        songs.append(_song(cell(row, title_col), artist, cell(row, album_col), _duration_ms(cell(row, duration_col))))
    return _cap(songs)


def _from_plain_row(row: List[str]) -> Optional[Dict]:
    cells = [c.strip() for c in row if c.strip()]
    if len(cells) >= 2:
        return _song(cells[1], cells[0])
    if cells:
        return _split_artist_title(cells[0])
    return None


def _split_artist_title(text: str) -> Optional[Dict]:
    """"Artist - Title" (also with an en dash); a lone title keeps no artist."""
    text = re.sub(r"^\d{1,3}[\s._-]+", "", text.strip())  # leading track number
    parts = re.split(r"\s+[-–—]\s+", text, maxsplit=1)
    if len(parts) == 2:
        return _song(parts[1], parts[0])
    return _song(text, "")


# ============ M3U ============

_EXTINF = re.compile(r"^#EXTINF:\s*(-?\d+(?:\.\d+)?)?[^,]*,(.*)$", re.IGNORECASE)
_AUDIO_EXT = re.compile(r"\.(mp3|m4a|flac|ogg|opus|wav|aac|wma|alac|aiff?)$", re.IGNORECASE)


def parse_m3u(text: str) -> List[Dict]:
    songs: List[Optional[Dict]] = []
    pending: Optional[Dict] = None
    for raw in text.lstrip("﻿").splitlines():
        line = raw.strip()
        if not line:
            continue
        m = _EXTINF.match(line)
        if m:
            seconds = float(m.group(1)) if m.group(1) else 0
            pending = _split_artist_title(m.group(2)) or None
            if pending and seconds > 0:
                pending["duration_ms"] = int(seconds * 1000)
            continue
        if line.startswith("#"):
            continue
        # A path or URL: the #EXTINF line before it names the song, else the path does
        songs.append(pending or _from_path(line))
        pending = None
    songs = _cap(songs)
    if not songs:
        raise ImportFailed("No songs found in this playlist file.") from None
    return songs


def _from_path(line: str) -> Optional[Dict]:
    path = PureWindowsPath(line) if "\\" in line else PurePosixPath(line)
    stem = _AUDIO_EXT.sub("", path.name)
    song = _split_artist_title(stem)
    if song and not song["artist"]:
        # Music/Artist/Album/01 Title.flac
        parents = [p for p in path.parts[:-1] if p not in ("/", "\\")]
        if len(parents) >= 2:
            song["artist"], song["album"] = parents[-2], parents[-1]
        elif parents:
            song["artist"] = parents[-1]
    return song


# ============ ListenBrainz ============

_MBID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


def _get_json(url: str, params: Optional[dict] = None, service: str = "ListenBrainz") -> dict:
    try:
        r = requests.get(url, params=params or {}, timeout=20, headers={"User-Agent": USER_AGENT})
    except requests.RequestException as e:
        raise CatalogUnavailable(f"{service} is not reachable ({type(e).__name__})") from e
    if r.status_code == 404:
        raise NotFound(url)
    try:
        data = r.json()
    except ValueError as e:
        raise CatalogUnavailable(f"{service} sent an unexpected response (HTTP {r.status_code})") from e
    if r.status_code != 200 or (isinstance(data, dict) and data.get("error")):
        message = data.get("message") or data.get("error") if isinstance(data, dict) else None
        if r.status_code == 200 or r.status_code == 400:
            raise ImportFailed(f"{service}: {message or 'request refused'}") from None
        raise CatalogUnavailable(f"{service} answered HTTP {r.status_code}")
    return data


def listenbrainz_playlist(link: str) -> Dict:
    m = _MBID.search(link or "")
    if not m:
        raise ImportFailed("Not a ListenBrainz playlist link (https://listenbrainz.org/playlist/…).") from None
    try:
        data = _get_json(f"{LISTENBRAINZ_API}/playlist/{m.group(0)}")["playlist"]
    except NotFound:
        raise ImportFailed("ListenBrainz has no public playlist with this link.") from None
    songs = [
        _song(t.get("title", ""), t.get("creator", ""), t.get("album", ""), t.get("duration"))
        for t in data.get("track") or []
    ]
    return {"name": data.get("title") or "ListenBrainz playlist", "songs": _cap(songs)}


def _listenbrainz_user(user: str) -> str:
    user = (user or "").strip().strip("/").split("/")[-1]
    if not re.fullmatch(r"[\w.\-]{1,64}", user):
        raise ImportFailed("Enter a ListenBrainz user name.") from None
    return user


LISTENBRAINZ_SERIES = ("Weekly Jams", "Weekly Exploration", "Daily Jams")


def listenbrainz_series(user: str, series: str) -> Dict:
    """The newest playlist of a series ListenBrainz makes for a user ("Weekly Jams"…)."""
    user = _listenbrainz_user(user)
    if series not in LISTENBRAINZ_SERIES:
        raise ImportFailed(f"Choose one of: {', '.join(LISTENBRAINZ_SERIES)}.")
    try:
        data = _get_json(f"{LISTENBRAINZ_API}/user/{user}/playlists/createdfor", {"count": 50})
    except NotFound:
        raise ImportFailed(f"No ListenBrainz user named {user}.") from None
    for item in data.get("playlists") or []:
        p = item.get("playlist") or {}
        if (p.get("title") or "").startswith(f"{series} for"):
            listing = listenbrainz_playlist(p.get("identifier") or "")
            return {**listing, "name": f"{user}'s {series} (ListenBrainz)"}
    raise ImportFailed(f"ListenBrainz has no {series} playlist for {user} yet.")


def listenbrainz_loved(user: str) -> Dict:
    user = _listenbrainz_user(user)
    songs: List[Optional[Dict]] = []
    offset = 0
    while len(songs) < MAX_TRACKS:
        try:
            data = _get_json(f"{LISTENBRAINZ_API}/feedback/user/{user}/get-feedback",
                             {"score": 1, "count": 100, "offset": offset, "metadata": "true"})
        except NotFound:
            raise ImportFailed(f"No ListenBrainz user named {user}.") from None
        batch = data.get("feedback") or []
        for item in batch:
            md = item.get("track_metadata") or {}
            songs.append(_song(md.get("track_name", ""), md.get("artist_name", ""), md.get("release_name", "")))
        if len(batch) < 100:
            break
        offset += 100
    return {"name": f"{user}'s loved songs (ListenBrainz)", "songs": _cap(songs)}


def listenbrainz_top(user: str, count: int = 100) -> Dict:
    user = _listenbrainz_user(user)
    try:
        data = _get_json(f"{LISTENBRAINZ_API}/stats/user/{user}/recordings",
                         {"count": max(1, min(count, 1000)), "range": "all_time"})
    except NotFound:
        raise ImportFailed(f"No ListenBrainz user named {user}, or no statistics yet.") from None
    recordings = ((data or {}).get("payload") or {}).get("recordings") or []
    songs = [_song(r.get("track_name", ""), r.get("artist_name", ""), r.get("release_name", "")) for r in recordings]
    return {"name": f"{user}'s top songs (ListenBrainz)", "songs": _cap(songs)}


# ============ Last.fm ============

def _lastfm_pages(method: str, user: str, key: str, limit: int) -> List[dict]:
    if not config.LASTFM_API_KEY:
        raise ImportFailed("Last.fm import needs LASTFM_API_KEY on the server (free at last.fm/api).") from None
    user = (user or "").strip().strip("/").split("/")[-1]
    if not re.fullmatch(r"[\w.\-]{1,64}", user):
        raise ImportFailed("Enter a Last.fm user name.") from None
    items: List[dict] = []
    page = 1
    while len(items) < limit:
        data = _get_json(LASTFM_API, {
            "method": method, "user": user, "api_key": config.LASTFM_API_KEY, "format": "json",
            "limit": 200, "page": page, **({"period": "overall"} if method == "user.gettoptracks" else {}),
        }, service="Last.fm")
        block = data.get(key) or {}
        tracks = block.get("track") or []
        if isinstance(tracks, dict):  # a single track is not wrapped in a list
            tracks = [tracks]
        items.extend(tracks)
        pages = int((block.get("@attr") or {}).get("totalPages") or 1)
        if page >= pages or not tracks:
            break
        page += 1
    return items[:limit]


def _lastfm_artist(track: dict) -> str:
    artist = track.get("artist") or ""
    if isinstance(artist, dict):  # {"name": ...} for loved tracks, {"#text": ...} elsewhere
        return artist.get("name") or artist.get("#text") or ""
    return str(artist)


def lastfm_loved(user: str) -> Dict:
    tracks = _lastfm_pages("user.getlovedtracks", user, "lovedtracks", MAX_TRACKS)
    return {"name": f"{user}'s loved songs (Last.fm)",
            "songs": _cap([_song(t.get("name", ""), _lastfm_artist(t)) for t in tracks])}


def lastfm_top(user: str, count: int = 100) -> Dict:
    tracks = _lastfm_pages("user.gettoptracks", user, "toptracks", max(1, min(count, MAX_TRACKS)))
    return {"name": f"{user}'s top songs (Last.fm)",
            "songs": _cap([_song(t.get("name", ""), _lastfm_artist(t), "",
                                 _duration_ms(str(t.get("duration") or ""))) for t in tracks])}


# ============ Matching to the catalog ============

# Labels that name the usual release of a song, not a different recording
_NOISE = re.compile(
    r"\s*[\(\[](?:feat\.?|ft\.?|featuring|explicit|clean|original mix|single|(?:album|single|lp) version"
    r"|(?:\d{4} )?remaster(?:ed)?)\b[^\)\]]*[\)\]]"
    r"|\s+-\s+(?:\d{4} )?remaster(?:ed)?.*$|\s+-\s+(?:album|single|lp) version$|\s+-\s+original mix$",
    re.IGNORECASE,
)
_ARTIST_EXTRA = re.compile(r"\s+(?:feat\.?|ft\.?|featuring|with|x|&|and|vs\.?)\s+.*$|\s*[,;/].*$", re.IGNORECASE)


def _key(text: str) -> str:
    text = "".join(c for c in unicodedata.normalize("NFKD", _NOISE.sub("", text or "")) if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", "", text.casefold())


def _words(text: str) -> set:
    text = "".join(c for c in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(c))
    return set(re.findall(r"\w+", re.sub(r"['’`]", "", text).casefold()))


def best_match(song: Dict, results: List[Dict]) -> Optional[Dict]:
    """The catalog track that is this song: same title (ignoring "feat."/remaster
    labels) and an artist in common; closest length and the same album win ties."""
    want_title = _key(song["title"])
    want_artist = _words(song.get("artist", ""))
    best, best_score = None, -1.0
    for r in results:
        if _key(r.get("name", "")) != want_title:
            continue
        artists = _words(" ".join(r.get("artists") or [r.get("artist", "")]))
        if want_artist and not (want_artist & artists):
            continue
        score = 1.0
        if song.get("album") and _key(song["album"]) == _key(r.get("album", "")):
            score += 0.5
        if song.get("duration_ms") and r.get("duration_ms"):
            score -= min(abs(song["duration_ms"] - r["duration_ms"]) / 60_000, 0.9)
        if score > best_score:
            best, best_score = r, score
    return best


def match_tracks(songs: List[Dict], search: Callable[[str, int], List[Dict]],
                 progress: Optional[Callable[[int], None]] = None) -> List[Dict]:
    """[{"song": ..., "track": catalog track or None}] in list order."""
    out = []
    for i, song in enumerate(songs):
        track = None
        query = f"{song['artist']} {song['title']}".strip()
        try:
            track = best_match(song, search(query, 10))
            main_artist = _ARTIST_EXTRA.sub("", song.get("artist") or "")
            if track is None and main_artist and main_artist != song["artist"]:
                # "Above & Beyond feat. Zoë Johnston": the catalog may list only the main artist
                track = best_match(song, search(f"{main_artist} {song['title']}", 10))
            if track is None and song.get("artist"):
                # A catalog title with extra words; search the title alone
                track = best_match(song, search(song["title"], 10))
        except CatalogUnavailable:
            raise
        except Exception as e:  # one odd title must not stop the import
            print(f"Import: search failed for {query!r}: {e}")
        out.append({"song": song, "track": track})
        if progress:
            progress(i + 1)
    return out
