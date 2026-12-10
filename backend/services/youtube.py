import yt_dlp
from ytmusicapi import YTMusic
import os
import re
import math
import shutil

import requests
from difflib import SequenceMatcher
from typing import Optional, Dict, List, Any, Tuple
import sys

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config

# Confidence threshold - below this, show candidates to user
CONFIDENCE_THRESHOLD = 0.65

# How strongly to trust YTMusic ordering (bigger = trust rank deeper)
# (tuned to match the debug script's improved model)
DEFAULT_RANK_STRENGTH = float(os.getenv("YTMUSIC_RANK_STRENGTH", "6.0"))

class YouTubeService:
    def __init__(self):
        self.output_format = config.OUTPUT_FORMAT
        self.audio_quality = config.AUDIO_QUALITY
        self.cookies_path = config.YOUTUBE_COOKIES_PATH
        try:
            self.ytmusic = YTMusic()
        except Exception as e:
            print(f"Failed to initialize YTMusic: {e}")
            self.ytmusic = None

    @staticmethod
    def _preferred_quality_for_extract(output_format: str, audio_quality: str) -> str:
        """yt-dlp FFmpegExtractAudio: bitrate for lossy; '0' is typical for lossless FLAC."""
        fmt = (output_format or "").lower()
        if fmt == "flac" or (audio_quality or "").lower() == "lossless":
            return "0"
        # "original" (sent with m4a) or anything else that is not a bitrate
        if not str(audio_quality or "").isdigit():
            return config.AUDIO_QUALITY if str(config.AUDIO_QUALITY).isdigit() else "192"
        return audio_quality

    @staticmethod
    def _ffmpeg_extract_preferredcodec(target_format: str) -> str:
        """Build FFmpegExtractAudio preferredcodec string.

        A bare codec name (e.g. 'flac') usually works, but yt-dlp may treat preferredcodec
        as 'best' if unset, or hit filecodec KeyError and fall back to MP3. An explicit
        ext->target mapping (m4a>flac/webm>flac/...) forces conversion to the requested format.
        """
        t = (target_format or "mp3").strip().lower()
        if t == "m4a":
            return "m4a"
        # YouTube audio commonly arrives as m4a (AAC) or webm (opus); cover common containers.
        sources = (
            "m4a", "webm", "opus", "ogg", "mp3", "aac", "wav", "flac", "mp4", "best"
        )
        return "/".join(f"{s}>{t}" for s in sources)

    @staticmethod
    def _output_base_path(output_path: str, output_format: str) -> str:
        """Strip trailing .ext from our target path (case-insensitive)."""
        ext = (output_format or "mp3").lower()
        suf = f".{ext}"
        if output_path.lower().endswith(suf):
            return output_path[: -len(suf)]
        return os.path.splitext(output_path)[0]

    @staticmethod
    def _yt_dlp_outtmpl(base_path: str) -> str:
        """yt-dlp requires %(ext)s or it may name files after the video title instead of base_path."""
        return f"{base_path}.%(ext)s"

    @staticmethod
    def _filepaths_from_info(info: Optional[Dict]) -> List[str]:
        """Collect candidate paths yt-dlp may attach after download/postprocess."""
        out: List[str] = []
        if not info:
            return out
        fp = info.get("filepath")
        if fp:
            out.append(fp)
        for req in info.get("requested_downloads") or []:
            if req.get("filepath"):
                out.append(req["filepath"])
        for ent in info.get("entries") or []:
            if ent:
                out.extend(YouTubeService._filepaths_from_info(ent))
        return out

    def _resolve_downloaded_audio(
        self,
        base_path: str,
        output_format: str,
        wants_m4a_passthrough: bool,
        info: dict,
        ydl: Any,
    ) -> Optional[str]:
        """Find the file on disk: expected name, yt-dlp metadata, or same-dir fallback."""
        ext = (output_format or "mp3").lower()
        expected = f"{base_path}.m4a" if wants_m4a_passthrough else f"{base_path}.{ext}"

        if os.path.exists(expected):
            return expected

        for p in self._filepaths_from_info(info):
            if p and os.path.exists(p):
                if p.lower().endswith(f".{ext}") or wants_m4a_passthrough and p.lower().endswith(".m4a"):
                    return p
        for p in self._filepaths_from_info(info):
            if p and os.path.exists(p):
                return p

        try:
            fn = ydl.prepare_filename(info)
            if os.path.exists(fn):
                return fn
            if fn.endswith(".webm") and os.path.exists(fn.replace(".webm", f".{ext}")):
                return fn.replace(".webm", f".{ext}")
            if fn.endswith(".m4a") and os.path.exists(fn.replace(".m4a", f".{ext}")):
                return fn.replace(".m4a", f".{ext}")
        except Exception:
            pass

        d = os.path.dirname(base_path)
        stem = os.path.basename(base_path)
        audio_suffixes = (
            f".{ext}",
            ".flac",
            ".mp3",
            ".m4a",
            ".opus",
            ".ogg",
            ".webm",
            ".wav",
        )
        if os.path.isdir(d):
            try:
                # Prefer exact extension, then any known audio file with same stem (yt-dlp quirk).
                candidates: List[str] = []
                for name in os.listdir(d):
                    low = name.lower()
                    if not any(low.endswith(s) for s in audio_suffixes):
                        continue
                    full = os.path.join(d, name)
                    if not os.path.isfile(full):
                        continue
                    if not (name.startswith(stem) or stem in name):
                        continue
                    candidates.append(full)
                for want in (f".{ext}", ".flac", ".mp3", ".m4a", ".opus", ".ogg", ".webm", ".wav"):
                    for full in candidates:
                        if full.lower().endswith(want):
                            return full
            except OSError:
                pass
        return None

    @staticmethod
    def _js_runtime_opts() -> Dict:
        """yt-dlp needs a JS runtime to solve YouTube challenges (EJS) and only looks for
        deno by default. If deno is missing but node or bun is installed, use that."""
        if shutil.which("deno"):
            return {}
        for runtime in ("node", "bun"):
            path = shutil.which(runtime)
            if path:
                return {"js_runtimes": {runtime: {"path": path}}}
        return {}

    def _add_common_opts(self, ydl_opts: Dict) -> Dict:
        """Options shared by every yt-dlp call: cookies and JS runtime."""
        ydl_opts = self._add_cookies_to_opts(ydl_opts)
        for key, value in self._js_runtime_opts().items():
            ydl_opts.setdefault(key, value)
        return ydl_opts

    def _add_cookies_to_opts(self, ydl_opts: Dict) -> Dict:
        """Add cookies to yt-dlp options if configured."""
        if self.cookies_path and os.path.exists(self.cookies_path):
            ydl_opts['cookiefile'] = self.cookies_path
            print(f"Using YouTube cookies from: {self.cookies_path}")
        elif self.cookies_path:
            print(f"Warning: Cookie file specified but not found: {self.cookies_path}")
        return ydl_opts
    
    def calculate_similarity(self, str1: str, str2: str) -> float:
        """Calculate similarity between two strings using SequenceMatcher."""
        str1 = (str1 or "").lower().strip()
        str2 = (str2 or "").lower().strip()
        return SequenceMatcher(None, str1, str2).ratio()

    def normalize_text(self, s: str) -> str:
        """Normalize text for cross-source matching (best-effort, multilingual-safe)."""
        s = (s or "").lower()

        # unify separators
        s = s.replace("–", " ").replace("—", " ").replace("-", " ").replace(":", " ")

        # remove common meta tokens
        meta_tokens = [
            "official audio",
            "official video",
            "official music video",
            "lyrics",
            "lyric video",
            "audio",
            "mv",
            "hd",
            "4k",
            "official",
            "music video",
        ]
        # Whole words only: "audio" must not be cut out of "Audioslave", nor "hd" out of words
        for t in meta_tokens:
            s = re.sub(rf"\b{re.escape(t)}\b", " ", s)

        # remove bracketed meta (best-effort)
        s = re.sub(r"\((official|mv|music video|lyrics|lyric video|audio|hd|4k)[^)]*\)", " ", s)
        s = re.sub(r"\[(official|mv|music video|lyrics|lyric video|audio|hd|4k)[^\]]*\]", " ", s)

        # normalize feat tokens
        s = re.sub(r"\b(feat\.|feat|ft\.|ft)\b", "feat", s)

        # collapse whitespace
        s = re.sub(r"\s+", " ", s).strip()
        return s

    def tokens(self, s: str) -> List[str]:
        s = self.normalize_text(s)
        return [p for p in re.split(r"\s+", s) if p]

    def title_score(self, spotify_title: str, yt_title: str) -> float:
        a = self.normalize_text(spotify_title)
        b = self.normalize_text(yt_title)

        sim = self.calculate_similarity(a, b)

        ts = [t for t in self.tokens(a) if len(t) >= 2 and t not in {"feat"}]
        if ts:
            hits = sum(1 for t in ts if t in b)
            contain = hits / len(ts)
            sim = max(sim, 0.55 * sim + 0.45 * contain)

        if a and a in b:
            sim = max(sim, 0.85)

        return max(0.0, min(sim, 1.0))

    def artist_score(self, spotify_artists: List[str], yt_artists_text: str, yt_title: str) -> Tuple[float, int]:
        """Score artist match against ANY Spotify artist. Returns (score, matched_count)."""
        yt_blob = self.normalize_text(yt_artists_text) + " " + self.normalize_text(yt_title)

        per: List[float] = []
        for a in (spotify_artists or []):
            a_norm = self.normalize_text(a)
            sim = self.calculate_similarity(a_norm, yt_blob)
            if a_norm and a_norm in yt_blob:
                sim = max(sim, 0.95)
            per.append(max(0.0, min(sim, 1.0)))

        if not per:
            return 0.0, 0

        best = max(per)
        matched = sum(1 for s in per if s >= 0.75)

        bonus = 0.0
        if matched >= 2:
            bonus = 0.08
        elif matched == 1:
            bonus = 0.02

        return max(0.0, min(best + bonus, 1.0)), matched

    def parse_duration_to_seconds(self, duration_str: str) -> Optional[int]:
        if not duration_str:
            return None
        parts = duration_str.strip().split(":")
        try:
            if len(parts) == 2:
                return int(parts[0]) * 60 + int(parts[1])
            if len(parts) == 3:
                return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
        except Exception:
            return None
        return None

    def duration_score(self, spotify_duration_ms: Optional[int], yt_duration_seconds: Optional[int], yt_duration_str: str = "") -> float:
        """Score duration similarity. Accepts either parsed seconds or a duration string."""
        if not spotify_duration_ms:
            return 0.5

        yt_sec = yt_duration_seconds
        if yt_sec is None and yt_duration_str:
            yt_sec = self.parse_duration_to_seconds(yt_duration_str)
        if yt_sec is None:
            return 0.5

        sp_sec = max(1.0, spotify_duration_ms / 1000.0)
        delta = abs(sp_sec - float(yt_sec))

        if delta <= 5:
            return 1.0
        if delta <= 15:
            return 0.85
        if delta <= 30:
            return 0.65
        if delta <= 60:
            return 0.35
        return 0.0

    def rank_prior(self, rank: int, strength: float) -> float:
        r = max(1, rank)
        return math.exp(-(r - 1) / max(1e-6, strength))

    def heuristic_adjustment(self, spotify_title: str, yt_title: str) -> float:
        sp = self.normalize_text(spotify_title)
        yt = self.normalize_text(yt_title)

        adj = 0.0

        def is_live(t: str) -> bool:
            return bool(re.search(r"\blive\b", t)) or "现场" in t or "現場" in t

        sp_live = is_live(sp)
        yt_live = is_live(yt)
        if sp_live and yt_live:
            adj += 0.05

        def has(word: str, t: str) -> bool:
            return bool(re.search(rf"\b{word}\b", t))

        if (has("cover", yt) or "翻唱" in yt) and not (has("cover", sp) or "翻唱" in sp):
            adj -= 0.12

        if has("remix", yt) and not has("remix", sp):
            adj -= 0.10

        return adj

    def calculate_match_score(
        self,
        youtube_title: str,
        youtube_channel: str,
        track_name: str,
        artist: str,
        track_info: Optional[Dict] = None,
        rank: int = 1,
        source: str = "ytmusic",
        yt_duration_seconds: Optional[int] = None,
        yt_duration_str: str = "",
    ) -> float:
        """Match score from title, artist and duration similarity plus result rank.

        To see the scores for a real track: scripts/match_debug.py.
        """
        spotify_title = track_name
        spotify_artists = []
        spotify_duration_ms: Optional[int] = None

        if track_info:
            spotify_title = track_info.get("name") or track_name
            spotify_artists = track_info.get("artists") or []
            spotify_duration_ms = track_info.get("duration_ms")

        # Fallback if track_info wasn't provided
        if not spotify_artists:
            spotify_artists = [a.strip() for a in (artist or "").split(",") if a.strip()]

        t_s = self.title_score(spotify_title, youtube_title)
        a_s, _matched = self.artist_score(spotify_artists, youtube_channel, youtube_title)
        d_s = self.duration_score(spotify_duration_ms, yt_duration_seconds, yt_duration_str)

        # Trust YTMusic ordering more than a raw YouTube web search.
        rank_strength = DEFAULT_RANK_STRENGTH
        if source != "ytmusic":
            rank_strength = max(3.0, DEFAULT_RANK_STRENGTH * 0.6)
        r_s = self.rank_prior(rank, rank_strength)

        heur = self.heuristic_adjustment(spotify_title, youtube_title)

        # Combine (same weights as debug script)
        final = (0.45 * t_s) + (0.25 * a_s) + (0.20 * d_s) + (0.10 * r_s) + heur
        final = max(0.0, min(final, 1.0))
        return final
    
    def search_candidates(self, track_name: str, artist: str, track_info: Dict = None, num_results: int = 5) -> Dict:
        """Search YouTube and return top candidates with confidence scores."""
        candidates = []
        yt_dlp_blocked = False  # Track if yt-dlp was blocked

        # Try YTMusic first
        if self.ytmusic:
            try:
                search_query = f"{artist} {track_name}"
                if track_info and track_info.get('album'):
                    search_query += f" {track_info.get('album')}"

                results = self.ytmusic.search(search_query, filter="songs", limit=num_results)

                for idx, res in enumerate(results, start=1):
                    video_id = res.get('videoId')
                    if not video_id:
                        continue

                    title = res.get('title', '')
                    artists_list = res.get('artists', [])
                    channel = ", ".join([a.get('name', '') for a in artists_list]) if artists_list else ''

                    duration_str = res.get('duration') or ''
                    duration = res.get('duration_seconds') or self.parse_duration_to_seconds(duration_str) or 0

                    thumbnails = res.get('thumbnails', [])
                    thumbnail = thumbnails[-1].get('url', '') if thumbnails else ''

                    score = self.calculate_match_score(
                        title,
                        channel,
                        track_name,
                        artist,
                        track_info=track_info,
                        rank=idx,
                        source='ytmusic',
                        yt_duration_seconds=duration,
                        yt_duration_str=duration_str,
                    )

                    candidates.append({
                        'video_id': video_id,
                        'title': title,
                        'channel': channel,
                        'duration': duration,
                        'thumbnail': thumbnail,
                        'score': round(score, 3),
                        'url': f"https://music.youtube.com/watch?v={video_id}",
                        'source': 'ytmusic'
                    })
            except Exception as e:
                print(f"YTMusic search failed: {e}")

        # Fallback to yt-dlp if no candidates found or YTMusic failed
        if not candidates:
            if track_info and track_info.get('album'):
                query = f"{artist} {track_name} {track_info.get('album')} official"
            else:
                query = f"{artist} {track_name} official audio"

            ydl_opts = {
                'quiet': True,
                'no_warnings': True,
                'extract_flat': True,
                'default_search': f'ytsearch{num_results}',
                'user_agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            }
            ydl_opts = self._add_common_opts(ydl_opts)

            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    search_query = f"ytsearch{num_results}:{query}"
                    info = ydl.extract_info(search_query, download=False)

                    if 'entries' in info and info['entries']:
                        for idx, entry in enumerate(info['entries'], start=1):
                            if not entry:
                                continue

                            title = entry.get('title', '')
                            channel = entry.get('channel', entry.get('uploader', ''))
                            video_id = entry.get('id', '')
                            duration = entry.get('duration', 0)
                            thumbnail = entry.get('thumbnail', '')

                            score = self.calculate_match_score(
                                title,
                                channel,
                                track_name,
                                artist,
                                track_info=track_info,
                                rank=idx,
                                source='yt-dlp',
                                yt_duration_seconds=int(duration) if isinstance(duration, (int, float)) and duration else None,
                                yt_duration_str="",
                            )

                            candidates.append({
                                'video_id': video_id,
                                'title': title,
                                'channel': channel,
                                'duration': duration,
                                'thumbnail': thumbnail,
                                'score': round(score, 3),
                                'url': f"https://www.youtube.com/watch?v={video_id}",
                                'source': 'yt-dlp'
                            })
            except Exception as e:
                error_msg = str(e)
                # Log the error but don't fail completely - we might have YTMusic candidates.
                # Not a bare '403' check: video ids in the message can contain "403"
                if re.search(r"HTTP Error 403|\bForbidden\b", error_msg):
                    print(f"yt-dlp search blocked by YouTube (403). Using YTMusic results only: {e}")
                    yt_dlp_blocked = True
                else:
                    print(f"yt-dlp search failed: {e}")
                # Continue with whatever candidates we have (from YTMusic if available)

        # Sort by score descending
        candidates.sort(key=lambda x: x['score'], reverse=True)
        
        if not candidates:
            return {
                'success': False,
                'error': "No results found on YouTube or YouTube Music. YouTube may be blocking requests (403). Try using YouTube cookies (see documentation).",
                'candidates': [],
                'needs_confirmation': False
            }

        best_score = candidates[0]['score']
        # Only show confirmation if confidence is really low
        # Disable aggressive confirmation for now - let it work normally
        needs_confirmation = best_score < CONFIDENCE_THRESHOLD
        
        result = {
            'success': True,
            'candidates': candidates[:max(3, num_results)],
            'best_score': best_score,
            'needs_confirmation': needs_confirmation,
            'threshold': CONFIDENCE_THRESHOLD
        }
        # Add warning if yt-dlp was blocked
        if yt_dlp_blocked:
            result['warning'] = 'YouTube blocked some requests (403). Consider configuring YouTube cookies for better reliability.'
        return result
    
    @staticmethod
    def is_unavailable_error(error: str) -> bool:
        """True if yt-dlp failed because this particular video can't be played (try another one)."""
        e = (error or "").lower()
        return any(k in e for k in (
            "not available",
            "video unavailable",
            "private video",
            "has been removed",
            "blocked it in your country",
            "uploader has not made this video available",
        ))

    def download_by_video_id(self, video_id: str, output_path: str, output_format: str = None, audio_quality: str = None) -> Dict:
        """Download a specific YouTube video by ID"""
        return self.download_url(f"https://www.youtube.com/watch?v={video_id}", output_path, output_format, audio_quality)

    def download_url(self, url: str, output_path: str, output_format: str = None, audio_quality: str = None) -> Dict:
        """Download the audio of any page yt-dlp supports (YouTube, SoundCloud) and convert it."""
        output_format = (output_format or self.output_format or "mp3").strip().lower()
        audio_quality = audio_quality or self.audio_quality

        output_path = os.path.abspath(output_path)
        base_path = self._output_base_path(output_path, output_format)

        # m4a: keep YouTube's AAC stream without re-encoding when it is available
        wants_m4a_passthrough = (output_format or "").lower() == "m4a"

        ydl_opts = {
            # Avoid HLS (m3u8) formats that get blocked - prefer direct audio formats
            # Format priority: m4a direct > opus/webm direct > bestaudio (non-HLS) > fallback
            'format': 'bestaudio[ext=m4a][protocol!=m3u8]/bestaudio[ext=webm][protocol!=m3u8]/bestaudio[ext=opus][protocol!=m3u8]/bestaudio[protocol!=m3u8]/best[ext=m4a][protocol!=m3u8]/best[ext=webm][protocol!=m3u8]/best[height<=720][protocol!=m3u8]/best',
            'user_agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'retries': 10,
            'fragment_retries': 10,
            'file_access_retries': 3,
            'outtmpl': self._yt_dlp_outtmpl(base_path),
            'fixup': 'never',
            # Progress bars flood the container log; warnings and errors still show
            'quiet': True,
            'noprogress': True,
            'no_warnings': False,
            'noplaylist': True,
        }

        pq = self._preferred_quality_for_extract(output_format, audio_quality)
        if wants_m4a_passthrough:
            # yt-dlp copies an AAC source as is ("Not converting audio"); anything
            # else (Opus) is encoded to real AAC. Forcing "-c:a copy" here used to put
            # Opus inside .m4a, which Apple devices and many players can't play.
            ydl_opts['postprocessors'] = [{
                'key': 'FFmpegExtractAudio',
                'preferredcodec': 'm4a',
                'preferredquality': pq,
                'nopostoverwrites': False,
            }]
        else:
            # Explicit ext>codec mapping avoids yt-dlp falling back to MP3
            ydl_opts['postprocessors'] = [{
                'key': 'FFmpegExtractAudio',
                'preferredcodec': self._ffmpeg_extract_preferredcodec(output_format),
                'preferredquality': pq,
                'nopostoverwrites': False,
            }]
            # Extra ffmpeg flags can interfere with lossless encoders; stereo 44.1 kHz for lossy only.
            if output_format not in ('flac', 'wav', 'alac'):
                ydl_opts['postprocessor_args'] = {'ffmpeg': ['-af', 'aresample=44100', '-ac', '2']}

        ydl_opts = self._add_common_opts(ydl_opts)

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)

                actual_path = self._resolve_downloaded_audio(
                    base_path, output_format, wants_m4a_passthrough, info, ydl
                )
                if not actual_path:
                    exp = f"{base_path}.m4a" if wants_m4a_passthrough else f"{base_path}.{output_format}"
                    raise FileNotFoundError(f"Downloaded file not found. Expected: {exp}")

                return {
                    'success': True,
                    'file_path': actual_path,
                    'title': info.get('title', ''),
                    'duration': info.get('duration', 0),
                    'url': info.get('webpage_url', '')
                }

        except Exception as e:
            error_msg = str(e)
            # Not a bare '403' check: video ids in the message can contain "403"
            if re.search(r"HTTP Error 403|\bForbidden\b", error_msg) and "youtube" in url:
                error_msg = "YouTube blocked the request (HTTP 403). Try again in a few minutes."
            return {
                'success': False,
                'error': error_msg
            }
    
    def search_and_download(self, track_name: str, artist: str, output_path: str, track_info: Dict = None, video_id: str = None, output_format: str = None, audio_quality: str = None) -> Dict:
        """Find the best YouTube match for a track and download it (or video_id if given).

        Candidates are tried best score first; one that is unavailable (removed,
        private, region-locked) is skipped. A low best score is still used, since
        it is the best scored option, but the result says so (low_confidence).
        """
        output_format = (output_format or self.output_format or "mp3").strip().lower()
        audio_quality = audio_quality or self.audio_quality

        if video_id:
            return self.download_by_video_id(video_id, output_path, output_format, audio_quality)

        search_result = self.search_candidates(track_name, artist, track_info, num_results=5)
        candidates = search_result.get("candidates") or []
        if not candidates:
            return {"success": False, "error": search_result.get("error") or "No match found on YouTube"}

        last_error = "No playable match found on YouTube"
        for candidate in candidates:
            low = candidate["score"] < CONFIDENCE_THRESHOLD
            print(
                f"Downloading candidate '{candidate['title']}' (score {candidate['score']}, "
                f"{candidate.get('source')}){' [low confidence]' if low else ''}"
            )
            result = self.download_by_video_id(candidate["video_id"], output_path, output_format, audio_quality)
            if result.get("success"):
                result["low_confidence"] = low
                result["match_title"] = candidate["title"]
                return result
            last_error = result.get("error", last_error)
            if not self.is_unavailable_error(last_error):
                return result
            print(f"Candidate {candidate['video_id']} is unavailable, trying the next match: {last_error}")
        return {"success": False, "error": last_error}

    @staticmethod
    def _jpeg_thumbnail(info: Dict) -> str:
        """Largest JPEG thumbnail that actually exists. YouTube's default is WebP,
        which MP3 and M4A cover tags don't support, and yt-dlp lists sizes without
        checking them (maxresdefault is missing for many older videos)."""
        thumbs = [t for t in (info.get('thumbnails') or []) if isinstance(t, dict) and t.get('url')]
        jpegs = [t for t in thumbs if t['url'].split('?')[0].lower().endswith(('.jpg', '.jpeg'))]
        jpegs.sort(key=lambda t: (t.get('preference') or 0, (t.get('width') or 0) * (t.get('height') or 0)), reverse=True)
        candidates = [t['url'] for t in jpegs[:2]]
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", str(info.get("id") or "")):
            candidates.append(f"https://i.ytimg.com/vi/{info['id']}/hqdefault.jpg")  # exists for every video
        for url in candidates:
            try:
                if requests.head(url, timeout=5, allow_redirects=True).status_code == 200:
                    return url
            except requests.RequestException:
                continue
        return candidates[-1] if candidates else (info.get('thumbnail') or '')

    def extract_video_info(self, url_or_id: str) -> Dict:
        """Extract YouTube video metadata (no download).

        Accepts a YouTube/YouTube Music URL or a raw video id.
        """
        ydl_opts = {
            'quiet': True,
            'no_warnings': True,
            'noplaylist': True,
            'skip_download': True,
            'user_agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        }
        ydl_opts = self._add_common_opts(ydl_opts)

        # Build a canonical URL if a bare ID was provided
        url = url_or_id
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", (url_or_id or "")):
            url = f"https://www.youtube.com/watch?v={url_or_id}"

        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)

            thumb_url = self._jpeg_thumbnail(info)

            return {
                'success': True,
                'video_id': info.get('id') or '',
                'title': info.get('title') or '',
                'uploader': info.get('uploader') or info.get('channel') or '',
                'duration': info.get('duration') or 0,
                'webpage_url': info.get('webpage_url') or url,
                'thumbnail': thumb_url,
            }
        except Exception as e:
            return {
                'success': False,
                'error': str(e),
            }

