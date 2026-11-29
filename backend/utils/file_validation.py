"""
File validation utilities
"""
from pathlib import Path
from backend.config import settings


def validate_upload(file_path: Path) -> tuple[bool, str]:
    """Return (ok, error_message). Call after the file is saved to disk."""
    suffix = file_path.suffix.lower()
    if suffix not in settings.allowed_ext_set:
        return False, (
            f"Unsupported file type '{suffix}'. "
            f"Allowed: {', '.join(sorted(settings.allowed_ext_set))}"
        )
    size_mb = file_path.stat().st_size / (1024 * 1024)
    if size_mb > settings.max_video_size_mb:
        return False, (
            f"File size {size_mb:.1f} MB exceeds the {settings.max_video_size_mb} MB limit."
        )
    return True, ""


def validate_script_upload(file_path: Path) -> tuple[bool, str]:
    """Return (ok, error_message) for uploaded script files (.txt, .md, .docx, .pdf)."""
    suffix = file_path.suffix.lower()
    if suffix not in settings.allowed_script_ext_set:
        return False, (
            f"Unsupported script file type '{suffix}'. "
            f"Allowed: {', '.join(sorted(settings.allowed_script_ext_set))}"
        )
    size_mb = file_path.stat().st_size / (1024 * 1024)
    if size_mb > settings.max_script_size_mb:
        return False, (
            f"Script size {size_mb:.1f} MB exceeds the {settings.max_script_size_mb} MB limit."
        )
    return True, ""


def validate_audio_upload(file_path: Path) -> tuple[bool, str]:
    """Return (ok, error_message) for uploaded audio SFX files (.mp3, .wav, .m4a, .aac, .ogg)."""
    suffix = file_path.suffix.lower()
    if suffix not in settings.allowed_audio_ext_set:
        return False, (
            f"Unsupported audio file type '{suffix}'. "
            f"Allowed: {', '.join(sorted(settings.allowed_audio_ext_set))}"
        )
    size_mb = file_path.stat().st_size / (1024 * 1024)
    if size_mb > settings.max_sfx_size_mb:
        return False, (
            f"Audio size {size_mb:.1f} MB exceeds the {settings.max_sfx_size_mb} MB limit."
        )
    return True, ""


def safe_resolve_path(base_dir: Path, filename: str) -> Path:
    """
    Resolve *filename* strictly inside *base_dir*, stripping directory traversal
    and raising ValueError if the resolved path escapes *base_dir*.
    """
    clean_name = Path(filename).name
    if not clean_name or clean_name in {".", ".."}:
        raise ValueError("Invalid filename.")
    base_resolved = base_dir.resolve()
    target = (base_resolved / clean_name).resolve()
    if target.parent != base_resolved and base_resolved not in target.parents:
        raise ValueError("Path traversal detected.")
    return target
