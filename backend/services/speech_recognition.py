"""
Speech recognition service – local, 100% free transcription with word-level
timestamps using faster-whisper (CTranslate2).
"""
import wave
from pathlib import Path
from typing import List, Optional
import numpy as np
from faster_whisper import WhisperModel
from backend.config import settings
from backend.models.schemas import WordTimestamp, SubtitleSegment

_model: Optional[WhisperModel] = None


def get_whisper_model() -> WhisperModel:
    """Lazily load and cache the local WhisperModel."""
    global _model
    if _model is None:
        _model = WhisperModel(
            settings.whisper_model,
            device=settings.whisper_device,
            compute_type=settings.whisper_compute_type,
        )
    return _model


def load_wav_as_float32(audio_path: Path) -> np.ndarray:
    """Read a 16 kHz mono PCM16 WAV file into a normalized float32 numpy array."""
    with wave.open(str(audio_path), "rb") as wf:
        raw = wf.readframes(wf.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def transcribe(audio_path: Path, language: Optional[str] = None) -> dict:
    """
    Transcribe *audio_path* locally using faster-whisper.
    Returns a dict with:
        language            : detected ISO-639-1 code
        language_confidence : probability (0.0–1.0)
        full_text           : complete transcript
        segments            : list of SubtitleSegment with word-level timestamps
    """
    model = get_whisper_model()
    audio = load_wav_as_float32(audio_path)

    segments_gen, info = model.transcribe(
        audio,
        language=language,
        word_timestamps=True,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500},
        beam_size=5,
    )

    segments: List[SubtitleSegment] = []
    text_parts: List[str] = []

    for seg in segments_gen:
        seg_text = seg.text.strip()
        if not seg_text:
            continue
        text_parts.append(seg_text)

        words: List[WordTimestamp] = []
        if seg.words:
            for w in seg.words:
                words.append(
                    WordTimestamp(
                        word=w.word,
                        start=round(w.start, 3),
                        end=round(w.end, 3),
                        confidence=round(getattr(w, "probability", 1.0), 3),
                    )
                )

        segments.append(
            SubtitleSegment(
                text=seg_text,
                start=round(seg.start, 3),
                end=round(seg.end, 3),
                words=words,
            )
        )

    return {
        "language": info.language or "en",
        "language_confidence": round(getattr(info, "language_probability", 1.0), 3),
        "full_text": " ".join(text_parts),
        "segments": segments,
    }
