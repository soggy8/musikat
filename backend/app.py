"""Musikat web server: the HTTP API and the page. The download work itself is in downloads.py."""

import base64
import hashlib
import os
import re
import secrets
import sys
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import quote, unquote

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

# Imports below are relative to this folder, wherever the server is started from
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import config  # noqa: E402
from downloads import (  # noqa: E402
    download_and_process,
    get_duplicate_download_reason,
    queue_track_batch,
    remove_stale_temp_files,
    reverse_download_and_process,
    schedule_temp_cleanup,
    submit_download,
)
from models import (  # noqa: E402
    AlbumDownloadRequest,
    DownloadRequest,
    LinkResolveRequest,
    PlaylistDownloadRequest,
    ReverseDownloadRequest,
    ReverseLookupRequest,
    SearchRequest,
    TrackResponse,
)
from services.errors import CatalogUnavailable  # noqa: E402
from services.clients import (  # noqa: E402
    deezer_service,
    metadata_service_for,
    navidrome_service,
    spotify_service,
    youtube_service,
)
from utils.job_store import (  # noqa: E402
    get_batch_aggregate,
    get_job,
    has_completed_download,
    init_jobs_db,
    prune_finished_jobs,
    reset_stale_inflight_jobs,
    upsert_job,
)
from utils.navidrome_library_sync import start_navidrome_library_sync_background  # noqa: E402
from validation import (  # noqa: E402
    DEFAULT_FORMAT,
    VIDEO_ID_RE,
    clamp_download_retries,
    expand_short_link,
    is_within,
    parse_catalog_url,
    require_youtube_url,
    resolve_format,
    resolve_metadata_provider,
    resolve_navidrome_library_path_optional,
    resolve_quality,
)

def get_metadata_service(provider: str):
    """The catalog service for a validated provider; 503 when Spotify is not configured."""
    svc = metadata_service_for(provider)
    if svc is None:
        raise HTTPException(
            status_code=503,
            detail="Spotify is not configured. Set SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET in your environment.",
        )
    return svc


app = FastAPI(title="Musikat API", version="1.2.0")

init_jobs_db()
_stale = reset_stale_inflight_jobs()
if _stale:
    print(f"Reset {_stale} stale download job(s) (queued/processing) after server start")
_pruned = prune_finished_jobs()
if _pruned:
    print(f"Removed {_pruned} finished download job(s) older than 30 days")


remove_stale_temp_files()

# CORS middleware (still useful for API endpoints)
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory=config.BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=config.BASE_DIR / "templates")


start_navidrome_library_sync_background(deezer_service, spotify_service)


@app.exception_handler(CatalogUnavailable)
async def catalog_unavailable(request: Request, exc: CatalogUnavailable):
    """Deezer/Spotify refused or is down: say so, instead of "not found"."""
    return JSONResponse(status_code=502, content={"detail": str(exc)})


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
    except CatalogUnavailable:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}") from e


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
    except CatalogUnavailable:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Reverse lookup failed: {str(e)}") from e


@app.post("/api/search/tracks/top")
def search_tracks_top(request: SearchRequest):
    """Search tracks with a small default limit (pick-lists)."""
    provider = resolve_metadata_provider(request.provider)
    svc = get_metadata_service(provider)
    try:
        limit = request.limit or 5
        limit = max(1, min(int(limit), 10))
        return svc.search_tracks(request.query, limit=limit)
    except CatalogUnavailable:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Search failed: {str(e)}") from e


@app.post("/api/search/albums")
def search_albums(request: SearchRequest):
    """Search for albums."""
    provider = resolve_metadata_provider(request.provider)
    svc = get_metadata_service(provider)
    try:
        return svc.search_albums(request.query, request.limit or 20)
    except CatalogUnavailable:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Album search failed: {str(e)}") from e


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
    except CatalogUnavailable:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching album: {str(e)}") from e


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
    except CatalogUnavailable:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error fetching track: {str(e)}") from e


@app.post("/api/download")
def download_track(request: DownloadRequest):
    """Start downloading a track"""
    if request.location not in ["local", "navidrome"]:
        request.location = "local"

    provider = resolve_metadata_provider(request.provider)
    get_metadata_service(provider)

    output_format = resolve_format(request.format)
    quality = resolve_quality(request.quality)
    if request.video_id and not VIDEO_ID_RE.match(request.video_id):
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
    submit_download(
        download_and_process,
        request.track_id,
        request.location,
        request.video_id,
        output_format,
        quality,
        provider,
        clamp_download_retries(request.max_retries),
        navidrome_path,
    )

    return {
        "status": "queued",
        "message": f"Download started to {location_msg}",
        "track_id": request.track_id,
    }


@app.post("/api/reverse/download")
def reverse_download(request: ReverseDownloadRequest):
    """Finalize reverse flow: download YouTube URL and tag with chosen track or manual metadata."""
    require_youtube_url(request.youtube_url)
    if not request.spotify_track_id:
        md = request.metadata or {}
        if not str(md.get("name") or md.get("title") or "").strip() or not str(md.get("artist") or "").strip():
            raise HTTPException(status_code=400, detail="Pick a catalog track, or enter at least an artist and a song title.")
        date = str(md.get("release_date") or "").strip()
        if date and not re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", date):
            raise HTTPException(status_code=400, detail="Release date must look like 2020, 2020-05 or 2020-05-17.")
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
    job_id = "yt-" + hashlib.sha1(key.encode("utf-8"), usedforsecurity=False).hexdigest()[:12]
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

    submit_download(
        reverse_download_and_process,
        job_id,
        request.youtube_url,
        location,
        request.spotify_track_id,
        request.metadata,
        provider,
        navidrome_path,
        request.skip_if_exists or False,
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


@app.post("/api/download/album")
def download_album(request: AlbumDownloadRequest):
    """Start downloading all tracks from an album"""
    provider = resolve_metadata_provider(request.provider)
    svc = get_metadata_service(provider)
    album = svc.get_album_details(request.album_id)
    if not album:
        raise HTTPException(status_code=404, detail="Album not found")

    result = queue_track_batch(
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
    result = queue_track_batch(
        f"{provider}-{request.playlist_id}", playlist["name"], playlist["artist"], playlist["tracks"],
        provider, request.location, request.format, request.quality,
        request.max_retries, request.navidrome_library, kind="playlist",
    )
    return {**result, "playlist_id": request.playlist_id}


@app.post("/api/link/resolve")
def resolve_link(request: LinkResolveRequest):
    """Album or playlist details for a pasted Deezer or Spotify link."""
    parsed = parse_catalog_url(request.url) or parse_catalog_url(expand_short_link(request.url))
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
    except CatalogUnavailable:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error searching YouTube: {str(e)}") from e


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
    if not file_path or not job.get("download_url") or not is_within(file_path, temp_dir):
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
    except CatalogUnavailable:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error checking track: {str(e)}") from e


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
async def health_check(request: Request):
    """Health check. Open without login (for Docker and uptime checks), so the
    details (library paths) are only shown when no login is set up or to a logged-in caller."""
    if config.AUTH_PASSWORD and not _credentials_ok(request.headers.get("authorization", "")):
        return {"status": "healthy"}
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

