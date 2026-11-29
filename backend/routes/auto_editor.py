"""
AI Auto Editor API Routes.

Integrates with existing AI Subtitle Studio services (audio extraction,
multilingual Faster-Whisper transcription, translation, subtitle generation,
FFmpeg rendering) while keeping all existing endpoints untouched.
"""
from __future__ import annotations
import shutil
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse

from backend.config import settings
from backend.models.auto_editor_schemas import (
    AnalyzeRequest,
    AutoEditorJobStatus,
    AutoEditorRenderRequest,
    CreatorIntroOutroSettings,
    LanguageInfo,
    ScriptUploadResponse,
    SyncReport,
    TimelineData,
    TimelineSegment,
    TimelineUpdateRequest,
    VideoMeta,
    VideosUploadResponse,
)
from backend.services.audio_extractor import extract_audio
from backend.services.auto_video_editor import (
    mix_outro_sound_effect,
    render_auto_edited_video,
    validate_rendered_video,
)
from backend.services.clip_extractor import extract_clip, probe_video
from backend.services.dialogue_duration_calculator import calculate_duration_summary
from backend.services.dialogue_segmenter import CutSpec, build_cut_specs
from backend.services.forced_aligner import align_matches
from backend.services.job_progress_tracker import (
    init_progress_state,
    mark_stage_completed,
    update_task,
)
from backend.services.job_store import job_store
from backend.services.language_registry import language_registry
from backend.services.script_parser import parse_script_file, parse_script_text
from backend.services.silence_detector import detect_silence_ffmpeg, trim_dialogue_with_silence
from backend.services.speech_matcher import detect_speech_turns, match_script_to_transcripts
from backend.services.speech_recognition import transcribe_multilingual
from backend.services.timeline_builder import build_timeline, recalculate_timeline
from backend.utils.file_validation import (
    safe_resolve_path,
    validate_audio_upload,
    validate_script_upload,
    validate_upload,
)

router = APIRouter(prefix="/auto-editor", tags=["auto-editor"])

CHUNK_SIZE = 1024 * 1024  # 1 MB streaming chunks


def _get_job_or_404(job_id: str) -> AutoEditorJobStatus:
    try:
        job = job_store.get(job_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid job identifier.")
    if job is None:
        raise HTTPException(status_code=404, detail="Auto Editor job not found.")
    return job


def _update_stage(
    job: AutoEditorJobStatus,
    status: str,
    stage: str,
    stage_index: int,
    progress: int,
) -> None:
    job.status = status
    job.stage = stage
    job.stage_name = stage
    job.stage_index = stage_index
    job.progress = progress
    job.overall_progress = progress
    if job.progress_detail:
        job.completed_tasks = job.progress_detail.get("completed_tasks", 0)
        job.total_tasks = job.progress_detail.get("total_tasks", 0)
        job.current_file = job.progress_detail.get("current_file")
        job.message = job.progress_detail.get("message")
    job_store.save(job)


def _sync_tracker_fields(job: AutoEditorJobStatus) -> None:
    if job.progress_detail:
        pd = job.progress_detail
        job.stage_name = pd.get("stage_name")
        job.overall_progress = pd.get("overall_progress", job.progress)
        job.completed_tasks = pd.get("completed_tasks", 0)
        job.total_tasks = pd.get("total_tasks", 0)
        job.current_file = pd.get("current_file")
        job.message = pd.get("message")
        job_store.save(job)


async def _stream_upload(file: UploadFile, dest: Path) -> None:
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("wb") as out:
            while chunk := await file.read(CHUNK_SIZE):
                out.write(chunk)
    except Exception as exc:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"File upload failed: {exc}")


@router.get("/languages", summary="List all supported Whisper & alignment languages")
async def list_languages():
    return {"languages": language_registry.list_all()}


@router.get("/sfx", summary="List uploaded Outro Sound Effects")
async def list_sfx():
    sfx_dir = settings.auto_editor_path / "sfx"
    sfx_dir.mkdir(parents=True, exist_ok=True)
    meta_file = sfx_dir / "index.json"
    import json

    items = []
    if meta_file.is_file():
        try:
            items = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            items = []
    # Filter to files that still exist
    items = [it for it in items if (sfx_dir / it.get("sfx_id", "")).is_file()]
    return {"sfx_files": items}


@router.post("/upload-sfx", summary="Upload an Outro Sound Effect (MP3, WAV, M4A, AAC, OGG)")
async def upload_sfx(
    file: UploadFile = File(...),
    job_id: Optional[str] = Form(None),
):
    if not file.filename:
        raise HTTPException(status_code=400, detail="Missing audio filename.")
    suffix = Path(file.filename).suffix.lower()
    if suffix not in settings.allowed_audio_ext_set:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported audio file '{suffix}'. Allowed: {', '.join(sorted(settings.allowed_audio_ext_set))}",
        )

    sfx_dir = settings.auto_editor_path / "sfx"
    sfx_dir.mkdir(parents=True, exist_ok=True)
    sfx_id = f"{uuid.uuid4()}{suffix}"
    dest = sfx_dir / sfx_id
    await _stream_upload(file, dest)

    ok, err = validate_audio_upload(dest)
    if not ok:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=err)

    try:
        probe = probe_video(dest)
        dur = float(probe.get("duration") or 0.0)
    except Exception:
        dur = 0.0

    orig_name = Path(file.filename).name
    entry = {
        "sfx_id": sfx_id,
        "filename": orig_name,
        "duration": round(dur, 2),
        "preview_url": f"/api/auto-editor/sfx/{sfx_id}",
    }

    import json

    meta_file = sfx_dir / "index.json"
    items = []
    if meta_file.is_file():
        try:
            items = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            items = []
    items.insert(0, entry)
    meta_file.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")

    if job_id:
        job = job_store.get(job_id)
        if job:
            cfg = job.intro_outro_settings or CreatorIntroOutroSettings()
            cfg.sfx_id = sfx_id
            cfg.sfx_filename = orig_name
            cfg.sfx_duration = round(dur, 2)
            job.intro_outro_settings = cfg
            job_store.save(job)

    return entry


@router.get("/sfx/{sfx_id}", summary="Stream an uploaded Outro Sound Effect")
async def stream_sfx(sfx_id: str):
    sfx_dir = settings.auto_editor_path / "sfx"
    try:
        target = safe_resolve_path(sfx_dir, sfx_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid SFX identifier.")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Sound effect not found.")
    return FileResponse(path=str(target))


@router.get("/jobs", summary="List saved Auto Editor projects")
async def list_projects():
    jobs = job_store.list_jobs()
    return {
        "jobs": [
            {
                "job_id": j.job_id,
                "status": j.status,
                "stage": j.stage,
                "progress": j.progress,
                "title": j.parsed_script.title if j.parsed_script else None,
                "updated_at": j.updated_at,
            }
            for j in jobs
        ]
    }


def _cleanup_job_files(job_id: str) -> None:
    safe_id = Path(job_id).name
    temp_dir = settings.temp_path / f"ae_{safe_id}"
    if temp_dir.exists():
        shutil.rmtree(temp_dir, ignore_errors=True)
    script_dir = settings.auto_editor_path / "scripts"
    if script_dir.exists():
        for p in script_dir.glob(f"{safe_id}.*"):
            p.unlink(missing_ok=True)
    for p in settings.upload_path.glob(f"ae_{safe_id}_*"):
        p.unlink(missing_ok=True)


@router.delete("/jobs/{job_id}", summary="Delete a single saved Auto Editor project")
async def delete_project(job_id: str):
    _get_job_or_404(job_id)
    job_store.delete(job_id)
    _cleanup_job_files(job_id)
    return {"message": f"Project {job_id} deleted."}


@router.delete("/jobs", summary="Clear all saved Auto Editor projects")
async def clear_all_projects():
    jobs = job_store.list_jobs()
    count = 0
    for j in jobs:
        job_store.delete(j.job_id)
        _cleanup_job_files(j.job_id)
        count += 1
    return {"deleted": count, "message": f"Cleared {count} saved project(s)."}


@router.post("/upload-script", response_model=ScriptUploadResponse)
async def upload_script(
    file: Optional[UploadFile] = File(None),
    script_text: Optional[str] = Form(None),
    job_id: Optional[str] = Form(None),
):
    """Step 1: Upload a script file (TXT, MD, DOCX, PDF) OR submit direct script text."""
    if file is None and (not script_text or not script_text.strip()):
        raise HTTPException(
            status_code=400,
            detail="Provide either a script file or direct script_text.",
        )

    jid = job_id or str(uuid.uuid4())
    existing = job_store.get(jid) if job_id else None
    job = existing or AutoEditorJobStatus(
        job_id=jid,
        status="queued",
        stage="Parsing script",
        stage_index=2,
        progress=10,
    )

    script_dir = settings.auto_editor_path / "scripts"
    script_dir.mkdir(parents=True, exist_ok=True)

    if file is not None and file.filename:
        suffix = Path(file.filename).suffix.lower()
        if suffix not in settings.allowed_script_ext_set:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported script file '{suffix}'. Allowed: {', '.join(sorted(settings.allowed_script_ext_set))}",
            )
        script_path = script_dir / f"{jid}{suffix}"
        await _stream_upload(file, script_path)

        ok, err = validate_script_upload(script_path)
        if not ok:
            script_path.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail=err)

        try:
            parsed = parse_script_file(script_path)
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"Failed to parse script: {exc}")
        display_name = Path(file.filename).name
    else:
        raw = (script_text or "").strip()
        script_path = script_dir / f"{jid}.txt"
        script_path.write_text(raw, encoding="utf-8")
        try:
            parsed = parse_script_text(raw)
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"Failed to parse script text: {exc}")
        display_name = "direct_script.txt"

    if not parsed.segments:
        raise HTTPException(
            status_code=422,
            detail="No 'Creator Speech:' or 'AI Speech:' dialogue blocks found in script.",
        )

    job.parsed_script = parsed
    if not job.progress_detail:
        job.progress_detail = init_progress_state()
    update_task(job, "file_upload", "upload_script", "completed", "Script uploaded", display_name, job_status="queued")
    mark_stage_completed(job, "script_analysis", "Script parsed and dialogue blocks ordered", display_name)
    _sync_tracker_fields(job)

    return ScriptUploadResponse(
        job_id=jid,
        filename=display_name,
        parsed_script=parsed,
    )


@router.post("/upload-videos", response_model=VideosUploadResponse)
async def upload_videos(
    job_id: str = Form(...),
    creator_video: UploadFile = File(...),
    ai_video: UploadFile = File(...),
):
    """Step 2: Upload Creator and AI videos for an existing Auto Editor job."""
    job = _get_job_or_404(job_id)

    def _save_meta(upload: UploadFile, role: str) -> tuple[Path, str]:
        if not upload.filename:
            raise HTTPException(status_code=400, detail=f"Missing {role} video filename.")
        suffix = Path(upload.filename).suffix.lower()
        if suffix not in settings.allowed_ext_set:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported {role} video type '{suffix}'. Allowed: {', '.join(sorted(settings.allowed_ext_set))}",
            )
        vid_name = f"ae_{job.job_id}_{role}{suffix}"
        return settings.upload_path / vid_name, vid_name

    c_path, c_name = _save_meta(creator_video, "creator")
    a_path, a_name = _save_meta(ai_video, "ai")

    await _stream_upload(creator_video, c_path)
    ok, err = validate_upload(c_path)
    if not ok:
        c_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"Creator video error: {err}")

    await _stream_upload(ai_video, a_path)
    ok, err = validate_upload(a_path)
    if not ok:
        a_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"AI video error: {err}")

    try:
        c_probe = probe_video(c_path)
        a_probe = probe_video(a_path)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Could not read video metadata: {exc}")

    c_meta = VideoMeta(
        video_id=c_name,
        original_filename=Path(creator_video.filename or c_name).name,
        size_mb=round(c_path.stat().st_size / (1024 * 1024), 2),
        duration=c_probe["duration"],
        width=c_probe["width"],
        height=c_probe["height"],
        fps=c_probe["fps"],
    )
    a_meta = VideoMeta(
        video_id=a_name,
        original_filename=Path(ai_video.filename or a_name).name,
        size_mb=round(a_path.stat().st_size / (1024 * 1024), 2),
        duration=a_probe["duration"],
        width=a_probe["width"],
        height=a_probe["height"],
        fps=a_probe["fps"],
    )

    job.creator_video = c_meta
    job.ai_video = a_meta
    mark_stage_completed(job, "file_upload", "All files uploaded and validated", a_meta.original_filename)
    job.status = "ready_for_analysis"
    job.stage = "Videos uploaded"
    _sync_tracker_fields(job)

    return VideosUploadResponse(
        job_id=job.job_id,
        creator_video=c_meta,
        ai_video=a_meta,
    )


def _infer_script_language_hint(segments) -> Optional[str]:
    """
    Infer a fallback Whisper language code from dominant non-Latin script
    characters OR distinctive Latin diacritics (Vietnamese, Romanian, etc.).
    """
    counts = {
        "hi": 0, "kn": 0, "ta": 0, "te": 0, "ml": 0, "bn": 0, "gu": 0, "pa": 0,
        "ar": 0, "ru": 0, "ja": 0, "ko": 0, "zh": 0,
        "vi": 0, "ro": 0, "tr": 0, "pl": 0,
    }
    vi_chars = set("ăâêôơưđĂÂÊÔƠƯĐàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợùúủũụừứửữựỳýỷỹỵ")
    ro_chars = set("șțȘȚ")
    tr_chars = set("ğışİçöüĞİŞÇÖÜ")
    pl_chars = set("ąćęłńśźżĄĆĘŁŃŚŹŻ")

    for seg in segments:
        for ch in seg.text:
            cp = ord(ch)
            if 0x0900 <= cp <= 0x097F: counts["hi"] += 1
            elif 0x0C80 <= cp <= 0x0CFF: counts["kn"] += 1
            elif 0x0B80 <= cp <= 0x0BFF: counts["ta"] += 1
            elif 0x0C00 <= cp <= 0x0C7F: counts["te"] += 1
            elif 0x0D00 <= cp <= 0x0D7F: counts["ml"] += 1
            elif 0x0980 <= cp <= 0x09FF: counts["bn"] += 1
            elif 0x0A80 <= cp <= 0x0AFF: counts["gu"] += 1
            elif 0x0A00 <= cp <= 0x0A7F: counts["pa"] += 1
            elif 0x0600 <= cp <= 0x06FF: counts["ar"] += 1
            elif 0x0400 <= cp <= 0x04FF: counts["ru"] += 1
            elif 0x3040 <= cp <= 0x30FF: counts["ja"] += 1
            elif 0xAC00 <= cp <= 0xD7AF: counts["ko"] += 1
            elif 0x4E00 <= cp <= 0x9FFF: counts["zh"] += 1
            elif ch in ro_chars: counts["ro"] += 2
            elif ch in vi_chars: counts["vi"] += 1
            elif ch in tr_chars: counts["tr"] += 1
            elif ch in pl_chars: counts["pl"] += 1
    best_lang, best_count = max(counts.items(), key=lambda kv: kv[1])
    return best_lang if best_count >= 3 else None


def _build_speaker_prompt(segments, speaker: str) -> str:
    lines = [s.text.strip() for s in segments if s.speaker == speaker and s.text.strip()]
    if not lines:
        lines = [s.text.strip() for s in segments if s.text.strip()]
    return " ".join(lines)[:240]


def _run_analysis_pipeline(req: AnalyzeRequest) -> None:
    job = job_store.get(req.job_id)
    if job is None:
        return
    try:
        if not job.parsed_script or not job.creator_video or not job.ai_video:
            raise RuntimeError("Script and both Creator/AI videos must be uploaded before analysis.")

        if req.segments:
            job.parsed_script.segments = req.segments
            job_store.save(job)

        c_video_path = safe_resolve_path(settings.upload_path, job.creator_video.video_id)
        a_video_path = safe_resolve_path(settings.upload_path, job.ai_video.video_id)
        cache_dir = settings.auto_editor_path / "cache"
        work_dir = settings.temp_path / f"ae_{job.job_id}"
        work_dir.mkdir(parents=True, exist_ok=True)

        # STAGE 3 – AUDIO EXTRACTION
        update_task(job, "audio_extraction", "extract_creator_audio", "running", "Extracting Creator audio", job.creator_video.original_filename, job_status="running")
        c_wav = work_dir / "creator.wav"
        a_wav = work_dir / "ai.wav"
        extract_audio(c_video_path, c_wav)
        update_task(job, "audio_extraction", "extract_creator_audio", "completed", "Creator audio extracted", job.creator_video.original_filename)

        update_task(job, "audio_extraction", "extract_ai_audio", "running", "Extracting AI audio", job.ai_video.original_filename)
        extract_audio(a_video_path, a_wav)
        mark_stage_completed(job, "audio_extraction", "Audio extracted and converted to 16 kHz WAV", job.ai_video.original_filename)

        # STAGE 4 & 5 – LANGUAGE DETECTION & SPEECH ANALYSIS
        update_task(job, "language_detection", "detect_creator_lang", "running", "Detecting Creator language", job.creator_video.original_filename)
        c_lang_override = language_registry.normalize_code(req.creator_language)
        a_lang_override = language_registry.normalize_code(req.ai_language)

        script_lang_hint = _infer_script_language_hint(job.parsed_script.segments)
        c_prompt = _build_speaker_prompt(job.parsed_script.segments, "creator")
        a_prompt = _build_speaker_prompt(job.parsed_script.segments, "ai")

        update_task(job, "speech_analysis", "transcribe_creator", "running", "Transcribing Creator speech", job.creator_video.original_filename)
        c_asr = transcribe_multilingual(
            c_wav,
            language=c_lang_override,
            model_size=req.model_size,
            code_switching=req.code_switching,
            cache_dir=cache_dir,
            initial_prompt=c_prompt,
        )
        update_task(job, "speech_analysis", "transcribe_ai", "running", "Transcribing AI speech", job.ai_video.original_filename)
        a_asr = transcribe_multilingual(
            a_wav,
            language=a_lang_override,
            model_size=req.model_size,
            code_switching=req.code_switching,
            cache_dir=cache_dir,
            initial_prompt=a_prompt,
        )

        # If one video had low confidence in auto mode, re-transcribe using
        # the script's inferred language OR the sibling video's high-confidence language.
        c_fallback = script_lang_hint or (a_asr["language"] if a_asr["language_confidence"] >= 0.78 else None)
        if c_lang_override is None and c_fallback and c_asr["language_confidence"] < 0.65 and c_asr["language"] != c_fallback:
            c_asr = transcribe_multilingual(
                c_wav,
                language=c_fallback,
                model_size=req.model_size,
                code_switching=req.code_switching,
                cache_dir=cache_dir,
                initial_prompt=c_prompt,
            )

        a_fallback = script_lang_hint or (c_asr["language"] if c_asr["language_confidence"] >= 0.78 else None)
        if a_lang_override is None and a_fallback and a_asr["language_confidence"] < 0.65 and a_asr["language"] != a_fallback:
            a_asr = transcribe_multilingual(
                a_wav,
                language=a_fallback,
                model_size=req.model_size,
                code_switching=req.code_switching,
                cache_dir=cache_dir,
                initial_prompt=a_prompt,
            )

        mark_stage_completed(job, "language_detection", "Languages detected & confidence recorded", job.ai_video.original_filename)
        mark_stage_completed(job, "speech_analysis", "Speech transcribed with word timestamps", job.ai_video.original_filename)

        c_spec = language_registry.get(c_asr["language"])
        a_spec = language_registry.get(a_asr["language"])

        c_lang_info = LanguageInfo(
            code=c_asr["language"],
            name=c_spec.name if c_spec else c_asr["language"].upper(),
            confidence=c_asr["language_confidence"],
            detected_languages=c_asr.get("detected_languages", []),
            whisperx_supported=language_registry.is_whisperx_supported(c_asr["language"]),
        )
        a_lang_info = LanguageInfo(
            code=a_asr["language"],
            name=a_spec.name if a_spec else a_asr["language"].upper(),
            confidence=a_asr["language_confidence"],
            detected_languages=c_asr.get("detected_languages", []) if False else a_asr.get("detected_languages", []),
            whisperx_supported=language_registry.is_whisperx_supported(a_asr["language"]),
        )

        # STAGE 6 – DIALOGUE SYNCHRONIZATION
        update_task(job, "dialogue_synchronization", "match_creator", "running", "Matching Creator & AI dialogue to script", job.creator_video.original_filename)
        matches = match_script_to_transcripts(
            script_segments=job.parsed_script.segments,
            creator_segments=c_asr["segments"],
            ai_segments=a_asr["segments"],
            creator_video_id=job.creator_video.video_id,
            ai_video_id=job.ai_video.video_id,
            creator_language=c_asr["language"],
            ai_language=a_asr["language"],
            creator_audio_path=c_wav,
            ai_audio_path=a_wav,
        )

        aligned_matches = align_matches(
            matches,
            creator_audio_path=c_wav,
            ai_audio_path=a_wav,
            creator_language=c_asr["language"],
            ai_language=a_asr["language"],
            padding_start=req.boundary_padding if req.boundary_padding else req.padding_start,
            padding_end=req.boundary_padding if req.boundary_padding else req.padding_end,
            remove_gaps=False,  # Silence trimming is handled cleanly in Stage 7 below
        )
        mark_stage_completed(job, "dialogue_synchronization", "Dialogue start/end timestamps & durations calculated")

        # STAGE 7 – SILENCE DETECTION (FFmpeg silencedetect per video independently)
        update_task(job, "silence_detection", "scan_creator_silence", "running", "Scanning Creator video for silence", job.creator_video.original_filename)
        c_silences = detect_silence_ffmpeg(
            c_wav,
            silence_threshold_db=req.silence_threshold_db,
            min_silence_duration=req.min_silence_duration,
            total_duration=job.creator_video.duration or 0.0,
        )
        update_task(job, "silence_detection", "scan_creator_silence", "completed", "Creator silence scanned", job.creator_video.original_filename)

        update_task(job, "silence_detection", "scan_ai_silence", "running", "Scanning AI video for silence", job.ai_video.original_filename)
        a_silences = detect_silence_ffmpeg(
            a_wav,
            silence_threshold_db=req.silence_threshold_db,
            min_silence_duration=req.min_silence_duration,
            total_duration=job.ai_video.duration or 0.0,
        )

        first_spk = job.parsed_script.segments[0].speaker if job.parsed_script.segments else "creator"
        creator_dur = float(job.creator_video.duration or 0.0)
        need_intro = (
            req.creator_intro_enabled
            and req.creator_intro_seconds > 0.0
            and (
                req.creator_intro_mode == "always"
                or (req.creator_intro_mode == "auto" and first_spk != "creator")
            )
        )
        eff_intro = round(req.creator_intro_seconds, 3) if need_intro else 0.0
        eff_outro = round(req.creator_outro_seconds, 3) if (req.creator_outro_enabled and req.creator_outro_seconds > 0.0) else 0.0

        # Validate requested intro/outro against actual Creator video duration
        if eff_intro > creator_dur > 0.0:
            raise RuntimeError(
                f"Requested Creator Intro ({eff_intro:.1f}s) exceeds Creator video duration ({creator_dur:.1f}s)."
            )
        if eff_outro > creator_dur > 0.0:
            raise RuntimeError(
                f"Requested Creator Outro ({eff_outro:.1f}s) exceeds Creator video duration ({creator_dur:.1f}s)."
            )
        if (eff_intro + eff_outro) > creator_dur > 0.0:
            raise RuntimeError(
                f"Requested Creator Intro + Outro ({eff_intro + eff_outro:.1f}s) exceeds Creator video duration ({creator_dur:.1f}s)."
            )

        job.intro_outro_settings = CreatorIntroOutroSettings(
            intro_enabled=req.creator_intro_enabled,
            intro_seconds=req.creator_intro_seconds,
            outro_enabled=req.creator_outro_enabled,
            outro_seconds=req.creator_outro_seconds,
        )

        protect_intro_until = eff_intro
        protect_outro_after = round(creator_dur - eff_outro, 3) if (eff_outro > 0.0 and creator_dur > eff_outro) else 0.0

        removed_silence_total = 0.0
        for m in aligned_matches:
            if m.status == "missing" or m.end <= m.start:
                continue
            sil_list = c_silences if m.speaker == "creator" else a_silences
            src_dur = creator_dur if m.speaker == "creator" else (job.ai_video.duration or 0.0)
            # Reserve intro & outro windows on Creator video so dialogue doesn't duplicate them
            if m.speaker == "creator":
                if protect_intro_until > 0.0 and m.start < protect_intro_until and m.end > protect_intro_until:
                    m.start = protect_intro_until
                if protect_outro_after > 0.0 and m.end > protect_outro_after and m.start < protect_outro_after:
                    m.end = protect_outro_after
            sub_spans, removed = trim_dialogue_with_silence(
                start=m.start,
                end=m.end,
                silence_intervals=sil_list,
                boundary_padding=req.boundary_padding,
                min_silence_duration=req.min_silence_duration,
                preserve_short_pauses=req.preserve_short_pauses,
                remove_long_gaps=req.remove_long_gaps and req.remove_gaps,
                protect_before_ts=protect_intro_until if m.speaker == "creator" else 0.0,
                protect_after_ts=protect_outro_after if m.speaker == "creator" else 0.0,
                total_duration=src_dur,
            )
            removed_silence_total += removed
            if sub_spans:
                m.start = sub_spans[0][0]
                m.end = sub_spans[-1][1]

        mark_stage_completed(job, "silence_detection", "Silence & long pauses analyzed (Intro/Outro protected)")

        # STAGE 8 – VIDEO SEGMENTATION
        update_task(job, "video_segmentation", "extract_creator_segs", "running", "Preparing Creator & AI segment cut specs", job.creator_video.original_filename)
        cut_specs = build_cut_specs(
            aligned_matches,
            creator_duration=creator_dur,
            ai_duration=job.ai_video.duration or 0.0,
            min_clip_duration=req.min_clip_duration,
            max_clip_duration=req.max_clip_duration,
        )

        # SPECIAL RULE: Creator Introduction (0 -> eff_intro) only when AI speaks first (or mode=always)
        if eff_intro > 0.0 and creator_dur >= eff_intro:
            intro_spec = CutSpec(
                segment_number=0,
                speaker="creator",
                source_video="creator",
                source_video_id=job.creator_video.video_id,
                start=0.0,
                end=eff_intro,
                duration=eff_intro,
                dialogue_text="[Creator Intro]",
                subtitle_text="",
                matched_transcription="",
                confidence=1.0,
                status="matched",
                alignment_method="camera_intro",
                detected_language=c_asr["language"],
                words=[],
                notes=f"Intentional {eff_intro:.1f}s Creator introduction before first AI dialogue.",
                included=True,
            )
            cut_specs.insert(0, intro_spec)

        # SPECIAL RULE: Creator Outro (creator_dur - eff_outro -> creator_dur) always appended when enabled
        if eff_outro > 0.0 and creator_dur >= eff_outro:
            outro_start = round(max(eff_intro, creator_dur - eff_outro), 3)
            outro_end = round(creator_dur, 3)
            if outro_end > outro_start:
                outro_spec = CutSpec(
                    segment_number=len(cut_specs) + 1,
                    speaker="creator",
                    source_video="creator",
                    source_video_id=job.creator_video.video_id,
                    start=outro_start,
                    end=outro_end,
                    duration=round(outro_end - outro_start, 3),
                    dialogue_text="[Creator Outro]",
                    subtitle_text="",
                    matched_transcription="",
                    confidence=1.0,
                    status="matched",
                    alignment_method="camera_outro",
                    detected_language=c_asr["language"],
                    words=[],
                    notes=f"Creator outro ({eff_outro:.1f}s from end of Creator video).",
                    included=True,
                )
                cut_specs.append(outro_spec)

        mark_stage_completed(job, "video_segmentation", "Segment cut specifications validated")

        # STAGE 9 – TIMELINE GENERATION
        update_task(job, "timeline_generation", "arrange_order", "running", "Arranging segments in exact script order")
        warnings = []
        matched_c = sum(1 for s in cut_specs if s.status == "matched")
        review_c = sum(1 for s in cut_specs if s.status == "needs_review")
        missing_c = sum(1 for s in cut_specs if s.status == "missing")
        if review_c:
            warnings.append(f"{review_c} segment(s) have uncertain alignment and need manual review.")
        if missing_c:
            warnings.append(f"{missing_c} segment(s) were not found in the audio and were excluded.")

        sync_report = SyncReport(
            total_segments=len(cut_specs),
            matched_count=matched_c,
            needs_review_count=review_c,
            missing_count=missing_c,
            creator_language=c_lang_info,
            ai_language=a_lang_info,
            warnings=warnings,
        )
        timeline = build_timeline(
            job_id=job.job_id,
            cut_specs=cut_specs,
            sync_report=sync_report,
            transition_duration=req.transition_duration,
            creator_original_duration=job.creator_video.duration or 0.0,
            ai_original_duration=job.ai_video.duration or 0.0,
            removed_silence_total=removed_silence_total,
        )

        job.sync_report = sync_report
        job.timeline = timeline
        job.ai_timeline_snapshot = timeline.model_copy(deep=True)
        job.duration_summary = timeline.duration_summary
        job.error = None
        mark_stage_completed(job, "timeline_generation", "Timeline ready for review")
        job.status = "awaiting_review"
        job.stage = "Timeline ready for review"
        if job.progress_detail:
            job.progress_detail["status"] = "awaiting_review"
        _sync_tracker_fields(job)

    except Exception as exc:
        job.status = "failed"
        job.stage = "Analysis failed"
        job.error = str(exc)
        job_store.save(job)


@router.post("/analyze", response_model=AutoEditorJobStatus)
async def analyze_project(req: AnalyzeRequest, background: BackgroundTasks):
    """Steps 3 & 4: Start background audio extraction, language detection, ASR, matching, and alignment."""
    job = _get_job_or_404(req.job_id)
    if not job.parsed_script or not job.creator_video or not job.ai_video:
        raise HTTPException(status_code=400, detail="Upload script and both videos first.")

    job.error = None
    _update_stage(job, "processing", "Queued for analysis", 3, 28)
    background.add_task(_run_analysis_pipeline, req)
    return job


@router.get("/jobs/{job_id}", response_model=AutoEditorJobStatus)
async def get_auto_editor_job(job_id: str):
    return _get_job_or_404(job_id)


@router.get("/jobs/{job_id}/timeline", response_model=TimelineData)
async def get_timeline(job_id: str):
    job = _get_job_or_404(job_id)
    if not job.timeline:
        raise HTTPException(status_code=404, detail="Timeline not yet generated.")
    return job.timeline


@router.put("/jobs/{job_id}/timeline", response_model=TimelineData)
async def update_timeline(job_id: str, req: TimelineUpdateRequest):
    job = _get_job_or_404(job_id)
    if not job.timeline:
        raise HTTPException(status_code=404, detail="Timeline not yet generated.")

    updated = recalculate_timeline(
        job.timeline,
        req.segments,
        approved=req.approved,
        transition_duration=req.transition_duration,
    )
    job.timeline = updated
    job.duration_summary = updated.duration_summary
    job_store.save(job)
    return updated


@router.put("/jobs/{job_id}/intro-outro", response_model=TimelineData)
async def update_intro_outro_settings(job_id: str, cfg: CreatorIntroOutroSettings):
    """
    Update Creator Intro & Outro durations/toggles on an existing timeline,
    validate against Creator video duration, persist settings, and recalculate.
    """
    job = _get_job_or_404(job_id)
    if not job.creator_video:
        raise HTTPException(status_code=400, detail="Creator video not uploaded yet.")

    creator_dur = float(job.creator_video.duration or 0.0)
    first_spk = (
        job.parsed_script.segments[0].speaker
        if (job.parsed_script and job.parsed_script.segments)
        else "creator"
    )
    eff_intro = round(cfg.intro_seconds, 3) if (cfg.intro_enabled and cfg.intro_seconds > 0.0 and first_spk != "creator") else 0.0
    eff_outro = round(cfg.outro_seconds, 3) if (cfg.outro_enabled and cfg.outro_seconds > 0.0) else 0.0

    if creator_dur > 0.0:
        if eff_intro > creator_dur:
            raise HTTPException(
                status_code=400,
                detail=f"Creator Intro ({eff_intro:.1f}s) exceeds Creator video duration ({creator_dur:.1f}s).",
            )
        if eff_outro > creator_dur:
            raise HTTPException(
                status_code=400,
                detail=f"Creator Outro ({eff_outro:.1f}s) exceeds Creator video duration ({creator_dur:.1f}s).",
            )
        if (eff_intro + eff_outro) > creator_dur:
            raise HTTPException(
                status_code=400,
                detail=f"Creator Intro + Outro ({eff_intro + eff_outro:.1f}s) exceeds Creator video duration ({creator_dur:.1f}s).",
            )

    job.intro_outro_settings = cfg

    if not job.timeline:
        job_store.save(job)
        raise HTTPException(status_code=404, detail="Timeline not yet generated.")

    # Remove existing camera_intro / camera_outro segments and re-apply cleanly
    core_segs = [
        s for s in job.timeline.segments
        if s.alignment_method not in ("camera_intro", "camera_outro")
    ]
    if eff_intro > 0.0:
        core_segs.insert(
            0,
            TimelineSegment(
                segment_number=0,
                speaker="creator",
                source_video="creator",
                source_video_id=job.creator_video.video_id,
                original_start=0.0,
                original_end=eff_intro,
                output_start=0.0,
                output_end=eff_intro,
                duration=eff_intro,
                dialogue_text="[Creator Intro]",
                subtitle_text="",
                confidence=1.0,
                status="matched",
                alignment_method="camera_intro",
                notes=f"Intentional {eff_intro:.1f}s Creator introduction before first AI dialogue.",
                included=True,
            ),
        )
    if eff_outro > 0.0 and creator_dur > 0.0:
        outro_start = round(max(eff_intro, creator_dur - eff_outro), 3)
        outro_end = round(creator_dur, 3)
        if outro_end > outro_start:
            core_segs.append(
                TimelineSegment(
                    segment_number=len(core_segs) + 1,
                    speaker="creator",
                    source_video="creator",
                    source_video_id=job.creator_video.video_id,
                    original_start=outro_start,
                    original_end=outro_end,
                    output_start=0.0,
                    output_end=round(outro_end - outro_start, 3),
                    duration=round(outro_end - outro_start, 3),
                    dialogue_text="[Creator Outro]",
                    subtitle_text="",
                    confidence=1.0,
                    status="matched",
                    alignment_method="camera_outro",
                    notes=f"Creator outro ({eff_outro:.1f}s from end of Creator video).",
                    included=True,
                )
            )

    updated = recalculate_timeline(job.timeline, core_segs)
    job.timeline = updated
    job.duration_summary = updated.duration_summary
    job_store.save(job)
    return updated


@router.get("/jobs/{job_id}/clip/{segment_number}")
async def preview_timeline_clip(
    job_id: str,
    segment_number: int,
    start: Optional[float] = Query(None),
    end: Optional[float] = Query(None),
):
    """Extract and stream an individual segment clip for Step 6 preview."""
    job = _get_job_or_404(job_id)
    if not job.timeline or not job.creator_video or not job.ai_video:
        raise HTTPException(status_code=404, detail="Timeline or videos not available.")

    seg = next((s for s in job.timeline.segments if s.segment_number == segment_number), None)
    if seg is None:
        raise HTTPException(status_code=404, detail="Segment not found.")

    eff_start = seg.original_start if start is None else max(0.0, start)
    eff_end = seg.original_end if end is None else end
    if eff_end <= eff_start:
        raise HTTPException(
            status_code=400,
            detail="Segment has invalid timestamps (end must be greater than start).",
        )

    src_id = job.creator_video.video_id if seg.speaker == "creator" else job.ai_video.video_id
    src_path = safe_resolve_path(settings.upload_path, src_id)
    clip_path = (
        settings.temp_path
        / f"ae_{job.job_id}"
        / "previews"
        / f"clip_{segment_number}_{eff_start:.2f}_{eff_end:.2f}.mp4"
    )
    if not clip_path.is_file():
        probe = probe_video(src_path)
        extract_clip(
            src_path,
            start=eff_start,
            end=eff_end,
            out_path=clip_path,
            has_audio=probe["has_audio"],
        )

    return FileResponse(path=str(clip_path), media_type="video/mp4")


@router.get("/jobs/{job_id}/outro-preview")
async def preview_outro_with_sfx(
    job_id: str,
    sfx_id: Optional[str] = Query(None),
    sfx_volume: float = Query(1.0, ge=0.0, le=2.0),
    orig_volume: float = Query(1.0, ge=0.0, le=2.0),
    fade_in: float = Query(0.0, ge=0.0, le=5.0),
    fade_out: float = Query(0.3, ge=0.0, le=5.0),
):
    """Preview the Creator Outro clip mixed with the selected Outro Sound Effect."""
    job = _get_job_or_404(job_id)
    if not job.timeline or not job.creator_video:
        raise HTTPException(status_code=404, detail="Timeline or Creator video not available.")

    outro_seg = next(
        (s for s in job.timeline.segments if s.alignment_method == "camera_outro" and s.included),
        None,
    )
    if outro_seg is None or outro_seg.original_end <= outro_seg.original_start:
        raise HTTPException(status_code=404, detail="No active Creator Outro segment in timeline.")

    c_path = safe_resolve_path(settings.upload_path, job.creator_video.video_id)
    prev_dir = settings.temp_path / f"ae_{job.job_id}" / "previews"
    prev_dir.mkdir(parents=True, exist_ok=True)
    raw_outro = prev_dir / f"outro_raw_{outro_seg.original_start:.2f}_{outro_seg.original_end:.2f}.mp4"
    if not raw_outro.is_file():
        probe = probe_video(c_path)
        extract_clip(
            c_path,
            start=outro_seg.original_start,
            end=outro_seg.original_end,
            out_path=raw_outro,
            has_audio=probe["has_audio"],
        )

    eff_sfx_id = sfx_id or (job.intro_outro_settings.sfx_id if job.intro_outro_settings else None)
    if not eff_sfx_id:
        return FileResponse(path=str(raw_outro), media_type="video/mp4")

    sfx_path = safe_resolve_path(settings.auto_editor_path / "sfx", eff_sfx_id)
    if not sfx_path.is_file():
        raise HTTPException(status_code=404, detail="Selected sound effect file not found.")

    mixed_outro = prev_dir / f"outro_sfx_{uuid.uuid4().hex[:8]}.mp4"
    mix_outro_sound_effect(
        outro_clip_path=raw_outro,
        sfx_path=sfx_path,
        out_path=mixed_outro,
        outro_duration=max(0.1, outro_seg.original_end - outro_seg.original_start),
        sfx_volume=sfx_volume,
        orig_volume=orig_volume,
        fade_in=fade_in,
        fade_out=fade_out,
    )
    return FileResponse(path=str(mixed_outro), media_type="video/mp4")


def _run_render_pipeline(job_id: str, req: AutoEditorRenderRequest) -> None:
    job = job_store.get(job_id)
    if job is None:
        return
    work_dir = settings.temp_path / f"ae_{job_id}" / "render"
    try:
        if not job.timeline or not job.creator_video or not job.ai_video:
            raise RuntimeError("Timeline or source videos missing.")

        update_task(job, "final_video_rendering", "norm_resolution", "running", "Preparing render…", job_status="rendering", stage_progress_override=5)

        def _on_render_progress(stage_text: str, pct: int) -> None:
            task_id = "norm_resolution"
            if "Merging" in stage_text:
                task_id = "combine_video"
            elif "subtitles" in stage_text.lower():
                task_id = "add_subtitles"
            update_task(job, "final_video_rendering", task_id, "running", stage_text, job_status="rendering", stage_progress_override=pct)
            job.progress = pct
            job_store.save(job)

        c_path = safe_resolve_path(settings.upload_path, job.creator_video.video_id)
        a_path = safe_resolve_path(settings.upload_path, job.ai_video.video_id)
        out_name = f"auto_edited_{job_id}.mp4"
        out_path = settings.output_path / out_name

        # Resolve Outro SFX from render request or saved project intro_outro_settings
        io_cfg = job.intro_outro_settings
        eff_sfx_id = req.outro_sfx_id or (io_cfg.sfx_id if io_cfg else None)
        outro_sfx_path: Optional[Path] = None
        if eff_sfx_id:
            candidate_sfx = safe_resolve_path(settings.auto_editor_path / "sfx", eff_sfx_id)
            if candidate_sfx.is_file():
                outro_sfx_path = candidate_sfx
                if io_cfg and not req.outro_sfx_id:
                    req.outro_sfx_volume = io_cfg.sfx_volume
                    req.outro_original_audio_volume = io_cfg.outro_original_audio_volume
                    req.outro_sfx_fade_in = io_cfg.sfx_fade_in
                    req.outro_sfx_fade_out = io_cfg.sfx_fade_out

        render_res = render_auto_edited_video(
            timeline=job.timeline,
            creator_video_path=c_path,
            ai_video_path=a_path,
            work_dir=work_dir,
            output_mp4_path=out_path,
            req=req,
            progress_cb=_on_render_progress,
            outro_sfx_path=outro_sfx_path,
            sfx_dir=settings.auto_editor_path / "sfx",
        )
        mark_stage_completed(job, "final_video_rendering", "MP4 encoding finished", out_name)

        # STAGE 11 – FINAL VALIDATION
        update_task(job, "final_validation", "check_duration", "running", "Validating output duration & A/V sync", out_name, job_status="rendering")
        validation = validate_rendered_video(out_path, expected_duration=job.timeline.total_duration)
        mark_stage_completed(job, "final_validation", "Output MP4 validated", out_name)

        srt_download_url = None
        if render_res.get("srt_path"):
            srt_src = Path(render_res["srt_path"])
            srt_out_name = f"auto_edited_{job_id}.srt"
            srt_dest = settings.output_path / srt_out_name
            shutil.copy2(srt_src, srt_dest)
            srt_download_url = f"/api/auto-editor/jobs/{job_id}/download?type=srt"

        job.result = {
            "output_video": out_name,
            "download_url": f"/api/auto-editor/jobs/{job_id}/download?type=mp4",
            "srt_download_url": srt_download_url,
            "duration": validation["duration"],
            "expected_duration": validation["expected_duration"],
            "duration_drift_seconds": validation["duration_drift_seconds"],
            "width": validation["width"],
            "height": validation["height"],
            "has_audio": validation["has_audio"],
            "resolution": req.resolution,
            "aspect_ratio": req.aspect_ratio,
        }
        job.ai_rendered_result = dict(job.result)
        job.last_render_request = req
        if not job.ai_timeline_snapshot and job.timeline:
            job.ai_timeline_snapshot = job.timeline.model_copy(deep=True)
        job.error = None
        mark_stage_completed(job, "completed", "Completed", out_name)
        job.status = "done"
        job.stage = "Complete"
        job.progress = 100
        if job.progress_detail:
            job.progress_detail["status"] = "completed"
        _sync_tracker_fields(job)

    except Exception as exc:
        job.status = "failed"
        job.stage = "Render failed"
        job.error = str(exc)
        job_store.save(job)
    finally:
        # Clean up temporary render intermediates
        if work_dir.exists():
            shutil.rmtree(work_dir, ignore_errors=True)


@router.post("/jobs/{job_id}/render", response_model=AutoEditorJobStatus)
async def render_project(
    job_id: str,
    req: AutoEditorRenderRequest,
    background: BackgroundTasks,
):
    """Step 7: Render final merged MP4 (with optional subtitles) in background."""
    job = _get_job_or_404(job_id)
    if not job.timeline:
        raise HTTPException(status_code=400, detail="No timeline available to render.")

    job.error = None
    _update_stage(job, "rendering", "Rendering final video", 10, 60)
    background.add_task(_run_render_pipeline, job_id, req)
    return job


@router.get("/jobs/{job_id}/download")
async def download_auto_edited_output(
    job_id: str,
    type: str = Query("mp4", pattern="^(mp4|srt)$"),
):
    job = _get_job_or_404(job_id)
    ext = "mp4" if type == "mp4" else "srt"
    filename = f"auto_edited_{job.job_id}.{ext}"
    target = safe_resolve_path(settings.output_path, filename)
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"Rendered {ext.upper()} not found.")

    media_type = "video/mp4" if ext == "mp4" else "application/x-subrip"
    return FileResponse(
        path=str(target),
        media_type=media_type,
        filename=filename,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ── Post-Render Optional Manual Editor Routes ─────────────────────────────────
@router.get("/jobs/{job_id}/manual-timeline", response_model=TimelineData)
async def get_manual_timeline(job_id: str):
    """Return manual timeline (or clone from AI timeline if first time editing)."""
    job = _get_job_or_404(job_id)
    if job.manual_timeline:
        return job.manual_timeline
    if job.timeline:
        if not job.ai_timeline_snapshot:
            job.ai_timeline_snapshot = job.timeline.model_copy(deep=True)
        job.manual_timeline = job.timeline.model_copy(deep=True)
        job_store.save(job)
        return job.manual_timeline
    raise HTTPException(status_code=404, detail="Timeline not yet generated.")


@router.put("/jobs/{job_id}/manual-timeline", response_model=TimelineData)
async def save_manual_timeline(job_id: str, req: TimelineUpdateRequest):
    """Persist manual timeline edits without overwriting the original AI snapshot."""
    job = _get_job_or_404(job_id)
    base_tl = job.manual_timeline or job.timeline
    if not base_tl:
        raise HTTPException(status_code=404, detail="Timeline not yet generated.")

    updated = recalculate_timeline(
        base_tl,
        req.segments,
        approved=req.approved,
        transition_duration=req.transition_duration,
    )
    job.manual_timeline = updated
    job_store.save(job)
    return updated


@router.post("/jobs/{job_id}/manual-reset", response_model=TimelineData)
async def reset_manual_timeline(job_id: str):
    """Restore manual timeline back to the original AI-generated timeline."""
    job = _get_job_or_404(job_id)
    snap = job.ai_timeline_snapshot or job.timeline
    if not snap:
        raise HTTPException(status_code=404, detail="Original AI timeline snapshot not found.")
    restored = snap.model_copy(deep=True)
    job.manual_timeline = restored
    job_store.save(job)
    return restored


def _run_manual_render_pipeline(job_id: str, req: AutoEditorRenderRequest) -> None:
    job = job_store.get(job_id)
    if job is None:
        return
    work_dir = settings.temp_path / f"ae_{job_id}" / "manual_render"
    try:
        tl = job.manual_timeline or job.timeline
        if not tl or not job.creator_video or not job.ai_video:
            raise RuntimeError("Manual timeline or source videos missing.")

        _update_stage(job, "rendering", "Rendering manual timeline…", 10, 5)

        def _on_prog(stage_text: str, pct: int) -> None:
            _update_stage(job, "rendering", stage_text, 10, pct)

        c_path = safe_resolve_path(settings.upload_path, job.creator_video.video_id)
        a_path = safe_resolve_path(settings.upload_path, job.ai_video.video_id)
        out_name = f"manual_edited_{job_id}.mp4"
        out_path = settings.output_path / out_name

        io_cfg = job.intro_outro_settings
        eff_sfx_id = req.outro_sfx_id or (io_cfg.sfx_id if io_cfg else None)
        outro_sfx_path: Optional[Path] = None
        if eff_sfx_id:
            cand = safe_resolve_path(settings.auto_editor_path / "sfx", eff_sfx_id)
            if cand.is_file():
                outro_sfx_path = cand

        render_res = render_auto_edited_video(
            timeline=tl,
            creator_video_path=c_path,
            ai_video_path=a_path,
            work_dir=work_dir,
            output_mp4_path=out_path,
            req=req,
            progress_cb=_on_prog,
            outro_sfx_path=outro_sfx_path,
            sfx_dir=settings.auto_editor_path / "sfx",
        )
        validation = validate_rendered_video(out_path, expected_duration=tl.total_duration)

        srt_download_url = None
        if render_res.get("srt_path"):
            srt_src = Path(render_res["srt_path"])
            srt_out_name = f"manual_edited_{job_id}.srt"
            srt_dest = settings.output_path / srt_out_name
            shutil.copy2(srt_src, srt_dest)
            srt_download_url = f"/api/auto-editor/jobs/{job_id}/manual-download?type=srt"

        job.manual_result = {
            "output_video": out_name,
            "download_url": f"/api/auto-editor/jobs/{job_id}/manual-download?type=mp4",
            "srt_download_url": srt_download_url,
            "duration": validation["duration"],
            "expected_duration": validation["expected_duration"],
            "width": validation["width"],
            "height": validation["height"],
            "has_audio": validation["has_audio"],
        }
        job.last_render_request = req
        job.error = None
        _update_stage(job, "done", "Manual render complete", 12, 100)
    except Exception as exc:
        job.status = "failed"
        job.stage = "Manual render failed"
        job.error = str(exc)
        job_store.save(job)
    finally:
        if work_dir.exists():
            shutil.rmtree(work_dir, ignore_errors=True)


@router.post("/jobs/{job_id}/manual-render", response_model=AutoEditorJobStatus)
async def render_manual_project(
    job_id: str,
    req: AutoEditorRenderRequest,
    background: BackgroundTasks,
):
    """Render the manually edited timeline to a separate MP4 (preserves AI master)."""
    job = _get_job_or_404(job_id)
    if not (job.manual_timeline or job.timeline):
        raise HTTPException(status_code=400, detail="No timeline available to render.")
    job.error = None
    _update_stage(job, "rendering", "Starting manual render…", 10, 5)
    background.add_task(_run_manual_render_pipeline, job_id, req)
    return job


@router.get("/jobs/{job_id}/manual-download")
async def download_manual_output(
    job_id: str,
    type: str = Query("mp4", pattern="^(mp4|srt)$"),
):
    job = _get_job_or_404(job_id)
    ext = "mp4" if type == "mp4" else "srt"
    filename = f"manual_edited_{job.job_id}.{ext}"
    target = safe_resolve_path(settings.output_path, filename)
    if not target.is_file():
        raise HTTPException(status_code=404, detail=f"Manual rendered {ext.upper()} not found.")

    media_type = "video/mp4" if ext == "mp4" else "application/x-subrip"
    return FileResponse(
        path=str(target),
        media_type=media_type,
        filename=filename,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
