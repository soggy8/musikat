"""Tags written by MetadataService: disc/track numbers, full date, genre, ISRC."""

from __future__ import annotations

import shutil
import subprocess

import pytest
from mutagen.flac import FLAC
from mutagen.id3 import ID3
from mutagen.mp4 import MP4
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis

from services.metadata import MetadataService

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")

TRACK = {
    "name": "Song",
    "artist": "Lead, Guest",
    "album_artist": "Various Artists",
    "album": "Comp",
    "track_number": 3,
    "total_tracks": 12,
    "disc_number": 2,
    "release_date": "2020-05-01",
    "genre": "Electro",
    "isrc": "USRC17607839",
    "lyrics": "[00:01.00] La la",
}


def _silence(path, codec_args):
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
         "-t", "0.2", *codec_args, str(path)],
        check=True,
    )


def test_mp3_tags(tmp_path):
    f = tmp_path / "a.mp3"
    _silence(f, ["-c:a", "libmp3lame"])
    assert MetadataService().apply_metadata(str(f), dict(TRACK))
    tags = ID3(f)
    assert str(tags["TRCK"]) == "3/12"
    assert str(tags["TPOS"]) == "2"
    assert str(tags["TPE2"]) == "Various Artists"
    assert str(tags["TDRC"]) == "2020-05-01"
    assert str(tags["TCON"]) == "Electro"
    assert str(tags["TSRC"]) == "USRC17607839"
    assert tags.getall("USLT")[0].text == "[00:01.00] La la"


def test_flac_tags(tmp_path):
    f = tmp_path / "a.flac"
    _silence(f, ["-c:a", "flac"])
    assert MetadataService().apply_metadata(str(f), dict(TRACK))
    tags = FLAC(f)
    assert tags["DISCNUMBER"] == ["2"]
    assert tags["TRACKTOTAL"] == ["12"]
    assert tags["ALBUMARTIST"] == ["Various Artists"]
    assert tags["GENRE"] == ["Electro"]
    assert tags["ISRC"] == ["USRC17607839"]
    assert tags["LYRICS"] == ["[00:01.00] La la"]


def test_m4a_tags(tmp_path):
    f = tmp_path / "a.m4a"
    _silence(f, ["-c:a", "aac"])
    assert MetadataService().apply_metadata(str(f), dict(TRACK))
    tags = MP4(f)
    assert tags["trkn"] == [(3, 12)]
    assert tags["disk"] == [(2, 0)]
    assert tags["\xa9day"] == ["2020-05-01"]
    assert tags["\xa9gen"] == ["Electro"]
    assert bytes(tags["----:com.apple.iTunes:ISRC"][0]) == b"USRC17607839"
    assert tags["\xa9lyr"] == ["[00:01.00] La la"]


@pytest.mark.parametrize("ext,codec,reader", [("opus", "libopus", OggOpus), ("ogg", "libvorbis", OggVorbis)])
def test_ogg_tags(tmp_path, ext, codec, reader):
    f = tmp_path / f"a.{ext}"
    _silence(f, ["-c:a", codec])
    assert MetadataService().apply_metadata(str(f), dict(TRACK))
    tags = reader(f)
    assert tags["TITLE"] == ["Song"]
    assert tags["DISCNUMBER"] == ["2"]
    assert tags["ALBUMARTIST"] == ["Various Artists"]
