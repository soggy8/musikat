"""Replace lossy files in the library with FLAC from Soulseek ("Upgrade to FLAC").

For each chosen file, the song is looked up on Soulseek by its own tags, and a
FLAC is taken only when its title, artist and length match. The old file's tags
and cover are copied onto it (so Navidrome files it the same way), it is put
next to the old file with a .flac extension, and the old file is removed.
"""

from __future__ import annotations

import base64
import hashlib
import os
import shutil
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import mutagen
from mutagen.flac import FLAC, Picture

import config
import playlist_files
from services.clients import navidrome_service
from services.soulseek import DURATION_TOLERANCE_SEC
from utils import library_index
from utils.job_store import upsert_job

# Tags carried over from the old file (mutagen "easy" names, the same as Vorbis comments)
COPIED_TAGS = (
    "title", "artist", "artists", "album", "albumartist", "date", "originaldate", "genre", "composer",
    "isrc", "copyright", "discsubtitle", "musicbrainz_trackid", "musicbrainz_albumid",
    "musicbrainz_artistid", "musicbrainz_albumartistid", "musicbrainz_releasegroupid",
)


def job_id_for(path: str) -> str:
    return "upgrade:" + hashlib.sha1(os.path.realpath(path).encode("utf-8", "surrogateescape")).hexdigest()[:16]


def _first(tags, key: str) -> str:
    try:
        value = tags.get(key)
    except (KeyError, ValueError):
        return ""
    if not value:
        return ""
    return str(value[0] if isinstance(value, list) else value).strip()


def read_song(path: str) -> Dict:
    """Catalog-style track info from a file's own tags."""
    audio = mutagen.File(path, easy=True)
    if audio is None:
        raise ValueError("not an audio file mutagen can read")
    tags = audio.tags or {}
    artist = _first(tags, "artist")
    album_artist = _first(tags, "albumartist") or artist
    return {
        "name": _first(tags, "title"),
        "artist": artist,
        "artists": [artist] if artist else [],
        "album": _first(tags, "album"),
        "album_artist": album_artist,
        "duration_ms": int((audio.info.length or 0) * 1000),
    }


def _number_pair(value: str) -> Tuple[str, str]:
    """"3/12" -> ("3", "12")."""
    number, _, total = (value or "").partition("/")
    return number.strip(), total.strip()


def _cover(path: str) -> Optional[Tuple[bytes, str]]:
    """(image bytes, mime type) of the embedded front cover, if any."""
    audio = mutagen.File(path)
    if audio is None or audio.tags is None:
        return None
    tags = audio.tags
    if hasattr(tags, "getall"):  # ID3
        frames = tags.getall("APIC")
        front = [f for f in frames if getattr(f, "type", None) == 3] or frames
        if front:
            return front[0].data, front[0].mime or "image/jpeg"
    if "covr" in tags:  # MP4
        cover = tags["covr"][0]
        mime = "image/png" if getattr(cover, "imageformat", None) == 14 else "image/jpeg"
        return bytes(cover), mime
    if isinstance(audio, FLAC) and audio.pictures:
        return audio.pictures[0].data, audio.pictures[0].mime
    for raw in tags.get("metadata_block_picture", []) if hasattr(tags, "get") else []:  # Ogg/Opus
        try:
            pic = Picture(base64.b64decode(raw))
            return pic.data, pic.mime
        except Exception:
            continue
    return None


def _lyrics(path: str) -> str:
    audio = mutagen.File(path)
    if audio is None or audio.tags is None:
        return ""
    tags = audio.tags
    if hasattr(tags, "getall"):
        frames = tags.getall("USLT")
        return str(frames[0].text) if frames else ""
    for key in ("\xa9lyr", "lyrics", "unsyncedlyrics"):
        if key in tags:
            value = tags[key]
            return str(value[0] if isinstance(value, list) else value)
    return ""


def copy_tags(src: str, dest_flac: str) -> None:
    """Replace the FLAC's tags (the uploader's) with the old file's tags and cover."""
    old = mutagen.File(src, easy=True)
    old_tags = (old.tags if old is not None else None) or {}
    flac = FLAC(dest_flac)
    flac.delete()
    flac.clear_pictures()
    for key in COPIED_TAGS:
        try:
            values = old_tags.get(key)
        except (KeyError, ValueError):
            values = None
        if values:
            flac[key] = [str(v) for v in (values if isinstance(values, list) else [values])]
    for key, total_key in (("tracknumber", "tracktotal"), ("discnumber", "disctotal")):
        number, total = _number_pair(_first(old_tags, key))
        if number:
            flac[key] = number
        if total:
            flac[total_key] = total
    lyrics = _lyrics(src)
    if lyrics:
        flac["lyrics"] = lyrics
    cover = _cover(src)
    if cover:
        pic = Picture()
        pic.type, pic.data, pic.mime = 3, cover[0], cover[1]
        flac.add_picture(pic)
    flac.save()


def _within(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([os.path.realpath(path), os.path.realpath(root)]) == os.path.realpath(root)
    except ValueError:
        return False


def resolve_paths(root: str, relative_paths: List[str]) -> List[str]:
    """Absolute paths of lossy files inside root; anything else is dropped."""
    out = []
    for rel in relative_paths:
        full = os.path.normpath(os.path.join(root, rel))
        if (_within(full, root) and os.path.isfile(full)
                and Path(full).suffix.lower() in library_index.LOSSY_EXTENSIONS):
            out.append(full)
    return out


def upgrade_file(job_id: str, path: str, soulseek) -> None:
    """Worker for one file (runs in the download queue)."""
    staged: Optional[str] = None

    def fail(message: str) -> None:
        if staged and os.path.exists(staged):
            os.remove(staged)
        upsert_job(job_id, status="error", message=message, error=message, stage=None, progress=0)

    try:
        upsert_job(job_id, status="processing", message="Reading tags...", stage="fetching", progress=5)
        song = read_song(path)
        if not song["name"] or not song["artist"]:
            return fail("The file has no title or artist tag to search with")

        def progress(pct: int, message: str) -> None:
            upsert_job(job_id, status="processing", message=message, stage="downloading",
                       progress=10 + max(0, min(pct, 100)) * 7 // 10)

        temp_dir = Path(config.DOWNLOAD_DIR) / "temp"
        temp_dir.mkdir(parents=True, exist_ok=True)
        result = soulseek.search_and_download(song, str(temp_dir / job_id.replace(":", "-")), progress,
                                              formats=["flac"])
        if not result.get("success"):
            return fail(f"Soulseek: {result.get('error')}")
        staged = result["file_path"]

        new_len = FLAC(staged).info.length
        if song["duration_ms"] and abs(new_len - song["duration_ms"] / 1000) > DURATION_TOLERANCE_SEC:
            return fail(f"The FLAC found is {new_len:.0f} s long, the file is {song['duration_ms'] / 1000:.0f} s")

        upsert_job(job_id, status="processing", message="Copying tags...", stage="tagging", progress=85)
        copy_tags(path, staged)

        target = str(Path(path).with_suffix(".flac"))
        if os.path.exists(target):
            return fail("A FLAC with this name is already next to the file")
        partial = os.path.join(os.path.dirname(target), f".{os.path.basename(target)}.part")
        shutil.copy2(staged, partial)
        os.replace(partial, target)
        os.remove(path)
        os.remove(staged)
        staged = None

        library_index.remove_file(path)
        library_index.upsert_file(target)
        playlist_files.refresh_soon()  # playlists pointing at the old file now get the FLAC
        navidrome_service.finalize_track(target)
        upsert_job(job_id, status="completed", stage="completed", progress=100, file_path=target,
                   message=f"Upgraded to FLAC (from {result.get('username') or 'Soulseek'})")
    except Exception as e:
        print(f"Upgrade of {path} failed: {e}")
        fail(f"Upgrade failed: {e}")
