"""The service objects shared by the API routes and the download workers."""

from typing import Optional

from services.deezer import DeezerService
from services.metadata import MetadataService
from services.navidrome import NavidromeService
from services.spotify import SpotifyService
from services.youtube import YouTubeService

deezer_service = DeezerService()


try:
    spotify_service = SpotifyService()
except Exception as e:
    print(f"Spotify not available (optional): {e}")
    spotify_service = None


youtube_service = YouTubeService()


metadata_service = MetadataService()


navidrome_service = NavidromeService()


def metadata_service_for(provider: str) -> Optional[object]:
    """The catalog service for "deezer" or "spotify"; None when Spotify is not configured."""
    return deezer_service if provider == "deezer" else spotify_service
