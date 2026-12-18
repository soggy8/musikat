"""Files the user downloaded by hand (mainly from Droploud, after its gate in the
browser): staged, tagged and delivered like any other download. The last step is
downloads._deliver, so the copy into the Navidrome library, the scan and the
downloads list behave the same as for a download made by Musikat."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import uuid
from typing import Dict, Optional, Tuple
from urllib.parse import urlparse

import mutagen
from fastapi import HTTPException, UploadFile

import downloads
from services.clients import metadata_service
from utils.file_handler import get_download_path
from utils.job_store import upsert_job
from validation import resolve_navidrome_library_path_optional

MAX_UPLOAD_BYTES = 500 * 1024 * 1024
COVER_HOSTS = ("r2.dev", "droploud.com", "sndcdn.com")
COPY_CHUNK_BYTES = 1024 * 1024
ACCEPTED_EXTENSIONS = {".mp3", ".m4a", ".aac", ".flac", ".wav", ".aiff", ".ogg", ".opus"}
# WAV and AIFF tags are unreliable, so they become FLAC first
TO_FLAC = {".wav", ".aiff"}
# Raw AAC (ADTS) has no tag container; stream copy into M4A keeps the audio as it is
TO_M4A = {".aac"}
SOURCES = {"droploud", "upload"}
TEXT_FIELD_MAX_CHARS = 300
FILENAME_RE = re.compile(r"^(?P<artist>.+?) - (?P<title>.+)$")
SOURCE_NOTES = {"droploud": " (added from Droploud)", "upload": " (added from a file)"}


def accept_upload(file: UploadFile, meta_json: Optional[str], location: Optional[str],
                  navidrome_library: Optional[str]) -> Dict:
    """POST /api/upload: stage the file, then tag and deliver it in the background.
    Returns {job_id}; the job shows in the downloads list while it runs."""
    original_name = os.path.basename(file.filename or "")
    ext = os.path.splitext(original_name)[1].lower()
    if ext not in ACCEPTED_EXTENSIONS:
        shown = ext or "no extension"
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type ({shown}). Use mp3, m4a, aac, flac, wav, aiff, ogg or opus.",
        )
    meta = _parse_meta(meta_json)
    if (ext in TO_FLAC or ext in TO_M4A) and not shutil.which("ffmpeg"):
        raise HTTPException(status_code=400, detail=f"ffmpeg is needed to convert {ext} files, and it is not installed on the server.")

    if location not in ["local", "navidrome"]:
        location = "local"
    navidrome_path = resolve_navidrome_library_path_optional(navidrome_library) if location == "navidrome" else None

    job_id = "upload-" + uuid.uuid4().hex
    folder = downloads.job_temp_dir(job_id)
    incoming = os.path.join(folder, "incoming" + ext)
    try:
        _save_stream(file, incoming)
    except HTTPException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    except OSError as e:
        shutil.rmtree(folder, ignore_errors=True)
        raise HTTPException(status_code=400, detail=f"Could not save the upload: {e}") from e

    track_info = _track_info(job_id, meta, _read_file_tags(incoming), original_name)
    upsert_job(job_id, status="processing", message="File received, tagging next...", stage="tagging", progress=50)
    downloads.submit_download(_finish_upload, job_id, incoming, ext, track_info, location,
                              navidrome_path, meta["source"])
    return {"job_id": job_id}


def _parse_meta(raw: Optional[str]) -> Dict[str, str]:
    """The optional JSON from the browser: name, artist, album, genre, cover_url,
    source ('droploud' or 'upload') and source_url. Missing fields come back empty."""
    if raw is None or not raw.strip():
        data = {}
    else:
        try:
            data = json.loads(raw)
        except ValueError as e:
            raise HTTPException(status_code=400, detail="Upload details (meta) must be valid JSON") from e
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Upload details (meta) must be a JSON object")

    fields = {}
    for key in ("name", "artist", "album", "genre", "cover_url", "source", "source_url"):
        value = data.get(key)
        if value is None:
            fields[key] = ""
            continue
        if not isinstance(value, str):
            raise HTTPException(status_code=400, detail=f"Upload details: {key} must be text")
        text = value.strip()
        if len(text) > TEXT_FIELD_MAX_CHARS:
            raise HTTPException(status_code=400, detail=f"Upload details: {key} is too long")
        fields[key] = text

    fields["source"] = fields["source"] or "upload"
    if fields["source"] not in SOURCES:
        raise HTTPException(status_code=400, detail="Upload source must be 'droploud' or 'upload'")
    for key in ("cover_url", "source_url"):
        if fields[key] and not fields[key].lower().startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail=f"Upload details: {key} must start with http:// or https://")
    # The server fetches the cover, and Musikat has no login: only image hosts Droploud uses
    # (its R2 bucket, SoundCloud's CDN), so a browser cannot make the server call other addresses.
    if fields["cover_url"]:
        host = (urlparse(fields["cover_url"]).hostname or "").lower()
        if not (fields["cover_url"].lower().startswith("https://")
                and any(host == h or host.endswith("." + h) for h in COVER_HOSTS)):
            fields["cover_url"] = ""
    return fields


def _save_stream(file: UploadFile, path: str) -> None:
    """Copy the upload to the staging folder in chunks; never held whole in memory."""
    written = 0
    with open(path, "wb") as out:
        while True:
            chunk = file.file.read(COPY_CHUNK_BYTES)
            if not chunk:
                break
            written += len(chunk)
            if written > MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=400, detail="File is larger than 500 MB")
            out.write(chunk)
    if written == 0:
        raise HTTPException(status_code=400, detail="The file is empty")


def _read_file_tags(path: str) -> Dict[str, str]:
    """Title and artist from the file's own tags; empty when it has none or cannot be read."""
    try:
        audio = mutagen.File(path, easy=True)
    except Exception:
        return {}
    tags = getattr(audio, "tags", None)
    if not tags:
        return {}

    def first(key: str) -> str:
        try:
            values = tags.get(key) or []
        except Exception:
            return ""
        return str(values[0]).strip() if values else ""

    return {"title": first("title"), "artist": first("artist")}


def _from_filename(original_name: str) -> Tuple[str, str]:
    """'Artist - Title.ext' -> (artist, title); any other name is all title."""
    stem = os.path.splitext(original_name)[0].strip()
    match = FILENAME_RE.match(stem)
    if match:
        return match.group("artist").strip(), match.group("title").strip()
    return "", stem


def _track_info(job_id: str, meta: Dict[str, str], tags: Dict[str, str], original_name: str) -> Dict:
    """Track info in the shape the other sources use. Each field comes from the browser's
    details first, then the file's tags, then the file name."""
    name_artist, name_title = _from_filename(original_name)
    title = meta["name"] or tags.get("title") or name_title or "Unknown Title"
    artist = meta["artist"] or tags.get("artist") or name_artist or "Unknown Artist"
    artists = [a.strip() for a in artist.split(";") if a.strip()] or [artist]
    default_album = "Droploud" if meta["source"] == "droploud" else "Uploads"
    return {
        "id": job_id,
        "name": title,
        "artist": artist,
        # ";" separates artists; commas belong to names like "Earth, Wind & Fire"
        "artists": artists,
        "album": meta["album"] or default_album,
        "album_artist": artists[0],
        "track_number": 1,
        "genre": meta["genre"],
        "release_date": "",
        "album_art": meta["cover_url"] or None,
        "duration_ms": 0,
        "external_url": meta["source_url"],
        "comment": meta["source_url"],
        "preview_url": None,
    }


def _finish_upload(job_id: str, incoming: str, ext: str, track_info: Dict, location: str,
                   navidrome_path: Optional[str], source: str) -> None:
    """Background step: convert if needed, name the file, write tags, then deliver."""
    try:
        folder = downloads.job_temp_dir(job_id)
        if ext in TO_FLAC or ext in TO_M4A:
            out_ext = "flac" if ext in TO_FLAC else "m4a"
            upsert_job(job_id, status="processing", message=f"Converting to {out_ext.upper()}...",
                       stage="converting", progress=60)
            target = get_download_path(track_info, folder, out_ext)
            _ffmpeg(incoming, target, ["-c:a", "flac"] if out_ext == "flac" else ["-c:a", "copy"])
        else:
            target = get_download_path(track_info, folder, ext.lstrip("."))
            os.replace(incoming, target)

        upsert_job(job_id, status="processing", message="Applying metadata...", stage="tagging", progress=85)
        # Files from other people carry their own tags, which may name another release
        tagged = metadata_service.apply_metadata(target, track_info, replace=True)
        note = SOURCE_NOTES[source] + ("" if tagged else downloads.TAGS_FAILED_NOTE)
        downloads._deliver(job_id, target, track_info, location, navidrome_path, note=note, record=None)
    except Exception as e:
        downloads._fail(job_id, f"Upload failed: {e}")
    finally:
        if os.path.exists(incoming):
            os.remove(incoming)


def _ffmpeg(src: str, dst: str, codec_args: list) -> None:
    """Convert with ffmpeg; the arguments are a list, never a shell string."""
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", src, "-map", "0:a:0", "-map_metadata", "0",
         *codec_args, dst],
        capture_output=True, text=True, timeout=900, check=False,
    )
    if result.returncode != 0 or not os.path.exists(dst):
        detail = (result.stderr or "").strip().splitlines()
        raise RuntimeError(f"ffmpeg could not convert the file: {detail[-1] if detail else 'unknown error'}")
