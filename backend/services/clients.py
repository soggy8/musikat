"""The service objects shared by the API routes and the download workers."""

from typing import Optional

import config

from services.deezer import DeezerService
from services.droploud import DroploudService
from services.itunes import ITunesService
from services.metadata import MetadataService
from services.navidrome import NavidromeService
from services.soulseek import SoulseekService
from services.soundcloud import SoundCloudService
from services.spotify import SpotifyService
from services.youtube import YouTubeService

deezer_service = DeezerService()
apple_service = ITunesService()


try:
    spotify_service = SpotifyService()
except Exception as e:
    print(f"Spotify not available (optional): {e}")
    spotify_service = None


youtube_service = YouTubeService()


# Search only (remixes and edits); needs no config
droploud_service = DroploudService()


metadata_service = MetadataService()


navidrome_service = NavidromeService()


soundcloud_service = SoundCloudService(youtube_service) if config.SOUNDCLOUD_ENABLED else None

# None unless SLSKD_URL, SLSKD_API_KEY and SLSKD_DOWNLOADS_DIR are set
soulseek_service = (
    SoulseekService(config.SLSKD_URL, config.SLSKD_API_KEY, config.SLSKD_DOWNLOADS_DIR)
    if config.SOULSEEK_ENABLED else None
)


def metadata_service_for(provider: str) -> Optional[object]:
    """The catalog service for "deezer", "apple" or "spotify"; None when Spotify is not configured."""
    if provider == "deezer":
        return deezer_service
    if provider == "apple":
        return apple_service
    return spotify_service
