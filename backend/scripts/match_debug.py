"""Show how Musikat picks a YouTube video for a track, using the app's own matching code.

Prints every candidate with its score, best first, and whether the best one is
below the confidence threshold (the app then marks the download "uncertain match").

Usage (from anywhere; reads backend/.env):
  backend/venv/bin/python backend/scripts/match_debug.py --track-id 3135556            # Deezer track
  backend/venv/bin/python backend/scripts/match_debug.py --track-id 47qRVFSWe652gcUjco279e --provider spotify
  backend/venv/bin/python backend/scripts/match_debug.py --artist "Daft Punk" --title "One More Time"
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

for stream in (sys.stdout, sys.stderr):  # CJK titles on Windows consoles
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--track-id", help="catalog track id")
    parser.add_argument("--provider", choices=("deezer", "spotify"), default="deezer")
    parser.add_argument("--artist")
    parser.add_argument("--title")
    parser.add_argument("--album", help="optional, with --artist/--title")
    parser.add_argument("--limit", type=int, default=10, help="results to fetch (default 10)")
    args = parser.parse_args()

    from services.youtube import YouTubeService

    if args.track_id:
        if args.provider == "spotify":
            from services.spotify import SpotifyService
            catalog = SpotifyService()
        else:
            from services.deezer import DeezerService
            catalog = DeezerService()
        info = catalog.get_track_details(args.track_id)
        if not info:
            print(f"Track {args.track_id} not found on {args.provider}", file=sys.stderr)
            return 1
    elif args.artist and args.title:
        info = {"name": args.title, "artist": args.artist, "artists": [args.artist], "album": args.album or ""}
    else:
        parser.error("give --track-id, or --artist and --title")

    secs = (info.get("duration_ms") or 0) // 1000
    print(f"Track: {info['artist']} - {info['name']}" + (f" [{info['album']}]" if info.get("album") else "")
          + (f" ({secs // 60}:{secs % 60:02d})" if secs else ""))

    result = YouTubeService().search_candidates(info["name"], info["artist"], info, num_results=args.limit)
    if not result.get("success"):
        print(result.get("error"), file=sys.stderr)
        return 1
    print(f"Threshold {result['threshold']}; best {result['best_score']}"
          + ("  -> uncertain match" if result["needs_confirmation"] else ""))
    for i, c in enumerate(result["candidates"], 1):
        d = int(c.get("duration") or 0)
        print(f"{i:2}. {c['score']:.3f}  {c['title']} | {c.get('channel', '')} | {d // 60}:{d % 60:02d}"
              f" | {c.get('source')} | https://youtu.be/{c['video_id']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
