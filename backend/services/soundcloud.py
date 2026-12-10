"""SoundCloud as a download source, through yt-dlp (no account or API key needed).

Used when YouTube has no match or refuses, or when chosen as the only source.
SoundCloud is full of covers, remixes, DJ sets and 30-second previews of paid
tracks, so a track is only taken when its title and artist words match the
catalog's, it has no extra "live"/"remix"/"cover" words, and both the listed
and the downloaded length are within a few seconds of the catalog's.
"""

from __future__ import annotations

import os
import subprocess
from typing import Callable, Dict, List, Optional

import yt_dlp

from services.soulseek import VARIANT_WORDS, _words, clean_title
from utils.file_handler import primary_album_artist, track_artists

DURATION_TOLERANCE_SEC = 5
MIN_SCORE = 0.65  # same bar as a confident YouTube match
SEARCH_RESULTS = 8
MAX_TRIES = 3


def _audio_length(path: str) -> Optional[float]:
    try:
        import mutagen

        audio = mutagen.File(path)
        if audio and audio.info and audio.info.length:
            return float(audio.info.length)
    except Exception:
        pass
    try:  # what ffmpeg reads from the audio itself
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=30,
        )
        return float(out.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _defragment_m4a(path: str) -> None:
    """SoundCloud's AAC stream is copied as fragmented MP4 with no length in its
    header (players and taggers show 0:00). Rewrite it as a plain MP4, no re-encoding."""
    if not path.lower().endswith(".m4a"):
        return
    tmp = path + ".remux.m4a"
    try:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", path, "-map", "0:a", "-c", "copy",
                        "-movflags", "+faststart", tmp], check=True, capture_output=True, timeout=300)
        os.replace(tmp, path)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"SoundCloud: could not rewrite {path} as plain MP4: {e}")
        if os.path.exists(tmp):
            os.remove(tmp)


class SoundCloudService:
    def __init__(self, youtube_service):
        # Reuses the yt-dlp download/convert code and the match scoring
        self.yt = youtube_service

    def _search(self, query: str) -> List[Dict]:
        opts = self.yt._add_common_opts({"quiet": True, "no_warnings": True, "extract_flat": True})
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"scsearch{SEARCH_RESULTS}:{query}", download=False)
        return [e for e in (info or {}).get("entries") or [] if e]

    def candidates(self, track_info: Dict, entries: List[Dict]) -> List[Dict]:
        """Entries that pass the checks, best first."""
        name = track_info.get("name", "")
        artist = (track_artists(track_info) or [primary_album_artist(track_info)])[0]
        want_title = set(_words(clean_title(name)))
        want_artist = set(_words(artist))
        allowed_variants = set(_words(name)) & VARIANT_WORDS
        expected = (track_info.get("duration_ms") or 0) / 1000

        out = []
        for rank, e in enumerate(entries, start=1):
            title = e.get("title") or ""
            uploader = e.get("uploader") or e.get("channel") or ""
            title_words = set(_words(title))
            if not want_title or not want_title <= title_words:
                continue
            if want_artist and not want_artist <= (title_words | set(_words(uploader))):
                continue
            if (title_words & VARIANT_WORDS) - allowed_variants:
                continue
            duration = e.get("duration")
            if expected and duration and abs(float(duration) - expected) > DURATION_TOLERANCE_SEC:
                continue
            url = e.get("url") or e.get("webpage_url")
            if not url:
                continue
            score = self.yt.calculate_match_score(
                title, uploader, name, artist, track_info=track_info, rank=rank, source="soundcloud",
                yt_duration_seconds=int(duration) if duration else None,
            )
            if score >= MIN_SCORE:
                out.append({"url": url, "title": title, "uploader": uploader, "score": round(score, 3),
                            "duration": int(duration) if duration else None,
                            "page_url": e.get("webpage_url") or url})
        out.sort(key=lambda c: c["score"], reverse=True)
        return out

    def find(self, track_info: Dict) -> List[Dict]:
        """Matching SoundCloud tracks, best first."""
        artist = (track_artists(track_info) or [primary_album_artist(track_info)])[0]
        query = " ".join(_words(artist) + _words(clean_title(track_info.get("name", ""))))
        return self.candidates(track_info, self._search(query))

    def download_one(self, c: Dict, track_info: Dict, output_path: str, output_format: str,
                     audio_quality: Optional[str] = None) -> Dict:
        """Download one track (c: url, title, uploader) and check it is the whole song."""
        result = self.yt.download_url(c["url"], output_path, output_format, audio_quality)
        if not result.get("success"):
            return {"success": False, "error": result.get("error") or "download failed"}
        path = result["file_path"]
        _defragment_m4a(path)
        length = _audio_length(path)
        expected = (track_info.get("duration_ms") or 0) / 1000
        # Paid ("Go+") tracks download as a 30-second preview
        if expected and (length is None or abs(length - expected) > DURATION_TOLERANCE_SEC):
            os.remove(path)
            return {"success": False,
                    "error": "only a short preview is free on SoundCloud" if length and length < expected / 2
                    else "the SoundCloud file has the wrong length"}
        title = f"{c.get('title') or c['url']}" + (f" ({c['uploader']})" if c.get("uploader") else "")
        return {"success": True, "file_path": path, "match_title": title, "url": c["url"]}

    def search_and_download(
        self,
        track_info: Dict,
        output_path: str,
        output_format: str,
        audio_quality: Optional[str] = None,
        progress: Optional[Callable[[str], None]] = None,
    ) -> Dict:
        try:
            found = self.find(track_info)
        except Exception as e:
            return {"success": False, "error": f"SoundCloud search failed: {e}"}
        if not found:
            return {"success": False, "error": "no matching track on SoundCloud"}

        error = "no matching track on SoundCloud"
        for c in found[:MAX_TRIES]:
            if progress:
                progress(f"Downloading from SoundCloud: {c['title']}")
            result = self.download_one(c, track_info, output_path, output_format, audio_quality)
            if result.get("success"):
                return result
            error = result.get("error") or error
        return {"success": False, "error": error}
