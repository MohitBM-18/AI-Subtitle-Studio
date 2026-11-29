"""
AI Subtitle Studio – Centralised configuration loaded from .env
"""
import os
from pathlib import Path
from pydantic_settings import BaseSettings
from pydantic import field_validator


BASE_DIR = Path(__file__).resolve().parent.parent  # project root


class Settings(BaseSettings):
    # ── Server ────────────────────────────────────────────────
    host: str = "127.0.0.1"
    port: int = 8000

    # ── OpenAI (optional) ─────────────────────────────────────
    openai_api_key: str = ""

    # ── Local Whisper (free, default) ─────────────────────────
    whisper_model: str = "small"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"

    # ── Upload limits ─────────────────────────────────────────
    max_video_size_mb: int = 500
    max_video_duration_seconds: int = 3600
    allowed_extensions: str = ".mp4,.mov,.mkv,.avi,.webm"

    # ── Storage ───────────────────────────────────────────────
    upload_dir: str = "storage/uploads"
    temp_dir:   str = "storage/temporary"
    output_dir: str = "storage/outputs"
    auto_editor_dir: str = "storage/auto_editor"

    # ── Auto Editor defaults ──────────────────────────────────
    auto_editor_script_extensions: str = ".txt,.md,.markdown,.docx,.pdf"
    auto_editor_audio_extensions: str = ".mp3,.wav,.m4a,.aac,.ogg"
    max_script_size_mb: int = 20
    max_sfx_size_mb: int = 50
    auto_editor_padding_start: float = 0.12
    auto_editor_padding_end: float = 0.15
    auto_editor_min_clip_duration: float = 0.35
    auto_editor_max_clip_duration: float = 120.0
    auto_editor_transition_duration: float = 0.0

    # ── CORS ──────────────────────────────────────────────────
    cors_origins: str = "*"

    # ── Cleanup ───────────────────────────────────────────────
    cleanup_after_hours: int = 24

    model_config = {"env_file": str(BASE_DIR / ".env"), "extra": "ignore"}

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    # ── Computed paths ────────────────────────────────────────
    @property
    def upload_path(self) -> Path:
        p = BASE_DIR / self.upload_dir
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def temp_path(self) -> Path:
        p = BASE_DIR / self.temp_dir
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def output_path(self) -> Path:
        p = BASE_DIR / self.output_dir
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def auto_editor_path(self) -> Path:
        p = BASE_DIR / self.auto_editor_dir
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def allowed_ext_set(self) -> set:
        return {e.strip().lower() for e in self.allowed_extensions.split(",")}

    @property
    def allowed_script_ext_set(self) -> set:
        return {e.strip().lower() for e in self.auto_editor_script_extensions.split(",")}

    @property
    def allowed_audio_ext_set(self) -> set:
        return {e.strip().lower() for e in self.auto_editor_audio_extensions.split(",")}


settings = Settings()
