from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from urllib.parse import quote, unquote, urlparse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel, Field, field_validator
from typing import List, Optional, Dict
import base64
import hashlib
import os
import re
import secrets
import sys
import shutil
from pathlib import Path
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

import requests

# Add parent directory to path for imports
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import config
from services.deezer import DeezerService
from services.spotify import SpotifyService
from utils.job_store import (
    init_jobs_db,
    reset_stale_inflight_jobs,
    upsert_job,
    get_job,
    get_batch_aggregate,
    prune_finished_jobs,
    record_completed_download,
    has_completed_download,
)

ALLOWED_METADATA_PROVIDERS = frozenset({"deezer", "spotify"})
# The format becomes a file extension and an ffmpeg codec, so only known values are allowed.
ALLOWED_FORMATS = ("m4a", "mp3", "opus", "ogg", "flac")
DEFAULT_FORMAT = config.OUTPUT_FORMAT.lower() if config.OUTPUT_FORMAT.lower() in ALLOWED_FORMATS else "m4a"


def resolve_format(raw: Optional[str]) -> str:
    fmt = (raw or DEFAULT_FORMAT).strip().lower()
    if fmt not in ALLOWED_FORMATS:
        raise HTTPException(status_code=400, detail=f"Unsupported format. Use one of: {', '.join(ALLOWED_FORMATS)}")
    return fmt


def resolve_quality(raw: Optional[str]) -> Optional[str]:
    """A bitrate in kbps (32-320), "lossless", "original", or None for the default."""
    if raw is None or str(raw).strip() == "":
        return None
    q = str(raw).strip().lower()
    if q in ("lossless", "original") or (q.isdigit() and 32 <= int(q) <= 320):
        return q
    raise HTTPException(status_code=400, detail="Unsupported quality. Use a bitrate from 32 to 320, or 'lossless'.")


_YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def require_youtube_url(url: str) -> str:
    """yt-dlp downloads from 1000+ sites; only let YouTube links (or bare video ids) through."""
    url = (url or "").strip()
    if _VIDEO_ID_RE.match(url):
        return url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or (parsed.hostname or "").lower() not in _YOUTUBE_HOSTS:
        raise HTTPException(status_code=400, detail="Only YouTube and YouTube Music links are supported.")
    return url


def _is_within(path: str, directory: str) -> bool:
    """True if path is directory or inside it (after resolving symlinks and '..')."""
    try:
        Path(os.path.realpath(path)).relative_to(os.path.realpath(directory))
        return True
    except ValueError:
        return False

# Extra download attempts after the first failure (each failure waits before retrying).
MAX_DOWNLOAD_RETRIES_CAP = 5


def _clamp_download_retries(n: Optional[int]) -> int:
    try:
        v = int(n) if n is not None else 0
    except (TypeError, ValueError):
        v = 0
    return max(0, min(v, MAX_DOWNLOAD_RETRIES_CAP))


def resolve_metadata_provider(raw: Optional[str]) -> str:
    p = (raw or config.DEFAULT_METADATA_PROVIDER or "deezer").lower().strip()
    if p not in ALLOWED_METADATA_PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid metadata provider. Use one of: {', '.join(sorted(ALLOWED_METADATA_PROVIDERS))}",
        )
    return p


def get_metadata_service(provider: str):
    if provider == "deezer":
        return deezer_service
    if provider == "spotify":
        if spotify_service is None:
            raise HTTPException(
                status_code=503,
                detail="Spotify is not configured. Set SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET in your environment.",
            )
        return spotify_service
    raise HTTPException(status_code=400, detail="Unknown metadata provider")


def resolve_navidrome_library_path_optional(raw: Optional[str]) -> str:
    """Return a configured Navidrome music root. Defaults to the first library."""
    if not raw or not str(raw).strip():
        return config.NAVIDROME_MUSIC_PATHS_LIST[0]
    norm = os.path.normpath(os.path.abspath(os.path.expanduser(str(raw).strip())))
    allowed_norms = {os.path.normpath(p) for p in config.NAVIDROME_MUSIC_PATHS_LIST}
    if norm not in allowed_norms:
        raise HTTPException(
            status_code=400,
            detail="Invalid Navidrome library path. Use a path from GET /api/navidrome/libraries.",
        )
    for p in config.NAVIDROME_MUSIC_PATHS_LIST:
        if os.path.normpath(p) == norm:
            return p
    return config.NAVIDROME_MUSIC_PATHS_LIST[0]


from services.youtube import YouTubeService
from services.metadata import MetadataService
from services.navidrome import NavidromeService
from utils.file_handler import get_download_path, sanitize_filename
from utils.navidrome_library_sync import start_navidrome_library_sync_background

app = FastAPI(title="Musikat API", version="1.1.0")

init_jobs_db()
_stale = reset_stale_inflight_jobs()
if _stale:
    print(f"Reset {_stale} stale download job(s) (queued/processing) after server start")
_pruned = prune_finished_jobs()
if _pruned:
    print(f"Removed {_pruned} finished download job(s) older than 30 days")


def _remove_stale_temp_files(max_age_sec: int = 86400) -> None:
    """Browser downloads nobody fetched (tab closed) and leftovers from crashed
    downloads would otherwise stay in DOWNLOAD_DIR/temp forever."""
    temp_dir = Path(config.DOWNLOAD_DIR) / "temp"
    if not temp_dir.is_dir():
        return
    cutoff = time.time() - max_age_sec
    for f in temp_dir.rglob("*"):
        try:
            if f.is_file() and f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError as e:
            print(f"Could not remove stale temp file {f}: {e}")
    for d in sorted((d for d in temp_dir.iterdir() if d.is_dir()), reverse=True):
        try:
            d.rmdir()  # only succeeds when empty
        except OSError:
            pass


_remove_stale_temp_files()

# CORS middleware (still useful for API endpoints)
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")

deezer_service = DeezerService()
try:
    spotify_service = SpotifyService()
except Exception as e:
    print(f"Spotify not available (optional): {e}")
    spotify_service = None

youtube_service = YouTubeService()
metadata_service = MetadataService()
navidrome_service = NavidromeService()

start_navidrome_library_sync_background(deezer_service, spotify_service)

# Downloads run here, not in FastAPI's request threadpool: a few long yt-dlp jobs
# must not starve the API, and YouTube throttles many parallel downloads.
download_executor = ThreadPoolExecutor(
    max_workers=config.MAX_CONCURRENT_DOWNLOADS, thread_name_prefix="download"
)


def _run_logged(fn, *args) -> None:
    try:
        fn(*args)
    except Exception:
        traceback.print_exc()


def _submit_download(fn, *args) -> None:
    """Queue a download job; jobs start in order as workers free up."""
    download_executor.submit(_run_logged, fn, *args)


def physical_track_file_exists(
    track_info: dict,
    location: str,
    output_format: str,
    navidrome_library_path: Optional[str] = None,
) -> bool:
    """True if the track is already in the chosen Navidrome library.

    Browser downloads ("local") end up on the user's computer, which the server
    cannot see, so they never count as existing.
    """
    if location != "navidrome":
        return False
    root = resolve_navidrome_library_path_optional(navidrome_library_path)
    return navidrome_service.track_file_exists(track_info, output_format, root)


def _remove_empty_dir(path: str) -> None:
    try:
        os.rmdir(path)
    except OSError:
        pass  # not empty or already gone


# Picking a free file name and writing it must be one step, or two parallel jobs
# for same-named tracks of one album could pick the same name.
_library_write_lock = threading.Lock()


def copy_into_library(src: str, track_info: dict, library_root: Optional[str]) -> Path:
    """Copy a finished download into <library>/<Album artist>/<Album>/ and remove
    the staged file. Copies to a hidden temp name first, so Navidrome never scans
    a half-written file and a failed copy leaves nothing behind."""
    ext = Path(src).suffix.lstrip(".")  # the real format yt-dlp produced
    with _library_write_lock:
        target = navidrome_service.get_target_path(track_info, ext, library_root)
        partial = target.with_name(f".{target.name}.part")
        try:
            shutil.copy2(src, partial)
            os.replace(partial, target)
        except BaseException:
            try:
                partial.unlink()
            except OSError:
                pass
            raise
    os.remove(src)
    _remove_empty_dir(os.path.dirname(src))
    return target


def job_temp_dir(job_id: str) -> str:
    """Staging folder for one job. Separate per job, so two tracks with the same
    artist and title downloading at once never write the same file."""
    path = os.path.join(config.DOWNLOAD_DIR, "temp", sanitize_filename(job_id, "job"))
    Path(path).mkdir(parents=True, exist_ok=True)
    return path


def get_duplicate_download_reason(
    track_id: str,
    provider: str,
    location: str,
    output_format: str,
    track_info: Optional[dict] = None,
    navidrome_library_path: Optional[str] = None,
) -> Optional[str]:
    """None if download is allowed; otherwise a short message for HTTP 409."""
    job = get_job(track_id)
    if job and job.get("status") in ("queued", "processing"):
        return "A download is already in progress for this track."

    if track_info is None:
        svc = deezer_service if provider == "deezer" else spotify_service
        if svc is None:
            return None
        track_info = svc.get_track_details(track_id)
    if not track_info:
        return None

    if physical_track_file_exists(track_info, location, output_format, navidrome_library_path):
        return "This track is already in your library."

    return None


# Request models
class SearchRequest(BaseModel):
    query: str = Field(..., max_length=300)
    limit: Optional[int] = Field(20, ge=1, le=100)
    provider: Optional[str] = None  # "deezer" | "spotify"

    @field_validator("query")
    @classmethod
    def _query_not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Enter something to search for")
        return v


class DownloadRequest(BaseModel):
    track_id: str
    location: Optional[str] = "local"  # 'local' or 'navidrome'
    video_id: Optional[str] = None  # YouTube video ID if user selected a specific candidate
    format: Optional[str] = None  # Audio format (mp3, m4a, opus, ogg, flac)
    quality: Optional[str] = None  # Audio quality/bitrate (e.g., "128", "192", "256", "320")
    provider: Optional[str] = None  # "deezer" | "spotify"
    max_retries: Optional[int] = 0  # Extra attempts if YouTube download fails (0–5)
    navidrome_library: Optional[str] = None  # Absolute path; must match server config (see GET /api/navidrome/libraries)


class AlbumDownloadRequest(BaseModel):
    album_id: str
    location: Optional[str] = "local"  # 'local' or 'navidrome'
    format: Optional[str] = None  # Audio format (mp3, m4a, opus, ogg, flac)
    quality: Optional[str] = None  # Audio quality/bitrate (e.g., "128", "192", "256", "320")
    provider: Optional[str] = None  # "deezer" | "spotify"
    max_retries: Optional[int] = 0  # Extra attempts per track if YouTube download fails (0–5)
    navidrome_library: Optional[str] = None


class ReverseLookupRequest(BaseModel):
    url: str
    provider: Optional[str] = None  # "deezer" | "spotify"


class ReverseDownloadRequest(BaseModel):
    youtube_url: str
    location: Optional[str] = "local"  # 'local' or 'navidrome'
    spotify_track_id: Optional[str] = None  # Catalog track id (Spotify or Deezer depending on provider)
    metadata: Optional[Dict] = None
    provider: Optional[str] = None  # "deezer" | "spotify"
    navidrome_library: Optional[str] = None


# Response models
class TrackResponse(BaseModel):
    id: str
    name: str
    artist: str
    artists: List[str]
    album: str
    duration_ms: int
    external_url: str
    preview_url: Optional[str]
    album_art: Optional[str]
    release_date: str


class DownloadStatusResponse(BaseModel):
    status: str
    message: str
    file_path: Optional[str] = None


def download_and_process(
    track_id: str,
    location: str = "local",
    video_id: str = None,
    output_format: str = None,
    audio_quality: str = None,
    metadata_provider: str = "deezer",
    max_retries: int = 0,
    navidrome_library_path: Optional[str] = None,
):
    """Background task to download and process a track.

    navidrome_library_path: resolved absolute root when location is navidrome (must be allowlisted).
    """
    output_format = output_format or DEFAULT_FORMAT
    audio_quality = audio_quality or config.AUDIO_QUALITY
    
    try:
        svc = deezer_service if metadata_provider == "deezer" else spotify_service
        if svc is None:
            upsert_job(
                track_id,
                status="error",
                message="Spotify is not configured",
                progress=0,
            )
            return

        upsert_job(
            track_id,
            status="processing",
            message="Fetching track info...",
            stage="fetching",
            progress=10,
        )

        track_info = svc.get_track_details(track_id)
        if not track_info:
            upsert_job(track_id,
                       status="error",
                       message="Could not fetch track information",
                       progress=0
                       )
            return

        if location == "navidrome" and physical_track_file_exists(
            track_info, location, output_format, navidrome_library_path
        ):
            upsert_job(track_id, status="completed", message="Already in your library", stage="completed",
                       progress=100)
            record_completed_download(track_id, metadata_provider)
            return

        upsert_job(track_id, status="processing", message="Preparing download location...", stage="preparing",
                   progress=15)

        # Download into a staging folder; Navidrome jobs are copied into the library
        # afterwards, browser jobs are served from there.
        download_path = get_download_path(track_info, job_temp_dir(track_id), output_format)
        print(f"Downloading track {track_id} ({location}): {download_path}")

        upsert_job(track_id,
                   status="processing",
                   message="Searching YouTube and downloading...",
                   stage="downloading",
                   progress=30)

        extra = _clamp_download_retries(max_retries)
        max_attempts = 1 + extra
        download_result = None
        last_err = "Unknown error"
        for attempt in range(max_attempts):
            if attempt > 0:
                delay_sec = min(8, 2 ** (attempt - 1))
                upsert_job(
                    track_id,
                    status="processing",
                    message=f"Download failed, retrying in {delay_sec}s (attempt {attempt + 1}/{max_attempts})...",
                    stage="downloading",
                    progress=30,
                )
                time.sleep(delay_sec)
                upsert_job(
                    track_id,
                    status="processing",
                    message="Searching YouTube and downloading...",
                    stage="downloading",
                    progress=30,
                )
            download_result = youtube_service.search_and_download(
                track_info['name'],
                track_info['artist'],
                download_path,
                track_info,
                video_id,
                output_format,
                audio_quality,
            )
            if download_result.get("success"):
                break
            last_err = download_result.get("error", "Unknown error")

        if not download_result or not download_result.get("success"):
            upsert_job(
                track_id,
                status="error",
                message=f"Download failed: {last_err}",
                progress=0,
            )
            return

        upsert_job(track_id,
                   status="processing",
                   message="Applying metadata...",
                   stage="tagging",
                   progress=85)

        # Apply metadata to downloaded file
        metadata_service.apply_metadata(download_result['file_path'], track_info)
        # Shown with the result so a likely wrong match can be checked
        match_note = (
            f" (uncertain match: \u201c{download_result.get('match_title')}\u201d)"
            if download_result.get("low_confidence") else ""
        )

        # Handle completion based on location
        if location == "navidrome":
            # Copy to Navidrome music directory with proper structure (Artist/Album/)
            upsert_job(track_id,
                       status="processing",
                       message="Copying to Navidrome library...",
                       stage="copying",
                       progress=90)

            try:
                target_path = copy_into_library(download_result['file_path'], track_info, navidrome_library_path)

                # Trigger Navidrome scan
                navidrome_result = navidrome_service.finalize_track(str(target_path))

                if navidrome_result.get('success'):
                    upsert_job(track_id,
                               status="completed",
                               message="Track successfully added to Navidrome library" + match_note,
                               file_path=str(target_path),
                               stage="completed",
                               progress=100
                               )
                    record_completed_download(track_id, metadata_provider)

                else:
                    upsert_job(track_id,
                               status="completed",
                               message=f"Track added to library, but the Navidrome scan failed: {navidrome_result.get('error', '')}" + match_note,
                               file_path=str(target_path),
                               stage="completed",
                               progress=100
                               )
                    record_completed_download(track_id, metadata_provider)

            except Exception as e:
                upsert_job(track_id,
                           status="error",
                           message=f"Failed to copy to Navidrome: {str(e)}",
                           progress=0
                           )
        else:
            # For local downloads, provide download URL for browser to handle
            # The file is ready, browser will download it to user's Downloads folder
            filename = os.path.basename(download_result['file_path'])
            # URL encode the filename to handle special characters (use query parameter)
            encoded_filename = quote(filename, safe='')
            download_url = f"api/download/file/{track_id}?filename={encoded_filename}"
            upsert_job(track_id,
                       status="completed",
                       message="Track ready for download" + match_note,
                       file_path=download_result['file_path'],
                       download_url=download_url,  # URL to trigger browser download
                       stage="completed",
                       progress=100
                       )

    except Exception as e:
        upsert_job(track_id,
                   status="error",
                   message=f"Error: {str(e)}",
                   progress=0
                   )


AUTH_EXEMPT_PATHS = {"/api/health"}


def _credentials_ok(header: str) -> bool:
    """Check an Authorization header against AUTH_USERNAME / AUTH_PASSWORD."""
    scheme, _, value = header.partition(" ")
    scheme = scheme.lower()
    password = config.AUTH_PASSWORD.encode()
    if scheme == "bearer":
        return secrets.compare_digest(value.strip().encode(), password)
    if scheme != "basic":
        return False
    try:
        user, _, pw = base64.b64decode(value.strip()).decode("utf-8").partition(":")
    except Exception:
        return False
    user_ok = secrets.compare_digest(user.encode(), config.AUTH_USERNAME.encode())
    pw_ok = secrets.compare_digest(pw.encode(), password)
    return user_ok and pw_ok


@app.middleware("http")
async def require_login(request: Request, call_next):
    """Optional HTTP Basic auth: on when AUTH_PASSWORD is set."""
    if (
        config.AUTH_PASSWORD
        and request.method != "OPTIONS"  # CORS preflight never carries credentials
        and request.url.path not in AUTH_EXEMPT_PATHS
        and not _credentials_ok(request.headers.get("authorization", ""))
    ):
        return Response(
            "Login required",
            status_code=401,
            headers={"WWW-Authenticate": 'Basic realm="Musikat", charset="UTF-8"'},
        )
    return await call_next(request)


@app.middleware("http")
async def add_root_path(request: Request, call_next):
    root_path = request.headers.get("X-Forwarded-Prefix", "")
    request.scope["root_path"] = root_path
    return await call_next(request)


@app.get("/", response_class=HTMLResponse)
async def root(request: Request):
    """Serve the frontend index.html"""
    return templates.TemplateResponse(request, "index.html")


@app.get("/api/metadata/providers")
async def metadata_providers():
    """Available metadata sources and server default."""
    return {
        "default": config.DEFAULT_METADATA_PROVIDER,
        "providers": [
            {"id": "deezer", "label": "Deezer", "configured": True},
            {
                "id": "spotify",
                "label": "Spotify",
                "configured": spotify_service is not None,
            },
        ],
    }


@app.post("/api/search", response_model=List[TrackResponse])
def search_tracks(request: SearchRequest):
    """Search for tracks using the selected catalog provider."""
    provider = resolve_metadata_provider(request.provider)
    svc = get_metadata_service(provider)
    try:
        return svc.search_tracks(request.query, request.limit or 20)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")


@app.post("/api/reverse/youtube")
def reverse_lookup_youtube(request: ReverseLookupRequest):
    """Given a YouTube URL, extract title and search the selected catalog."""
    provider = resolve_metadata_provider(request.provider)
    svc = get_metadata_service(provider)
    try:
        yt_info = youtube_service.extract_video_info(require_youtube_url(request.url))
        if not yt_info.get('success'):
            raise HTTPException(status_code=400,
                                detail=f"Failed to read YouTube URL: {yt_info.get('error', 'Unknown error')}")

        title = (yt_info.get('title') or '').strip()
        if not title:
            raise HTTPException(status_code=400, detail="YouTube title was empty")

        candidates = svc.search_tracks(title, limit=5)

        return {
            "youtube": yt_info,
            "query": title,
            "spotify_candidates": candidates,
            "provider": provider,
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Reverse lookup failed: {str(e)}")


@app.post("/api/search/tracks/top")
def search_tracks_top(request: SearchRequest):
    """Search tracks with a small default limit (pick-lists)."""
    provider = resolve_metadata_provider(request.provider)
    svc = get_metadata_service(provider)
    try:
        limit = request.limit or 5
        limit = max(1, min(int(limit), 10))
        return svc.search_tracks(request.query, limit=limit)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}")


@app.post("/api/search/albums")
def search_albums(request: SearchRequest):
    """Search for albums."""
    provider = resolve_metadata_provider(request.provider)
    svc = get_metadata_service(provider)
    try:
        return svc.search_albums(request.query, request.limit or 20)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Album search failed: {str(e)}")


@app.get("/api/album/{album_id}")
def get_album(album_id: str, provider: Optional[str] = Query(None)):
    """Get album details including all tracks"""
    p = resolve_metadata_provider(provider)
    svc = get_metadata_service(p)
    try:
        album = svc.get_album_details(album_id)
        if not album:
            raise HTTPException(status_code=404, detail="Album not found")
        return album
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching album: {str(e)}")


@app.get("/api/track/{track_id}", response_model=TrackResponse)
def get_track(track_id: str, provider: Optional[str] = Query(None)):
    """Get details for a specific track"""
    p = resolve_metadata_provider(provider)
    svc = get_metadata_service(p)
    try:
        track = svc.get_track_details(track_id)
        if not track:
            raise HTTPException(status_code=404, detail="Track not found")
        return track
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching track: {str(e)}")


@app.post("/api/download")
def download_track(request: DownloadRequest):
    """Start downloading a track"""
    if request.location not in ["local", "navidrome"]:
        request.location = "local"

    provider = resolve_metadata_provider(request.provider)
    get_metadata_service(provider)

    output_format = resolve_format(request.format)
    quality = resolve_quality(request.quality)
    if request.video_id and not _VIDEO_ID_RE.match(request.video_id):
        raise HTTPException(status_code=400, detail="Invalid YouTube video id")
    navidrome_path: Optional[str] = None
    if request.location == "navidrome":
        navidrome_path = resolve_navidrome_library_path_optional(request.navidrome_library)

    dup = get_duplicate_download_reason(
        request.track_id,
        provider,
        request.location,
        output_format,
        navidrome_library_path=navidrome_path,
    )
    if dup:
        raise HTTPException(status_code=409, detail=dup)

    location_msg = "local downloads folder" if request.location == "local" else "Navidrome server"
    upsert_job(
        request.track_id,
        status="queued",
        message=f"Download queued for {location_msg}",
        progress=0,
        stage="queued",
        payload={"provider": provider, "record_track_id": request.track_id},
    )
    _submit_download(
        download_and_process,
        request.track_id,
        request.location,
        request.video_id,
        output_format,
        quality,
        provider,
        _clamp_download_retries(request.max_retries),
        navidrome_path,
    )

    return {
        "status": "queued",
        "message": f"Download started to {location_msg}",
        "track_id": request.track_id,
    }


def reverse_download_and_process(
    job_id: str,
    youtube_url: str,
    location: str,
    track_id: Optional[str],
    metadata: Optional[Dict],
    metadata_provider: str = "deezer",
    navidrome_library_path: Optional[str] = None,
):
    """Background task: download a specific YouTube URL and tag using catalog or manual metadata."""
    try:
        upsert_job(job_id, status="processing", message="Extracting YouTube info...", stage="fetching", progress=10)

        yt_info = youtube_service.extract_video_info(youtube_url)
        if not yt_info.get('success'):
            upsert_job(job_id, status="error",
                       message=f"Failed to read YouTube URL: {yt_info.get('error', 'Unknown error')}", progress=0)
            return

        video_id = yt_info.get('video_id')
        if not video_id:
            upsert_job(job_id, status="error", message="Could not determine YouTube video id", progress=0)
            return

        track_info: Optional[Dict] = None
        if track_id:
            svc = deezer_service if metadata_provider == "deezer" else spotify_service
            if svc is None:
                upsert_job(job_id, status="error", message="Spotify is not configured", progress=0)
                return
            upsert_job(job_id, status="processing", message="Fetching track info...", stage="fetching",
                       progress=20)
            track_info = svc.get_track_details(track_id)
            if not track_info:
                upsert_job(job_id, status="error", message="Could not fetch track information", progress=0)
                return
        else:
            # Validate manual metadata (name + artist required)
            md = metadata or {}
            name = (md.get('name') or md.get('title') or '').strip()
            artist = (md.get('artist') or '').strip()
            if not name or not artist:
                upsert_job(job_id, status="error", message="Manual metadata requires 'name' (song title) and 'artist'",
                           progress=0)
                return

            # Default album/album_artist to "YouTube" if not provided
            album_artist = (md.get('album_artist') or '').strip() or "YouTube"
            album = (md.get('album') or md.get('album_name') or '').strip() or "YouTube"

            # If user didn't provide album art, use YouTube thumbnail
            album_art = md.get('album_art') or yt_info.get('thumbnail') or None

            track_info = {
                'id': job_id,
                'name': name,
                'artist': artist,
                'artists': [a.strip() for a in re.split(r"[;,]", artist) if a.strip()],
                'album_artist': album_artist,
                'album': album,
                'track_number': int(md['track_number']) if str(md.get('track_number') or '').isdigit() else 1,
                'release_date': (md.get('release_date') or '').strip(),
                'album_art': album_art,
                'duration_ms': 0,
                'external_url': yt_info.get('webpage_url') or youtube_url,
                'preview_url': None,
            }

        upsert_job(job_id, status="processing", message="Preparing download location...", stage="preparing",
                   progress=20)

        # Determine download path
        download_path = get_download_path(track_info, job_temp_dir(job_id), DEFAULT_FORMAT)

        upsert_job(job_id, status="processing", message="Downloading from YouTube...", stage="downloading", progress=40)
        download_result = youtube_service.download_by_video_id(video_id, download_path, DEFAULT_FORMAT)
        if not download_result.get('success'):
            upsert_job(job_id, status="error",
                       message=f"Download failed: {download_result.get('error', 'Unknown error')}", progress=0)
            return

        upsert_job(job_id, status="processing", message="Applying metadata...", stage="tagging", progress=80)
        metadata_service.apply_metadata(download_result['file_path'], track_info)

        # Handle completion based on location
        if location == "navidrome":
            upsert_job(job_id, status="processing", message="Copying to Navidrome library...", stage="copying",
                       progress=90)
            try:
                target_path = copy_into_library(download_result['file_path'], track_info, navidrome_library_path)

                navidrome_result = navidrome_service.finalize_track(str(target_path))
                upsert_job(job_id,
                           status="completed",
                           message="Track successfully added to Navidrome library" if navidrome_result.get(
                               'success') else f"Track added to library, but the Navidrome scan failed: {navidrome_result.get('error', '')}",
                           file_path=str(target_path),
                           stage="completed",
                           progress=100,
                           )
                if track_id:
                    record_completed_download(track_id, metadata_provider)
            except Exception as e:
                upsert_job(job_id, status="error", message=f"Failed to copy to Navidrome: {str(e)}", progress=0)
        else:
            filename = os.path.basename(download_result['file_path'])
            encoded_filename = quote(filename, safe='')
            download_url = f"api/download/file/{job_id}?filename={encoded_filename}"
            upsert_job(job_id,
                       status="completed",
                       message="Track ready for download",
                       file_path=download_result['file_path'],
                       download_url=download_url,
                       stage="completed",
                       progress=100,
                       )

    except Exception as e:
        upsert_job(job_id, status="error", message=f"Error: {str(e)}", progress=0)


@app.post("/api/reverse/download")
def reverse_download(request: ReverseDownloadRequest):
    """Finalize reverse flow: download YouTube URL and tag with chosen track or manual metadata."""
    require_youtube_url(request.youtube_url)
    provider = resolve_metadata_provider(request.provider)
    get_metadata_service(provider)  # validate Spotify configured if needed

    location = request.location if request.location in ["local", "navidrome"] else "local"
    location_msg = "local downloads folder" if location == "local" else "Navidrome server"

    navidrome_path: Optional[str] = None
    if location == "navidrome":
        navidrome_path = resolve_navidrome_library_path_optional(request.navidrome_library)

    if request.spotify_track_id:
        dup = get_duplicate_download_reason(
            request.spotify_track_id,
            provider,
            location,
            DEFAULT_FORMAT,
            navidrome_library_path=navidrome_path,
        )
        if dup:
            raise HTTPException(status_code=409, detail=dup)

    # Stable across restarts (Python's hash() is randomized per process)
    key = "|".join((request.youtube_url.strip(), request.spotify_track_id or "", location, provider))
    job_id = "yt-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
    existing = get_job(job_id)
    if existing and existing.get("status") in ("queued", "processing"):
        raise HTTPException(status_code=409, detail="This download is already in progress.")

    upsert_job(
        job_id,
        status="queued",
        message=f"Reverse download queued for {location_msg}",
        progress=0,
        stage="queued",
        payload={"provider": provider, "record_track_id": request.spotify_track_id},
    )

    _submit_download(
        reverse_download_and_process,
        job_id,
        request.youtube_url,
        location,
        request.spotify_track_id,
        request.metadata,
        provider,
        navidrome_path,
    )

    return {
        "status": "queued",
        "message": f"Reverse download started to {location_msg}",
        "job_id": job_id,
    }


@app.get("/api/download/status/{track_id}")
def get_download_status(track_id: str):
    job = get_job(track_id)
    if not job:
        raise HTTPException(status_code=404, detail="Download not found")
    # Keep response shape compatible with old dict
    return {
        "status": job.get("status"),
        "message": job.get("message"),
        "stage": job.get("stage"),
        "progress": job.get("progress"),
        "file_path": job.get("file_path"),
        "download_url": job.get("download_url"),
        "error": job.get("error"),
    }


class PlaylistDownloadRequest(BaseModel):
    playlist_id: str
    provider: Optional[str] = None  # "deezer" | "spotify"
    location: Optional[str] = "local"  # 'local' or 'navidrome'
    format: Optional[str] = None
    quality: Optional[str] = None
    max_retries: Optional[int] = 0
    navidrome_library: Optional[str] = None


class LinkResolveRequest(BaseModel):
    url: str


def _queue_track_batch(
    batch_id: str,
    title: str,
    artist: str,
    tracks: List[Dict],
    provider: str,
    location: Optional[str],
    output_format: Optional[str],
    quality: Optional[str],
    max_retries: Optional[int],
    navidrome_library: Optional[str],
    kind: str = "album",
    album_artist: Optional[str] = None,
) -> Dict:
    """Queue every track of an album or playlist that is not downloaded yet.

    batch_id groups the track jobs (album_id column) so their progress can be summed.
    """
    location = location if location in ["local", "navidrome"] else "local"
    location_msg = "local downloads folder" if location == "local" else "Navidrome server"
    output_format = resolve_format(output_format)
    quality = resolve_quality(quality)
    navidrome_path: Optional[str] = None
    if location == "navidrome":
        navidrome_path = resolve_navidrome_library_path_optional(navidrome_library)

    to_queue = []
    seen = set()
    for track in tracks:
        if track["id"] in seen:  # playlists can list the same song twice
            continue
        seen.add(track["id"])
        # Use the listing's data instead of one catalog request per track (a 200-track
        # playlist would take minutes and hit Deezer's rate limit). The worker checks
        # again with full details, e.g. the album artist of a playlist track.
        listed = {**track, "album_artist": album_artist} if album_artist else track
        if (
            get_duplicate_download_reason(
                track["id"],
                provider,
                location,
                output_format,
                track_info=listed,
                navidrome_library_path=navidrome_path,
            )
            is None
        ):
            to_queue.append(track)

    if not to_queue:
        raise HTTPException(
            status_code=400,
            detail=f"All tracks in this {kind} are already downloaded or still downloading.",
        )

    upsert_job(
        f"{kind}:{batch_id}",
        status="queued",
        message=f"{kind.capitalize()} '{title}' queued",
        stage="queued",
        progress=0,
        album_id=batch_id,
        payload={
            "album_id": batch_id,
            "album_name": title,
            "artist": artist,
            "track_ids": [t["id"] for t in to_queue],
            "total_tracks": len(to_queue),
        },
    )

    for track in to_queue:
        upsert_job(
            track["id"],
            status="queued",
            message=f"Queued ({kind.capitalize()}: {title})",
            progress=0,
            stage="queued",
            album_id=batch_id,
            payload={"provider": provider, "record_track_id": track["id"]},
        )
        _submit_download(
            download_and_process,
            track["id"],
            location,
            None,
            output_format,
            quality,
            provider,
            _clamp_download_retries(max_retries),
            navidrome_path,
        )

    skipped = len(seen) - len(to_queue)
    return {
        "status": "queued",
        "message": f"Queued {len(to_queue)} track(s) from '{title}' to {location_msg}"
        + (f" ({skipped} skipped — already in library)" if skipped else ""),
        "total_tracks": len(to_queue),
        "skipped_tracks": skipped,
        "queued_track_ids": [t["id"] for t in to_queue],
    }


@app.post("/api/download/album")
def download_album(request: AlbumDownloadRequest):
    """Start downloading all tracks from an album"""
    provider = resolve_metadata_provider(request.provider)
    svc = get_metadata_service(provider)
    album = svc.get_album_details(request.album_id)
    if not album:
        raise HTTPException(status_code=404, detail="Album not found")

    result = _queue_track_batch(
        request.album_id, album["name"], album["artist"], album["tracks"],
        provider, request.location, request.format, request.quality, request.max_retries,
        request.navidrome_library, album_artist=(album.get("artists") or [album["artist"]])[0],
    )
    return {**result, "album_id": request.album_id}


def _get_playlist_or_404(provider: str, playlist_id: str) -> Dict:
    svc = get_metadata_service(provider)
    playlist = svc.get_playlist_details(playlist_id)
    if not playlist:
        detail = "Playlist not found."
        if provider == "spotify":
            detail += (
                " Spotify only lets apps read public playlists made by users; its own"
                " editorial and personalised playlists (e.g. Today's Top Hits, Discover Weekly)"
                " and private playlists can't be imported."
            )
        raise HTTPException(status_code=404, detail=detail)
    if not playlist["tracks"]:
        raise HTTPException(status_code=400, detail="This playlist has no downloadable tracks.")
    return playlist


@app.get("/api/playlist/{playlist_id}")
def get_playlist(playlist_id: str, provider: Optional[str] = Query(None)):
    provider = resolve_metadata_provider(provider)
    return {**_get_playlist_or_404(provider, playlist_id), "provider": provider, "type": "playlist"}


@app.post("/api/download/playlist")
def download_playlist(request: PlaylistDownloadRequest):
    """Download every track of a Deezer or Spotify playlist into the usual Artist/Album layout."""
    provider = resolve_metadata_provider(request.provider)
    playlist = _get_playlist_or_404(provider, request.playlist_id)
    result = _queue_track_batch(
        f"{provider}-{request.playlist_id}", playlist["name"], playlist["artist"], playlist["tracks"],
        provider, request.location, request.format, request.quality,
        request.max_retries, request.navidrome_library, kind="playlist",
    )
    return {**result, "playlist_id": request.playlist_id}


# Hosts whose short links redirect to a full catalog URL. Only these are followed.
_SHORT_LINK_HOSTS = {"link.deezer.com", "deezer.page.link", "spotify.link", "spotify.app.link"}


def parse_catalog_url(url: str) -> Optional[Dict[str, str]]:
    """Deezer/Spotify album or playlist link -> {provider, type, id}; None if not one."""
    url = (url or "").strip()
    m = re.match(r"^spotify:(album|playlist):([A-Za-z0-9]+)$", url)
    if m:
        return {"provider": "spotify", "type": m.group(1), "id": m.group(2)}
    m = re.match(
        r"^https?://open\.spotify\.com/(?:intl-[a-z-]+/)?(?:user/[^/]+/)?(album|playlist)/([A-Za-z0-9]+)",
        url,
    )
    if m:
        return {"provider": "spotify", "type": m.group(1), "id": m.group(2)}
    m = re.match(r"^https?://(?:www\.)?deezer\.com/(?:[a-z]{2}(?:-[a-z]{2})?/)?(album|playlist)/(\d+)", url)
    if m:
        return {"provider": "deezer", "type": m.group(1), "id": m.group(2)}
    return None


def _expand_short_link(url: str) -> str:
    m = re.match(r"^https?://([^/]+)/", url.strip() + "/")
    if not m or m.group(1).lower() not in _SHORT_LINK_HOSTS:
        return url
    try:
        r = requests.get(url.strip(), allow_redirects=True, timeout=10, stream=True)
        r.close()
        return r.url
    except Exception as e:
        print(f"Could not expand short link {url}: {e}")
        return url


@app.post("/api/link/resolve")
def resolve_link(request: LinkResolveRequest):
    """Album or playlist details for a pasted Deezer or Spotify link."""
    parsed = parse_catalog_url(request.url) or parse_catalog_url(_expand_short_link(request.url))
    if not parsed:
        raise HTTPException(
            status_code=400,
            detail="Not a Deezer or Spotify album or playlist link.",
        )
    provider = resolve_metadata_provider(parsed["provider"])
    if parsed["type"] == "playlist":
        data = _get_playlist_or_404(provider, parsed["id"])
    else:
        data = get_metadata_service(provider).get_album_details(parsed["id"])
        if not data:
            raise HTTPException(status_code=404, detail="Album not found")
    return {**data, "provider": provider, "type": parsed["type"]}


@app.get("/api/download/album/status/{album_id}")
def get_album_download_status(album_id: str):
    """Progress of an album or playlist download (album_id is the batch id it was queued under)."""
    meta_job = get_job(f"album:{album_id}") or get_job(f"playlist:{album_id}")
    if not meta_job:
        raise HTTPException(status_code=404, detail="Album download not found")

    payload = meta_job.get("payload") or {}
    track_ids = payload.get("track_ids") or []
    agg = get_batch_aggregate(track_ids)
    return {
        "status": agg["status"],
        "album_name": payload.get("album_name"),
        "artist": payload.get("artist"),
        "total_tracks": agg["total_tracks"],
        "completed_tracks": agg["completed_tracks"],
        "failed_tracks": agg["failed_tracks"],
        "current_track": agg["current_track"],
        "track_ids": track_ids,
    }


@app.get("/api/youtube/candidates/{track_id}")
def get_youtube_candidates(track_id: str, provider: Optional[str] = Query(None)):
    """Get YouTube candidates for a track to let user choose if confidence is low"""
    p = resolve_metadata_provider(provider)
    svc = get_metadata_service(p)
    try:
        track_info = svc.get_track_details(track_id)
        if not track_info:
            raise HTTPException(status_code=404, detail="Track not found")

        result = youtube_service.search_candidates(
            track_info['name'],
            track_info['artist'],
            track_info
        )

        return {
            "track": {
                "id": track_id,
                "name": track_info['name'],
                "artist": track_info['artist'],
                "album": track_info.get('album', '')
            },
            **result
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error searching YouTube: {str(e)}")


@app.get("/api/download/file/{track_id}")
def download_file(track_id: str, filename: str = Query(...)):
    """Download a file (for local browser downloads) and delete temp file afterward"""

    job = get_job(track_id)
    if not job:
        raise HTTPException(status_code=404, detail="Download not found")

    if job.get("status") != "completed":
        raise HTTPException(status_code=400, detail="File not ready for download")

    file_path = job.get("file_path")
    temp_dir = os.path.join(config.DOWNLOAD_DIR, "temp")
    # Only staged browser downloads are served (and deleted afterwards). A Navidrome
    # job's file_path points into the music library and must never be touched here.
    if not file_path or not job.get("download_url") or not _is_within(file_path, temp_dir):
        raise HTTPException(status_code=404, detail="File not found")
    if not os.path.isfile(file_path):
        raise HTTPException(status_code=404, detail="File not found")

    decoded_filename = unquote(filename)
    if os.path.basename(file_path) != decoded_filename:
        raise HTTPException(status_code=400, detail="Invalid filename")

    # Return file for browser to download (saves to user's Downloads folder)
    # Use RFC 5987 encoding for non-ASCII filenames in Content-Disposition header
    # This handles special characters like ć, č, š, etc.
    ascii_filename = decoded_filename.encode('ascii', 'ignore').decode('ascii') or 'download.mp3'
    encoded_filename = quote(decoded_filename)

    ext = Path(file_path).suffix.lower()
    media_type = {
        ".flac": "audio/flac",
        ".mp3": "audio/mpeg",
        ".m4a": "audio/mp4",
        ".opus": "audio/opus",
        ".ogg": "audio/ogg",
        ".webm": "audio/webm",
    }.get(ext, "application/octet-stream")

    response = FileResponse(
        file_path,
        media_type=media_type,
        filename=ascii_filename,  # Fallback ASCII filename
        headers={
            "Content-Disposition": f"attachment; filename=\"{ascii_filename}\"; filename*=UTF-8''{encoded_filename}"
        }
    )

    # Delete the staged file once the browser has had time to fetch it. A timer
    # thread, so waiting does not hold one of the request workers.
    schedule_temp_cleanup(file_path)

    return response


def schedule_temp_cleanup(file_path: str) -> None:
    """Delete a served temp file after TEMP_FILE_CLEANUP_DELAY_SEC, so duplicate
    requests (extra tabs, extensions, browser retries) still find it."""

    def remove() -> None:
        try:
            os.remove(file_path)
            print(f"Cleaned up temp file: {file_path}")
        except FileNotFoundError:
            pass
        except OSError as e:
            print(f"Error cleaning up temp file {file_path}: {e}")
        _remove_empty_dir(os.path.dirname(file_path))

    timer = threading.Timer(max(2, config.TEMP_FILE_CLEANUP_DELAY_SEC), remove)
    timer.daemon = True
    timer.start()


@app.get("/api/navidrome/libraries")
async def list_navidrome_libraries():
    """Configured Navidrome music folder roots (from NAVIDROME_MUSIC_PATHS / labels)."""
    return {"libraries": config.navidrome_libraries_public()}


@app.get("/api/track/{track_id}/exists")
def check_track_exists(
    track_id: str,
    provider: Optional[str] = Query(None),
    location: str = Query("local"),
    navidrome_library: Optional[str] = Query(None),
    format: Optional[str] = Query(None),
):
    """Check if a track is already present (see below).

    - location=local: only files on this server (downloads/temp or downloads root).
      Does not use completed_track_downloads. Local browser saves go to the client PC.
    - location=navidrome: on-disk file under the chosen library (navidrome_library path),
      or any configured library if navidrome_library is omitted; also completion DB / temp.
    """
    p = resolve_metadata_provider(provider)
    svc = get_metadata_service(p)
    try:
        if location not in ("local", "navidrome"):
            location = "local"

        track_info = svc.get_track_details(track_id)
        if not track_info:
            return {"exists": False, "file_path": None}

        ext = resolve_format(format)
        if location == "local":
            # Browser downloads are saved on the user's computer; the server can't see them
            return {"exists": False, "file_path": None}

        if navidrome_library:
            roots = [resolve_navidrome_library_path_optional(navidrome_library)]
        else:
            if has_completed_download(track_id, p):
                return {"exists": True, "file_path": None}
            roots = config.NAVIDROME_MUSIC_PATHS_LIST
        exists = any(navidrome_service.track_file_exists(track_info, ext, root) for root in roots)
        return {"exists": exists, "file_path": None}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error checking track: {str(e)}")


@app.get("/api/formats")
async def get_available_formats():
    """Get available audio formats and quality options"""
    return {
        "formats": [
            {"value": "m4a", "label": "M4A/AAC", "description": "Original YouTube audio, no re-encoding (recommended)"},
            {"value": "mp3", "label": "MP3", "description": "Re-encoded, plays everywhere"},
            {"value": "opus", "label": "Opus", "description": "Re-encoded, efficient compression"},
            {"value": "ogg", "label": "OGG Vorbis", "description": "Re-encoded, open format"},
            {"value": "flac", "label": "FLAC", "description": "Much bigger files, no better than the lossy source"}
        ],
        "qualities": [
            {"value": "96", "label": "96 kbps", "description": "Small files"},
            {"value": "128", "label": "128 kbps", "description": "Standard"},
            {"value": "192", "label": "192 kbps", "description": "Good (default)"},
            {"value": "256", "label": "256 kbps", "description": "High"},
            {"value": "320", "label": "320 kbps", "description": "Maximum"},
            {"value": "lossless", "label": "Lossless", "description": "FLAC only"}
        ],
        "default_format": DEFAULT_FORMAT,
        "default_quality": config.AUDIO_QUALITY
    }

@app.get("/api/health")
async def health_check():
    """Health check endpoint"""
    return {
        "status": "healthy",
        "default_metadata_provider": config.DEFAULT_METADATA_PROVIDER,
        "spotify_configured": spotify_service is not None,
        "navidrome_path": config.NAVIDROME_MUSIC_PATH,
        "navidrome_libraries": config.navidrome_libraries_public(),
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=config.API_HOST, port=config.API_PORT)

