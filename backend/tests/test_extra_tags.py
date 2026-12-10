"""MusicBrainz recording IDs and ReplayGain in every output format."""

from __future__ import annotations

import shutil
import subprocess

import pytest
from mutagen.flac import FLAC
from mutagen.id3 import ID3
from mutagen.mp4 import MP4
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis

from services import metadata as metadata_module
from services import musicbrainz, replaygain
from services.metadata import MetadataService

MBID = "e83bc6ba-eff9-412c-8c11-5153672f25e7"
TRACK = {"name": "Midnight City", "artist": "M83", "album": "Hurry Up", "isrc": "GB55H1100002",
         "duration_ms": 3000, "lyrics": ""}
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


@pytest.fixture
def tagging(monkeypatch):
    monkeypatch.setattr(metadata_module.config, "MUSICBRAINZ_IDS_ENABLED", True)
    monkeypatch.setattr(metadata_module.config, "REPLAYGAIN_ENABLED", True)
    monkeypatch.setattr(musicbrainz, "recording_id", lambda *a, **k: MBID)


def tone(path, codec):
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=3", *codec, str(path)],
                   check=True)
    return str(path)


@needs_ffmpeg
def test_mp3(tmp_path, tagging):
    f = tone(tmp_path / "a.mp3", ["-c:a", "libmp3lame"])
    assert MetadataService().apply_metadata(f, dict(TRACK))
    tags = ID3(f)
    assert tags.getall("UFID")[0].owner == "http://musicbrainz.org"
    assert tags.getall("UFID")[0].data == MBID.encode()
    gain = tags.getall("TXXX:REPLAYGAIN_TRACK_GAIN")[0].text[0]
    assert gain.endswith(" dB") and 2 < float(gain.split()[0]) < 7  # a quiet test tone needs boosting
    assert 0 < float(tags.getall("TXXX:REPLAYGAIN_TRACK_PEAK")[0].text[0]) <= 1


@needs_ffmpeg
def test_m4a(tmp_path, tagging):
    f = tone(tmp_path / "a.m4a", ["-c:a", "aac"])
    assert MetadataService().apply_metadata(f, dict(TRACK))
    tags = MP4(f)
    assert bytes(tags["----:com.apple.iTunes:MusicBrainz Track Id"][0]) == MBID.encode()
    assert bytes(tags["----:com.apple.iTunes:replaygain_track_gain"][0]).endswith(b" dB")


@needs_ffmpeg
@pytest.mark.parametrize("ext,codec,reader", [
    ("flac", ["-c:a", "flac"], FLAC),
    ("ogg", ["-c:a", "libvorbis"], OggVorbis),
])
def test_vorbis_formats(tmp_path, tagging, ext, codec, reader):
    f = tone(tmp_path / f"a.{ext}", codec)
    assert MetadataService().apply_metadata(f, dict(TRACK))
    tags = reader(f)
    assert tags["MUSICBRAINZ_TRACKID"] == [MBID]
    assert tags["REPLAYGAIN_TRACK_GAIN"][0].endswith(" dB")


@needs_ffmpeg
def test_opus_also_gets_r128_gain(tmp_path, tagging):
    f = tone(tmp_path / "a.opus", ["-c:a", "libopus"])
    assert MetadataService().apply_metadata(f, dict(TRACK))
    tags = OggOpus(f)
    rg = float(tags["REPLAYGAIN_TRACK_GAIN"][0].split()[0])
    # Same loudness, 5 dB lower reference, in 1/256 dB steps
    assert abs(int(tags["R128_TRACK_GAIN"][0]) / 256 - (rg - 5)) < 0.05


@needs_ffmpeg
def test_switched_off(tmp_path, monkeypatch):
    monkeypatch.setattr(metadata_module.config, "MUSICBRAINZ_IDS_ENABLED", False)
    monkeypatch.setattr(metadata_module.config, "REPLAYGAIN_ENABLED", False)
    called = []
    monkeypatch.setattr(musicbrainz, "recording_id", lambda *a, **k: called.append(1))
    f = tone(tmp_path / "a.flac", ["-c:a", "flac"])
    assert MetadataService().apply_metadata(f, dict(TRACK))
    tags = FLAC(f)
    assert "MUSICBRAINZ_TRACKID" not in tags and "REPLAYGAIN_TRACK_GAIN" not in tags and not called


@needs_ffmpeg
def test_silence_gets_no_gain(tmp_path):
    f = tmp_path / "s.flac"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=44100", "-t", "2", "-c:a", "flac", str(f)],
                   check=True)
    assert replaygain.measure(str(f)) is None


def rec(id_, title, artist, length):
    return {"id": id_, "title": title, "length": length, "artist-credit": [{"name": artist}]}


def test_pick_recording():
    recs = [
        rec("live", "Midnight City (Live)", "M83", 250_000),
        rec("cover", "Midnight City", "Somebody", 243_000),
        rec("edit", "Midnight City", "M83", 200_000),
        rec("lp", "Midnight City", "M83", 243_278),
        rec("remaster", "Midnight City (Remastered)", "M83", 244_000),
    ]
    assert musicbrainz.pick_recording(recs, "Midnight City", ["M83"], 243_000) == "lp"
    assert musicbrainz.pick_recording(recs, "Wait", ["M83"], 243_000) is None
    assert musicbrainz.pick_recording([rec("x", "Song", "A", None)], "Song", ["A"], 0) == "x"


def test_lookup_retries_once_when_busy_and_caches(monkeypatch):
    musicbrainz._cache.clear()
    monkeypatch.setattr(musicbrainz, "MIN_INTERVAL_SEC", 0)
    monkeypatch.setattr(musicbrainz.time, "sleep", lambda s: None)
    answers = [(503, {"error": "busy"}), (200, {"recordings": [rec("lp", "Hey", "Pixies", 211_000)]})]
    calls = []

    class Resp:
        def __init__(self, code, data):
            self.status_code, self._data = code, data

        def json(self):
            return self._data

    def get(url, params=None, timeout=None, headers=None):
        calls.append((url, headers["User-Agent"]))
        return Resp(*answers[len(calls) - 1])

    monkeypatch.setattr(musicbrainz.requests, "get", get)
    assert musicbrainz.recording_id("usabc1234567", "Hey", ["Pixies"], 211_500) == "lp"
    assert musicbrainz.recording_id("USABC1234567", "Hey", ["Pixies"], 211_500) == "lp"
    assert len(calls) == 2 and calls[0][0].endswith("/isrc/USABC1234567")
    assert "github.com/soggy8/musikat" in calls[0][1]
