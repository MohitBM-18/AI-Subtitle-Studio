"""
Dedicated Silence & Pause Detection Service.

Uses FFmpeg's `silencedetect` filter (with configurable dB threshold and
minimum silence duration) to scan Creator and AI audio independently,
trim unnecessary leading/trailing dead air, remove long pauses (>= min_silence_duration),
preserve natural short pauses (< min_silence_duration), and never touch the
intentional 2-second Creator camera introduction.
"""
from __future__ import annotations
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple


_SILENCE_START_RE = re.compile(r"silence_start:\s*([0-9.]+)")
_SILENCE_END_RE = re.compile(r"silence_end:\s*([0-9.]+)\s*\|\s*silence_duration:\s*([0-9.]+)")


@dataclass
class SilenceInterval:
    start: float
    end: float
    duration: float


def detect_silence_ffmpeg(
    media_path: Path,
    silence_threshold_db: float = -35.0,
    min_silence_duration: float = 0.5,
    total_duration: float = 0.0,
) -> List[SilenceInterval]:
    """
    Run FFmpeg `silencedetect` on *media_path* (WAV or MP4) and return
    chronological SilenceInterval objects.
    """
    if not media_path.is_file():
        return []

    cmd = [
        "ffmpeg", "-hide_banner", "-nostats",
        "-i", str(media_path),
        "-af", f"silencedetect=noise={silence_threshold_db}dB:d={min_silence_duration}",
        "-f", "null",
        "-",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    stderr = res.stderr or ""

    intervals: List[SilenceInterval] = []
    cur_start: Optional[float] = None

    for line in stderr.splitlines():
        m_start = _SILENCE_START_RE.search(line)
        if m_start:
            cur_start = round(float(m_start.group(1)), 3)
            continue
        m_end = _SILENCE_END_RE.search(line)
        if m_end:
            end_t = round(float(m_end.group(1)), 3)
            dur = round(float(m_end.group(2)), 3)
            start_t = cur_start if cur_start is not None else round(max(0.0, end_t - dur), 3)
            intervals.append(SilenceInterval(start=start_t, end=end_t, duration=dur))
            cur_start = None

    if cur_start is not None and total_duration > cur_start:
        dur = round(total_duration - cur_start, 3)
        if dur >= min_silence_duration:
            intervals.append(SilenceInterval(start=cur_start, end=round(total_duration, 3), duration=dur))

    return intervals


def trim_dialogue_with_silence(
    start: float,
    end: float,
    silence_intervals: List[SilenceInterval],
    boundary_padding: float = 0.08,
    min_silence_duration: float = 0.5,
    preserve_short_pauses: bool = True,
    remove_long_gaps: bool = True,
    protect_before_ts: float = 0.0,
    protect_after_ts: float = 0.0,
    total_duration: float = 0.0,
) -> Tuple[List[Tuple[float, float]], float]:
    """
    Given a matched dialogue span [start, end] and FFmpeg silence intervals:
      1. Trims unnecessary silence at the start/end of the block (respecting
         *boundary_padding* so breaths and first/last syllables are preserved).
      2. If *remove_long_gaps* is True, splits out internal silence gaps whose
         duration >= *min_silence_duration* (while preserving short natural
         pauses < *min_silence_duration* when *preserve_short_pauses* is True).
      3. Never trims inside [0.0, protect_before_ts] (Creator camera intro).

    Returns (active_sub_spans, removed_silence_seconds).
    """
    if end <= start:
        return [], 0.0

    orig_dur = end - start
    eff_start = start
    eff_end = end

    # 1. Trim leading / trailing silence inside [start, end]
    for si in silence_intervals:
        if si.end <= eff_start or si.start >= eff_end:
            continue
        if si.start <= eff_start + 0.05 and si.end < eff_end:
            candidate_start = max(protect_before_ts, si.end - boundary_padding)
            if candidate_start > eff_start and (eff_end - candidate_start) >= 0.25:
                eff_start = round(candidate_start, 3)
        elif si.end >= eff_end - 0.05 and si.start > eff_start:
            candidate_end = si.start + boundary_padding
            if candidate_end < eff_end and (candidate_end - eff_start) >= 0.25:
                eff_end = round(candidate_end, 3)

    if total_duration > 0.0:
        eff_end = min(round(total_duration, 3), eff_end)
    if protect_after_ts > 0.0 and eff_end > protect_after_ts and eff_start < protect_after_ts:
        eff_end = round(protect_after_ts, 3)

    # 2. Split internal long silence gaps if enabled
    if not remove_long_gaps:
        removed = max(0.0, round(orig_dur - (eff_end - eff_start), 3))
        return [(eff_start, eff_end)], removed

    sub_spans: List[Tuple[float, float]] = []
    cursor = eff_start

    for si in silence_intervals:
        if si.end <= eff_start or si.start >= eff_end:
            continue
        if preserve_short_pauses and si.duration < min_silence_duration:
            continue
        gap_s = max(eff_start, si.start + boundary_padding)
        gap_e = min(eff_end, si.end - boundary_padding)
        if gap_e - gap_s >= 0.15 and gap_s > cursor + 0.12:
            sub_spans.append((round(cursor, 3), round(gap_s, 3)))
            cursor = gap_e

    if eff_end > cursor + 0.12:
        sub_spans.append((round(cursor, 3), round(eff_end, 3)))

    if not sub_spans:
        sub_spans = [(eff_start, eff_end)]

    kept_dur = sum(e - s for s, e in sub_spans)
    removed_silence = max(0.0, round(orig_dur - kept_dur, 3))
    return sub_spans, removed_silence
