import hashlib
import secrets
from pathlib import Path
from typing import Dict, Optional

import requests

import config
from utils.file_handler import primary_album_artist, sanitize_filename


class NavidromeService:
    def __init__(self):
        self.music_path = config.NAVIDROME_MUSIC_PATH
        self.api_url = (config.NAVIDROME_API_URL or "").rstrip("/")
        self.username = config.NAVIDROME_USERNAME
        self.password = config.NAVIDROME_PASSWORD

    def _album_dir(self, track_info: Dict, library_root: Optional[str]) -> Path:
        """<root>/<Album artist>/<Album>"""
        root = Path(library_root or self.music_path)
        artist = sanitize_filename(primary_album_artist(track_info), "Unknown Artist")
        album = sanitize_filename(track_info.get("album"), "Unknown Album")
        return root / artist / album

    @staticmethod
    def _stem(track_info: Dict) -> str:
        return sanitize_filename(track_info.get("name"), "Unknown Title")

    def get_target_path(self, track_info: Dict, file_extension: str, library_root: Optional[str] = None) -> Path:
        """Free path for a track under a configured Navidrome music root (numbered if taken)."""
        target_dir = self._album_dir(track_info, library_root)
        target_dir.mkdir(parents=True, exist_ok=True)
        ext = file_extension.lstrip(".")
        stem = self._stem(track_info)
        target_path = target_dir / f"{stem}.{ext}"
        counter = 1
        while target_path.exists():
            target_path = target_dir / f"{stem} ({counter}).{ext}"
            counter += 1
        return target_path

    def track_file_exists(self, track_info: Dict, file_extension: str, library_root: Optional[str] = None) -> bool:
        """True if a file for this track already exists under the given root (incl. numbered duplicates)."""
        target_dir = self._album_dir(track_info, library_root)
        if not target_dir.is_dir():
            return False
        stem = self._stem(track_info)
        ext = file_extension.lstrip(".")
        if (target_dir / f"{stem}.{ext}").is_file():
            return True
        return any((target_dir / f"{stem} ({n}).{ext}").is_file() for n in range(1, 100))

    def finalize_track(self, file_path: str) -> Dict:
        """Ask Navidrome to rescan so the new file shows up.

        success is False only when a scan was attempted and failed; Navidrome also
        picks up new files on its own scheduled scan / file watcher.
        """
        if not (self.api_url and self.username and self.password):
            return {"success": True, "target_path": file_path, "scan": "not configured"}
        error = self._trigger_scan()
        if error:
            return {"success": False, "target_path": file_path, "error": error}
        return {"success": True, "target_path": file_path, "scan": "started"}

    def _trigger_scan(self) -> Optional[str]:
        """Start a library scan via the Subsonic API. Returns an error message, or None.

        Uses token auth (md5(password + salt)) so the password is never sent in the URL.
        """
        salt = secrets.token_hex(8)
        # MD5 is what the Subsonic protocol requires; marked so FIPS-mode Python allows it
        token = hashlib.md5((self.password + salt).encode("utf-8"), usedforsecurity=False).hexdigest()
        params = {"u": self.username, "t": token, "s": salt, "v": "1.16.1", "c": "musikat", "f": "json"}
        try:
            response = requests.get(f"{self.api_url}/rest/startScan.view", params=params, timeout=10)
        except requests.RequestException as e:
            # Never include str(e): it contains the request URL, and the token and
            # salt in it are enough to log in to Navidrome.
            if isinstance(e, requests.Timeout):
                reason = "timed out"
            elif isinstance(e, requests.ConnectionError):
                reason = "could not connect"
            else:
                reason = type(e).__name__
            return f"Navidrome not reachable at {self.api_url} ({reason})"
        if response.status_code != 200:
            return f"Navidrome scan request failed (HTTP {response.status_code})"
        try:
            body = response.json().get("subsonic-response", {})
        except ValueError:
            return "Navidrome returned an unexpected response"
        if body.get("status") != "ok":
            err = body.get("error") or {}
            # Code 50: user is not an admin; 40: wrong username or password
            return f"Navidrome refused the scan: {err.get('message') or 'unknown error'}"
        return None
