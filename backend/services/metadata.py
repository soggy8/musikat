import base64
from pathlib import Path
from typing import Dict, Optional

import mutagen
import requests
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TPOS, TRCK, TSRC, TXXX, UFID, USLT
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4, MP4Cover, MP4FreeForm
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis

import config
from services import musicbrainz, replaygain
from services.lyrics import fetch_lyrics
from utils.file_handler import primary_album_artist, track_artists


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _number_tag(number, total) -> str:
    """'3/12' when the total is known, otherwise '3'."""
    n = _int(number) or 1
    t = _int(total)
    return f"{n}/{t}" if t >= n else str(n)


MAX_COVER_BYTES = 10 * 1024 * 1024


def _image_mime(data: bytes) -> Optional[str]:
    """MIME type for JPEG or PNG data; None for anything else (WebP, HTML error
    pages), which cover tags in MP3/M4A files don't support."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    return None


class MetadataService:
    def apply_metadata(self, file_path: str, track_info: Dict, replace: bool = False) -> bool:
        """Write tags, cover art and lyrics. Never modifies track_info.

        replace: remove the file's existing tags first (files from Soulseek carry the
        uploader's tags, which can name another release or hold stale IDs)."""
        file_ext = Path(file_path).suffix.lower()
        writers = {
            ".mp3": self._apply_mp3_metadata,
            ".flac": self._apply_flac_metadata,
            ".m4a": self._apply_m4a_metadata,
            ".opus": self._apply_ogg_metadata,
            ".ogg": self._apply_ogg_metadata,
        }
        writer = writers.get(file_ext)
        if writer is None:
            print(f"Metadata tagging not supported for {file_ext}")
            return False
        try:
            tags = self._collect(track_info)
            tags["replaygain"] = replaygain.measure(file_path) if config.REPLAYGAIN_ENABLED else None
            if replace:
                self._clear_tags(file_path)
            writer(file_path, tags)
            return True
        except Exception as e:
            print(f"Error applying metadata to {file_path}: {e}")
            return False

    @staticmethod
    def _clear_tags(file_path: str) -> None:
        audio = mutagen.File(file_path)
        if audio is None:
            return
        if isinstance(audio, FLAC):
            audio.clear_pictures()
        if audio.tags is not None:
            audio.tags.clear()
        audio.save()

    def _collect(self, track_info: Dict) -> Dict:
        """Normalized tag values shared by every format."""
        lyrics = track_info["lyrics"] if "lyrics" in track_info else fetch_lyrics(track_info)
        return {
            "title": str(track_info.get("name") or ""),
            "artists": track_artists(track_info),
            "album_artist": primary_album_artist(track_info),
            "album": str(track_info.get("album") or ""),
            "track": _int(track_info.get("track_number")) or 1,
            "total": _int(track_info.get("total_tracks")),
            "disc": _int(track_info.get("disc_number")) or 1,
            "date": str(track_info.get("release_date") or "")[:10],
            "genre": track_info.get("genre") or "",
            "isrc": track_info.get("isrc") or "",
            "mbid": self._recording_id(track_info),
            "lyrics": lyrics or "",
            "art": self._download_album_art(track_info.get("album_art")),
        }

    @staticmethod
    def _recording_id(track_info: Dict) -> str:
        if not config.MUSICBRAINZ_IDS_ENABLED or not track_info.get("isrc"):
            return ""
        try:
            return musicbrainz.recording_id(
                track_info["isrc"], str(track_info.get("name") or ""), track_artists(track_info),
                _int(track_info.get("duration_ms")),
            ) or ""
        except Exception as e:
            print(f"MusicBrainz lookup failed: {e}")
            return ""

    @staticmethod
    def _gain_text(t: Dict) -> Optional[tuple]:
        """("-8.70 dB", "0.988553") for the REPLAYGAIN_TRACK_* tags."""
        rg = t.get("replaygain")
        return (f"{rg[0]:.2f} dB", f"{rg[1]:.6f}") if rg else None

    def _download_album_art(self, url: Optional[str]) -> Optional[bytes]:
        if not url or not str(url).startswith(("http://", "https://")):
            return None
        try:
            response = requests.get(url, timeout=10, headers={"User-Agent": "Mozilla/5.0"}, stream=True)
            if response.status_code != 200:
                return None
            data = response.raw.read(MAX_COVER_BYTES + 1, decode_content=True)
            if len(data) > MAX_COVER_BYTES:
                print(f"Album art too large, skipped: {url}")
                return None
            if _image_mime(data) is None:
                print(f"Album art is not a JPEG or PNG image, skipped: {url}")
                return None
            return data
        except Exception as e:
            print(f"Error downloading album art: {e}")
        return None

    def _apply_mp3_metadata(self, file_path: str, t: Dict) -> None:
        audio = MP3(file_path, ID3=ID3)
        if audio.tags is None:
            audio.add_tags()
        tags = audio.tags
        tags.setall("TIT2", [TIT2(encoding=3, text=t["title"])])
        # ID3v2.4 multi-value frame; Navidrome and most players split it into artists
        tags.setall("TPE1", [TPE1(encoding=3, text=t["artists"])])
        tags.setall("TPE2", [TPE2(encoding=3, text=t["album_artist"])])
        tags.setall("TALB", [TALB(encoding=3, text=t["album"])])
        tags.setall("TRCK", [TRCK(encoding=3, text=_number_tag(t["track"], t["total"]))])
        tags.setall("TPOS", [TPOS(encoding=3, text=str(t["disc"]))])
        if t["date"]:
            tags.setall("TDRC", [TDRC(encoding=3, text=t["date"])])
        if t["genre"]:
            tags.setall("TCON", [TCON(encoding=3, text=t["genre"])])
        if t["isrc"]:
            tags.setall("TSRC", [TSRC(encoding=3, text=t["isrc"])])
        if t["lyrics"]:
            tags.setall("USLT", [USLT(encoding=3, lang="XXX", desc="", text=t["lyrics"])])
        if t["mbid"]:
            # Where Picard and Navidrome keep the MusicBrainz recording ID
            tags.setall("UFID", [UFID(owner="http://musicbrainz.org", data=t["mbid"].encode("ascii"))])
        gain = self._gain_text(t)
        if gain:
            tags.setall("TXXX:REPLAYGAIN_TRACK_GAIN", [TXXX(encoding=3, desc="REPLAYGAIN_TRACK_GAIN", text=gain[0])])
            tags.setall("TXXX:REPLAYGAIN_TRACK_PEAK", [TXXX(encoding=3, desc="REPLAYGAIN_TRACK_PEAK", text=gain[1])])
        if t["art"]:
            # setall replaces an existing cover instead of adding a second one
            tags.setall("APIC", [APIC(encoding=3, mime=_image_mime(t["art"]), type=3, desc="Cover", data=t["art"])])
        audio.save()

    @staticmethod
    def _vorbis_comments(audio, t: Dict) -> None:
        """Shared by FLAC, Opus and Ogg Vorbis."""
        audio["TITLE"] = t["title"]
        audio["ARTIST"] = t["artists"]
        audio["ALBUMARTIST"] = t["album_artist"]
        audio["ALBUM"] = t["album"]
        audio["TRACKNUMBER"] = str(t["track"])
        audio["DISCNUMBER"] = str(t["disc"])
        if t["total"]:
            audio["TRACKTOTAL"] = str(t["total"])
        for key, value in (("DATE", t["date"]), ("GENRE", t["genre"]), ("ISRC", t["isrc"]), ("LYRICS", t["lyrics"]),
                           ("MUSICBRAINZ_TRACKID", t.get("mbid"))):
            if value:
                audio[key] = value
        gain = MetadataService._gain_text(t)
        if gain:
            audio["REPLAYGAIN_TRACK_GAIN"], audio["REPLAYGAIN_TRACK_PEAK"] = gain

    @staticmethod
    def _picture(data: bytes) -> Picture:
        picture = Picture()
        picture.type = 3  # Cover (front)
        picture.mime = _image_mime(data)
        picture.data = data
        return picture

    def _apply_flac_metadata(self, file_path: str, t: Dict) -> None:
        audio = FLAC(file_path)
        self._vorbis_comments(audio, t)
        if t["art"]:
            audio.clear_pictures()
            audio.add_picture(self._picture(t["art"]))
        audio.save()

    def _apply_ogg_metadata(self, file_path: str, t: Dict) -> None:
        try:
            audio = OggOpus(file_path)
        except Exception:
            audio = OggVorbis(file_path)
        self._vorbis_comments(audio, t)
        if isinstance(audio, OggOpus) and t.get("replaygain"):
            # Opus players read R128_TRACK_GAIN (relative to -23 LUFS) rather than ReplayGain
            audio["R128_TRACK_GAIN"] = replaygain.opus_r128_gain(t["replaygain"][2])
        if t["art"]:
            audio["METADATA_BLOCK_PICTURE"] = [base64.b64encode(self._picture(t["art"]).write()).decode("ascii")]
        audio.save()

    def _apply_m4a_metadata(self, file_path: str, t: Dict) -> None:
        audio = MP4(file_path)
        audio["\xa9nam"] = [t["title"]]
        audio["\xa9ART"] = t["artists"]
        audio["aART"] = [t["album_artist"]]
        audio["\xa9alb"] = [t["album"]]
        audio["trkn"] = [(t["track"], t["total"])]
        audio["disk"] = [(t["disc"], 0)]
        if t["date"]:
            audio["\xa9day"] = [t["date"]]
        if t["genre"]:
            audio["\xa9gen"] = [t["genre"]]
        if t["isrc"]:
            audio["----:com.apple.iTunes:ISRC"] = [MP4FreeForm(t["isrc"].encode("utf-8"))]
        if t["lyrics"]:
            audio["\xa9lyr"] = [t["lyrics"]]
        if t["mbid"]:
            audio["----:com.apple.iTunes:MusicBrainz Track Id"] = [MP4FreeForm(t["mbid"].encode("ascii"))]
        gain = self._gain_text(t)
        if gain:
            audio["----:com.apple.iTunes:replaygain_track_gain"] = [MP4FreeForm(gain[0].encode("ascii"))]
            audio["----:com.apple.iTunes:replaygain_track_peak"] = [MP4FreeForm(gain[1].encode("ascii"))]
        if t["art"]:
            fmt = MP4Cover.FORMAT_PNG if _image_mime(t["art"]) == "image/png" else MP4Cover.FORMAT_JPEG
            audio["covr"] = [MP4Cover(t["art"], imageformat=fmt)]
        audio.save()
