# Use Python 3.11 for better compatibility (avoid 3.13 issues with pydantic)
FROM python:3.11-slim

# Install system dependencies
# --no-install-recommends keeps the download small (ffmpeg pulls in hundreds of MB
# of optional packages otherwise); noninteractive avoids debconf prompts.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# JavaScript runtime for yt-dlp's YouTube challenge solver (EJS).
# Without it many videos fail or only expose low-quality formats.
# https://github.com/yt-dlp/yt-dlp/wiki/EJS
COPY --from=denoland/deno:bin-2.9.8 /deno /usr/local/bin/deno

# Set working directory
WORKDIR /app

# Copy requirements first for better caching
COPY backend/requirements.txt .

# Install Python dependencies
RUN pip install --no-cache-dir -r requirements.txt

# Copy backend code
COPY backend/ ./backend/
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

# Create downloads directory
RUN mkdir -p /app/downloads/temp

# Expose port
EXPOSE 8000

# Set environment variables
ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app

# Run the application. app.py reads API_HOST / API_PORT (default 8000)
# from the environment or backend/.env.
WORKDIR /app/backend
# The entrypoint updates yt-dlp first (YTDLP_AUTO_UPDATE=false to skip).
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["python", "app.py"]

