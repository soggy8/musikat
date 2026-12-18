"""Musikat web server: the HTTP API and the page. The download work itself is in downloads.py."""

import base64
import hashlib
import os
import posixpath
import re
import secrets
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import quote, unquote

import requests
from fastapi import Depends, File, FastAPI, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

# Imports below are relative to this folder, wherever the server is started from
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import accounts  # noqa: E402
import config  # noqa: E402
import uploads  # noqa: E402
from downloads import (  # noqa: E402
    download_and_process,
    get_duplicate_download_reason,
    plan_track_batch,
    queue_track_batch,
    skip_summary,
    track_in_library,
    remove_stale_temp_files,
    reverse_download_and_process,
    schedule_temp_cleanup,
    submit_download,
)
from models import (  # noqa: E402
    AuthRequest,
    AlbumDownloadRequest,
    ArtistDownloadRequest,
    ImportDownloadRequest,
    ImportRequest,
    SubscriptionRequest,
    UpgradeRequest,
    DownloadRequest,
    LinkResolveRequest,
    PlaylistDownloadRequest,
    ReverseDownloadRequest,
    ReverseLookupRequest,
    SearchRequest,
    TrackResponse,
    SettingsRequest,
    TracksExistsRequest,
    WantedRetryRequest,
)
from services import clients, importers  # noqa: E402
from services.errors import CatalogUnavailable  # noqa: E402
from services.clients import (  # noqa: E402
    deezer_service,
    metadata_service_for,
    spotify_service,
    youtube_service,
)
from utils.job_store import (  # noqa: E402
    get_batch_aggregate,
    get_job,
    init_jobs_db,
    prune_finished_jobs,
    reset_stale_inflight_jobs,
    upsert_job,
)
import playlist_files  # noqa: E402
import subscriptions  # noqa: E402
import wanted  # noqa: E402
import preferences  # noqa: E402
import upgrade  # noqa: E402
from utils import import_store, library_index  # noqa: E402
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
    resolve_pick,
    resolve_quality,
    resolve_source,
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


app = FastAPI(title="Musikat API", version="1.6.0")

init_jobs_db()
accounts.init_accounts_db()
accounts.seed_admin()
import_store.init_import_db()
subscriptions.init_subscriptions_db()
playlist_files.init_playlist_files_db()
wanted.init_wanted_db()
preferences.init_preferences_db()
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
library_index.init_library_index_db()
library_index.start_library_index_background()
subscriptions.start_background(get_metadata_service)
playlist_files.start_background()


@app.exception_handler(CatalogUnavailable)
async def catalog_unavailable(request: Request, exc: CatalogUnavailable):
    """Deezer/Spotify refused or is down: say so, instead of "not found"."""
    return JSONResponse(status_code=502, content={"detail": str(exc)})


AUTH_EXEMPT_PATHS = {"/api/health", "/manifest.webmanifest"}
# Browsers fetch the manifest and its icons without the login, so they must be public
AUTH_EXEMPT_PREFIXES = ("/static/icons/",)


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
        and not posixpath.normpath(request.url.path).startswith(AUTH_EXEMPT_PREFIXES)
        and not _credentials_ok(request.headers.get("authorization", ""))
    ):
        return Response(
            "Login required",
            status_code=401,
            headers={"WWW-Authenticate": 'Basic realm="Musikat", charset="UTF-8"'},
        )
    # Past the site login (AUTH_PASSWORD): counts as the admin (accounts.is_admin)
    request.state.site_login = bool(config.AUTH_PASSWORD) and request.url.path not in AUTH_EXEMPT_PATHS
    return await call_next(request)


@app.middleware("http")
async def add_root_path(request: Request, call_next):
    root_path = request.headers.get("X-Forwarded-Prefix", "")
    request.scope["root_path"] = root_path
    return await call_next(request)


@app.get("/", response_class=HTMLResponse)
async def root(request: Request):
    """Serve the frontend index.html"""
    response = templates.TemplateResponse(request, "index.html")
    response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


# Lets phones and desktop browsers install Musikat as an app. Served next to the
# page, not under /static, so the relative start_url and scope are the app itself
# (also behind a reverse-proxy subpath).
WEB_MANIFEST = {
    "name": "Musikat",
    "short_name": "Musikat",
    "description": "Search songs and add them to your Navidrome library",
    "start_url": "./",
    "scope": "./",
    "display": "standalone",
    "background_color": "#121212",
    "theme_color": "#121212",
    "icons": [
        {"src": "static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
        {"src": "static/icons/icon-512.png", "sizes": "512x512", "type": "image/png"},
        {"src": "static/icons/icon-maskable-192.png", "sizes": "192x192", "type": "image/png", "purpose": "maskable"},
        {"src": "static/icons/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
    ],
    # Installed on Android, Musikat shows up in the share menu: a shared Spotify,
    # Deezer or YouTube link (or song name) opens as /?url=…&text=…&title=…
    "share_target": {"action": "./", "method": "GET", "params": {"title": "title", "text": "text", "url": "url"}},
}


@app.get("/manifest.webmanifest", include_in_schema=False)
async def web_manifest():
    return JSONResponse(WEB_MANIFEST, media_type="application/manifest+json")


@app.get("/api/metadata/providers")
async def metadata_providers():
    """Available metadata sources and server default."""
    return {
        "default": config.DEFAULT_METADATA_PROVIDER,
        "providers": [
            {"id": "deezer", "label": "Deezer", "configured": True},
            {"id": "apple", "label": "Apple Music", "configured": True},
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


@app.post("/api/search/artists")
def search_artists(request: SearchRequest):
    """Search for artists."""
    provider = resolve_metadata_provider(request.provider)
    svc = get_metadata_service(provider)
    try:
        return svc.search_artists(request.query, request.limit or 20)
    except CatalogUnavailable:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Artist search failed: {str(e)}") from e


@app.get("/api/artist/{artist_id}")
def get_artist(artist_id: str, provider: Optional[str] = Query(None)):
    """Artist details including albums."""
    p = resolve_metadata_provider(provider)
    artist = get_metadata_service(p).get_artist_details(artist_id)
    if not artist:
        raise HTTPException(status_code=404, detail="Artist not found")
    return artist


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
def download_track(request: DownloadRequest, http: Request):
    """Start downloading a track"""
    if request.location not in ["local", "navidrome"]:
        request.location = "local"
    accounts.require_admin_for_library(http, request.location, request.navidrome_library)

    provider = resolve_metadata_provider(request.provider)
    get_metadata_service(provider)

    output_format = resolve_format(request.format)
    quality = resolve_quality(request.quality)
    source = resolve_source(request.source)
    if request.video_id and not VIDEO_ID_RE.match(request.video_id):
        raise HTTPException(status_code=400, detail="Invalid YouTube video id")
    pick = resolve_pick(request.soulseek_file, request.soundcloud_track, request.video_id)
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
        source,
        pick,
    )

    return {
        "status": "queued",
        "message": f"Download started to {location_msg}",
        "track_id": request.track_id,
    }


@app.post("/api/upload")
def upload_track_file(
    file: UploadFile = File(...),
    meta: Optional[str] = Form(None),
    location: Optional[str] = Form(None),
    navidrome_library: Optional[str] = Form(None),
    _admin: None = Depends(accounts.require_admin),
):
    """Add a file the user downloaded by hand (e.g. from Droploud). meta is optional JSON:
    name, artist, album, genre, cover_url, source ('droploud' | 'upload'), source_url."""
    return uploads.accept_upload(file, meta, location, navidrome_library)


@app.post("/api/reverse/download")
def reverse_download(request: ReverseDownloadRequest, http: Request):
    """Finalize reverse flow: download YouTube URL and tag with chosen track or manual metadata."""
    accounts.require_admin_for_library(http, request.location, request.navidrome_library)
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
        # {song, wanted, used, reason} when it came from another source than the chosen one
        "fallback": job.get("fallback"),
    }


@app.post("/api/download/album")
def download_album(request: AlbumDownloadRequest, http: Request):
    """Start downloading all tracks from an album"""
    accounts.require_admin_for_library(http, request.location, request.navidrome_library)
    provider = resolve_metadata_provider(request.provider)
    svc = get_metadata_service(provider)
    album = svc.get_album_details(request.album_id)
    if not album:
        raise HTTPException(status_code=404, detail="Album not found")

    result = queue_track_batch(
        request.album_id, album["name"], album["artist"], album["tracks"],
        provider, request.location, request.format, request.quality, request.max_retries,
        request.navidrome_library, album_artist=(album.get("artists") or [album["artist"]])[0],
        source=resolve_source(request.source),
    )
    return {**result, "album_id": request.album_id}


# Albums queued at most by one "download all" click
ARTIST_ALBUM_CAP = 50


@app.post("/api/download/artist")
def download_artist(request: ArtistDownloadRequest, http: Request):
    """Queue downloads for all albums by an artist (skips tracks already in the library)."""
    accounts.require_admin_for_library(http, request.location, request.navidrome_library)
    provider = resolve_metadata_provider(request.provider)
    if request.location != "navidrome":
        # Browser downloads are fetched one track at a time by the page; hundreds of
        # them would pile up in the server's temp folder and be cleaned up unfetched
        raise HTTPException(status_code=400, detail="Downloading a whole discography only works into a Navidrome library.")
    svc = get_metadata_service(provider)
    artist = svc.get_artist_details(request.artist_id)
    if not artist:
        raise HTTPException(status_code=404, detail="Artist not found")

    location = "navidrome"
    location_msg = "Navidrome server"
    output_format = resolve_format(request.format)
    quality = resolve_quality(request.quality)
    navidrome_path: Optional[str] = None
    if location == "navidrome":
        navidrome_path = resolve_navidrome_library_path_optional(request.navidrome_library)
    max_retries = clamp_download_retries(request.max_retries)
    source = resolve_source(request.source)
    artist_name = artist.get("name") or "Artist"

    albums_out = []
    total_queued = skipped_library = skipped_inflight = reattached = failed_albums = 0
    for alb in (artist.get("albums") or [])[:ARTIST_ALBUM_CAP]:
        album_id = str(alb.get("id") or "")
        if not album_id:
            continue
        try:
            album = svc.get_album_details(album_id)
        except Exception as e:
            print(f"Artist download: failed to fetch album {album_id}: {e}")
            failed_albums += 1
            continue
        if not album or not album.get("tracks"):
            continue
        result = plan_track_batch(
            album_id, album["name"], album["artist"], album["tracks"], provider, location,
            output_format, quality, max_retries, navidrome_path,
            album_artist=(album.get("artists") or [album["artist"]])[0], source=source,
        )
        skipped_library += result["skipped_library"]
        skipped_inflight += result["skipped_inflight"]
        entry = {
            "album_id": album_id,
            "name": album.get("name") or alb.get("name") or "Album",
            "artist": album.get("artist") or artist_name,
            "album_art": album.get("album_art") or alb.get("album_art"),
        }
        if result["already_running"]:
            # Still downloading from an earlier click: re-attach so the client shows progress
            reattached += 1
            albums_out.append({**entry, "total_tracks": max(result["skipped_inflight"], 1),
                               "skipped_tracks": 0, "queued_track_ids": [], "already_running": True})
        elif result["queued"]:
            total_queued += len(result["queued"])
            albums_out.append({**entry, "total_tracks": len(result["queued"]),
                               "skipped_tracks": result["skipped_library"] + result["skipped_inflight"],
                               "queued_track_ids": [t["id"] for t in result["queued"]]})

    skipped = skip_summary(skipped_library, skipped_inflight)
    if not albums_out:
        if skipped_inflight and not skipped_library:
            detail = f"All of {artist_name}'s tracks are still downloading; check the queue."
        elif skipped_inflight:
            detail = f"Nothing new to download: {skipped}."
        else:
            detail = f"All of {artist_name}'s tracks are already in your library."
        raise HTTPException(status_code=400, detail=detail)

    if total_queued == 0 and reattached:
        message = f"Already downloading; showing {reattached} album(s) by {artist_name} in progress"
    else:
        message = f"Queued {total_queued} track(s) across {len(albums_out)} album(s) by {artist_name} to {location_msg}"
    if skipped:
        message += f" ({skipped} skipped)"
    if failed_albums:
        message += f" ({failed_albums} album(s) failed to load)"
    return {
        "status": "queued" if total_queued else "already_running",
        "message": message,
        "artist_id": request.artist_id,
        "artist_name": artist_name,
        "albums": albums_out,
        "total_queued": total_queued,
        "total_skipped": skipped_library + skipped_inflight,
    }


def _get_playlist_or_404(provider: str, playlist_id: str) -> Dict:
    svc = get_metadata_service(provider)
    playlist = svc.get_playlist_details(playlist_id)
    if not playlist:
        detail = "Playlist not found."
        if provider == "spotify":
            detail += " Private Spotify playlists can't be imported; make it public or use a Deezer link."
        raise HTTPException(status_code=404, detail=detail)
    if not playlist["tracks"]:
        raise HTTPException(status_code=400, detail="This playlist has no downloadable tracks.")
    return playlist


@app.get("/api/playlist/{playlist_id}")
def get_playlist(playlist_id: str, provider: Optional[str] = Query(None)):
    provider = resolve_metadata_provider(provider)
    return {**_get_playlist_or_404(provider, playlist_id), "provider": provider, "type": "playlist"}


@app.post("/api/download/playlist")
def download_playlist(request: PlaylistDownloadRequest, http: Request):
    """Download every track of a Deezer or Spotify playlist into the usual Artist/Album layout."""
    accounts.require_admin_for_library(http, request.location, request.navidrome_library)
    provider = resolve_metadata_provider(request.provider)
    playlist = _get_playlist_or_404(provider, request.playlist_id)
    # First, so the playlist is made even when every song is already in the library
    made = _make_playlist_file(request, f"playlist-{provider}-{request.playlist_id}", playlist["name"],
                               playlist["tracks"])
    with _mention_playlist_file(made):
        result = queue_track_batch(
            f"{provider}-{request.playlist_id}", playlist["name"], playlist["artist"], playlist["tracks"],
            provider, request.location, request.format, request.quality,
            request.max_retries, request.navidrome_library, kind="playlist",
            source=resolve_source(request.source),
        )
    return {**result, "playlist_id": request.playlist_id, "playlist_file": made}


@contextmanager
def _mention_playlist_file(made: Optional[str]):
    """"Nothing to download" still made the playlist: say so in the message."""
    try:
        yield
    except HTTPException as e:
        if made and e.status_code == 400:
            e.detail = f"{e.detail} The playlist is saved in your library as {made}."
        raise


def _make_playlist_file(request, key: str, name: str, tracks: List[Dict]) -> Optional[str]:
    """Playlist file for a playlist or import downloaded into the library; its path
    relative to the library, or None."""
    if not (request.make_playlist and request.location == "navidrome" and config.PLAYLIST_FILES_ENABLED):
        return None
    root = resolve_navidrome_library_path_optional(request.navidrome_library)
    saved = playlist_files.save(key, name, root, playlist_files.songs_from_tracks(tracks))
    return os.path.relpath(saved["file"], root) if saved else None


# ============ IMPORT (CSV, M3U, ListenBrainz, Last.fm) ============

SAVE_EVERY_SONGS = 5

_IMPORT_READERS = {
    "csv": lambda r: {"name": r.name or "Imported CSV", "songs": importers.parse_csv(r.text or "")},
    "m3u": lambda r: {"name": r.name or "Imported playlist", "songs": importers.parse_m3u(r.text or "")},
    "listenbrainz_playlist": lambda r: importers.listenbrainz_playlist(r.value or ""),
    "listenbrainz_loved": lambda r: importers.listenbrainz_loved(r.value or ""),
    "listenbrainz_top": lambda r: importers.listenbrainz_top(r.value or ""),
    "lastfm_loved": lambda r: importers.lastfm_loved(r.value or ""),
    "lastfm_top": lambda r: importers.lastfm_top(r.value or ""),
}


@app.post("/api/import")
def start_import(request: ImportRequest):
    """Read a song list and start matching it to the catalog in the background."""
    reader = _IMPORT_READERS.get(request.kind)
    if not reader:
        raise HTTPException(status_code=400, detail=f"Unknown import kind. Use one of: {', '.join(_IMPORT_READERS)}")
    provider = resolve_metadata_provider(request.provider)
    get_metadata_service(provider)  # 400 if this catalog isn't set up
    try:
        listing = reader(request)
    except importers.ImportFailed as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    songs = listing["songs"]
    if not songs:
        raise HTTPException(status_code=400, detail="No songs found in this list.")

    job = import_store.create_import(secrets.token_hex(6), listing["name"][:200], provider, songs)
    _start_matching(job)
    return {"import_id": job["id"], "name": job["name"], "total": job["total"]}


def _start_matching(job: Dict) -> None:
    """Match the songs not matched yet, saving progress as it goes."""
    svc = get_metadata_service(job["provider"])
    matches = list(job["matches"])

    def progress(_n: int) -> None:
        if len(matches) % SAVE_EVERY_SONGS == 0:
            import_store.save_progress(job["id"], matches)

    def run() -> None:
        try:
            for song in job["songs"][len(matches):]:
                matches.extend(importers.match_tracks([song], svc.search_tracks))
                progress(len(matches))
            import_store.save_progress(job["id"], matches, status="done")
        except Exception as e:
            import_store.save_progress(job["id"], matches, status="error", error=str(e))

    threading.Thread(target=run, daemon=True, name=f"import-{job['id']}").start()


def resume_imports() -> None:
    for job in import_store.unfinished_imports():
        print(f"Resuming import '{job['name']}' ({len(job['matches'])}/{job['total']} matched)")
        _start_matching(job)


resume_imports()


def _get_import(import_id: str) -> Dict:
    job = import_store.get_import(import_id)
    if not job:
        raise HTTPException(status_code=404, detail="Import not found (it may have expired; start it again).")
    return job


@app.get("/api/imports")
def list_imports():
    """The latest imports, newest first."""
    return {"imports": import_store.list_imports()}


@app.get("/api/import/{import_id}")
def get_import(import_id: str):
    """Matching progress, then every song with its catalog match (track is null when none was found)."""
    job = _get_import(import_id)
    return {k: job[k] for k in ("id", "name", "provider", "status", "done", "total", "error")} | {
        "matches": job["matches"] if job["status"] == "done" else [],
    }


@app.post("/api/import/{import_id}/download")
def download_import(import_id: str, request: ImportDownloadRequest, http: Request):
    """Download the chosen matches like a playlist."""
    accounts.require_admin_for_library(http, request.location, request.navidrome_library)
    job = _get_import(import_id)
    if job["status"] != "done":
        raise HTTPException(status_code=409, detail="The songs are still being matched.")
    wanted = set(request.track_ids)
    tracks = [m["track"] for m in job["matches"] if m["track"] and str(m["track"]["id"]) in wanted]
    if not tracks:
        raise HTTPException(status_code=400, detail="Choose at least one matched song.")
    made = _make_playlist_file(request, f"import-{import_id}", job["name"], tracks)
    with _mention_playlist_file(made):
        result = queue_track_batch(
            f"import-{import_id}", job["name"], "", tracks, job["provider"], request.location,
            request.format, request.quality, request.max_retries, request.navidrome_library,
            kind="playlist", source=resolve_source(request.source),
        )
    return {**result, "batch_id": f"import-{import_id}", "playlist_file": made}


# ============ SETTINGS SAVED ON THE SERVER ============

def _settings_answer() -> Dict:
    return {
        "download_source": preferences.get_download_source(),
        "sources": [{"id": s, "label": preferences.LABELS[s]} for s in preferences.available_sources()],
    }


@app.get("/api/settings")
def get_settings():
    """The download source tried first, for every download including automatic ones."""
    return _settings_answer()


@app.put("/api/settings")
def put_settings(request: SettingsRequest, _admin: None = Depends(accounts.require_admin)):
    if request.download_source is not None:
        source = resolve_source(request.download_source)  # 400 when it isn't set up here
        if source == "auto":
            raise HTTPException(status_code=400, detail="Choose soulseek, youtube or soundcloud.")
        preferences.set_download_source(source)
    return _settings_answer()


# ============ FAILED DOWNLOADS, TRIED AGAIN LATER ============

def _start_wanted(item: Dict) -> None:
    o = item["options"]
    try:
        library = resolve_navidrome_library_path_optional(o.get("navidrome_library"))
    except HTTPException:
        library = config.NAVIDROME_MUSIC_PATHS_LIST[0]  # that library is no longer configured
    upsert_job(item["track_id"], status="queued", message="Trying again (it failed before)", progress=0,
               stage="queued", payload={"provider": item["provider"], "record_track_id": item["track_id"]})
    submit_download(download_and_process, item["track_id"], "navidrome", None, o.get("format"), o.get("quality"),
                    item["provider"], clamp_download_retries(o.get("max_retries")), library, "auto")


wanted.start_background(_start_wanted)


@app.get("/api/wanted")
def list_wanted():
    """Downloads into the library that failed, and when they are tried again."""
    return {"items": wanted.list_all(), "retry_times": config.RETRY_FAILED_TIMES,
            "retry_hours": config.RETRY_FAILED_HOURS}


@app.post("/api/wanted/retry")
def retry_wanted(request: WantedRetryRequest, _admin: None = Depends(accounts.require_admin)):
    """Try now: the songs given, or all of them."""
    if request.items:
        items = [x for x in (wanted.get(i.track_id, i.provider) for i in request.items) if x]
    else:
        items = wanted.list_all()
    return {"started": wanted.retry(items, _start_wanted)}


@app.delete("/api/wanted/{provider}/{track_id}")
def delete_wanted(provider: str, track_id: str, _admin: None = Depends(accounts.require_admin)):
    if not wanted.remove(track_id, provider):
        raise HTTPException(status_code=404, detail="Not found")
    return {"deleted": True}


# ============ UPGRADE TO FLAC ============

def _require_soulseek():
    if not clients.soulseek_service:
        raise HTTPException(status_code=400, detail="Upgrading to FLAC needs Soulseek (see SLSKD_URL in the README).")
    return clients.soulseek_service


@app.get("/api/upgrade/files")
def upgrade_files(navidrome_library: Optional[str] = None, q: str = "", offset: int = 0,
                  limit: int = Query(100, ge=1, le=500)):
    """Lossy files in a Navidrome library, with the state of any upgrade already started."""
    root = resolve_navidrome_library_path_optional(navidrome_library)
    found = library_index.lossy_files(root, q, limit, max(0, offset))
    files = []
    for f in found["files"]:
        job = get_job(upgrade.job_id_for(f["path"]))
        files.append({
            "path": os.path.relpath(f["path"], root),
            "artist": f["artist"], "album": f["album"], "title": f["title"],
            "ext": (f["ext"] or "").lstrip("."), "size": f["size"],
            "job_status": job["status"] if job else None,
        })
    from services import clients

    return {"total": found["total"], "files": files, "soulseek_enabled": bool(clients.soulseek_service)}


@app.post("/api/upgrade")
def start_upgrade(request: UpgradeRequest, _admin: None = Depends(accounts.require_admin)):
    """Queue FLAC upgrades; each file becomes a job (id "upgrade:…") in the download queue."""
    soulseek = _require_soulseek()
    root = resolve_navidrome_library_path_optional(request.navidrome_library)
    paths = upgrade.resolve_paths(root, request.paths)
    if not paths:
        raise HTTPException(status_code=400, detail="None of those files are lossy files in this library.")
    queued, skipped = [], 0
    for path in paths:
        job_id = upgrade.job_id_for(path)
        job = get_job(job_id)
        if job and job["status"] in ("queued", "processing"):
            skipped += 1
            continue
        title = os.path.splitext(os.path.basename(path))[0]
        upsert_job(job_id, status="queued", message="Waiting to look for a FLAC...", stage="queued", progress=0)
        submit_download(upgrade.upgrade_file, job_id, path, soulseek)
        queued.append({"job_id": job_id, "path": os.path.relpath(path, root), "name": title})
    message = f"Looking for FLAC versions of {len(queued)} file(s)"
    if skipped:
        message += f" ({skipped} already in progress)"
    return {"queued": queued, "message": message}


# ============ FOLLOWED ARTISTS AND SYNCED PLAYLISTS ============

@app.get("/api/subscriptions")
def list_subscriptions():
    return {"subscriptions": subscriptions.list_all(), "check_hours": config.SUBSCRIPTION_CHECK_HOURS}


@app.post("/api/subscriptions")
def create_subscription(request: SubscriptionRequest, _admin: None = Depends(accounts.require_admin)):
    """Follow an artist (new releases from now on) or sync a playlist or song list
    (everything now, then what gets added). Downloads go into a Navidrome library."""
    kind = request.kind
    if kind not in subscriptions.KINDS:
        raise HTTPException(status_code=400, detail=f"Unknown kind. Use one of: {', '.join(subscriptions.KINDS)}")
    provider = resolve_metadata_provider(request.provider)
    svc = get_metadata_service(provider)
    ref = request.ref.strip()
    existing = subscriptions.find(kind, provider, ref)
    if existing:
        existing.pop("known", None)
        return {"subscription": existing, "already": True}

    options = {
        "navidrome_library": resolve_navidrome_library_path_optional(request.navidrome_library),
        "format": resolve_format(request.format),
        "quality": resolve_quality(request.quality),
        "max_retries": clamp_download_retries(request.max_retries),
        # No source: follows use the one saved in Settings at the time of each download
        "playlist_file": bool(request.playlist_file),
    }
    known: List[str] = []
    if kind == "artist":
        artist = svc.get_artist_details(ref)
        if not artist:
            raise HTTPException(status_code=404, detail="Artist not found")
        name, art = artist.get("name") or "Artist", artist.get("artist_art")
        # Only releases from now on; "Download all albums" is there for the rest
        known = [str(a["id"]) for a in artist.get("albums") or [] if a.get("id")]
    elif kind == "playlist":
        playlist = svc.get_playlist_details(ref)
        if not playlist:
            raise HTTPException(status_code=404, detail="Playlist not found (it may be private)")
        name, art = playlist.get("name") or "Playlist", playlist.get("album_art")
    else:
        try:
            listing = subscriptions.LIST_KINDS[kind](ref)
        except importers.ImportFailed as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        except TypeError:
            raise HTTPException(status_code=400, detail="Use \"user|Weekly Jams\" for a ListenBrainz series.") from None
        name, art = listing["name"], None

    sub = subscriptions.create(kind, provider, ref, name, art, options, known)
    subscriptions.check_in_background(sub["id"], get_metadata_service)
    sub.pop("known", None)
    return {"subscription": {**sub, "status": "checking"}, "already": False}


@app.post("/api/subscriptions/{sub_id}/check")
def check_subscription(sub_id: str, _admin: None = Depends(accounts.require_admin)):
    sub = subscriptions.get(sub_id)
    if not sub:
        raise HTTPException(status_code=404, detail="Not found")
    if sub["status"] != "checking":
        subscriptions.check_in_background(sub_id, get_metadata_service)
    return {"status": "checking"}


@app.delete("/api/subscriptions/{sub_id}")
def delete_subscription(sub_id: str, _admin: None = Depends(accounts.require_admin)):
    if not subscriptions.delete(sub_id):
        raise HTTPException(status_code=404, detail="Not found")
    playlist_files.forget(f"sub-{sub_id}")  # the playlist stays in Navidrome, no longer updated
    return {"deleted": True}


@app.get("/api/import-sources")
def import_sources():
    return {"lastfm": bool(config.LASTFM_API_KEY)}


def spotify_page_names(kind: str, item_id: str) -> Optional[str]:
    """"M83 Midnight City" (or "M83" for an artist) from the public Spotify page."""
    import html as html_lib

    try:
        r = requests.get(f"https://open.spotify.com/{kind}/{item_id}", timeout=10,
                         headers={"User-Agent": "Mozilla/5.0 (compatible; Musikat)"})
    except requests.RequestException:
        return None
    if r.status_code != 200:
        return None

    def meta(prop: str) -> str:
        m = re.search(rf'<meta property="og:{prop}" content="([^"]*)"', r.text)
        return html_lib.unescape(m.group(1)).strip() if m else ""

    title = meta("title")
    if not title:
        return None
    if kind == "artist":
        return title
    artist = meta("description").split(" · ")[0].strip()  # "M83 · Hurry Up… · Song · 2011"
    return f"{artist} {title}".strip()


@app.post("/api/link/resolve")
def resolve_link(request: LinkResolveRequest):
    """Album or playlist details for a pasted Deezer, Spotify or Apple Music link."""
    parsed = parse_catalog_url(request.url) or parse_catalog_url(expand_short_link(request.url))
    if not parsed:
        raise HTTPException(
            status_code=400,
            detail="Not a Deezer, Spotify or Apple Music album, playlist, song or artist link.",
        )
    provider = resolve_metadata_provider(parsed["provider"])
    if parsed["type"] in ("track", "artist"):
        if metadata_service_for(provider) is None:
            # A Spotify link on a server without Spotify credentials: search the
            # default catalog for what the public Spotify page names
            found = spotify_page_names(parsed["type"], parsed["id"])
            if not found:
                raise HTTPException(status_code=400, detail="Spotify is not set up here, and the link's page could not be read.")
            return {"type": "search", "query": found, "search_type": "artists" if parsed["type"] == "artist" else "tracks"}
        svc = get_metadata_service(provider)
        if parsed["type"] == "artist":
            return {"type": "artist", "provider": provider, "id": parsed["id"]}
        track = svc.get_track_details(parsed["id"])
        if not track:
            raise HTTPException(status_code=404, detail="Song not found")
        return {"type": "track", "provider": provider, "track": track}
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
        "fallbacks": agg["fallbacks"],
    }


SOURCE_PICKER_LIMIT = 12


@app.get("/api/sources/{source}/{track_id}")
def source_candidates(source: str, track_id: str, provider: Optional[str] = Query(None)):
    """Files for a track on one download source, best first, for the source picker.
    Soulseek takes about SOULSEEK_SEARCH_TIMEOUT_SEC; the others a few seconds."""
    if source not in ("soulseek", "youtube", "soundcloud", "droploud"):
        raise HTTPException(status_code=404, detail="Unknown source")
    if source != "droploud":  # always on, and not a download source
        resolve_source(source)  # 400 when that source isn't set up here
    svc = get_metadata_service(resolve_metadata_provider(provider))
    track_info = svc.get_track_details(track_id)
    if not track_info:
        raise HTTPException(status_code=404, detail="Track not found")
    try:
        if source == "soulseek":
            found = clients.soulseek_service.find(track_info)
        elif source == "soundcloud":
            found = clients.soundcloud_service.find(track_info)
        elif source == "droploud":
            found = clients.droploud_service.find(track_info)
        else:
            found = youtube_service.search_candidates(
                track_info["name"], track_info["artist"], track_info, num_results=8,
            ).get("candidates") or []
    except Exception as e:
        print(f"Source picker: {source} search failed: {type(e).__name__}: {e}")
        raise HTTPException(status_code=502, detail=f"Could not search {source.title()}: {e}") from e
    return {
        "source": source,
        "track": {"id": track_id, "name": track_info.get("name"), "artist": track_info.get("artist"),
                  "duration_ms": track_info.get("duration_ms")},
        "candidates": found[:SOURCE_PICKER_LIMIT],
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
    """Check if a track is already in the library.

    - location=local: always false. Browser downloads go to the user's computer.
    - location=navidrome: the fingerprint index or an on-disk file under the chosen
      library (any configured library if navidrome_library is omitted), or the download history.
    """
    p = resolve_metadata_provider(provider)
    svc = get_metadata_service(p)
    if location != "navidrome":
        return {"exists": False, "file_path": None}
    ext = resolve_format(format)
    track_info = svc.get_track_details(track_id)
    if not track_info:
        return {"exists": False, "file_path": None}
    return {"exists": track_in_library(track_id, track_info, p, location, navidrome_library, ext),
            "file_path": None}


@app.post("/api/tracks/exists")
def check_tracks_exist(request: TracksExistsRequest):
    """Batch "already in library" check for search results. The client sends the
    track metadata it already has, so no catalog request is made per track."""
    p = resolve_metadata_provider(request.provider)
    results: Dict[str, bool] = {}
    for item in request.tracks:
        info = {"id": item.id, "name": item.name or "", "artist": item.artist or "", "album": item.album or ""}
        try:
            results[item.id] = track_in_library(item.id, info, p, request.location or "local",
                                                request.navidrome_library, DEFAULT_FORMAT)
        except HTTPException:
            raise
        except Exception as e:
            print(f"tracks/exists check failed for {item.id}: {e}")
            results[item.id] = False
    return {"results": results}


@app.get("/api/album/{album_id}/exists")
def check_album_exists(
    album_id: str,
    provider: Optional[str] = Query(None),
    location: str = Query("local"),
    navidrome_library: Optional[str] = Query(None),
):
    """How many of an album's tracks are already in the chosen library."""
    p = resolve_metadata_provider(provider)
    album = get_metadata_service(p).get_album_details(album_id)
    if not album:
        raise HTTPException(status_code=404, detail="Album not found")
    tracks = album.get("tracks") or []
    have_ids = [
        str(t["id"]) for t in tracks
        if t.get("id") and track_in_library(str(t["id"]), t, p, location, navidrome_library, DEFAULT_FORMAT)
    ]
    return {
        "album_id": str(album.get("id", album_id)),
        "total": len(tracks),
        "have": len(have_ids),
        "exists": bool(tracks) and len(have_ids) == len(tracks),
        "track_ids": have_ids,
    }


@app.post("/api/library/reindex")
def reindex_library(_admin: None = Depends(accounts.require_admin)):
    """Rescan all library folders into the fingerprint index (no catalog requests)."""
    threading.Thread(target=library_index.scan_library, daemon=True, name="library-reindex").start()
    return {"status": "started", "message": "Library rescan started"}


@app.get("/api/library/index-stats")
def get_library_index_stats():
    """Fingerprint index size and last scan time."""
    return library_index.index_stats()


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
        "default_quality": config.AUDIO_QUALITY,
        # Soulseek files keep their own format; the format above is for YouTube downloads
        "soulseek_enabled": config.SOULSEEK_ENABLED,
        "soulseek_formats": config.SOULSEEK_FORMATS if config.SOULSEEK_ENABLED else [],
        "soundcloud_enabled": config.SOUNDCLOUD_ENABLED,
        "playlist_files_enabled": config.PLAYLIST_FILES_ENABLED,
    }

# ============ ACCOUNTS ============

def _me_answer(request: Request) -> Dict:
    user = accounts.current_user(request)
    return {
        "user": {"username": user["username"], "is_admin": user["is_admin"]} if user else None,
        "is_admin": accounts.is_admin(request),
        "site_login": bool(getattr(request.state, "site_login", False)),
        "signup_allowed": config.ALLOW_SIGNUP,
    }


@app.get("/api/auth/me")
def auth_me(request: Request):
    return _me_answer(request)


@app.post("/api/auth/register")
def auth_register(body: AuthRequest, request: Request, response: Response):
    if not config.ALLOW_SIGNUP:
        raise HTTPException(status_code=403, detail="Registration is closed")
    accounts.check_register_allowed(request)
    user = accounts.create_user(body.username, body.password)
    accounts.start_session(response, request, user["id"])
    return {"user": {"username": user["username"], "is_admin": False}, "is_admin": False}


@app.post("/api/auth/login")
def auth_login(body: AuthRequest, request: Request, response: Response):
    accounts.check_login_allowed(request, body.username)
    user = accounts.authenticate(body.username, body.password)
    if not user:
        accounts.record_login_failure(request, body.username)
        raise HTTPException(status_code=401, detail="Wrong username or password")
    accounts.clear_login_failures(request, body.username)
    accounts.start_session(response, request, user["id"])
    return {"user": {"username": user["username"], "is_admin": user["is_admin"]}, "is_admin": user["is_admin"]}


@app.post("/api/auth/logout")
def auth_logout(request: Request, response: Response):
    accounts.end_session(response, request)
    return {"user": None}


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
        "soulseek_configured": config.SOULSEEK_ENABLED,
        "navidrome_path": config.NAVIDROME_MUSIC_PATH,
        "navidrome_libraries": config.navidrome_libraries_public(),
    }


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=config.API_HOST, port=config.API_PORT)

