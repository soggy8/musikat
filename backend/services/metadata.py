import base64
import os
import requests
from mutagen.id3 import ID3, TIT2, TPE1, TPE2, TALB, APIC, TDRC, TRCK, TPOS, TCON, TSRC, USLT
from mutagen.mp3 import MP3
from mutagen.flac import FLAC, Picture
from mutagen.mp4 import MP4, MP4Cover, MP4FreeForm
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis
from typing import Dict
from pathlib import Path

from services.lyrics import fetch_lyrics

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


class MetadataService:
    def __init__(self):
        pass

    def apply_metadata(self, file_path: str, track_info: Dict) -> bool:
        """Apply metadata and album art to audio file"""
        try:
            file_ext = Path(file_path).suffix.lower()
            if 'lyrics' not in track_info:
                track_info = {**track_info, 'lyrics': fetch_lyrics(track_info)}

            if file_ext == '.mp3':
                return self._apply_mp3_metadata(file_path, track_info)
            elif file_ext == '.flac':
                return self._apply_flac_metadata(file_path, track_info)
            elif file_ext == '.m4a':
                return self._apply_m4a_metadata(file_path, track_info)
            elif file_ext in ('.opus', '.ogg'):
                return self._apply_ogg_metadata(file_path, track_info)
            else:
                print(f"Metadata tagging not supported for {file_ext}")
                return False

        except Exception as e:
            print(f"Error applying metadata: {e}")
            return False

    def _download_album_art(self, url: str) -> bytes | None:
        if not url:
            return None
        try:
            response = requests.get(url, timeout=10, headers={'User-Agent': 'Mozilla/5.0'})
            if response.status_code == 200:
                return response.content
        except Exception as e:
            print(f"Error downloading album art: {e}")
        return None

    def _apply_mp3_metadata(self, file_path: str, track_info: Dict) -> bool:
        """Apply metadata to MP3 file"""
        try:
            # Ensure artist names are joined with semicolons
            if 'artist' in track_info and isinstance(track_info.get('artist'), str):
                track_info['artist'] = track_info['artist'].replace(',', ';')

            artist_name = ''
            if 'album_artist' in track_info and isinstance(track_info.get('album_artist'), str):
                track_info['album_artist'] = track_info['album_artist'].replace(',', ';')
                # Extract only the first artist for album artist
                artist_name = track_info['album_artist'].split(';')[0].strip()

            audio = MP3(file_path, ID3=ID3)

            # Add ID3 tag if it doesn't exist
            try:
                audio.add_tags()
            except Exception:
                pass

            # Set basic metadata
            audio['TIT2'] = TIT2(encoding=3, text=track_info.get('name', ''))
            audio['TPE1'] = TPE1(encoding=3, text=track_info.get('artist', ''))
            audio['TPE2'] = TPE2(encoding=3, text=artist_name)
            audio['TALB'] = TALB(encoding=3, text=track_info.get('album', ''))
            audio['TRCK'] = TRCK(encoding=3, text=_number_tag(track_info.get('track_number'), track_info.get('total_tracks')))
            audio['TPOS'] = TPOS(encoding=3, text=str(_int(track_info.get('disc_number')) or 1))

            if track_info.get('release_date'):
                audio['TDRC'] = TDRC(encoding=3, text=str(track_info['release_date'])[:10])
            if track_info.get('genre'):
                audio['TCON'] = TCON(encoding=3, text=track_info['genre'])
            if track_info.get('isrc'):
                audio['TSRC'] = TSRC(encoding=3, text=track_info['isrc'])
            if track_info.get('lyrics'):
                audio.tags.setall('USLT', [USLT(encoding=3, lang='XXX', desc='', text=track_info['lyrics'])])

            # Add album art
            if track_info.get('album_art'):
                art_bytes = self._download_album_art(track_info.get('album_art'))
                if art_bytes:
                    try:
                        audio.tags.add(APIC(
                            encoding=3,
                            mime='image/jpeg',
                            type=3,
                            desc='Cover',
                            data=art_bytes
                        ))
                    except Exception as e:
                        print(f"Error adding album art: {e}")

            audio.save()
            return True

        except Exception as e:
            print(f"Error applying MP3 metadata: {e}")
            return False

    def _apply_flac_metadata(self, file_path: str, track_info: Dict) -> bool:
        """Apply metadata to FLAC file"""
        try:
            audio = FLAC(file_path)

            audio['TITLE'] = track_info.get('name', '')
            audio['ARTIST'] = track_info.get('artist', '')
            audio['ALBUM'] = track_info.get('album', '')
            audio['TRACKNUMBER'] = str(_int(track_info.get('track_number')) or 1)
            audio['DISCNUMBER'] = str(_int(track_info.get('disc_number')) or 1)
            if _int(track_info.get('total_tracks')):
                audio['TRACKTOTAL'] = str(_int(track_info['total_tracks']))
            album_artist = track_info.get('album_artist')
            if isinstance(album_artist, str) and album_artist.strip():
                audio['ALBUMARTIST'] = album_artist.replace(',', ';').split(';')[0].strip()

            if track_info.get('release_date'):
                audio['DATE'] = str(track_info['release_date'])[:10]
            if track_info.get('genre'):
                audio['GENRE'] = track_info['genre']
            if track_info.get('isrc'):
                audio['ISRC'] = track_info['isrc']
            if track_info.get('lyrics'):
                audio['LYRICS'] = track_info['lyrics']

            if track_info.get('album_art'):
                art_bytes = self._download_album_art(track_info.get('album_art'))
                if art_bytes:
                    try:
                        picture = Picture()
                        picture.type = 3  # Cover (front)
                        picture.mime = 'image/jpeg'
                        picture.data = art_bytes
                        audio.add_picture(picture)
                    except Exception as e:
                        print(f"Error adding album art: {e}")

            audio.save()
            return True

        except Exception as e:
            print(f"Error applying FLAC metadata: {e}")
            return False

    def _apply_m4a_metadata(self, file_path: str, track_info: Dict) -> bool:
        """Apply metadata to M4A (MP4) file."""
        try:
            audio = MP4(file_path)

            title = track_info.get('name', '')
            artist = track_info.get('artist', '')
            album = track_info.get('album', '')
            track_number = track_info.get('track_number', 1)
            album_artist = track_info.get('album_artist')

            if isinstance(artist, str):
                # MP4 typically expects a list for artists
                artists = [a.strip() for a in artist.replace(';', ',').split(',') if a.strip()]
            else:
                artists = []

            audio['\xa9nam'] = [title] if title else []
            audio['\xa9ART'] = artists
            audio['\xa9alb'] = [album] if album else []

            if album_artist and isinstance(album_artist, str):
                aa = album_artist.split(',')[0].split(';')[0].strip()
                audio['aART'] = [aa] if aa else []

            # track number is tuple: (track, total)
            audio['trkn'] = [(_int(track_number) or 1, _int(track_info.get('total_tracks')))]
            audio['disk'] = [(_int(track_info.get('disc_number')) or 1, 0)]

            if track_info.get('release_date'):
                audio['\xa9day'] = [str(track_info['release_date'])[:10]]
            if track_info.get('genre'):
                audio['\xa9gen'] = [track_info['genre']]
            if track_info.get('isrc'):
                audio['----:com.apple.iTunes:ISRC'] = [MP4FreeForm(track_info['isrc'].encode('utf-8'))]
            if track_info.get('lyrics'):
                audio['\xa9lyr'] = [track_info['lyrics']]

            # Album art
            art_url = track_info.get('album_art')
            if art_url:
                art_bytes = self._download_album_art(art_url)
                if art_bytes:
                    # Mutagen uses MP4Cover with imageformat
                    cover = MP4Cover(art_bytes, imageformat=MP4Cover.FORMAT_JPEG)
                    audio['covr'] = [cover]

            audio.save()
            return True

        except Exception as e:
            print(f"Error applying M4A metadata: {e}")
            return False

    def _apply_ogg_metadata(self, file_path: str, track_info: Dict) -> bool:
        """Apply Vorbis comments to Opus or Ogg Vorbis files."""
        try:
            try:
                audio = OggOpus(file_path)
            except Exception:
                audio = OggVorbis(file_path)

            audio['TITLE'] = track_info.get('name', '')
            audio['ARTIST'] = track_info.get('artist', '')
            audio['ALBUM'] = track_info.get('album', '')
            audio['TRACKNUMBER'] = str(_int(track_info.get('track_number')) or 1)
            audio['DISCNUMBER'] = str(_int(track_info.get('disc_number')) or 1)
            if _int(track_info.get('total_tracks')):
                audio['TRACKTOTAL'] = str(_int(track_info['total_tracks']))
            album_artist = track_info.get('album_artist')
            if isinstance(album_artist, str) and album_artist.strip():
                audio['ALBUMARTIST'] = album_artist.replace(',', ';').split(';')[0].strip()
            if track_info.get('release_date'):
                audio['DATE'] = str(track_info['release_date'])[:10]
            if track_info.get('genre'):
                audio['GENRE'] = track_info['genre']
            if track_info.get('isrc'):
                audio['ISRC'] = track_info['isrc']
            if track_info.get('lyrics'):
                audio['LYRICS'] = track_info['lyrics']

            art_bytes = self._download_album_art(track_info.get('album_art'))
            if art_bytes:
                picture = Picture()
                picture.type = 3
                picture.mime = 'image/jpeg'
                picture.data = art_bytes
                audio['METADATA_BLOCK_PICTURE'] = [base64.b64encode(picture.write()).decode('ascii')]

            audio.save()
            return True

        except Exception as e:
            print(f"Error applying Ogg metadata: {e}")
            return False
