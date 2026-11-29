"""
Pydantic schemas for the AI Script-Based Auto Video Editor.
"""
from __future__ import annotations
from typing import Optional, List, Literal, Dict, Any
from pydantic import BaseModel, Field


SpeakerType = Literal["creator", "ai"]
MatchStatus = Literal["matched", "needs_review", "missing"]
AspectRatioType = Literal["original", "9:16", "1:1", "16:9"]
AspectFitMode = Literal["blur", "fit", "crop"]
ResolutionType = Literal["original", "1080p", "720p", "480p"]
SubtitleModeType = Literal["none", "sentence", "karaoke"]
SubtitleOutputType = Literal["overlay", "original", "translated", "both"]


# ── Script Parsing ────────────────────────────────────────────────────────────
class ScriptSegment(BaseModel):
    order: int
    speaker: SpeakerType
    text: str
    overlay_text: Optional[str] = None
    slot: Optional[int] = None
    creator_name: Optional[str] = None
    hook: Optional[str] = None
    language: str = "auto"


class ParsedScript(BaseModel):
    title: Optional[str] = None
    hooks: List[str] = Field(default_factory=list)
    slots: List[Dict[str, Any]] = Field(default_factory=list)
    segments: List[ScriptSegment] = Field(default_factory=list)
    raw_text: Optional[str] = None


class ScriptUploadResponse(BaseModel):
    job_id: str
    filename: str
    parsed_script: ParsedScript
    message: str = "Script uploaded and parsed successfully."


# ── Video Upload ──────────────────────────────────────────────────────────────
class VideoMeta(BaseModel):
    video_id: str
    original_filename: str
    size_mb: float
    duration: Optional[float] = None
    width: Optional[int] = None
    height: Optional[int] = None
    fps: Optional[float] = None


class VideosUploadResponse(BaseModel):
    job_id: str
    creator_video: VideoMeta
    ai_video: VideoMeta
    message: str = "Both videos uploaded successfully."


# ── Language Detection & Analysis Request ─────────────────────────────────────
class LanguageInfo(BaseModel):
    code: str
    name: str
    confidence: float
    detected_languages: List[Dict[str, Any]] = Field(default_factory=list)
    whisperx_supported: bool = False


class CreatorIntroOutroSettings(BaseModel):
    intro_enabled: bool = True
    intro_seconds: float = Field(default=2.0, ge=0.0, le=10.0)
    outro_enabled: bool = True
    outro_seconds: float = Field(default=4.0, ge=0.0, le=15.0)
    sfx_id: Optional[str] = None
    sfx_filename: Optional[str] = None
    sfx_duration: Optional[float] = None
    sfx_volume: float = Field(default=1.0, ge=0.0, le=2.0)
    outro_original_audio_volume: float = Field(default=1.0, ge=0.0, le=2.0)
    sfx_fade_in: float = Field(default=0.0, ge=0.0, le=5.0)
    sfx_fade_out: float = Field(default=0.3, ge=0.0, le=5.0)


class AnalyzeRequest(BaseModel):
    job_id: str
    segments: Optional[List[ScriptSegment]] = None  # optional user-edited script segments
    creator_language: Optional[str] = None          # "auto" or ISO-639-1 code
    ai_language: Optional[str] = None               # "auto" or ISO-639-1 code
    model_size: Optional[str] = None                # tiny|base|small|medium|large-v3
    padding_start: float = 0.12
    padding_end: float = 0.15
    min_clip_duration: float = 0.35
    max_clip_duration: float = 120.0
    transition_duration: float = 0.0
    code_switching: bool = True
    remove_gaps: bool = True
    creator_intro_enabled: bool = True
    creator_intro_mode: Literal["auto", "always", "off"] = "auto"
    creator_intro_seconds: float = Field(default=2.0, ge=0.0, le=10.0)
    creator_outro_enabled: bool = True
    creator_outro_seconds: float = Field(default=4.0, ge=0.0, le=15.0)
    silence_threshold_db: float = -35.0
    min_silence_duration: float = 0.5
    preserve_short_pauses: bool = True
    remove_long_gaps: bool = True
    boundary_padding: float = 0.08


# ── Timeline & Matching ───────────────────────────────────────────────────────
class TimelineSegment(BaseModel):
    segment_number: int
    speaker: SpeakerType
    source_video: str                               # "creator" | "ai"
    source_video_id: str
    original_start: float
    original_end: float
    output_start: float
    output_end: float
    duration: float
    dialogue_text: str
    subtitle_text: Optional[str] = None
    matched_transcription: str = ""
    confidence: float = 0.0
    status: MatchStatus = "matched"
    alignment_method: str = "whisper_word_energy"
    detected_language: Optional[str] = None
    words: List[Dict[str, Any]] = Field(default_factory=list)
    notes: Optional[str] = None
    clip_filename: Optional[str] = None
    included: bool = True
    volume: float = 1.0
    muted: bool = False
    sfx_id: Optional[str] = None
    sfx_volume: float = 1.0


class SyncReport(BaseModel):
    total_segments: int = 0
    matched_count: int = 0
    needs_review_count: int = 0
    missing_count: int = 0
    creator_language: Optional[LanguageInfo] = None
    ai_language: Optional[LanguageInfo] = None
    warnings: List[str] = Field(default_factory=list)


class DurationSummary(BaseModel):
    creator_original_duration: float = 0.0
    ai_original_duration: float = 0.0
    creator_dialogue_duration: float = 0.0
    ai_dialogue_duration: float = 0.0
    removed_silence: float = 0.0
    creator_introduction: float = 0.0
    creator_outro: float = 0.0
    final_estimated_duration: float = 0.0
    creator_segments: int = 0
    ai_segments: int = 0
    matched_dialogues: int = 0
    unmatched_dialogues: int = 0
    sync_warnings: int = 0


class TimelineData(BaseModel):
    job_id: str
    approved: bool = False
    total_duration: float = 0.0
    transition_duration: float = 0.0
    segments: List[TimelineSegment] = Field(default_factory=list)
    sync_report: Optional[SyncReport] = None
    duration_summary: Optional[DurationSummary] = None


class TimelineUpdateRequest(BaseModel):
    approved: Optional[bool] = None
    transition_duration: Optional[float] = None
    segments: List[TimelineSegment]


# ── Render & Export ───────────────────────────────────────────────────────────
class AutoEditorRenderRequest(BaseModel):
    resolution: ResolutionType = "original"
    aspect_ratio: AspectRatioType = "original"
    aspect_fit_mode: AspectFitMode = "blur"
    transition_duration: float = 0.0
    subtitle_mode: SubtitleModeType = "none"
    subtitle_output: SubtitleOutputType = "overlay"
    target_language: Optional[str] = None
    crf: int = 18
    remove_gaps: bool = True
    outro_sfx_id: Optional[str] = None
    outro_sfx_volume: float = Field(default=1.0, ge=0.0, le=2.0)
    outro_original_audio_volume: float = Field(default=1.0, ge=0.0, le=2.0)
    outro_sfx_fade_in: float = Field(default=0.0, ge=0.0, le=5.0)
    outro_sfx_fade_out: float = Field(default=0.3, ge=0.0, le=5.0)


class AutoEditorJobStatus(BaseModel):
    job_id: str
    status: str                                     # queued|ready_for_analysis|running|processing|awaiting_review|rendering|completed|done|failed
    stage: str = "Created"
    stage_name: Optional[str] = None
    stage_index: int = 0
    progress: int = 0
    overall_progress: int = 0
    message: Optional[str] = None
    completed_tasks: int = 0
    total_tasks: int = 0
    current_file: Optional[str] = None
    error: Optional[str] = None
    parsed_script: Optional[ParsedScript] = None
    creator_video: Optional[VideoMeta] = None
    ai_video: Optional[VideoMeta] = None
    sync_report: Optional[SyncReport] = None
    duration_summary: Optional[DurationSummary] = None
    intro_outro_settings: Optional[CreatorIntroOutroSettings] = None
    timeline: Optional[TimelineData] = None
    ai_timeline_snapshot: Optional[TimelineData] = None
    manual_timeline: Optional[TimelineData] = None
    progress_detail: Optional[Dict[str, Any]] = None
    result: Optional[Dict[str, Any]] = None
    ai_rendered_result: Optional[Dict[str, Any]] = None
    manual_result: Optional[Dict[str, Any]] = None
    last_render_request: Optional[AutoEditorRenderRequest] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
