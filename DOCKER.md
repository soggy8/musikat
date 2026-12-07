# Docker Deployment Guide

**Just clone the repo and run it!** The Dockerfile automatically uses your local files - no GitHub downloads needed.

## Prerequisites

- Docker and Docker Compose installed
- (Optional) Navidrome server

Default catalog is **Deezer** (no API key). Optional **Spotify**: set credentials in `backend/.env`.

## Quick Start (3 Steps!)

1. **Clone and setup**
   ```bash
   git clone https://github.com/soggy8/musikat.git
   cd musikat
   cp backend/env.example backend/.env
   ```

2. **Edit `backend/.env`** (optional) - Configure Navidrome path, etc. No API keys needed.

3. **Run it!**
   ```bash
   docker-compose up -d
   ```

**Done!** Open http://localhost:8000 in your browser.

### Prebuilt image (no build, works on Raspberry Pi)

A ready image is published for **amd64** and **arm64** (Raspberry Pi 4/5 with a 64-bit OS, other ARM boards):

- `ghcr.io/soggy8/musikat:latest`: the newest commit on `main`
- `ghcr.io/soggy8/musikat:1.2.0` (or `:1.2`): a fixed release (version tags start with the next release after v1.1.0)

In `docker-compose.yml`, comment out the `build:` block and uncomment `image: ghcr.io/soggy8/musikat:latest`, then run `docker compose pull && docker compose up -d`.

### Optional: Connect to Navidrome

If you want to download directly to Navidrome, edit `docker-compose.yml`:
```yaml
volumes:
  - /path/to/your/navidrome/music:/music:rw
```

## Configuration

### Environment Variables

Edit `backend/.env` file with your settings:

```env
# DEFAULT_METADATA_PROVIDER=deezer
# Optional Spotify: SPOTIFY_CLIENT_ID= SPOTIFY_CLIENT_SECRET=

# Navidrome Configuration
NAVIDROME_MUSIC_PATH=/music  # Inside container, don't change
NAVIDROME_API_URL=http://host.docker.internal:4533  # If Navidrome on host
# Or: NAVIDROME_API_URL=http://navidrome:4533  # If Navidrome in Docker
NAVIDROME_USERNAME=admin
NAVIDROME_PASSWORD=your_password

# Download Configuration
OUTPUT_FORMAT=m4a  # original YouTube audio, no re-encoding
AUDIO_QUALITY=192  # kbps, used for mp3/opus/ogg

# YouTube Configuration (optional)
# Path to YouTube cookies file for bypassing bot detection
# See "YouTube Cookies Setup" section below for instructions
# YOUTUBE_COOKIES_PATH=/app/youtube_cookies.txt

# API Configuration
API_HOST=0.0.0.0
API_PORT=8000
CORS_ORIGINS=http://localhost:8000
```

### Volume Mounts

The docker-compose.yml mounts:
- **Navidrome music directory**: Maps your host Navidrome music folder to `/music` in the container
- **Downloads directory**: Maps `./downloads` to `/app/downloads`: staging files and `jobs.db` (download history and "already downloaded" records), kept across container updates
- **YouTube cookies file**: Optional, for bypassing YouTube bot detection (see below)

### YouTube Cookies Setup

If you encounter "Sign in to confirm you're not a bot" errors, you can use YouTube cookies to authenticate:

1. **Export cookies from your browser:**
   - Install a browser extension like "Get cookies.txt LOCALLY" (Chrome/Firefox)
   - Visit youtube.com and log in
   - Export cookies in Netscape format to a file (e.g., `youtube_cookies.txt`)

2. **Mount the cookies file in docker-compose.yml:**
   ```yaml
   volumes:
     - /path/to/youtube_cookies.txt:/app/youtube_cookies.txt:ro
   ```

3. **Set the environment variable in docker-compose.yml:**
   ```yaml
   environment:
     - YOUTUBE_COOKIES_PATH=/app/youtube_cookies.txt
   ```

4. **Or set it in backend/.env:**
   ```env
   YOUTUBE_COOKIES_PATH=/app/youtube_cookies.txt
   ```

**Alternative method using yt-dlp:**
```bash
# Export cookies directly using yt-dlp
yt-dlp --cookies-from-browser chrome --cookies youtube_cookies.txt "https://www.youtube.com"
```

**Note:** Cookies expire periodically. You may need to re-export them if downloads start failing again.

### Navidrome Integration

#### If Navidrome is running on the host machine:
```yaml
environment:
  - NAVIDROME_API_URL=http://host.docker.internal:4533
```

#### If Navidrome is running in Docker:
1. Connect to the same network or use external network
2. Use Navidrome service name:
```yaml
environment:
  - NAVIDROME_API_URL=http://navidrome:4533
networks:
  - navidrome-network
networks:
  navidrome-network:
    external: true
```

## Docker Compose Commands

```bash
# Start services
docker-compose up -d

# View logs
docker-compose logs -f

# Stop services
docker-compose down

# Rebuild and restart
docker-compose up -d --build

# View running containers
docker-compose ps
```

## Troubleshooting

### Container can't access Navidrome

- If Navidrome is on host: Use `host.docker.internal:4533` (Linux may need `172.17.0.1` instead)
- If Navidrome is in Docker: Ensure both containers are on the same network

### Permission errors with music directory / files owned by root

By default the container runs as root, so new files in your library belong to root. Set `PUID` and `PGID` (in `docker-compose.yml` under `environment:`, or in `backend/.env`) to the user that owns your music, which you can find with `id`:
```yaml
environment:
  - PUID=1000
  - PGID=1000
```
That user needs write access to the music folder. If earlier downloads were written as root, give them back once:
```bash
sudo chown -R 1000:1000 /path/to/navidrome/music
```

### Build hangs at `apt-get install ffmpeg`

The `debconf: unable to initialize frontend` lines are harmless. If the step sits there for minutes, the build container usually can't reach the Debian mirrors (DNS, MTU or firewall issues with Docker's bridge network). Build with the host network instead: uncomment `network: host` under `build:` in `docker-compose.yml`, or run `docker build --network host -t musikat .`.

### HTTP 403 or "Signature solving failed"

YouTube changes often break older yt-dlp releases. The container updates yt-dlp every time it starts, so restart it to pick up a fix: `docker restart musikat`. Set `YTDLP_AUTO_UPDATE=false` in `backend/.env` to keep the version baked into the image instead.

### FFmpeg not found

FFmpeg is installed in the Docker image. If you see errors, ensure you're using the provided Dockerfile.

### Port already in use / changing the port

Set `API_PORT` in a `.env` file next to `docker-compose.yml` (or export it in your shell), then recreate the container:
```bash
echo "API_PORT=8001" > .env
docker compose up -d
```
The container listens on that port and Compose publishes the same port on the host. `API_PORT` in `backend/.env` is ignored under Docker Compose, because Compose sets it explicitly.

With plain `docker run`, pass it as an environment variable: `docker run -e API_PORT=8001 -p 8001:8001 ...`

## Building the Image Manually

```bash
docker build -t musikat .
docker run -p 8000:8000 \
  -v /path/to/navidrome/music:/music \
  -v $(pwd)/backend/.env:/app/backend/.env \
  musikat
```

## Production Deployment

For production:
1. Use environment variables instead of .env file (more secure)
2. Set up a reverse proxy (nginx/traefik) for HTTPS
3. Use Docker secrets for sensitive data
4. Consider using Docker volumes for downloads directory persistence
5. Set resource limits in docker-compose.yml:
   ```yaml
   deploy:
     resources:
       limits:
         cpus: '2'
         memory: 2G
   ```

