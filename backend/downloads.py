"""The download queue and its workers.

A job goes: catalog lookup -> Soulseek (when set up) or YouTube download into a
per-job staging folder -> tagging -> copy into the Navidrome library, or kept for
the browser to fetch.
Job state lives in utils.job_store, so the UI can poll it.
"""

import os
import shutil
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import quote

from fastapi import HTTPException

import config
import notify
import playlist_files
import preferences
import wanted
from services.errors import CatalogUnavailable
from services.clients import (
    metadata_service,
    metadata_service_for,
    navidrome_service,
    soulseek_service,
    soundcloud_service,
    youtube_service,
)
from utils import library_index
from utils.file_handler import get_download_path, sanitize_filename
from utils.job_store import get_batch_aggregate, get_job, has_completed_download, record_completed_download, upsert_job
from validation import (
    DEFAULT_FORMAT,
    clamp_download_retries,
    resolve_format,
    resolve_navidrome_library_path_optional,
    resolve_quality,
)


# Added to the completion message when the file was saved but its tags were not
TAGS_FAILED_NOTE = " (tags and cover could not be written; see the server log)"


def remove_stale_temp_files(max_age_sec: int = 86400) -> None:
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
    finally:
        if args and isinstance(args[0], str):
            _job_labels.pop(args[0], None)
            _retry_plans.pop(args[0], None)


def submit_download(fn, *args) -> None:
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
    # Soulseek files keep their own format, so a FLAC from there counts too
    extensions = [output_format] + (config.SOULSEEK_FORMATS if soulseek_service else [])
    return any(navidrome_service.track_file_exists(track_info, ext, root) for ext in dict.fromkeys(extensions))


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
    # Index it right away so duplicate checks see it before the next scan
    try:
        library_index.upsert_file(str(target))
    except Exception as e:
        print(f"Library index upsert failed (non-fatal): {e}")
    playlist_files.refresh_soon()
    return target


def _job_dir(job_id: str) -> str:
    return os.path.join(config.DOWNLOAD_DIR, "temp", sanitize_filename(job_id, "job"))


def job_temp_dir(job_id: str) -> str:
    """Staging folder for one job, created if needed. Separate per job, so two tracks
    with the same artist and title downloading at once never write the same file."""
    path = _job_dir(job_id)
    Path(path).mkdir(parents=True, exist_ok=True)
    return path


# Why a track is not queued again (get_duplicate_download_reason)
IN_PROGRESS = "A download is already in progress for this track."
IN_LIBRARY = "This track is already in your library."


def track_in_library(
    track_id: str,
    track_info: dict,
    provider: str,
    location: str,
    navidrome_library: Optional[str],
    output_format: str,
) -> bool:
    """True if the track is already in the library: by the fingerprint index (any
    naming scheme or format), the download history, or the expected file path."""
    if location != "navidrome":
        # Browser downloads are saved on the user's computer; the server can't see them
        return False
    try:
        if library_index.find_track(
            artist=track_info.get("artist"),
            title=track_info.get("name"),
            album=track_info.get("album"),
            location=location,
            navidrome_library=navidrome_library,
        ):
            return True
    except Exception as e:
        print(f"Library index lookup failed (non-fatal): {e}")
    if navidrome_library:
        roots = [resolve_navidrome_library_path_optional(navidrome_library)]
    else:
        if has_completed_download(track_id, provider):
            return True
        roots = config.NAVIDROME_MUSIC_PATHS_LIST
    return any(navidrome_service.track_file_exists(track_info, output_format, root) for root in roots)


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
        return IN_PROGRESS

    if track_info is None:
        svc = metadata_service_for(provider)
        if svc is None:
            return None
        track_info = svc.get_track_details(track_id)
    if not track_info:
        return None

    # Fuzzy fingerprint index: catches different naming schemes and formats
    if location == "navidrome":
        try:
            if library_index.find_track(
                artist=track_info.get("artist"),
                title=track_info.get("name"),
                album=track_info.get("album"),
                location=location,
                navidrome_library=navidrome_library_path,
            ):
                return IN_LIBRARY
        except Exception as e:
            print(f"Library index dedup check failed (non-fatal): {e}")

    if physical_track_file_exists(track_info, location, output_format, navidrome_library_path):
        return IN_LIBRARY

    return None


# "Artist - Title" of running jobs, for failure notifications
_job_labels: Dict[str, str] = {}
# How to try a running library download again if it fails (see wanted.py)
_retry_plans: Dict[str, Dict] = {}


def _fail(job_id: str, message: str) -> None:
    """Mark a job failed and remove whatever it staged (partial downloads, .part files)."""
    upsert_job(job_id, status="error", message=message, progress=0)
    shutil.rmtree(_job_dir(job_id), ignore_errors=True)
    label = _job_labels.pop(job_id, "")
    notify.download_failed(label, message)
    plan = _retry_plans.pop(job_id, None)
    if plan:
        try:
            wanted.record_failure(job_id, plan["provider"], label or job_id, plan["options"], message)
        except Exception as e:
            print(f"Could not keep {job_id} for a later try: {e}")


def _deliver(
    job_id: str,
    file_path: str,
    track_info: Dict,
    location: str,
    navidrome_library_path: Optional[str],
    note: str = "",
    record: Optional[tuple] = None,
    fallback: Optional[Dict] = None,
) -> None:
    """Last step of every download: copy into the Navidrome library, or keep the
    staged file for the browser to fetch. record = (track_id, provider) to remember
    as downloaded; fallback = which source was used instead of the chosen one."""
    if location != "navidrome":
        _job_labels.pop(job_id, None)
        filename = quote(os.path.basename(file_path), safe="")
        upsert_job(job_id, status="completed", message="Track ready for download" + note,
                   file_path=file_path, download_url=f"api/download/file/{quote(job_id, safe='')}?filename={filename}",
                   stage="completed", progress=100, fallback=fallback)
        _tell_fallback(fallback)
        return

    upsert_job(job_id, status="processing", message="Copying to Navidrome library...", stage="copying", progress=90)
    try:
        target_path = copy_into_library(file_path, track_info, navidrome_library_path)
    except Exception as e:
        _fail(job_id, f"Failed to copy to Navidrome: {e}")
        return
    scan = navidrome_service.finalize_track(str(target_path))
    message = (
        "Track successfully added to Navidrome library"
        if scan.get("success")
        else f"Track added to library, but the Navidrome scan failed: {scan.get('error', '')}"
    )
    upsert_job(job_id, status="completed", message=message + note, file_path=str(target_path),
               stage="completed", progress=100, fallback=fallback)
    _job_labels.pop(job_id, None)
    _tell_fallback(fallback)
    if record and record[0]:
        record_completed_download(*record)
        wanted.resolved(*record)


def _tell_fallback(fallback: Optional[Dict]) -> None:
    if fallback:
        notify.came_from_elsewhere(fallback["song"], preferences.LABELS[fallback["wanted"]],
                                   preferences.LABELS[fallback["used"]], fallback["reason"])


def _from_soulseek(track_id: str, track_info: Dict, download_path: str) -> Dict:
    """Soulseek step of a job; its progress fills 30-80% of the bar."""
    def progress(pct: int, message: str) -> None:
        upsert_job(track_id, status="processing", message=message, stage="downloading",
                   progress=30 + max(0, min(pct, 100)) // 2)

    return soulseek_service.search_and_download(track_info, os.path.splitext(download_path)[0], progress)


def _from_youtube(track_id: str, track_info: Dict, download_path: str, video_id: Optional[str],
                  output_format: str, audio_quality: str, max_retries) -> Dict:
    """YouTube step of a job, with up to max_retries more tries."""
    max_attempts = 1 + clamp_download_retries(max_retries)
    result: Dict = {"success": False, "error": "Unknown error"}
    for attempt in range(max_attempts):
        if attempt > 0:
            delay_sec = min(8, 2 ** (attempt - 1))
            upsert_job(track_id, status="processing", stage="downloading", progress=30,
                       message=f"Download failed, retrying in {delay_sec}s (attempt {attempt + 1}/{max_attempts})...")
            time.sleep(delay_sec)
        upsert_job(track_id, status="processing", message="Searching YouTube and downloading...",
                   stage="downloading", progress=30)
        result = youtube_service.search_and_download(
            track_info['name'], track_info['artist'], download_path, track_info,
            video_id, output_format, audio_quality,
        )
        if result.get("success"):
            break
    return result


def _download_picked(track_id: str, pick: Dict, track_info: Dict, download_path: str, output_format: str,
                     audio_quality: str, location: str, navidrome_library_path: Optional[str],
                     metadata_provider: str) -> None:
    """The file the user chose in the source picker; no fallback to other sources."""
    if pick.get("source") == "soulseek":
        if not soulseek_service:
            _fail(track_id, "Soulseek is not set up on this server")
            return
        upsert_job(track_id, status="processing", message=f"Asking {pick['username']} on Soulseek...",
                   stage="downloading", progress=30)
        result = soulseek_service.download_one(
            pick, os.path.splitext(download_path)[0],
            lambda pct, msg: upsert_job(track_id, status="processing", message=msg, stage="downloading",
                                        progress=30 + max(0, min(pct, 100)) // 2),
        )
        if not result.get("success"):
            _fail(track_id, f"Soulseek: {result.get('error')}")
            return
        upsert_job(track_id, status="processing", message="Applying metadata...", stage="tagging", progress=85)
        tagged = metadata_service.apply_metadata(result["file_path"], track_info, replace=True)
        note = f" (from Soulseek, {result['format'].upper()}, {pick['username']})" + ("" if tagged else TAGS_FAILED_NOTE)
    else:
        if not soundcloud_service:
            _fail(track_id, "SoundCloud is turned off on this server")
            return
        upsert_job(track_id, status="processing", message="Downloading from SoundCloud...",
                   stage="downloading", progress=40)
        result = soundcloud_service.download_one(pick, track_info, download_path, output_format, audio_quality)
        if not result.get("success"):
            _fail(track_id, f"SoundCloud: {result.get('error')}")
            return
        upsert_job(track_id, status="processing", message="Applying metadata...", stage="tagging", progress=85)
        tagged = metadata_service.apply_metadata(result["file_path"], track_info)
        note = f" (from SoundCloud: \u201c{result.get('match_title')}\u201d)" + ("" if tagged else TAGS_FAILED_NOTE)
    _deliver(track_id, result["file_path"], track_info, location, navidrome_library_path,
             note=note, record=(track_id, metadata_provider))


def download_and_process(
    track_id: str,
    location: str = "local",
    video_id: str = None,
    output_format: str = None,
    audio_quality: str = None,
    metadata_provider: str = "deezer",
    max_retries: int = 0,
    navidrome_library_path: Optional[str] = None,
    source: str = "auto",
    pick: Optional[Dict] = None,
):
    """Worker: look up a catalog track, download it from Soulseek or YouTube, tag it, deliver it.

    navidrome_library_path: resolved absolute root when location is navidrome (must be allowlisted).
    source: "auto" tries Soulseek first when it is set up; a chosen YouTube video always uses YouTube.
    pick: a file chosen in the source picker ({"source": "soulseek", username, filename, size}
    or {"source": "soundcloud", url, title, uploader}); only that file is tried.
    """
    output_format = output_format or DEFAULT_FORMAT
    audio_quality = audio_quality or config.AUDIO_QUALITY
    try:
        if location == "navidrome" and not pick:
            _retry_plans[track_id] = {"provider": metadata_provider, "options": {
                "format": output_format, "quality": audio_quality, "max_retries": max_retries,
                "navidrome_library": navidrome_library_path}}
        svc = metadata_service_for(metadata_provider)
        if svc is None:
            _fail(track_id, "Spotify is not configured")
            return

        upsert_job(track_id, status="processing", message="Fetching track info...", stage="fetching", progress=10)
        track_info = svc.get_track_details(track_id)
        if not track_info:
            _fail(track_id, "Could not fetch track information")
            return
        _job_labels[track_id] = f"{track_info.get('artist')} - {track_info.get('name')}"

        if location == "navidrome" and physical_track_file_exists(
            track_info, location, output_format, navidrome_library_path
        ):
            upsert_job(track_id, status="completed", message="Already in your library", stage="completed",
                       progress=100)
            record_completed_download(track_id, metadata_provider)
            wanted.resolved(track_id, metadata_provider)
            return

        download_path = get_download_path(track_info, job_temp_dir(track_id), output_format)
        print(f"Downloading track {track_id} ({location}): {download_path}")
        if pick:
            _download_picked(track_id, pick, track_info, download_path, output_format, audio_quality,
                             location, navidrome_library_path, metadata_provider)
            return

        # The chosen source first (this request's, else the one saved in Settings), then the others.
        # A YouTube video chosen on the page is downloaded as is.
        available = [s for s, svc in (("soulseek", soulseek_service), ("youtube", youtube_service),
                                      ("soundcloud", soundcloud_service)) if svc]
        order = ["youtube"] if video_id else preferences.source_order(None if source == "auto" else source, available)
        errors: List[str] = []  # why earlier sources weren't used
        for step in order:
            label = preferences.LABELS[step]
            if step == "soulseek":
                result = _from_soulseek(track_id, track_info, download_path)
            elif step == "youtube":
                result = _from_youtube(track_id, track_info, download_path, video_id, output_format,
                                       audio_quality, max_retries)
            else:
                upsert_job(track_id, status="processing", message="Searching SoundCloud and downloading...",
                           stage="downloading", progress=50)
                result = soundcloud_service.search_and_download(
                    track_info, download_path, output_format, audio_quality,
                    progress=lambda msg: upsert_job(track_id, status="processing", message=msg,
                                                    stage="downloading", progress=55),
                )
            if not result.get("success"):
                errors.append(f"{label}: {result.get('error') or 'Unknown error'}")
                print(f"{label} failed for {track_id} ({result.get('error')})")
                continue

            upsert_job(track_id, status="processing", message="Applying metadata...", stage="tagging", progress=85)
            # Soulseek files: replace the uploader's tags, which may belong to another release
            tagged = metadata_service.apply_metadata(result["file_path"], track_info,
                                                     **({"replace": True} if step == "soulseek" else {}))
            details = [f"from {label}"]
            if step == "soulseek":
                details[0] += f", {result['format'].upper()}"
            elif step == "soundcloud":
                details[0] += f", match: \u201c{result.get('match_title')}\u201d"
            if step != order[0] or (step == "youtube" and errors):
                details += errors  # why the chosen source wasn't used
            note = f" ({'; '.join(details)})" if step != "youtube" or errors else ""
            # Shown with the result so a likely wrong match can be checked
            if step == "youtube" and result.get("low_confidence"):
                note += f" (uncertain match: \u201c{result.get('match_title')}\u201d)"
            note += "" if tagged else TAGS_FAILED_NOTE
            fallback = None
            if step != order[0]:
                fallback = {"song": _job_labels.get(track_id) or track_info.get("name") or track_id,
                            "wanted": order[0], "used": step, "reason": errors[0] if errors else ""}
            _deliver(track_id, result["file_path"], track_info, location, navidrome_library_path,
                     note=note, record=(track_id, metadata_provider), fallback=fallback)
            return

        if len(errors) == 1:  # one source tried: its error as is
            errors[0] = errors[0].split(": ", 1)[1]
        _fail(track_id, f"Download failed: {'; '.join(errors) or 'no download source is set up'}")
    except CatalogUnavailable as e:
        _fail(track_id, str(e))
    except Exception as e:
        traceback.print_exc()
        _fail(track_id, f"Error: {e}")


def manual_track_info(md: Dict, job_id: str, yt_info: Dict) -> Dict:
    """Track info from the manual metadata form (validated in the endpoint)."""
    def text(key: str, *alts: str) -> str:
        for k in (key, *alts):
            v = md.get(k)
            if v is not None and str(v).strip():
                return str(v).strip()
        return ""

    artist = text("artist")
    track_number = text("track_number")
    return {
        'id': job_id,
        'name': text("name", "title"),
        'artist': artist,
        # ";" separates artists (as the form says); commas belong to names like "Earth, Wind & Fire"
        'artists': [a.strip() for a in artist.split(";") if a.strip()],
        'album_artist': text("album_artist") or "YouTube",
        'album': text("album", "album_name") or "YouTube",
        'track_number': int(track_number) if track_number.isdigit() else 1,
        'release_date': text("release_date"),
        # The video thumbnail stands in for a cover
        'album_art': yt_info.get('thumbnail') or None,
        'duration_ms': int((yt_info.get('duration') or 0) * 1000),
        'external_url': yt_info.get('webpage_url') or '',
        'preview_url': None,
    }


def reverse_download_and_process(
    job_id: str,
    youtube_url: str,
    location: str,
    track_id: Optional[str],
    metadata: Optional[Dict],
    metadata_provider: str = "deezer",
    navidrome_library_path: Optional[str] = None,
    skip_if_exists: bool = False,
):
    """Worker: download a specific YouTube video and tag it with a catalog track or manual metadata."""
    try:
        upsert_job(job_id, status="processing", message="Extracting YouTube info...", stage="fetching", progress=10)
        yt_info = youtube_service.extract_video_info(youtube_url)
        if not yt_info.get('success'):
            _fail(job_id, f"Failed to read YouTube URL: {yt_info.get('error', 'Unknown error')}")
            return
        video_id = yt_info.get('video_id')
        if not video_id:
            _fail(job_id, "Could not determine YouTube video id")
            return

        if track_id:
            svc = metadata_service_for(metadata_provider)
            if svc is None:
                _fail(job_id, "Spotify is not configured")
                return
            upsert_job(job_id, status="processing", message="Fetching track info...", stage="fetching", progress=20)
            track_info = svc.get_track_details(track_id)
            if not track_info:
                _fail(job_id, "Could not fetch track information")
                return
        else:
            track_info = manual_track_info(metadata or {}, job_id, yt_info)

        if skip_if_exists and physical_track_file_exists(track_info, location, DEFAULT_FORMAT, navidrome_library_path):
            # "completed" so the web UI and album totals treat it as done; API
            # clients can tell a skip by stage == "skipped"
            upsert_job(job_id, status="completed", message="Already in your library, skipped",
                       stage="skipped", progress=100)
            return

        upsert_job(job_id, status="processing", message="Downloading from YouTube...", stage="downloading", progress=40)
        download_path = get_download_path(track_info, job_temp_dir(job_id), DEFAULT_FORMAT)
        download_result = youtube_service.download_by_video_id(video_id, download_path, DEFAULT_FORMAT)
        if not download_result.get('success'):
            _fail(job_id, f"Download failed: {download_result.get('error', 'Unknown error')}")
            return

        upsert_job(job_id, status="processing", message="Applying metadata...", stage="tagging", progress=80)
        tagged = metadata_service.apply_metadata(download_result['file_path'], track_info)
        _deliver(job_id, download_result['file_path'], track_info, location, navidrome_library_path,
                 note="" if tagged else TAGS_FAILED_NOTE,
                 record=(track_id, metadata_provider) if track_id else None)
    except CatalogUnavailable as e:
        _fail(job_id, str(e))
    except Exception as e:
        traceback.print_exc()
        _fail(job_id, f"Error: {e}")


def plan_track_batch(
    batch_id: str,
    title: str,
    artist: str,
    tracks: List[Dict],
    provider: str,
    location: str,
    output_format: str,
    quality: Optional[str],
    max_retries: int,
    navidrome_path: Optional[str],
    kind: str = "album",
    album_artist: Optional[str] = None,
    source: str = "auto",
) -> Dict:
    """Queue every track of an album or playlist that is not downloaded yet; never raises.

    Returns {queued, skipped_library, skipped_inflight, already_running}. If the batch's
    tracks are still downloading from an earlier request, returns already_running=True
    without queueing again, so callers can re-attach to the running jobs.
    batch_id groups the track jobs (album_id column) so their progress can be summed.
    """
    batch_job_id = f"{kind}:{batch_id}"
    previous = get_job(batch_job_id)
    previous_ids = ((previous or {}).get("payload") or {}).get("track_ids")
    if previous_ids:
        agg = get_batch_aggregate(previous_ids)
        if agg.get("status") == "downloading":
            inflight = agg["total_tracks"] - agg["completed_tracks"] - agg["failed_tracks"]
            return {"queued": [], "skipped_library": 0, "skipped_inflight": max(inflight, 0),
                    "already_running": True}

    to_queue: List[Dict] = []
    seen = set()
    skipped_library = skipped_inflight = 0
    for track in tracks:
        if track["id"] in seen:  # playlists can list the same song twice
            continue
        seen.add(track["id"])
        # Use the listing's data instead of one catalog request per track (a 200-track
        # playlist would take minutes and hit Deezer's rate limit). The worker checks
        # again with full details, e.g. the album artist of a playlist track.
        listed = {**track, "album_artist": album_artist} if album_artist else track
        reason = get_duplicate_download_reason(
            track["id"], provider, location, output_format,
            track_info=listed, navidrome_library_path=navidrome_path,
        )
        if reason is None:
            to_queue.append(track)
        elif reason == IN_PROGRESS:
            skipped_inflight += 1
        else:
            skipped_library += 1

    if to_queue:
        upsert_job(
            batch_job_id,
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
        submit_download(
            download_and_process,
            track["id"],
            location,
            None,
            output_format,
            quality,
            provider,
            max_retries,
            navidrome_path,
            source,
        )
    return {"queued": to_queue, "skipped_library": skipped_library,
            "skipped_inflight": skipped_inflight, "already_running": False}


def skip_summary(skipped_library: int, skipped_inflight: int) -> str:
    parts = []
    if skipped_library:
        parts.append(f"{skipped_library} already in library")
    if skipped_inflight:
        parts.append(f"{skipped_inflight} still downloading")
    return ", ".join(parts)


def queue_track_batch(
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
    source: str = "auto",
) -> Dict:
    """Queue an album or playlist for an API request (HTTP 400 when nothing is left to queue)."""
    location = location if location in ["local", "navidrome"] else "local"
    location_msg = "local downloads folder" if location == "local" else "Navidrome server"
    output_format = resolve_format(output_format)
    quality = resolve_quality(quality)
    navidrome_path: Optional[str] = None
    if location == "navidrome":
        navidrome_path = resolve_navidrome_library_path_optional(navidrome_library)

    if not tracks:
        raise HTTPException(status_code=400, detail=f"This {kind} has no tracks that can be downloaded.")

    result = plan_track_batch(
        batch_id, title, artist, tracks, provider, location, output_format, quality,
        clamp_download_retries(max_retries), navidrome_path, kind=kind, album_artist=album_artist,
        source=source,
    )
    if result["already_running"]:
        return {
            "status": "already_running",
            "message": f"'{title}' is already downloading; showing its progress",
            "total_tracks": result["skipped_inflight"],
            "skipped_tracks": 0,
            "queued_track_ids": [],
            "already_running": True,
        }
    to_queue = result["queued"]
    skipped = skip_summary(result["skipped_library"], result["skipped_inflight"])
    if not to_queue:
        if result["skipped_inflight"] and not result["skipped_library"]:
            detail = f"All tracks in this {kind} are still downloading."
        elif result["skipped_inflight"]:
            detail = f"Nothing new to download: {skipped}."
        else:
            detail = f"All tracks in this {kind} are already in your library."
        raise HTTPException(status_code=400, detail=detail)

    return {
        "status": "queued",
        "message": f"Queued {len(to_queue)} track(s) from '{title}' to {location_msg}"
        + (f" ({skipped} skipped)" if skipped else ""),
        "total_tracks": len(to_queue),
        "skipped_tracks": result["skipped_library"] + result["skipped_inflight"],
        "queued_track_ids": [t["id"] for t in to_queue],
    }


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
