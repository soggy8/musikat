"""
Periodically scan NAVIDROME_MUSIC_PATH and match files to catalog tracks via tags,
then record completed_track_downloads so the UI / duplicate checks stay in sync.
"""
from __future__ import annotations

import re
import threading
import unicodedata
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import config
from utils.job_store import get_synced_mtimes, mark_file_synced, record_completed_download

AUDIO_EXTENSIONS = frozenset(
    {".mp3", ".m4a", ".flac", ".opus", ".ogg", ".wav", ".aac", ".wma"}
)


def _norm(s: str) -> str:
    """Letters and digits only, in any script, without accents or case:
    "Beyoncé" -> "beyonce", "Тоше Проески" -> "тошепроески"."""
    if not s:
        return ""
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", "", s.casefold())


def _norm_title(s: str) -> str:
    """Title without version notes: "Song (Remastered 2011)" / "Song - Live" -> "song"."""
    s = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", s or "")
    s = re.split(r"\s[-\u2013\u2014]\s", s)[0]
    return _norm(s)


def _first_tag_value(audio: Any, keys: Tuple[str, ...]) -> Optional[str]:
    for k in keys:
        try:
            if k not in audio:
                continue
            v = audio[k]
        except (KeyError, ValueError):  # e.g. "©ART" is not a valid Vorbis (FLAC/Ogg) key
            continue
        if isinstance(v, list):
            for item in v:
                if item is None:
                    continue
                if hasattr(item, "text") and item.text:
                    return str(item.text[0]).strip()
                s = str(item).strip()
                if s:
                    return s
        elif hasattr(v, "text") and v.text:
            return str(v.text[0]).strip()
        else:
            s = str(v).strip()
            if s:
                return s
    return None


def read_artist_title(path: Path) -> Optional[Tuple[str, str]]:
    """Read (artist, title) from tags, with filename fallback."""
    try:
        from mutagen import File as MutagenFile

        audio = MutagenFile(str(path))
    except Exception:
        audio = None
    if audio is None:
        return _parse_filename_stem(path)

    artist = _first_tag_value(
        audio,
        (
            "TPE1",
            "TPE2",
            "TXXX:artist",
            "artist",
            "ARTIST",
            "Album Artist",
            "albumartist",
            "©ART",
        ),
    )
    title = _first_tag_value(
        audio,
        ("TIT2", "title", "TITLE", "TXXX:title", "©nam"),
    )

    tags = getattr(audio, "tags", None)
    if tags:
        if not artist and "TPE1" in tags:
            try:
                artist = str(tags["TPE1"].text[0]).strip()
            except Exception:
                pass
        if not title and "TIT2" in tags:
            try:
                title = str(tags["TIT2"].text[0]).strip()
            except Exception:
                pass

    if not artist or not title:
        parsed = _parse_filename_stem(path)
        if parsed:
            if not artist:
                artist = parsed[0]
            if not title:
                title = parsed[1]
    if artist and title:
        return (artist.strip(), title.strip())
    return None


def read_isrc(path: Path) -> Optional[str]:
    """ISRC tag (written by Musikat and most taggers), if any."""
    try:
        from mutagen import File as MutagenFile

        audio = MutagenFile(str(path))
    except Exception:
        return None
    if audio is None or not getattr(audio, "tags", None):
        return None
    value = _first_tag_value(audio.tags, ("TSRC", "ISRC", "isrc", "----:com.apple.iTunes:ISRC"))
    if isinstance(value, str) and value.startswith("b'"):
        value = value[2:-1]
    value = (value or "").strip().upper()
    return value if re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3}\d{7}", value) else None


def _parse_filename_stem(path: Path) -> Optional[Tuple[str, str]]:
    stem = path.stem
    if " - " in stem:
        a, t = stem.split(" - ", 1)
        a, t = a.strip(), t.strip()
        if a and t:
            return (a, t)
    return None


def iter_audio_files(root: Path):
    if not root.is_dir():
        return
    for p in root.rglob("*"):
        if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS:
            yield p


def _best_catalog_id(
    hits: List[Dict[str, Any]], artist: str, title: str
) -> Optional[str]:
    """Search hit that matches both title and artist, or None.

    A weak or missing match returns None: recording the wrong track as downloaded
    would hide it from the user as "already in your library".
    """
    na, nt = _norm(artist), _norm(title)
    if not na or not nt:
        return None
    best_id = None
    best_score = -1
    for h in hits or []:
        ha = _norm(h.get("artist") or "")
        ht = _norm(h.get("name") or "")
        if not ha or not ht:
            continue
        if nt == ht:
            t_score = 100
        elif _norm_title(title) and _norm_title(title) == _norm_title(h.get("name") or ""):
            t_score = 60  # same song, different version note
        else:
            continue
        if na == ha:
            a_score = 80
        elif na in ha or ha in na:
            a_score = 40
        else:
            continue
        if t_score + a_score > best_score and h.get("id"):
            best_score = t_score + a_score
            best_id = str(h["id"])
    return best_id


def _match(service: Any, path: Path, isrc: Optional[str], artist: str, title: str) -> Optional[str]:
    if isrc:
        hit = service.get_track_by_isrc(isrc)
        if hit and hit.get("id"):
            return str(hit["id"])
    hits = service.search_tracks(f"{artist} {title}", limit=15)
    return _best_catalog_id(hits, artist, title)


def run_navidrome_library_sync(deezer_service: Any, spotify_service: Any = None) -> None:
    files = []
    for music_root in config.NAVIDROME_MUSIC_PATHS_LIST:
        root = Path(music_root)
        if not root.is_dir():
            print(f"Navidrome library sync: skip (not a directory): {root}")
            continue
        files.extend(iter_audio_files(root))

    if not files:
        print("Navidrome library sync: no audio files found under configured library paths")
        return

    deezer_ok = 0
    spotify_ok = 0
    failed = 0
    skipped = 0
    synced = get_synced_mtimes()

    for path in files:
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            continue
        if synced.get(str(path)) == mtime_ns:
            skipped += 1
            continue
        meta = read_artist_title(path)
        if not meta:
            failed += 1
            mark_file_synced(str(path), mtime_ns)
            continue
        artist, title = meta
        isrc = read_isrc(path)
        complete = True
        for name, service in (("deezer", deezer_service), ("spotify", spotify_service)):
            if service is None:
                continue
            try:
                found = _match(service, path, isrc, artist, title)
                if found:
                    record_completed_download(found, name)
                    if name == "deezer":
                        deezer_ok += 1
                    else:
                        spotify_ok += 1
            except Exception as e:
                complete = False  # try this file again next run
                print(f"Navidrome sync {name} error ({path.name}): {e}")
        if complete:
            mark_file_synced(str(path), mtime_ns)

        time.sleep(float(config.NAVIDROME_SYNC_API_DELAY_SEC))

    print(
        f"Navidrome library sync: {len(files)} files ({skipped} unchanged since last run), "
        f"Deezer matches {deezer_ok}, Spotify matches {spotify_ok}, no tags/filename {failed}"
    )


def start_navidrome_library_sync_background(deezer_service: Any, spotify_service: Any) -> None:
    if not config.NAVIDROME_SYNC_ENABLED:
        print("Navidrome library sync: disabled (NAVIDROME_SYNC_ENABLED)")
        return

    interval_sec = max(3600, int(config.NAVIDROME_SYNC_INTERVAL_HOURS * 3600))
    initial_delay = int(config.NAVIDROME_SYNC_INITIAL_DELAY_SEC)

    def runner() -> None:
        time.sleep(initial_delay)
        while True:
            try:
                run_navidrome_library_sync(deezer_service, spotify_service)
            except Exception as e:
                print(f"Navidrome library sync run failed: {e}")
            time.sleep(interval_sec)

    t = threading.Thread(target=runner, daemon=True, name="navidrome-library-sync")
    t.start()
    print(
        f"Navidrome library sync: background thread started "
        f"(first run after {initial_delay}s, then every {interval_sec // 3600}h)"
    )
