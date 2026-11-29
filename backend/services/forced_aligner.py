"""
Word-Level Forced Alignment Service.

Uses WhisperX wav2vec2 forced alignment when `whisperx` is installed AND the
language has a compatible alignment model in `language_registry`.
For all other languages (or when WhisperX is not installed), performs
high-precision word-timestamp + audio-energy boundary refinement on the 16 kHz
WAV file so the first and last syllables of every dialogue block remain intact.
"""
from __future__ import annotations
import wave
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple
import numpy as np

from backend.services.language_registry import language_registry
from backend.services.speech_matcher import DialogueMatch


def _load_wav_duration_and_samples(audio_path: Optional[Path]) -> Tuple[float, Optional[np.ndarray], int]:
    if audio_path is None or not audio_path.is_file():
        return 0.0, None, 16000
    with wave.open(str(audio_path), "rb") as wf:
        sr = wf.getframerate()
        n_frames = wf.getnframes()
        raw = wf.readframes(n_frames)
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    duration = len(samples) / float(sr) if sr > 0 else 0.0
    return duration, samples, sr


def _refine_boundary_with_energy(
    samples: Optional[np.ndarray],
    sr: int,
    t: float,
    direction: str,
    search_window: float = 0.14,
) -> float:
    """
    Inspect short-time RMS energy around timestamp *t* (10 ms frames) to avoid
    cutting mid-syllable:
      - direction == "start": look slightly backward up to *search_window* for a
        low-energy valley before speech onset.
      - direction == "end": look slightly forward up to *search_window* for a
        low-energy valley after speech offset.
    """
    if samples is None or len(samples) == 0 or sr <= 0:
        return t

    frame_len = max(1, int(0.01 * sr))  # 10 ms
    total_dur = len(samples) / float(sr)

    if direction == "start":
        w_start = max(0.0, t - search_window)
        w_end = min(total_dur, t + 0.02)
    else:
        w_start = max(0.0, t - 0.02)
        w_end = min(total_dur, t + search_window)

    i0 = int(w_start * sr)
    i1 = int(w_end * sr)
    if i1 - i0 < frame_len * 2:
        return t

    chunk = samples[i0:i1]
    n_frames = len(chunk) // frame_len
    if n_frames < 2:
        return t

    frames = chunk[: n_frames * frame_len].reshape(n_frames, frame_len)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    peak = float(np.max(rms)) if len(rms) else 0.0
    if peak < 1e-5:
        return t

    # Find lowest-energy frame in the search window (threshold <= 35% of peak)
    quiet_idx = int(np.argmin(rms))
    if rms[quiet_idx] <= peak * 0.35:
        refined = w_start + (quiet_idx + 0.5) * (frame_len / float(sr))
        return round(max(0.0, min(total_dur, refined)), 3)
    return t


def tight_trim_to_speech(
    samples: Optional[np.ndarray],
    sr: int,
    start: float,
    end: float,
    margin: float = 0.035,
) -> Tuple[float, float]:
    """
    Trim leading and trailing silence inside [start, end] down to the exact
    spoken onset and offset (+ a tiny *margin* so syllables are never clipped).
    Removes dead-air gaps between consecutive Creator/AI dialogues.
    """
    if samples is None or len(samples) == 0 or sr <= 0 or end <= start:
        return start, end

    total_dur = len(samples) / float(sr)
    i0 = max(0, int(start * sr))
    i1 = min(len(samples), int(end * sr))
    frame_len = max(1, int(0.01 * sr))  # 10 ms
    chunk = samples[i0:i1]
    n_frames = len(chunk) // frame_len
    if n_frames < 3:
        return start, end

    frames = chunk[: n_frames * frame_len].reshape(n_frames, frame_len)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    peak = float(np.max(rms)) if len(rms) else 0.0
    if peak < 1e-4:
        return start, end

    thr = max(0.008, peak * 0.14)
    active = np.where(rms >= thr)[0]
    if len(active) == 0:
        return start, end

    first_frame = int(active[0])
    last_frame = int(active[-1])
    onset = start + first_frame * 0.01 - margin
    offset = start + (last_frame + 1) * 0.01 + margin

    new_start = round(max(0.0, min(start + 0.01 * first_frame, onset)), 3)
    new_end = round(min(total_dur, max(new_start + 0.08, offset)), 3)
    return new_start, new_end


def _try_whisperx_align(
    matches: List[DialogueMatch],
    audio_path: Path,
    language_code: Optional[str],
) -> Optional[List[Dict[str, Any]]]:
    """Attempt WhisperX forced alignment if installed and language is supported."""
    if not language_code or not language_registry.is_whisperx_supported(language_code):
        return None
    try:
        import whisperx  # type: ignore
        import torch  # type: ignore

        device = "cuda" if torch.cuda.is_available() else "cpu"
        audio = whisperx.load_audio(str(audio_path))
        model_a, metadata = whisperx.load_align_model(language_code=language_code, device=device)
        segs = [
            {"text": m.matched_transcription or m.script_dialogue, "start": m.start, "end": m.end}
            for m in matches
            if m.status != "missing" and m.end > m.start
        ]
        if not segs:
            return None
        aligned = whisperx.align(segs, model_a, metadata, audio, device, return_char_alignments=False)
        return aligned.get("segments", [])
    except Exception:
        return None


def align_matches(
    matches: List[DialogueMatch],
    creator_audio_path: Optional[Path],
    ai_audio_path: Optional[Path],
    creator_language: Optional[str] = None,
    ai_language: Optional[str] = None,
    padding_start: float = 0.12,
    padding_end: float = 0.15,
    remove_gaps: bool = True,
) -> List[DialogueMatch]:
    """
    Perform word-level forced alignment (WhisperX when available & supported,
    otherwise word-timestamp + audio-energy boundary refinement) and apply
    configurable padding without clipping first/last syllables.
    """
    c_dur, c_samples, c_sr = _load_wav_duration_and_samples(creator_audio_path)
    a_dur, a_samples, a_sr = _load_wav_duration_and_samples(ai_audio_path)

    # Attempt WhisperX per speaker if available
    wx_creator = (
        _try_whisperx_align(
            [m for m in matches if m.speaker == "creator"], creator_audio_path, creator_language
        )
        if creator_audio_path
        else None
    )
    wx_ai = (
        _try_whisperx_align(
            [m for m in matches if m.speaker == "ai"], ai_audio_path, ai_language
        )
        if ai_audio_path
        else None
    )
    wx_iters = {
        "creator": iter(wx_creator) if wx_creator else None,
        "ai": iter(wx_ai) if wx_ai else None,
    }

    for m in matches:
        if m.status == "missing" or m.end <= m.start:
            continue

        samples = c_samples if m.speaker == "creator" else a_samples
        sr = c_sr if m.speaker == "creator" else a_sr
        dur = c_dur if m.speaker == "creator" else a_dur

        used_wx = False
        wx_it = wx_iters.get(m.speaker)
        if wx_it is not None:
            try:
                wx_seg = next(wx_it)
                wx_words = wx_seg.get("words") or []
                valid_w = [w for w in wx_words if "start" in w and "end" in w]
                if valid_w:
                    m.start = round(float(valid_w[0]["start"]), 3)
                    m.end = round(float(valid_w[-1]["end"]), 3)
                    m.words = [
                        {
                            "word": w.get("word", ""),
                            "start": round(float(w["start"]), 3),
                            "end": round(float(w["end"]), 3),
                            "confidence": round(float(w.get("score", 0.9)), 3),
                        }
                        for w in valid_w
                    ]
                    used_wx = True
            except StopIteration:
                pass

        if not used_wx:
            # Refine first/last word boundaries using audio energy valleys
            refined_start = _refine_boundary_with_energy(samples, sr, m.start, "start")
            refined_end = _refine_boundary_with_energy(samples, sr, m.end, "end")
            if refined_end > refined_start:
                m.start = refined_start
                m.end = refined_end

        if remove_gaps and samples is not None:
            # Trim leading/trailing silence tightly so there is no dead-air pause
            # between consecutive Creator & AI turns, keeping a 35 ms syllable buffer.
            t_start, t_end = tight_trim_to_speech(samples, sr, m.start, m.end, margin=0.035)
            m.start = t_start
            m.end = max(t_start + 0.05, t_end)
        else:
            # Apply configurable padding (clamped to [0, duration])
            padded_start = max(0.0, round(m.start - max(0.0, padding_start), 3))
            padded_end = round(m.end + max(0.0, padding_end), 3)
            if dur > 0.0:
                padded_end = min(round(dur, 3), padded_end)

            m.start = padded_start
            m.end = max(padded_start + 0.05, padded_end)
        m.notes = (m.notes or "").strip() or None
        # Tag alignment method on words/metadata via notes if needed
        m._alignment_method = "whisperx" if used_wx else "whisper_word_energy"  # type: ignore[attr-defined]

    return matches
