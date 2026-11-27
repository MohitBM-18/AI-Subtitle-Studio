"""
Language detection service – free local detection via faster-whisper.
"""
from pathlib import Path
from backend.services.speech_recognition import get_whisper_model, load_wav_as_float32


def detect_language(audio_path: Path) -> tuple[str, float]:
    """
    Returns (language_code, confidence), e.g. ('en', 0.98).
    """
    model = get_whisper_model()
    audio = load_wav_as_float32(audio_path)
    _, info = model.transcribe(audio, beam_size=1, vad_filter=True)
    language = getattr(info, "language", "en") or "en"
    confidence = round(getattr(info, "language_probability", 1.0), 3)
    return language, confidence
