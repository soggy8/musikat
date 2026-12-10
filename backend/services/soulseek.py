"""Downloads from Soulseek through slskd's REST API (https://github.com/slskd/slskd).

slskd is a separate Soulseek client (usually its own container). This app asks it
to search, picks the best matching file, has slskd download it, then takes the
finished file from slskd's downloads folder, which both containers share.
"""

import os
import re
import shutil
import threading
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Callable, Dict, List, Optional
from urllib.parse import quote

import requests

import config
from utils.file_handler import primary_album_artist, track_artists

API = "/api/v0"

# Words that mark a different recording than the catalog track, unless its title has them too
# (a radio edit or extended mix is caught by the duration check instead).
VARIANT_WORDS = {
    "live", "remix", "rmx", "instrumental", "karaoke", "acoustic", "cover", "demo", "rehearsal",
    "nightcore", "slowed", "reverb", "sped", "8bit", "acapella", "unplugged",
}
# Catalog title parts that are not in most file names: "(feat. X)", "- 2011 Remaster", "[Explicit]"
_TITLE_NOISE = re.compile(
    r"\s*[\(\[](?:feat\.?|ft\.?|with|explicit|clean)[^\)\]]*[\)\]]"
    r"|\s+-\s+(?:.*\bremaster(?:ed)?\b.*|.*\bversion\b.*|.*\bmono\b.*|.*\bstereo\b.*)$",
    re.IGNORECASE,
)
LOSSLESS = {"flac"}
MIN_LOSSY_KBPS = 320
DURATION_TOLERANCE_SEC = 4
MIN_FILE_BYTES = 500_000
POLL_SEC = 2.0


def _words(text: str) -> List[str]:
    """Lower-case words without accents or apostrophes: "Beyoncé – Don't!" -> ['beyonce', 'dont'].
    Other scripts (CJK, Cyrillic) are kept as they are."""
    text = "".join(c for c in unicodedata.normalize("NFKD", str(text or "")) if not unicodedata.combining(c))
    return re.findall(r"\w+", re.sub(r"['’`]", "", text).lower())


def clean_title(title: str) -> str:
    return _TITLE_NOISE.sub("", str(title or "")).strip() or str(title or "")


def _split_remote(path: str) -> List[str]:
    """Soulseek paths usually use Windows separators."""
    return [p for p in re.split(r"[\\/]+", path or "") if p]


def _ext(f: Dict) -> str:
    ext = (f.get("extension") or "").lower().lstrip(".")
    if not ext:
        parts = _split_remote(f.get("filename", ""))
        ext = Path(parts[-1]).suffix.lower().lstrip(".") if parts else ""
    return ext


def score_file(response: Dict, f: Dict, track_info: Dict, formats: List[str]) -> Optional[float]:
    """How good a search result is for the track; None if it is the wrong song or not good enough."""
    ext = _ext(f)
    if ext not in formats:
        return None
    if (f.get("size") or 0) < MIN_FILE_BYTES:
        return None
    if ext not in LOSSLESS and f.get("bitRate") and f["bitRate"] < MIN_LOSSY_KBPS:
        return None

    parts = _split_remote(f.get("filename", ""))
    if not parts:
        return None
    name_words = set(_words(Path(parts[-1]).stem))
    path_words = set(_words(" ".join(parts)))

    title_words = _words(clean_title(track_info.get("name", "")))
    if not title_words or not set(title_words) <= name_words:
        return None
    artist = (track_artists(track_info) or [primary_album_artist(track_info)])[0]
    if not set(_words(artist)) <= path_words:
        return None
    extra_variants = (name_words & VARIANT_WORDS) - set(_words(track_info.get("name", "")))
    if extra_variants:
        return None

    score = 0.0
    want_sec = (track_info.get("duration_ms") or 0) / 1000
    if want_sec and f.get("length"):
        if abs(f["length"] - want_sec) > DURATION_TOLERANCE_SEC:
            return None
        score += 100
    score += (len(formats) - formats.index(ext)) * 1000
    album_words = set(_words(track_info.get("album", ""))) - {"the", "a", "an"}
    if album_words and album_words <= path_words:
        score += 150
    if response.get("hasFreeUploadSlot"):
        score += 300
    score -= min(response.get("queueLength") or 0, 50) * 5
    score += min((response.get("uploadSpeed") or 0) / 100_000, 100)
    return score


def rank_candidates(responses: List[Dict], track_info: Dict, formats: List[str]) -> List[Dict]:
    """Matching files, best first, one per user (a second file from a user who failed rarely helps)."""
    scored = []
    for r in responses or []:
        for f in r.get("files") or []:
            s = score_file(r, f, track_info, formats)
            if s is not None:
                scored.append((s, r.get("username"), f, r))
    scored.sort(key=lambda x: x[0], reverse=True)
    best, seen = [], set()
    for s, user, f, r in scored:
        if user and user not in seen:
            seen.add(user)
            best.append({"username": user, "filename": f["filename"], "size": f["size"],
                         "extension": _ext(f), "score": s,
                         # Shown in the source picker
                         "length": f.get("length"), "bit_rate": f.get("bitRate"),
                         "bit_depth": f.get("bitDepth"), "sample_rate": f.get("sampleRate"),
                         "free_slot": bool(r.get("hasFreeUploadSlot")), "queue": r.get("queueLength") or 0,
                         "speed": r.get("uploadSpeed") or 0})
    return best


def search_text(track_info: Dict) -> str:
    artist = (track_artists(track_info) or [primary_album_artist(track_info)])[0]
    return " ".join(_words(artist) + _words(clean_title(track_info.get("name", ""))))


def _within(path: str, directory: str) -> bool:
    try:
        Path(os.path.realpath(path)).relative_to(os.path.realpath(directory))
        return True
    except ValueError:
        return False


class SoulseekError(Exception):
    pass


class SoulseekService:
    def __init__(self, url: str, api_key: str, downloads_dir: str):
        self.url = url.rstrip("/")
        self.downloads_dir = downloads_dir
        self.session = requests.Session()
        self.session.headers["X-API-Key"] = api_key
        # slskd runs one search or enqueue call at a time and answers others with 429
        self._lock = threading.Lock()

    # --- HTTP -------------------------------------------------------------
    def _call(self, method: str, path: str, **kwargs) -> requests.Response:
        for attempt in range(6):
            try:
                r = self.session.request(method, f"{self.url}{API}{path}", timeout=15, **kwargs)
            except requests.RequestException as e:
                raise SoulseekError(f"slskd not reachable at {self.url} ({type(e).__name__})") from None
            if r.status_code == 429 and attempt < 5:
                time.sleep(1 + attempt)
                continue
            if r.status_code in (401, 403):
                raise SoulseekError("slskd refused the API key (check SLSKD_API_KEY)")
            return r
        return r

    def _json(self, method: str, path: str, ok=(200, 201), **kwargs):
        r = self._call(method, path, **kwargs)
        if r.status_code not in ok and "must be connected and logged in" in r.text:
            raise SoulseekError("slskd is not logged in to Soulseek (check its Soulseek username and password)")
        if r.status_code not in ok:
            raise SoulseekError(f"slskd {method} {path.split('?')[0]} failed (HTTP {r.status_code}): {r.text[:200]}")
        try:
            return r.json() if r.content else None
        except ValueError:
            return None

    # --- search -----------------------------------------------------------
    def search(self, text: str) -> List[Dict]:
        search_id = str(uuid.uuid4())
        with self._lock:
            self._json("POST", "/searches", json={
                "id": search_id,
                "searchText": text,
                "searchTimeout": config.SOULSEEK_SEARCH_TIMEOUT_SEC * 1000,
                "filterResponses": True,
                "responseLimit": 200,
                "fileLimit": 20000,
            })
        try:
            deadline = time.monotonic() + config.SOULSEEK_SEARCH_TIMEOUT_SEC + 15
            while time.monotonic() < deadline:
                state = self._json("GET", f"/searches/{search_id}") or {}
                if "Completed" in str(state.get("state", "")):
                    break
                time.sleep(POLL_SEC)
            return self._json("GET", f"/searches/{search_id}/responses") or []
        finally:
            try:
                self._call("DELETE", f"/searches/{search_id}")
            except SoulseekError:
                pass

    # --- download ---------------------------------------------------------
    def _transfer_path(self, username: str, transfer_id: str = "") -> str:
        p = f"/transfers/downloads/{quote(username, safe='')}"
        return f"{p}/{quote(transfer_id, safe='')}" if transfer_id else p

    def _enqueue(self, cand: Dict) -> str:
        with self._lock:
            body = self._json("POST", self._transfer_path(cand["username"]),
                              json=[{"filename": cand["filename"], "size": cand["size"]}])
        if isinstance(body, dict):
            if body.get("failed"):
                raise SoulseekError("the peer did not accept the download")
            for t in body.get("enqueued") or []:
                if t.get("id"):
                    return t["id"]
        # Older slskd versions return no body: find the transfer by file name
        listing = self._json("GET", self._transfer_path(cand["username"]), ok=(200,)) or {}
        for d in listing.get("directories") or []:
            for t in d.get("files") or []:
                if t.get("filename") == cand["filename"] and not t.get("removed"):
                    return t["id"]
        raise SoulseekError("slskd did not report the queued download")

    def _remove_transfer(self, username: str, transfer_id: str) -> None:
        try:
            self._call("DELETE", self._transfer_path(username, transfer_id) + "?remove=true")
        except SoulseekError:
            pass

    def _wait(self, cand: Dict, transfer_id: str, progress: Callable[[int, str], None]) -> Dict:
        last_change, last_seen = time.monotonic(), None
        while True:
            t = self._json("GET", self._transfer_path(cand["username"], transfer_id), ok=(200,)) or {}
            state = str(t.get("state", ""))
            if "Completed" in state:
                if "Succeeded" in state:
                    return t
                raise SoulseekError(f"transfer ended: {state}")
            seen = (state, t.get("bytesTransferred"))
            if seen != last_seen:
                last_seen, last_change = seen, time.monotonic()
            elif time.monotonic() - last_change > config.SOULSEEK_STALL_TIMEOUT_SEC:
                raise SoulseekError("the peer stopped sending" if "InProgress" in state else "stuck in the peer's queue")
            pct = t.get("percentComplete")
            if "InProgress" in state and pct is not None:
                progress(int(pct), f"Downloading from Soulseek ({int(pct)}%)...")
            elif "Queued" in state:
                where = f", place {t['placeInQueue']}" if t.get("placeInQueue") else ""
                progress(0, f"Waiting in a Soulseek user's queue{where}...")
            time.sleep(POLL_SEC)

    def _find_local_file(self, cand: Dict, started: float) -> Optional[str]:
        """Where slskd put the finished file. It names folders with a configurable
        pattern and renames on conflicts, so look for the name stem and exact size."""
        parts = _split_remote(cand["filename"])
        stem, ext = Path(parts[-1]).stem, Path(parts[-1]).suffix.lower()
        expected = [os.path.join(self.downloads_dir, *parts[-2:]), os.path.join(self.downloads_dir, parts[-1])]
        for p in expected:
            if _within(p, self.downloads_dir) and os.path.isfile(p) and os.path.getsize(p) == cand["size"]:
                return p
        for root, _dirs, files in os.walk(self.downloads_dir):
            for name in files:
                p = os.path.join(root, name)
                if (name.startswith(stem) and Path(name).suffix.lower() == ext and not os.path.islink(p)
                        and os.path.getsize(p) == cand["size"] and os.path.getmtime(p) >= started - 120):
                    return p
        return None

    def _take_file(self, src: str, dest_base: str) -> str:
        dest = dest_base + Path(src).suffix.lower()
        shutil.copy2(src, dest)
        try:
            os.remove(src)
            parent = os.path.dirname(src)
            if os.path.realpath(parent) != os.path.realpath(self.downloads_dir):
                os.rmdir(parent)  # only when empty
        except OSError:
            pass  # another user's file permissions; slskd's own cleanup can handle it
        return dest

    def download(self, cand: Dict, dest_base: str, progress: Callable[[int, str], None]) -> str:
        started = time.time()
        transfer_id = self._enqueue(cand)
        try:
            self._wait(cand, transfer_id, progress)
        except Exception:
            self._remove_transfer(cand["username"], transfer_id)  # cancels it too
            raise
        src = None
        for _ in range(10):  # slskd moves the file out of "incomplete" right after
            src = self._find_local_file(cand, started)
            if src:
                break
            time.sleep(1)
        self._remove_transfer(cand["username"], transfer_id)
        if not src:
            raise SoulseekError(f"downloaded, but the file is not in SLSKD_DOWNLOADS_DIR ({self.downloads_dir})")
        return self._take_file(src, dest_base)

    # --- the whole step ---------------------------------------------------
    def find(self, track_info: Dict, formats: Optional[List[str]] = None) -> List[Dict]:
        """Matching files on Soulseek, best first (raises SoulseekError)."""
        return rank_candidates(self.search(search_text(track_info)), track_info,
                               formats or config.SOULSEEK_FORMATS)

    def download_one(self, cand: Dict, dest_base: str,
                     progress: Callable[[int, str], None] = lambda p, m: None) -> Dict:
        """Download one file the user picked."""
        try:
            path = self.download(cand, dest_base, progress)
        except SoulseekError as e:
            return {"success": False, "error": str(e)}
        return {"success": True, "file_path": path, "format": _ext(cand), "username": cand["username"]}

    def search_and_download(self, track_info: Dict, dest_base: str,
                            progress: Callable[[int, str], None] = lambda p, m: None,
                            formats: Optional[List[str]] = None) -> Dict:
        """dest_base: staging path without extension; the file keeps its own format.
        formats: file types to take, best first (default SOULSEEK_FORMATS)."""
        try:
            progress(0, "Searching Soulseek...")
            candidates = self.find(track_info, formats)
        except SoulseekError as e:
            return {"success": False, "error": str(e)}
        if not candidates:
            return {"success": False, "error": "no matching file on Soulseek"}
        errors = []
        for cand in candidates[: config.SOULSEEK_MAX_PEERS]:
            try:
                path = self.download(cand, dest_base, progress)
                return {"success": True, "file_path": path, "format": cand["extension"],
                        "username": cand["username"]}
            except SoulseekError as e:
                print(f"Soulseek download from {cand['username']} failed: {e}")
                errors.append(str(e))
        return {"success": False, "error": "; ".join(errors) or "download failed"}
