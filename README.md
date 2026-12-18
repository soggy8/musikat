# Musikat — Navidrome and local downloads

Search **Deezer** (default, no API key), **Apple Music** (no API key) or **Spotify** (optional credentials) for tracks, albums and artists, download audio from **Soulseek** (lossless FLAC, optional), **YouTube** or **SoundCloud** with **yt-dlp**, apply ID3 tags and artwork, then save to your **browser downloads** or copy into **one or more Navidrome music library folders** on the server.

Choose the catalog in the web UI (**Catalog**) or set `DEFAULT_METADATA_PROVIDER` in `.env`. Apple Music is useful for songs Deezer lacks; it has no ISRCs (so no MusicBrainz IDs for its songs) and allows about 20 searches a minute, so Musikat caches its answers and paces long imports. Deezer, Spotify and Apple Music links all work when pasted or shared.

## Screenshots

### Main Interface
![Main Interface](images/main-interface.png)

### Download Queue with Progress Bars
![Download Queue](images/download-queue.png)

## Features

- Search **Deezer** or **Spotify** for tracks, albums and artists, with results as you type (arrow keys + Enter to pick one)
- **Artist pages:** see an artist's albums and singles and download the whole discography into a Navidrome library in one click
- **Playlist import:** paste a Deezer or Spotify playlist (or album) link into the search box to download every track. Any public Spotify playlist works, however long, including Spotify's own like Today's Top Hits. When the Spotify API refuses (it needs Premium on the developer app's owner, and gives apps only that owner's playlists), Musikat reads playlists, albums and songs from Spotify's public pages with [SpotifyScraper](https://github.com/AliAkhtari78/SpotifyScraper): its embed page, then the web player's own API, anonymously, for songs past the first 100. That web player API isn't Spotify's public API and may be against Spotify's terms, but no Spotify account is used, so none can be banned. If Spotify changes it, Musikat says so instead of importing part of a playlist; update Musikat or use a Deezer link.
- **Soulseek (optional):** lossless FLAC downloads through [slskd](https://github.com/slskd/slskd), falling back to YouTube when a song isn't found. See [Soulseek](#soulseek-lossless-downloads).
- **Upgrade to FLAC:** with Soulseek set up, **Settings → Upgrade to FLAC** lists the MP3, M4A and other lossy files in your library. For each one you pick, a FLAC with the same title, artist and length is downloaded, the old file's tags, cover and lyrics are copied onto it, and it replaces the old file. Navidrome sees it as a new file, so play counts and stars on the old one don't carry over.
- **Choose the source:** the list button next to a song's Download button opens every file found for it on Soulseek, YouTube and SoundCloud, side by side: format, bit depth and sample rate, size, length (and how far it is off), the uploader and their queue, or the match score with a link to listen first. Download exactly the one you want, for that one download.
- **Your download source:** **Settings → Download from** picks Soulseek, YouTube or SoundCloud. It's saved on the server, so it applies to every download (albums, playlists, followed artists, synced lists and retries) until you change it. When a song isn't there, the other sources are tried, and the page, the download queue and a notification (`fallback`) say which songs came from where. The default is `DOWNLOAD_SOURCE`, else Soulseek when it is set up.
- **SoundCloud fallback:** when YouTube has no match or blocks the server, the song is looked for on SoundCloud (no account needed). Only uploads with the same title, artist and length are taken, so covers, remixes and 30-second previews of paid tracks are skipped. Turn it off with `SOUNDCLOUD_ENABLED=false`.
- **Follow artists:** press **Follow** on an artist's page and their new albums and singles are downloaded into Navidrome as they come out (releases from before you followed are left alone; **Download all albums** gets those).
- **Keep playlists in sync:** **Keep in sync** in a Deezer or Spotify playlist's window downloads it, then every song added to it later. The **Following** tab does the same for ListenBrainz Weekly Jams, Weekly Exploration, Daily Jams, loved songs and playlists, and Last.fm loved songs. Checks run every `SUBSCRIPTION_CHECK_HOURS` (default 6) or with **Check now**.
- **Failed downloads are tried again:** a song that fails to download into your library (YouTube blocking the server, Soulseek peers offline) is tried again on its own after 6 hours, then 24 and 96 (`RETRY_FAILED_HOURS`, `RETRY_FAILED_TIMES`). The **Following** tab lists them with **Try now** and **Remove**.
- **Notifications:** set `NOTIFY_URLS` to get a message when a followed artist or synced playlist brings new music, and when downloads fail or a song came from another source than yours (collected for a minute, so an album is one message). Works with [ntfy](https://ntfy.sh) (`https://ntfy.sh/your-topic`), Gotify (`https://host/message?token=…`), Discord and Slack webhooks, and any other endpoint (`json+https://…` gets `{"title", "message", "event"}`).
- **Playlists in Navidrome:** a synced playlist, or a playlist or import downloaded into a library, is also saved there as `Playlists/<name>.m3u`, which Navidrome imports on its next scan (Jellyfin, Plex and mpd read these files too). Songs are added as their downloads land, in the playlist's order, and a synced playlist's file follows its changes (Weekly Jams shows the current week). Imported playlists are private to Navidrome's first admin unless you set `ND_DEFAULTPLAYLISTPUBLICVISIBILITY=true` in Navidrome. Removing a sync leaves its playlist in place. Turn it off under **Settings → Make playlists in the library**, or for the whole server with `PLAYLIST_FILES=false`.
- **Import song lists:** the **Import** tab reads a CSV file (Exportify, TuneMyMusic, Soundiiz or a spreadsheet), an M3U/M3U8 playlist from a music player, a ListenBrainz playlist link, your ListenBrainz or Last.fm loved and top songs. Each song is matched to the catalog (same title and artist; "feat." and remaster labels are ignored), you untick any you don't want, and the rest download like a playlist, skipping songs already in your library. Last.fm needs `LASTFM_API_KEY` (free at [last.fm/api](https://www.last.fm/api/account/create)); the rest need no account.
- Download from YouTube using catalog metadata; optional **YouTube cookies** when YouTube blocks automation
- Tags for MP3, M4A, FLAC, Opus and OGG: artist, album artist, album, disc and track number, date, genre, ISRC, cover art, and lyrics from [LRCLIB](https://lrclib.net) (time-synced when available)
- **Download to:** local (browser) **or** any **configured Navidrome music root** (multiple libraries supported — no need to run separate app instances)
- **"In library" marks:** songs, albums and artists already in your Navidrome library are marked, even when their files are named differently or are in another format. Albums you only partly have offer "Download missing".
- Web UI with toasts, a download queue that folds into a corner button, and status polling
- **Install as an app:** on a phone, "Add to Home Screen" (Safari) or "Install app" (Chrome) opens Musikat full screen with its own icon. Works behind a reverse-proxy subpath and with `AUTH_PASSWORD` (the manifest and icons are the only public files).
- **Even volume and MusicBrainz IDs:** every download gets ReplayGain track gain, measured from the audio, and its MusicBrainz recording ID (`REPLAYGAIN`, `MUSICBRAINZ_IDS`).
- **Share to Musikat:** installed on Android, Musikat appears in the share menu. Share a song, artist, album or playlist from Spotify, Deezer or YouTube (or just a song name) and it opens right at that song, artist or list. Song and artist links can also be pasted into the search box. Spotify links work without Spotify credentials: Musikat reads the song's name from its public page and searches your catalog.
- Background **library sync** (optional): scan Navidrome folders and align “already downloaded” state with the catalog

## Architecture

| Layer | Technology |
|--------|------------|
| Frontend | HTML, CSS, vanilla JavaScript |
| Backend | Python **FastAPI** |
| Catalog | **Deezer** (public search) or **Spotify Web API** (optional) |
| Audio | **yt-dlp** + **FFmpeg** |
| Tags | **mutagen** |
| Server library | Files copied under **Navidrome** music path(s); optional Navidrome API for scans |

## Prerequisites

**Docker:** Docker and Docker Compose  

**Manual:** Python 3.10+ (3.11+ recommended), **FFmpeg** and **[Deno](https://deno.com)** on `PATH`, optional Navidrome instance  

**Spotify** in the UI requires `SPOTIFY_CLIENT_ID` and `SPOTIFY_CLIENT_SECRET` in `backend/.env`. If Spotify errors say *"Active premium subscription required for the owner of the app"*, the Spotify account that owns the developer app needs Premium for search and artists; playlists, albums and songs still work by reading Spotify's public pages (see **Playlist import**). Deezer works without any account.

## Installation

### Docker Compose (recommended)

```bash
git clone https://github.com/soggy8/musikat.git
cd musikat

cp backend/env.example backend/.env
# Edit backend/.env: Navidrome path(s), optional Spotify, DEFAULT_METADATA_PROVIDER

docker-compose up -d
```

Open [http://localhost:8000](http://localhost:8000).  

Mount your Navidrome music directory in `docker-compose.yml` (see [DOCKER.md](DOCKER.md)).

### Manual install

See [SETUP.md](SETUP.md).

```bash
cd backend
python -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

Install **FFmpeg** (e.g. `sudo apt install ffmpeg` on Debian/Ubuntu, `brew install ffmpeg` on macOS).

Install **Deno** (`curl -fsSL https://deno.land/install.sh | sh`, or `brew install deno`). yt-dlp needs a JavaScript runtime to solve YouTube's challenges ([EJS](https://github.com/yt-dlp/yt-dlp/wiki/EJS)); without one, many videos fail with "This video is not available" or "Signature solving failed". The Docker image already includes it.

## Configuration (`backend/.env`)

Copy `backend/env.example` to `backend/.env` and adjust.

### Metadata catalog

| Variable | Description |
|----------|-------------|
| `DEFAULT_METADATA_PROVIDER` | `deezer` (default), `apple` or `spotify` |
| `ITUNES_COUNTRY` | Apple Music store to search, as a two-letter country code (default `us`) |
| `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET` | Required if you use Spotify in the UI |
| `SPOTIFY_REDIRECT_URI` | OAuth redirect (default `http://localhost:8000/callback`) |
| `SPOTIFY_MARKET` | Optional two-letter country code; only show Spotify tracks playable there (default: all) |

### Navidrome — one or multiple library folders

The app writes files **on disk** under paths the server is allowed to use. Navidrome should use the same folder(s) as its music library.

| Variable | Description |
|----------|-------------|
| `NAVIDROME_MUSIC_PATH` | Single absolute path (default in code: `/music` if unset). Used when `NAVIDROME_MUSIC_PATHS` is not set. |
| `NAVIDROME_MUSIC_PATHS` | Optional. Comma- or newline-separated **absolute** paths. Each appears as a separate **Download to** target. |
| `NAVIDROME_MUSIC_LABELS` | Optional. Same order as `NAVIDROME_MUSIC_PATHS`; labels shown in the UI (defaults to folder basename). |
| `NAVIDROME_API_URL` | Navidrome base URL (for scans), e.g. `http://localhost:4533` |
| `NAVIDROME_USERNAME` / `NAVIDROME_PASSWORD` | Optional; for triggering library scans via API |
| `NAVIDROME_SYNC_ENABLED` | `true`/`false` — background scan of library paths to sync “already downloaded” hints (default on) |
| `NAVIDROME_SYNC_INTERVAL_HOURS` | Between sync runs |
| `NAVIDROME_SYNC_INITIAL_DELAY_SEC` | Delay before first sync after startup |
| `RETRY_FAILED_TIMES` | How often a failed download into the library is tried again on its own (default `3`; `0` = never) |
| `RETRY_FAILED_HOURS` | Hours before the first new try; later tries wait 4× and 16× as long (default `6`) |
| `NOTIFY_URLS` | Where to send notifications, separated by commas: ntfy topic, Gotify `/message?token=…`, Discord or Slack webhook, or `json+https://…` for any JSON endpoint |
| `NOTIFY_ON` | Which events: `new_music`, `failed`, `fallback` (a song came from another source; default all) |
| `PLAYLIST_FILES` | Save synced, downloaded and imported playlists into the library as `.m3u` files for Navidrome (default `true`) |
| `PLAYLISTS_DIR` | Folder in the library for those files (default `Playlists`) |
| `SUBSCRIPTION_CHECK_HOURS` | How often followed artists and synced playlists are checked for new music (default `6`; `0` = only with **Check now**) |
| `LASTFM_API_KEY` | Lets the Import tab read Last.fm loved and top songs (free key from [last.fm/api](https://www.last.fm/api/account/create)) |
| `DOWNLOAD_SOURCE` | Source tried first until it is changed in Settings: `soulseek`, `youtube` or `soundcloud` (default Soulseek when it is set up, else YouTube) |
| `SOUNDCLOUD_ENABLED` | Look on SoundCloud when YouTube has no match (default `true`) |
| `LIBRARY_INDEX_REFRESH_MINUTES` | How often the library index rescans your music folders for "In library" marks (default 10; only changed files are read). Settings → **Rescan library now** runs it at once. |

**Examples**

Single folder (typical Docker mount):

```env
NAVIDROME_MUSIC_PATH=/music
```

Multiple libraries:

```env
NAVIDROME_MUSIC_PATHS=/data/music/rock,/data/music/classical
NAVIDROME_MUSIC_LABELS=Rock,Classical
```

### Downloads and API

| Variable | Description |
|----------|-------------|
| `DOWNLOAD_DIR` | Server temp/staging for downloads (default `./downloads`) |
| `OUTPUT_FORMAT` / `AUDIO_QUALITY` | Default format and bitrate. `m4a` (default) keeps YouTube's original audio with no re-encoding; `mp3`, `opus` and `ogg` are re-encoded at `AUDIO_QUALITY` kbps (default `192`). YouTube audio is lossy, so `flac` only makes files bigger. |
| `LYRICS_ENABLED` | Embed lyrics from LRCLIB in downloaded files (default `true`) |
| `REPLAYGAIN` | Measure each file's loudness and write ReplayGain track gain (and `R128_TRACK_GAIN` for Opus), so players that support it play songs at even volume (default `true`) |
| `MUSICBRAINZ_IDS` | Look up the song's MusicBrainz recording ID by its ISRC and write it, so Navidrome sends exact IDs with ListenBrainz scrobbles (default `true`; at most one request per second). Album and artist IDs are not written: Navidrome groups by them and would split albums and artists that also have older untagged files |
| `MAX_CONCURRENT_DOWNLOADS` | Downloads that run at the same time; the rest wait in a queue (default `2`) |
| `YOUTUBE_COOKIES_PATH` | Netscape cookies file for yt-dlp when YouTube blocks requests |
| `PUID` / `PGID` | Docker only: run as this user and group instead of root, so new files in your library aren't owned by root (find yours with `id`) |
| `YTDLP_AUTO_UPDATE` | Docker only: update yt-dlp each time the container starts (default `true`; set `false` to pin the version in the image) |
| `AUTH_USERNAME` / `AUTH_PASSWORD` | Optional login. When `AUTH_PASSWORD` is set, the web UI and API ask for this username (default `admin`) and password; API clients can also send `Authorization: Bearer <password>`. `/api/health` stays open. Set it if Musikat is reachable from outside your home network, since anyone who can open it can write files into your library. |
| `MUSIKAT_ADMIN_USERNAME` / `MUSIKAT_ADMIN_PASSWORD` | Optional accounts. The admin account is created (or its password updated) from these at startup, and nobody can register that username. **Only the admin may add music to the Navidrome library or change server state.** Without them there is no admin, so nobody can write to Navidrome, unless the whole site is behind `AUTH_PASSWORD` (that login counts as admin). |
| `MUSIKAT_ALLOW_SIGNUP` | Let visitors register a normal account (default `true`). Normal accounts and anonymous visitors can search, use the source picker and the Droploud finder, and download to their browser. |
| `API_HOST` / `API_PORT` | Bind address |
| `CORS_ORIGINS` | Comma-separated allowed origins |

### Soulseek (lossless downloads)

YouTube only has lossy audio. To get FLAC files, Musikat can download from the Soulseek network through [slskd](https://github.com/slskd/slskd), a Soulseek client you run next to it. Each download then searches Soulseek first and picks a file that matches the song's title, artist and length, preferring peers with a free upload slot. If no file matches or the peers don't send it, the download falls back to YouTube (or fails, if you choose **Soulseek only** under **Settings → Source**).

1. Run slskd. With Docker Compose, uncomment the `slskd` service in `docker-compose.yml`, fill in a Soulseek username and password, and set an API key: put `SLSKD_API_KEY=<16+ characters>` in a `.env` file next to `docker-compose.yml` (for slskd) and in `backend/.env` (for Musikat).
2. Uncomment the Soulseek lines in the `musikat` service: the `./slskd/downloads:/slskd-downloads` volume, `SLSKD_URL` and `SLSKD_DOWNLOADS_DIR`.
3. Use the same `PUID`/`PGID` for both containers, so Musikat can move finished files out of slskd's folder.
4. Keep slskd's port `50300` published (the example does). Peers connect to it to send files; without it most downloads fail with "The wait timed out after 5000 milliseconds" and fall back to YouTube. Forwarding it on your router as well lets even more peers reach you.

| Variable | Description |
|----------|-------------|
| `SLSKD_URL` | slskd's address, e.g. `http://slskd:5030` |
| `SLSKD_API_KEY` | slskd's API key (`SLSKD_API_KEY` in slskd's own settings) |
| `SLSKD_DOWNLOADS_DIR` | slskd's downloads folder as Musikat sees it |
| `SOULSEEK_FORMATS` | File types to take, most wanted first (default `flac`; e.g. `flac,mp3`). MP3 and other lossy files must be 320 kbps. |
| `SOULSEEK_SEARCH_TIMEOUT_SEC` | How long to collect search results (default `15`) |
| `SOULSEEK_STALL_TIMEOUT_SEC` | Move on from a peer whose transfer is queued or silent this long (default `60`) |
| `SOULSEEK_MAX_PEERS` | Peers to try per song before falling back (default `3`) |

Files from Soulseek keep their own format, so **Format** and **Quality** only apply to YouTube downloads. Musikat replaces the uploader's tags with the catalog's. Soulseek is a sharing network: share your library in slskd (the example shares it read-only), since many users don't upload to people who share nothing.

## Running

```bash
cd backend
uvicorn app:app --host 0.0.0.0 --port 8000 --reload
```

Or `python app.py` if your entrypoint wraps uvicorn. The UI is served from the same process (no separate frontend server).

## Usage

1. Open the app in the browser.
2. Under **Download to**, choose **My Downloads Folder (System)** or a **Navidrome** path (loaded from `GET /api/navidrome/libraries` / your env).
3. Pick **Catalog** (Deezer or Spotify).
4. Search tracks or albums, then download. Watch the queue for progress.
5. **Local:** the browser saves the finished file. **Navidrome:** the server copies the file under the selected music root (Artist/Album layout).

## How it works

1. **Search** — Deezer or Spotify returns track/album metadata and IDs.
2. **Match** — with Soulseek set up, slskd searches and the best matching file is chosen; otherwise (or when nothing matches) YouTube candidates are chosen (with optional confirmation if confidence is low). If YouTube has nothing usable, SoundCloud is searched.
3. **Download** — slskd fetches the Soulseek file, or yt-dlp fetches the YouTube or SoundCloud audio and FFmpeg converts if needed.
4. **Tag** — Metadata service writes tags and artwork.
5. **Deliver** — Either serve to the browser or copy into the chosen Navidrome root; optional Navidrome API notification for scanning.

## Accounts and the admin

Accounts are optional and separate from the `AUTH_PASSWORD` site lock, which keeps working unchanged. Users and sessions are stored in `jobs.db`; passwords use scrypt with a per-user salt, and the `musikat_session` cookie (HttpOnly, SameSite=Lax, Secure over https, 30 days) holds a random token whose hash is stored server-side. Endpoints: `POST /api/auth/register`, `/api/auth/login` (5 failures per 10 minutes for one address and username, then 429), `/api/auth/logout`, `GET /api/auth/me`.

The server refuses these unless the caller is the admin account (or has passed the `AUTH_PASSWORD` login), with `403 {"detail": "Only the admin account can add music to the Navidrome library"}`:

- `POST /api/download`, `/api/download/album`, `/api/download/artist`, `/api/download/playlist`, `/api/import/{id}/download`, `/api/reverse/download`: only when `location` is `navidrome` or a `navidrome_library` is sent (`location: "local"`, downloads to the browser, is open to everyone)
- `POST /api/upload` (always)
- `POST /api/subscriptions`, `POST /api/subscriptions/{id}/check`, `DELETE /api/subscriptions/{id}`
- `POST /api/wanted/retry`, `DELETE /api/wanted/{provider}/{track_id}`
- `POST /api/upgrade`
- `POST /api/library/reindex`
- `PUT /api/settings`

The page hides these controls for everyone else; the checks above are the real protection.

## API (selected)

| Method | Path | Notes |
|--------|------|--------|
| GET | `/api/health` | Status, `navidrome_path`, `navidrome_libraries`, etc. (only `status` without login when `AUTH_PASSWORD` is set) |
| GET | `/api/metadata/providers` | Deezer / Spotify and whether Spotify is configured |
| GET | `/api/navidrome/libraries` | `{ "libraries": [ { "path", "label" }, ... ] }` — roots from env |
| GET | `/api/formats` | Audio format and quality defaults |
| POST | `/api/search` | Track search. Body: `query`, `provider`, `limit` |
| POST | `/api/search/albums` | Album search |
| POST | `/api/search/artists` | Artist search |
| GET | `/api/album/{id}` | Album plus tracks |
| GET | `/api/artist/{id}` | Artist plus albums and singles |
| GET | `/api/album/{id}/exists` | `{ have, total, exists, track_ids }` for the chosen library |
| POST | `/api/tracks/exists` | Batch "in library" check for up to 100 tracks. Body: `tracks` (`id`, `name`, `artist`, `album`), `location`, `navidrome_library` |
| POST | `/api/download/artist` | Every album of an artist (up to 50) into a Navidrome library; skips songs you have |
| POST | `/api/download` | Body includes `track_id`, `location` (`local` \| `navidrome`), optional `navidrome_library` (absolute path; must match server config), `provider`, format/quality, `source` (tried first for this download instead of the saved one; others follow if the song isn't there). To download one chosen file: `video_id`, or `soulseek_file` (`username`, `filename`, `size`), or `soundcloud_track` (`url`) from `/api/sources` |
| GET | `/api/settings` | The saved `download_source` and the `sources` set up here. `PUT` with `{"download_source": "youtube"}` changes it |
| GET | `/api/wanted` | Failed downloads into the library, with their next try. `POST /api/wanted/retry` (body `items: [{track_id, provider}]`, empty = all) tries now; `DELETE /api/wanted/{provider}/{track_id}` forgets one |
| GET | `/api/sources/{source}/{track_id}` | Files for a song on `soulseek`, `youtube` or `soundcloud`, best first (`?provider=`). Soulseek takes about `SOULSEEK_SEARCH_TIMEOUT_SEC` |
| POST | `/api/download/album` | Album download; same `location` / `navidrome_library` pattern |
| POST | `/api/link/resolve` | Body: `url` (Deezer/Spotify album, playlist, song or artist link). Returns the album or playlist with its tracks; `{type: "track", track}`; `{type: "artist", id}`; or, for Spotify links without Spotify set up, `{type: "search", query}` |
| GET | `/api/playlist/{id}` | Playlist with tracks; `?provider=` |
| POST | `/api/download/playlist` | Body: `playlist_id`, `provider`, plus the same options as album downloads |
| GET | `/api/upgrade/files` | Lossy files in a library. Query: `navidrome_library`, `q`, `offset`, `limit` |
| POST | `/api/upgrade` | Replace files with FLAC from Soulseek. Body: `paths` (relative to the library), `navidrome_library`. Each file is a job `upgrade:…` in `/api/download/status/{id}` |
| GET | `/api/subscriptions` | Followed artists and synced lists, with their last check |
| POST | `/api/subscriptions` | Follow or sync. Body: `kind` (`artist`, `playlist`, `listenbrainz_playlist`, `listenbrainz_series`, `listenbrainz_loved`, `lastfm_loved`), `ref` (artist or playlist id, link, user name, or `user\|Weekly Jams`), `provider`, `navidrome_library`, `format`, `quality`, `source` |
| POST | `/api/subscriptions/{id}/check` | Check for new music now |
| DELETE | `/api/subscriptions/{id}` | Stop following or syncing |
| POST | `/api/import` | Read a song list and start matching it. Body: `kind` (`csv`, `m3u`, `listenbrainz_playlist`, `listenbrainz_loved`, `listenbrainz_top`, `lastfm_loved`, `lastfm_top`), `text` (file contents) or `value` (link or user name), optional `name`, `provider` |
| GET | `/api/import/{id}` | Matching progress, then each song with its catalog `track` (or `null`) |
| POST | `/api/import/{id}/download` | Body: `track_ids` plus the same options as playlist downloads |
| POST | `/api/reverse/download` | YouTube → metadata flow. Optional `skip_if_exists`: if the song is already in the library, nothing is downloaded and the job completes with `stage: "skipped"` |
| POST | `/api/library/reindex` | Rescan the library index now |
| GET | `/api/library/index-stats` | Files in the library index and the last scan time |
| GET | `/api/track/{id}/exists` | Duplicate check; supports `location` and optional `navidrome_library` |
| GET | `/api/download/status/{track_id}` | Job status; `fallback` (`song`, `wanted`, `used`, `reason`) when the song came from another source than the chosen one. Album and playlist status list them in `fallbacks` |

Full behavior is defined in `backend/app.py`.

## Project structure

```
musikat/
├── backend/
│   ├── app.py               # HTTP API and the page
│   ├── downloads.py         # download queue and workers
│   ├── subscriptions.py     # followed artists and synced playlists
│   ├── upgrade.py           # Upgrade to FLAC
│   ├── validation.py        # allow-lists for request values
│   ├── models.py            # request/response bodies
│   ├── config.py
│   ├── requirements.txt
│   ├── env.example
│   ├── static/              # styles.css, js/ (frontend, one file per feature)
│   ├── templates/           # index.html
│   ├── services/            # catalogs, download sources, tagging, importers, MusicBrainz, ReplayGain
│   ├── utils/               # file_handler, job_store, library_index, import_store
│   ├── scripts/             # match_debug.py: see how a track's YouTube match is scored
│   └── tests/
├── images/
├── Dockerfile
├── docker-compose.yml
├── DOCKER.md
├── DEPLOYMENT.md
├── SETUP.md
└── README.md
```

### Tests

```bash
cd backend
pip install -r requirements-dev.txt
pytest -q
```

The browser tests in `tests/test_ui.py` run the page in Chromium against a real server with a fake catalog. They are skipped unless Playwright is installed: `pip install playwright==1.57.0 && python -m playwright install chromium`, then `pytest -q -m ui` for only those. CI runs both.

## Troubleshooting

### No search results

- Try the other catalog or a more specific query (artist + title).

### YouTube errors (“Sign in to confirm you’re not a bot”, 403, etc.)

- Install FFmpeg and ensure it is on `PATH`.
- Install Deno and ensure it is on `PATH` (`deno --version`). Warnings like "No supported JavaScript runtime could be found" or "Signature solving failed" mean yt-dlp cannot find it.
- Update yt-dlp (`pip install -U "yt-dlp[default]"`); YouTube changes often break older versions. The Docker image does this on every container start, so `docker restart musikat` is enough there.
- Export **cookies** (Netscape format) and set `YOUTUBE_COOKIES_PATH` (see [yt-dlp FAQ](https://github.com/yt-dlp/yt-dlp/wiki/FAQ#how-do-i-pass-cookies-to-yt-dlp)). Cookies expire; re-export if downloads start failing.

### Navidrome: file not appearing or upload fails

- Paths must be **writable** by the process running Musikat.
- For multiple roots, each path in `NAVIDROME_MUSIC_PATHS` must match what you select in the UI (server validates against the allowlist).
- Check `GET /api/navidrome/libraries` matches your Docker mounts and permissions.

### CORS

- Add your site origin to `CORS_ORIGINS` in `.env` (required if the browser loads the UI from a **different origin** than the API, e.g. another port or domain).

### Reverse proxy (HTTPS, subpath)

If Musikat is served under a path such as `https://example.com/musikat/`, nginx must forward requests to the app and ideally send `X-Forwarded-Prefix: /musikat` so links and env match. The frontend also **infers** `/musikat` from the browser URL when that header is missing, so API calls target `/musikat/api/...` instead of `/api/...` (which would 404).

## Legal

Use for **personal** use only. Respect copyright and the terms of Deezer, Spotify, YouTube, and your jurisdiction.

## License

MIT — see [LICENSE](LICENSE).

## Contributing

Pull requests are welcome.

## More docs

- [DOCKER.md](DOCKER.md) — Docker deployment
- [DEPLOYMENT.md](DEPLOYMENT.md) — production notes
- [SETUP.md](SETUP.md) — manual setup
