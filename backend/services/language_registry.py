"""
Extensible Multilingual Language Registry.

Dynamically discovers all 100 languages supported by faster-whisper's tokenizer
instead of hardcoding a fixed subset, while tracking WhisperX alignment model
availability, script family, and translation code mappings.
"""
from __future__ import annotations
from dataclasses import dataclass
from typing import Dict, List, Optional


@dataclass
class LanguageSpec:
    code: str
    name: str
    script_family: str = "other"
    whisperx_supported: bool = False
    translate_code: Optional[str] = None


# Human-readable names for Whisper's 100 language codes
_LANGUAGE_NAMES: Dict[str, str] = {
    "en": "English", "zh": "Chinese", "de": "German", "es": "Spanish", "ru": "Russian",
    "ko": "Korean", "fr": "French", "ja": "Japanese", "pt": "Portuguese", "tr": "Turkish",
    "pl": "Polish", "ca": "Catalan", "nl": "Dutch", "ar": "Arabic", "sv": "Swedish",
    "it": "Italian", "id": "Indonesian", "hi": "Hindi", "fi": "Finnish", "vi": "Vietnamese",
    "he": "Hebrew", "uk": "Ukrainian", "el": "Greek", "ms": "Malay", "cs": "Czech",
    "ro": "Romanian", "da": "Danish", "hu": "Hungarian", "ta": "Tamil", "no": "Norwegian",
    "th": "Thai", "ur": "Urdu", "hr": "Croatian", "bg": "Bulgarian", "lt": "Lithuanian",
    "la": "Latin", "mi": "Maori", "ml": "Malayalam", "cy": "Welsh", "sk": "Slovak",
    "te": "Telugu", "fa": "Persian", "lv": "Latvian", "bn": "Bengali", "sr": "Serbian",
    "az": "Azerbaijani", "sl": "Slovenian", "kn": "Kannada", "et": "Estonian", "mk": "Macedonian",
    "br": "Breton", "eu": "Basque", "is": "Icelandic", "hy": "Armenian", "ne": "Nepali",
    "mn": "Mongolian", "bs": "Bosnian", "kk": "Kazakh", "sq": "Albanian", "sw": "Swahili",
    "gl": "Galician", "mr": "Marathi", "pa": "Punjabi", "si": "Sinhala", "km": "Khmer",
    "sn": "Shona", "yo": "Yoruba", "so": "Somali", "af": "Afrikaans", "oc": "Occitan",
    "ka": "Georgian", "be": "Belarusian", "tg": "Tajik", "sd": "Sindhi", "gu": "Gujarati",
    "am": "Amharic", "yi": "Yiddish", "lo": "Lao", "uz": "Uzbek", "fo": "Faroese",
    "ht": "Haitian Creole", "ps": "Pashto", "tk": "Turkmen", "nn": "Nynorsk", "mt": "Maltese",
    "sa": "Sanskrit", "lb": "Luxembourgish", "my": "Myanmar", "bo": "Tibetan", "tl": "Tagalog",
    "mg": "Malagasy", "as": "Assamese", "tt": "Tatar", "haw": "Hawaiian", "ln": "Lingala",
    "ha": "Hausa", "ba": "Bashkir", "jw": "Javanese", "su": "Sundanese", "yue": "Cantonese",
}

# Languages with verified WhisperX default wav2vec2 alignment models
_WHISPERX_ALIGN_SUPPORTED = {
    "en", "fr", "de", "es", "it", "ja", "zh", "nl", "uk", "pt", "ar",
    "cs", "ru", "pl", "hu", "fi", "fa", "el", "tr", "da", "he", "vi",
    "ko", "ur", "te", "hi", "ca", "ml", "no", "nn", "sk", "sl", "hr",
    "ro", "eu", "gl", "ka",
}

_TRANSLATE_OVERRIDES = {
    "zh": "zh-CN",
    "jw": "jv",
    "he": "iw",
}

_LATIN_CODES = {
    "en", "de", "es", "fr", "pt", "ca", "nl", "sv", "it", "id", "vi", "ms", "cs", "ro",
    "da", "hu", "no", "hr", "lt", "la", "mi", "cy", "sk", "lv", "sl", "et", "br", "eu",
    "is", "bs", "sq", "sw", "gl", "sn", "yo", "so", "af", "oc", "uz", "fo", "ht", "tk",
    "nn", "mt", "lb", "tl", "mg", "haw", "ln", "ha", "jw", "su", "tr", "pl", "fi", "az",
}


def _infer_script_family(code: str) -> str:
    if code in _LATIN_CODES:
        return "latin"
    if code in {"hi", "mr", "ne", "sa"}:
        return "devanagari"
    if code in {"kn", "ta", "te", "ml"}:
        return "dravidian"
    if code in {"bn", "as"}:
        return "bengali"
    if code in {"pa", "gu"}:
        return "indic_other"
    if code in {"zh", "yue", "ja", "ko"}:
        return "cjk"
    if code in {"ar", "ur", "fa", "ps", "sd"}:
        return "arabic"
    if code in {"ru", "uk", "bg", "sr", "mk", "be", "kk", "tg", "tt", "ba"}:
        return "cyrillic"
    return "other"


class LanguageRegistry:
    """Extensible registry of Whisper-supported and custom-registered languages."""

    def __init__(self) -> None:
        self._languages: Dict[str, LanguageSpec] = {}
        self._load_whisper_languages()

    def _load_whisper_languages(self) -> None:
        codes: List[str] = []
        try:
            from faster_whisper.tokenizer import _LANGUAGE_CODES  # type: ignore

            codes = list(_LANGUAGE_CODES)
        except Exception:
            codes = list(_LANGUAGE_NAMES.keys())

        for code in codes:
            c = code.lower().strip()
            self._languages[c] = LanguageSpec(
                code=c,
                name=_LANGUAGE_NAMES.get(c, c.upper()),
                script_family=_infer_script_family(c),
                whisperx_supported=(c in _WHISPERX_ALIGN_SUPPORTED),
                translate_code=_TRANSLATE_OVERRIDES.get(c, c),
            )

    def register(self, spec: LanguageSpec) -> None:
        """Register or override a language at runtime."""
        self._languages[spec.code.lower().strip()] = spec

    def get(self, code: Optional[str]) -> Optional[LanguageSpec]:
        if not code:
            return None
        c = code.lower().strip()
        if c in self._languages:
            return self._languages[c]
        # Allow matching by full English name (e.g., "Romanian" -> "ro")
        for spec in self._languages.values():
            if spec.name.lower() == c:
                return spec
        return None

    def normalize_code(self, code_or_name: Optional[str]) -> Optional[str]:
        if not code_or_name or code_or_name.strip().lower() == "auto":
            return None
        spec = self.get(code_or_name)
        return spec.code if spec else code_or_name.strip().lower()

    def is_whisperx_supported(self, code: Optional[str]) -> bool:
        spec = self.get(code)
        return bool(spec and spec.whisperx_supported)

    def list_all(self) -> List[Dict[str, object]]:
        return [
            {
                "code": spec.code,
                "name": spec.name,
                "script_family": spec.script_family,
                "whisperx_supported": spec.whisperx_supported,
            }
            for spec in sorted(self._languages.values(), key=lambda s: s.name)
        ]


language_registry = LanguageRegistry()
