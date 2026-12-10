"""ReplayGain 2.0 track gain, measured with ffmpeg's EBU R128 filter.

Players that support ReplayGain (Navidrome's web player, most Subsonic apps)
use it to play every song at about the same loudness."""

from __future__ import annotations

import re
import subprocess
from typing import Optional, Tuple

REFERENCE_LUFS = -18.0  # ReplayGain 2.0
OPUS_REFERENCE_LUFS = -23.0  # R128_TRACK_GAIN (RFC 7845)


def measure(path: str) -> Optional[Tuple[float, float, float]]:
    """(gain dB, peak as a 0-1 sample value, integrated loudness LUFS), or None."""
    try:
        out = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats", "-i", path, "-map", "0:a:0",
             "-af", "ebur128=peak=true", "-f", "null", "-"],
            capture_output=True, text=True, timeout=300,
        ).stderr
    except (OSError, subprocess.SubprocessError) as e:
        print(f"ReplayGain: could not measure {path}: {e}")
        return None
    summary = out[out.rfind("Integrated loudness:"):] if "Integrated loudness:" in out else ""
    loudness = re.search(r"I:\s*(-?[\d.]+)\s*LUFS", summary)
    peak = re.search(r"Peak:\s*(-?[\d.]+|-inf)\s*dBFS", summary)
    if not loudness:
        return None
    lufs = float(loudness.group(1))
    if lufs <= -70:  # silence: no meaningful gain
        return None
    peak_linear = 10 ** (float(peak.group(1)) / 20) if peak and peak.group(1) != "-inf" else 0.0
    return round(REFERENCE_LUFS - lufs, 2), round(peak_linear, 6), lufs


def opus_r128_gain(lufs: float) -> str:
    """R128_TRACK_GAIN: Q7.8 fixed point, relative to -23 LUFS."""
    return str(max(-32768, min(32767, round((OPUS_REFERENCE_LUFS - lufs) * 256))))
