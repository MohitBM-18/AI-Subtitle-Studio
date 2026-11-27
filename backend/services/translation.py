"""
Translation service – 100% free translation via deep-translator (Google Translate).
Supports 100+ languages without requiring any API key.
"""
from deep_translator import GoogleTranslator

# Map UI language names to GoogleTranslator language codes where needed
LANGUAGE_CODE_MAP = {
    "english": "en",
    "hindi": "hi",
    "kannada": "kn",
    "tamil": "ta",
    "telugu": "te",
    "malayalam": "ml",
    "bengali": "bn",
    "marathi": "mr",
    "gujarati": "gu",
    "punjabi": "pa",
    "spanish": "es",
    "french": "fr",
    "german": "de",
    "italian": "it",
    "portuguese": "pt",
    "japanese": "ja",
    "korean": "ko",
    "chinese": "zh-CN",
    "arabic": "ar",
    "russian": "ru",
}


def translate_text(text: str, target_language: str) -> str:
    """
    Translate *text* into *target_language* (e.g. "English", "Hindi", "Kannada").
    """
    if not text.strip():
        return text

    target_key = target_language.strip().lower()
    target_code = LANGUAGE_CODE_MAP.get(target_key, target_key)

    translator = GoogleTranslator(source="auto", target=target_code)
    translated = translator.translate(text)
    return (translated or text).strip()
