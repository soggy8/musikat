#!/bin/sh
# YouTube changes often break older yt-dlp releases (HTTP 403, "Signature solving
# failed"), and a published image can be months old. Update yt-dlp on every start
# so a container restart picks up the fix. Disable with YTDLP_AUTO_UPDATE=false.
case "${YTDLP_AUTO_UPDATE:-true}" in
  false|False|FALSE|0|no|off)
    ;;
  *)
    echo "Updating yt-dlp (set YTDLP_AUTO_UPDATE=false to skip)..."
    if timeout 120 pip install --no-cache-dir --disable-pip-version-check -q -U "yt-dlp[default]"; then
      python -c 'import yt_dlp.version as v; print("yt-dlp", v.__version__)'
    else
      echo "yt-dlp update failed; continuing with the installed version" >&2
    fi
    ;;
esac

# Run as PUID:PGID instead of root when set, so files written into the music
# library belong to the same user as the rest of it (like linuxserver.io images).
# Unset keeps the old behaviour (root) so existing root-owned libraries still work.
if [ -n "${PUID:-}" ] && [ "$(id -u)" = "0" ]; then
  PGID="${PGID:-$PUID}"
  home=/home/musikat
  mkdir -p "$home" "${DOWNLOAD_DIR:-./downloads}" /app/downloads
  chown -R "$PUID:$PGID" "$home" "${DOWNLOAD_DIR:-./downloads}" /app/downloads
  echo "Running as uid $PUID, gid $PGID"
  exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups env HOME="$home" "$@"
fi

exec "$@"
