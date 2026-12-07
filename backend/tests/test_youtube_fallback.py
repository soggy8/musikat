"""Auto-download should skip unavailable videos and try the next confident match."""

from __future__ import annotations

from services.youtube import CONFIDENCE_THRESHOLD, YouTubeService


def _service(monkeypatch, results: dict) -> tuple[YouTubeService, list]:
    svc = YouTubeService.__new__(YouTubeService)
    svc.output_format = "mp3"
    svc.audio_quality = "320"
    tried: list = []
    monkeypatch.setattr(svc, "search_candidates", lambda *a, **k: {
        "success": True,
        "candidates": [
            {"video_id": "v1", "title": "A", "score": CONFIDENCE_THRESHOLD + 20},
            {"video_id": "v2", "title": "B", "score": CONFIDENCE_THRESHOLD + 10},
            {"video_id": "v3", "title": "C", "score": CONFIDENCE_THRESHOLD - 30},
        ],
    })

    def fake_download(video_id, *a, **k):
        tried.append(video_id)
        return results[video_id]

    monkeypatch.setattr(svc, "download_by_video_id", fake_download)
    return svc, tried


def test_unavailable_video_falls_back_to_next_candidate(monkeypatch) -> None:
    svc, tried = _service(monkeypatch, {
        "v1": {"success": False, "error": "ERROR: [youtube] v1: This video is not available"},
        "v2": {"success": True, "file_path": "/tmp/x.mp3"},
    })
    result = svc.search_and_download("Song", "Artist", "/tmp/out.mp3")
    assert result["success"] is True
    assert tried == ["v1", "v2"]


def test_other_errors_are_not_retried_with_other_candidates(monkeypatch) -> None:
    svc, tried = _service(monkeypatch, {
        "v1": {"success": False, "error": "YouTube blocked the request (HTTP 403)."},
    })
    result = svc.search_and_download("Song", "Artist", "/tmp/out.mp3")
    assert result["success"] is False
    assert tried == ["v1"]


def test_is_unavailable_error() -> None:
    assert YouTubeService.is_unavailable_error("ERROR: [youtube] x: Video unavailable")
    assert YouTubeService.is_unavailable_error("This video is not available")
    assert not YouTubeService.is_unavailable_error("HTTP Error 403: Forbidden")


def test_low_score_uses_best_scored_candidate_and_flags_it(monkeypatch) -> None:
    svc, tried = _service(monkeypatch, {
        "v1": {"success": False, "error": "Video unavailable"},
        "v2": {"success": False, "error": "Private video"},
        "v3": {"success": True, "file_path": "/tmp/x.mp3"},
    })
    result = svc.search_and_download("Song", "Artist", "/tmp/out.mp3")
    assert tried == ["v1", "v2", "v3"]
    assert result["success"] and result["low_confidence"] is True


def test_no_candidates_is_an_error_not_a_blind_search(monkeypatch) -> None:
    svc = YouTubeService.__new__(YouTubeService)
    svc.output_format, svc.audio_quality = "mp3", "320"
    monkeypatch.setattr(svc, "search_candidates", lambda *a, **k: {"success": False, "candidates": [], "error": "none"})
    monkeypatch.setattr(svc, "download_by_video_id", lambda *a, **k: (_ for _ in ()).throw(AssertionError))
    assert svc.search_and_download("Song", "Artist", "/tmp/out.mp3") == {"success": False, "error": "none"}


def test_meta_words_removed_only_as_whole_words() -> None:
    svc = YouTubeService.__new__(YouTubeService)
    assert "audioslave" in svc.normalize_text("Audioslave - Like a Stone (Official Audio)")
    assert "official" not in svc.normalize_text("Audioslave - Like a Stone (Official Audio)")


def test_video_id_containing_403_is_not_reported_as_blocked(monkeypatch):
    import yt_dlp

    from services.youtube import YouTubeService

    class FakeYDL:
        def __init__(self, opts):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download=True):
            raise yt_dlp.utils.DownloadError("ERROR: [youtube] ab403cdEFgh: Video unavailable")

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)
    r = YouTubeService().download_by_video_id("ab403cdEFgh", "/tmp/x.m4a", "m4a")
    assert "Video unavailable" in r["error"]
