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

exec "$@"
