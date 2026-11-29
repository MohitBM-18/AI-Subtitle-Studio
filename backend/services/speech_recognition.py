"""
Speech recognition service – local, 100% free transcription with word-level
timestamps using faster-whisper (CTranslate2).
"""
import hashlib
import json
import wave
from pathlib import Path
from typing import Dict, List, Optional, Any
import numpy as np
from faster_whisper import WhisperModel
from backend.config import settings
from backend.models.schemas import WordTimestamp, SubtitleSegment

_models: Dict[str, WhisperModel] = {}


def _resolve_device_and_compute() -> tuple[str, str]:
    device = settings.whisper_device
    compute_type = settings.whisper_compute_type
    if device == "auto":
        try:
            import ctranslate2

            if ctranslate2.get_cuda_device_count() > 0:
                return "cuda", "float16"
        except Exception:
            pass
        return "cpu", "int8"
    return device, compute_type


def get_whisper_model(model_size: Optional[str] = None) -> WhisperModel:
    """Lazily load and cache a local WhisperModel keyed by model size."""
    size = (model_size or settings.whisper_model).strip()
    if size not in _models:
        device, compute_type = _resolve_device_and_compute()
        _models[size] = WhisperModel(
            size,
            device=device,
            compute_type=compute_type,
        )
    return _models[size]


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


def _audio_cache_key(
    audio_path: Path,
    model_size: str,
    language: Optional[str],
    code_switching: bool,
    initial_prompt: Optional[str] = None,
) -> str:
    h = hashlib.sha256()
    with audio_path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    h.update(
        f"|{model_size}|{language or 'auto'}|{int(code_switching)}|{initial_prompt or ''}".encode("utf-8")
    )
    return h.hexdigest()


def transcribe_multilingual(
    audio_path: Path,
    language: Optional[str] = None,
    model_size: Optional[str] = None,
    code_switching: bool = True,
    cache_dir: Optional[Path] = None,
    initial_prompt: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Multilingual transcription with disk caching, optional script initial_prompt
    priming, and code-switching language inspection across segments.
    """
    eff_model = (model_size or settings.whisper_model).strip()
    eff_lang = None if not language or language.lower() == "auto" else language.lower()
    eff_prompt = initial_prompt.strip()[:240] if initial_prompt and initial_prompt.strip() else None

    cache_file: Optional[Path] = None
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        key = _audio_cache_key(audio_path, eff_model, eff_lang, code_switching, eff_prompt)
        cache_file = cache_dir / f"asr_{key}.json"
        if cache_file.is_file():
            data = json.loads(cache_file.read_text(encoding="utf-8"))
            data["segments"] = [SubtitleSegment(**s) for s in data["segments"]]
            data["cached"] = True
            return data

    model = get_whisper_model(eff_model)
    audio = load_wav_as_float32(audio_path)
    duration = round(len(audio) / 16000.0, 3)

    segments_gen, info = model.transcribe(
        audio,
        language=eff_lang,
        initial_prompt=eff_prompt,
        word_timestamps=True,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 200, "speech_pad_ms": 150},
        beam_size=5,
        condition_on_previous_text=not code_switching,
    )

    primary_lang = info.language or "en"
    primary_conf = round(float(getattr(info, "language_probability", 1.0)), 3)

    segments: List[SubtitleSegment] = []
    text_parts: List[str] = []
    lang_counts: Dict[str, float] = {primary_lang: primary_conf}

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
                        confidence=round(float(getattr(w, "probability", 1.0)), 3),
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

    # Code-switching check: if auto-language and multiple segments exist,
    # probe longer segments (>2.0s) when primary confidence < 0.92 to surface secondary languages.
    if eff_lang is None and code_switching and len(segments) > 1 and primary_conf < 0.92:
        for seg in segments[:12]:
            if (seg.end - seg.start) < 2.0:
                continue
            s_idx = max(0, int(seg.start * 16000))
            e_idx = min(len(audio), int(seg.end * 16000))
            if e_idx - s_idx < 16000:
                continue
            try:
                _, seg_info = model.transcribe(audio[s_idx:e_idx], beam_size=1, vad_filter=False)
                s_lang = getattr(seg_info, "language", None)
                s_prob = round(float(getattr(seg_info, "language_probability", 0.0)), 3)
                if s_lang and s_prob >= 0.65:
                    lang_counts[s_lang] = max(lang_counts.get(s_lang, 0.0), s_prob)
            except Exception:
                pass

    detected_languages = [
        {"code": k, "confidence": v}
        for k, v in sorted(lang_counts.items(), key=lambda kv: kv[1], reverse=True)
    ]

    result = {
        "language": primary_lang,
        "language_confidence": primary_conf,
        "detected_languages": detected_languages,
        "full_text": " ".join(text_parts),
        "segments": segments,
        "duration": duration,
        "cached": False,
    }

    if cache_file is not None:
        serializable = {
            **result,
            "segments": [s.model_dump() for s in segments],
        }
        cache_file.write_text(json.dumps(serializable, ensure_ascii=False), encoding="utf-8")

    return result
