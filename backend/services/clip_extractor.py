"""
Clip Extractor & Media Prober – uses FFprobe/FFmpeg to inspect source videos
and extract frame-accurate, A/V-synchronized dialogue clips.
"""
from __future__ import annotations
import difflib
import json
import re
import subprocess
import wave
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
import numpy as np


_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)


def _norm_subclip_text(text: str) -> str:
    cleaned = _PUNCT_RE.sub(" ", (text or "").lower())
    return " ".join(cleaned.split())


def _word_field(w: Any, key: str, default: Any = None) -> Any:
    if isinstance(w, dict):
        return w.get(key, default)
    return getattr(w, key, default)


def filter_repeated_subclips(
    sub_ranges: List[Tuple[float, float]],
    words: Optional[List[Any]] = None,
    dialogue_text: str = "",
) -> List[Tuple[float, float]]:
    """
    Final gap-cut check-up on active subclips within a single dialogue segment.
    Removes false-start stutters (e.g. 'wha' followed by 'what') and accidental
    retake duplicates (e.g. 'what' repeated twice) so the same dialogue is never
    spoken twice after silence gaps are cut.
    """
    if len(sub_ranges) <= 1 or not words:
        return sub_ranges

    sub_texts: List[str] = []
    for s, e in sub_ranges:
        matched_words: List[str] = []
        for w in words:
            ws = float(_word_field(w, "start", 0.0) or 0.0)
            we = float(_word_field(w, "end", ws) or ws)
            mid = (ws + we) * 0.5
            if (s - 0.04) <= mid <= (e + 0.04):
                w_txt = str(_word_field(w, "word", "") or "").strip()
                if w_txt:
                    matched_words.append(w_txt)
        sub_texts.append(_norm_subclip_text(" ".join(matched_words)))

    # If no words mapped to any subclip, keep as-is rather than guessing
    if not any(sub_texts):
        return sub_ranges

    script_norm = _norm_subclip_text(dialogue_text)
    script_toks = script_norm.split()

    def _is_intentional_repeat(phrase: str) -> bool:
        if not phrase or not script_norm:
            return False
        toks = phrase.split()
        if len(toks) == 0 or len(toks) > len(script_toks):
            return False
        count = 0
        for idx in range(len(script_toks) - len(toks) + 1):
            if script_toks[idx : idx + len(toks)] == toks:
                count += 1
        return count >= 2

    keep = [True] * len(sub_ranges)

    # 1. Drop short empty/breath subclips when other subclips carry the dialogue
    for i, (s, e) in enumerate(sub_ranges):
        if not sub_texts[i] and (e - s) < 0.45:
            keep[i] = False

    # 2. Detect false-start stutters and duplicate retakes across subclips
    for i in range(len(sub_ranges)):
        if not keep[i] or not sub_texts[i]:
            continue
        t_i = sub_texts[i]
        toks_i = t_i.split()

        for j in range(i + 1, len(sub_ranges)):
            if not keep[j] or not sub_texts[j]:
                continue
            t_j = sub_texts[j]
            toks_j = t_j.split()

            if _is_intentional_repeat(t_i):
                continue

            # Case A: False start / stutter prefix (e.g. "wha" -> "what", "what is" -> "what is this")
            is_prefix = (
                len(toks_i) <= 3
                and len(t_i) >= 2
                and t_j.startswith(t_i)
            )
            is_word_stutter = (
                len(toks_i) == 1
                and len(toks_i[0]) >= 2
                and (
                    toks_j[0].startswith(toks_i[0])
                    or difflib.SequenceMatcher(None, toks_i[0], toks_j[0]).ratio() >= 0.72
                )
            )
            is_phrase_restart = (
                len(toks_i) <= len(toks_j)
                and toks_j[: len(toks_i)] == toks_i
            )

            if is_prefix or is_word_stutter or is_phrase_restart:
                keep[i] = False
                break

            # Case B: Duplicate / near-duplicate retake (e.g. "what" -> "what")
            sim = difflib.SequenceMatcher(None, t_i, t_j).ratio()
            if sim >= 0.78:
                score_i = difflib.SequenceMatcher(None, t_i, script_norm).ratio() if script_norm else 0.0
                score_j = difflib.SequenceMatcher(None, t_j, script_norm).ratio() if script_norm else 0.0
                if score_i > score_j + 0.08:
                    keep[j] = False
                else:
                    # Keep later (cleaner) take by default
                    keep[i] = False
                    break

    filtered = [r for r, k in zip(sub_ranges, keep) if k]
    return filtered or [sub_ranges[-1]]


def detect_active_subclips(
    audio_path: Optional[Path],
    start: float,
    end: float,
    min_silence_gap: float = 0.25,
    margin: float = 0.035,
) -> List[Tuple[float, float]]:
    """
    Inspect [start, end] in a 16 kHz mono WAV and split out any internal silence
    gaps >= *min_silence_gap* so video & audio stay 100% in sync with zero dead air.
    """
    if audio_path is None or not audio_path.is_file() or end <= start:
        return [(start, end)]
    try:
        with wave.open(str(audio_path), "rb") as wf:
            sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    except Exception:
        return [(start, end)]

    total_dur = len(samples) / float(sr) if sr > 0 else 0.0
    i0 = max(0, int(start * sr))
    i1 = min(len(samples), int(end * sr))
    frame_len = max(1, int(0.02 * sr))  # 20 ms
    chunk = samples[i0:i1]
    n_frames = len(chunk) // frame_len
    if n_frames < 4:
        return [(start, end)]

    frames = chunk[: n_frames * frame_len].reshape(n_frames, frame_len)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    peak = float(np.max(rms)) if len(rms) else 0.0
    if peak < 1e-4:
        return [(start, end)]

    thr = max(0.008, peak * 0.14)
    active = rms >= thr

    spans: List[Tuple[float, float]] = []
    cur_s: Optional[float] = None
    for idx, is_act in enumerate(active):
        t = start + idx * 0.02
        if is_act and cur_s is None:
            cur_s = t
        elif not is_act and cur_s is not None:
            if spans and (cur_s - spans[-1][1]) < min_silence_gap:
                spans[-1] = (spans[-1][0], t)
            else:
                spans.append((cur_s, t))
            cur_s = None
    if cur_s is not None:
        end_t = start + n_frames * 0.02
        if spans and (cur_s - spans[-1][1]) < min_silence_gap:
            spans[-1] = (spans[-1][0], end_t)
        else:
            spans.append((cur_s, end_t))

    cleaned: List[Tuple[float, float]] = []
    for s, e in spans:
        if (e - s) < 0.08:
            continue
        ns = round(max(start, s - margin), 3)
        ne = round(min(end, total_dur if total_dur > 0 else end, e + margin), 3)
        if ne > ns:
            if cleaned and ns <= cleaned[-1][1]:
                cleaned[-1] = (cleaned[-1][0], max(cleaned[-1][1], ne))
            else:
                cleaned.append((ns, ne))

    return cleaned or [(start, end)]


def probe_video(video_path: Path) -> Dict[str, Any]:
    """Return duration, width, height, fps, and has_audio via ffprobe."""
    cmd = [
        "ffprobe",
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(video_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"ffprobe failed for {video_path.name}: {res.stderr}")

    data = json.loads(res.stdout or "{}")
    fmt = data.get("format", {})
    duration = float(fmt.get("duration") or 0.0)

    width: Optional[int] = None
    height: Optional[int] = None
    fps: Optional[float] = None
    has_audio = False

    for st in data.get("streams", []):
        if st.get("codec_type") == "video" and width is None:
            width = int(st.get("width") or 0) or None
            height = int(st.get("height") or 0) or None
            r_fps = st.get("r_frame_rate") or st.get("avg_frame_rate") or "30/1"
            try:
                num, den = r_fps.split("/")
                fps = round(float(num) / float(den), 3) if float(den) > 0 else 30.0
            except Exception:
                fps = 30.0
        elif st.get("codec_type") == "audio":
            has_audio = True

    return {
        "duration": round(duration, 3),
        "width": width,
        "height": height,
        "fps": fps,
        "has_audio": has_audio,
    }


def extract_clip(
    video_path: Path,
    start: float,
    end: float,
    out_path: Path,
    has_audio: bool = True,
    crf: int = 18,
) -> Path:
    """
    Extract [start, end] from *video_path* with frame-accurate trimming and
    preserved A/V synchronization (H.264 + AAC 48 kHz stereo).
    """
    if end <= start:
        raise ValueError(f"Invalid clip bounds: start={start}, end={end}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    duration = round(end - start, 3)

    # Fast seek just before start, then accurate trim
    pre_seek = max(0.0, start - 1.0)
    accurate_offset = round(start - pre_seek, 3)

    if has_audio:
        cmd = [
            "ffmpeg", "-y",
            "-ss", f"{pre_seek:.3f}",
            "-i", str(video_path),
            "-ss", f"{accurate_offset:.3f}",
            "-t", f"{duration:.3f}",
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", str(crf),
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-ar", "48000",
            "-ac", "2",
            "-af", "aresample=async=1:first_pts=0",
            "-avoid_negative_ts", "make_zero",
            "-movflags", "+faststart",
            str(out_path),
        ]
    else:
        # Synthesize silent audio track so concat never fails on silent clips
        cmd = [
            "ffmpeg", "-y",
            "-ss", f"{pre_seek:.3f}",
            "-i", str(video_path),
            "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000",
            "-ss", f"{accurate_offset:.3f}",
            "-t", f"{duration:.3f}",
            "-map", "0:v:0",
            "-map", "1:a:0",
            "-shortest",
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", str(crf),
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-ar", "48000",
            "-ac", "2",
            "-movflags", "+faststart",
            str(out_path),
        ]

    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg clip extraction failed:\n{res.stderr}")
    return out_path
