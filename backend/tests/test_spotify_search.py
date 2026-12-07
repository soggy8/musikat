"""Spotify search paging (Development Mode apps reject limit > 10)."""

from __future__ import annotations

from services.spotify import SEARCH_PAGE_SIZE, SpotifyService


def _album(i: int) -> dict:
    return {
        "id": f"a{i}",
        "name": f"Album {i}",
        "artists": [{"name": "Artist"}],
        "images": [],
        "external_urls": {"spotify": f"https://open.spotify.com/album/a{i}"},
    }


class FakeClient:
    def __init__(self, total: int):
        self.total = total
        self.calls = []

    def search(self, q, type, limit, offset, market=None):
        if limit > SEARCH_PAGE_SIZE:
            raise RuntimeError("http status: 400 - Invalid limit")
        self.calls.append((limit, offset))
        end = min(offset + limit, self.total)
        items = [_album(i) for i in range(offset, end)]
        return {f"{type}s": {"items": items, "next": "x" if end < self.total else None}}


def _service(total: int) -> SpotifyService:
    svc = SpotifyService.__new__(SpotifyService)  # skip credential setup
    svc.client = FakeClient(total)
    return svc


def test_search_albums_pages_in_chunks_of_ten() -> None:
    svc = _service(total=100)
    albums = svc.search_albums("q", limit=20)
    assert [a["id"] for a in albums] == [f"a{i}" for i in range(20)]
    assert svc.client.calls == [(10, 0), (10, 10)]


def test_search_stops_when_results_run_out() -> None:
    svc = _service(total=13)
    albums = svc.search_albums("q", limit=20)
    assert len(albums) == 13
    assert svc.client.calls == [(10, 0), (10, 10)]


def test_search_small_limit_single_request() -> None:
    svc = _service(total=100)
    assert len(svc.search_albums("q", limit=5)) == 5
    assert svc.client.calls == [(5, 0)]
