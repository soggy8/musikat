import os
import re
from pathlib import Path
from typing import Dict, List

# Most filesystems allow 255 bytes per name; leave room for " (12).flac" and similar.
MAX_NAME_BYTES = 200


def sanitize_filename(name: str, fallback: str = "Unknown") -> str:
    """Make a catalog string safe to use as one file or folder name.

    Removes path separators and characters Windows/SMB shares reject, control
    characters, and leading/trailing dots and spaces (so "..", "." or "Album."
    can never name a parent folder or an invalid Windows folder). Truncates to
    MAX_NAME_BYTES of UTF-8 without splitting a character.
    """
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]', '', str(name or ''))
    name = re.sub(r'\s+', ' ', name).strip(' .')
    encoded = name.encode('utf-8')
    if len(encoded) > MAX_NAME_BYTES:
        name = encoded[:MAX_NAME_BYTES].decode('utf-8', 'ignore').strip(' .')
    return name or fallback


def track_artists(track_info: Dict) -> List[str]:
    """Track artists as a list. Prefers the catalog's list, because splitting the
    display string on commas breaks names like "Tyler, The Creator"."""
    artists = track_info.get('artists')
    if isinstance(artists, list) and any(str(a).strip() for a in artists):
        return [str(a).strip() for a in artists if str(a).strip()]
    raw = str(track_info.get('artist') or '')
    return [a.strip() for a in re.split(r'[;,]', raw) if a.strip()]


def primary_album_artist(track_info: Dict) -> str:
    """The one artist used for the library folder and the album-artist tag."""
    album_artists = track_info.get('album_artists')
    if isinstance(album_artists, list) and album_artists and str(album_artists[0]).strip():
        return str(album_artists[0]).strip()
    raw = track_info.get('album_artist')
    if isinstance(raw, str) and raw.strip():
        # Only ";" separates artists here: "Earth, Wind & Fire" is one name
        return raw.split(';')[0].strip() or raw.strip()
    artists = track_artists(track_info)
    return artists[0] if artists else 'Unknown Artist'


def get_download_path(track_info: dict, base_dir: str, extension: str = "mp3") -> str:
    """Staging path for a download: <base_dir>/<Artist> - <Title>.<ext>"""
    artist = sanitize_filename(track_info.get('artist'), 'Unknown Artist')
    title = sanitize_filename(track_info.get('name'), 'Unknown Title')
    Path(base_dir).mkdir(parents=True, exist_ok=True)
    return os.path.join(base_dir, f"{artist} - {title}.{extension}")
