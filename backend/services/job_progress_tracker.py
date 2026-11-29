"""
Real-Time 12-Stage Job Progress Tracker.

Tracks granular task states (waiting | running | completed | failed | skipped)
across all 12 stages of the AI Auto Editor pipeline and persists every update
via the persistent job store.
"""
from __future__ import annotations
import time
from typing import Dict, List, Optional, Any

from backend.models.auto_editor_schemas import AutoEditorJobStatus
from backend.services.job_store import job_store


STAGE_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "key": "file_upload",
        "title": "STAGE 1 – FILE UPLOAD",
        "tasks": [
            ("upload_script", "Uploading script"),
            ("upload_creator", "Uploading Creator video"),
            ("upload_ai", "Uploading AI video"),
            ("validate_formats", "Validating file formats"),
            ("validate_sizes", "Validating file sizes"),
        ],
    },
    {
        "key": "script_analysis",
        "title": "STAGE 2 – SCRIPT ANALYSIS",
        "tasks": [
            ("read_script", "Reading script"),
            ("detect_blocks", "Detecting dialogue blocks"),
            ("id_creator", "Identifying Creator Speech"),
            ("id_ai", "Identifying AI Speech"),
            ("id_overlay", "Identifying Text Overlay"),
            ("order_dialogue", "Establishing dialogue order"),
        ],
    },
    {
        "key": "audio_extraction",
        "title": "STAGE 3 – AUDIO EXTRACTION",
        "tasks": [
            ("extract_creator_audio", "Extracting Creator audio"),
            ("extract_ai_audio", "Extracting AI audio"),
            ("convert_audio_format", "Converting audio to processing format"),
        ],
    },
    {
        "key": "language_detection",
        "title": "STAGE 4 – LANGUAGE DETECTION",
        "tasks": [
            ("detect_creator_lang", "Detecting Creator language"),
            ("detect_ai_lang", "Detecting AI language"),
            ("detect_mixed_lang", "Detecting mixed-language speech"),
            ("record_lang_conf", "Recording language confidence"),
        ],
    },
    {
        "key": "speech_analysis",
        "title": "STAGE 5 – SPEECH ANALYSIS",
        "tasks": [
            ("transcribe_creator", "Transcribing Creator speech"),
            ("transcribe_ai", "Transcribing AI speech"),
            ("word_timestamps", "Generating word timestamps"),
            ("compare_script", "Comparing speech with the script"),
        ],
    },
    {
        "key": "dialogue_synchronization",
        "title": "STAGE 6 – DIALOGUE SYNCHRONIZATION",
        "tasks": [
            ("match_creator", "Matching Creator dialogue"),
            ("match_ai", "Matching AI dialogue"),
            ("id_start_ts", "Identifying start timestamps"),
            ("id_end_ts", "Identifying end timestamps"),
            ("calc_durations", "Calculating dialogue durations"),
            ("check_sync_conf", "Checking synchronization confidence"),
        ],
    },
    {
        "key": "silence_detection",
        "title": "STAGE 7 – SILENCE DETECTION",
        "tasks": [
            ("scan_creator_silence", "Scanning Creator video for silence"),
            ("scan_ai_silence", "Scanning AI video for silence"),
            ("detect_pauses", "Detecting unnecessary pauses"),
            ("calc_removable_gaps", "Calculating removable gaps"),
            ("preserve_short_pauses", "Preserving natural speech pauses"),
            ("protect_creator_intro", "Protecting the 2-second Creator introduction"),
        ],
    },
    {
        "key": "video_segmentation",
        "title": "STAGE 8 – VIDEO SEGMENTATION",
        "tasks": [
            ("extract_creator_segs", "Extracting Creator segments"),
            ("extract_ai_segs", "Extracting AI segments"),
            ("calc_seg_durations", "Calculating final segment durations"),
            ("validate_clips", "Validating each extracted clip"),
        ],
    },
    {
        "key": "timeline_generation",
        "title": "STAGE 9 – TIMELINE GENERATION",
        "tasks": [
            ("arrange_order", "Arranging segments in script order"),
            ("add_creator_intro", "Adding Creator introduction when required"),
            ("calc_total_duration", "Calculating total duration"),
            ("validate_continuity", "Validating timeline continuity"),
            ("check_black_gaps", "Checking for black frames and audio gaps"),
        ],
    },
    {
        "key": "final_video_rendering",
        "title": "STAGE 10 – FINAL VIDEO RENDERING",
        "tasks": [
            ("norm_resolution", "Normalizing resolution"),
            ("norm_fps", "Normalizing frame rate"),
            ("combine_video", "Combining video segments"),
            ("combine_audio", "Combining audio"),
            ("add_subtitles", "Adding subtitles if enabled"),
            ("encode_mp4", "Encoding final MP4"),
        ],
    },
    {
        "key": "final_validation",
        "title": "STAGE 11 – FINAL VALIDATION",
        "tasks": [
            ("check_duration", "Checking video duration"),
            ("check_av_sync", "Checking audio synchronization"),
            ("check_missing_dialogue", "Checking missing dialogue"),
            ("check_playback", "Checking playback compatibility"),
            ("confirm_integrity", "Confirming output file integrity"),
        ],
    },
    {
        "key": "completed",
        "title": "STAGE 12 – COMPLETED",
        "tasks": [
            ("ready_preview", "Final video ready for preview & download"),
        ],
    },
]


def init_progress_state() -> Dict[str, Any]:
    """Create a fresh 12-stage progress structure with all tasks in 'waiting'."""
    stages = []
    total_tasks = 0
    for s_idx, s_def in enumerate(STAGE_DEFINITIONS, start=1):
        tasks = [
            {
                "id": tid,
                "label": label,
                "status": "waiting",  # waiting | running | completed | failed | skipped
                "message": None,
            }
            for tid, label in s_def["tasks"]
        ]
        total_tasks += len(tasks)
        stages.append(
            {
                "index": s_idx,
                "key": s_def["key"],
                "title": s_def["title"],
                "status": "waiting",
                "progress": 0,
                "tasks": tasks,
            }
        )

    return {
        "stage": "file_upload",
        "stage_name": "Initializing pipeline",
        "progress": 0,
        "overall_progress": 0,
        "status": "queued",
        "message": "Waiting to start",
        "completed_tasks": 0,
        "total_tasks": total_tasks,
        "current_file": None,
        "started_at": time.time(),
        "eta_seconds": None,
        "stages": stages,
    }


def _recompute_counts(state: Dict[str, Any]) -> None:
    completed = 0
    total = 0
    for st in state.get("stages", []):
        tasks = st.get("tasks", [])
        total += len(tasks)
        done_in_stage = sum(1 for t in tasks if t["status"] in ("completed", "skipped"))
        running_in_stage = any(t["status"] == "running" for t in tasks)
        failed_in_stage = any(t["status"] == "failed" for t in tasks)
        completed += done_in_stage

        if failed_in_stage:
            st["status"] = "failed"
        elif tasks and done_in_stage == len(tasks):
            st["status"] = "completed"
        elif running_in_stage or done_in_stage > 0:
            st["status"] = "running"
        else:
            st["status"] = "waiting"
        st["progress"] = int((done_in_stage / len(tasks)) * 100) if tasks else 0

    state["completed_tasks"] = completed
    state["total_tasks"] = total
    overall = int((completed / total) * 100) if total > 0 else 0
    state["overall_progress"] = overall

    # Reliable ETA only after at least 4 tasks have completed
    started_at = state.get("started_at")
    if started_at and 4 <= completed < total:
        elapsed = max(0.5, time.time() - float(started_at))
        rate = completed / elapsed
        state["eta_seconds"] = int(round((total - completed) / rate)) if rate > 0 else None
    elif completed >= total:
        state["eta_seconds"] = 0
    else:
        state["eta_seconds"] = None


def update_task(
    job: AutoEditorJobStatus,
    stage_key: str,
    task_id: str,
    task_status: str,
    message: Optional[str] = None,
    current_file: Optional[str] = None,
    job_status: Optional[str] = None,
    stage_progress_override: Optional[int] = None,
) -> None:
    """Update a specific task's state, recompute overall progress, and persist."""
    if not job.progress_detail:
        job.progress_detail = init_progress_state()

    state = job.progress_detail
    target_stage = None
    for st in state["stages"]:
        if st["key"] == stage_key:
            target_stage = st
            for t in st["tasks"]:
                if t["id"] == task_id:
                    t["status"] = task_status
                    t["message"] = message
                    break
            break

    _recompute_counts(state)

    if target_stage is not None:
        state["stage"] = stage_key
        state["stage_name"] = message or target_stage["title"]
        if stage_progress_override is not None:
            target_stage["progress"] = max(0, min(100, int(stage_progress_override)))
        state["progress"] = target_stage["progress"]
        job.stage_index = target_stage["index"]
        job.stage = state["stage_name"]

    if message is not None:
        state["message"] = message
    if current_file is not None:
        state["current_file"] = current_file

    if task_status == "failed":
        state["status"] = "failed"
        job.status = "failed"
        job.error = message or f"Task '{task_id}' failed."
    elif job_status is not None:
        state["status"] = job_status
        job.status = job_status
    else:
        state["status"] = "running"

    job.progress = state["overall_progress"]
    job_store.save(job)


def mark_stage_completed(
    job: AutoEditorJobStatus,
    stage_key: str,
    message: Optional[str] = None,
    current_file: Optional[str] = None,
) -> None:
    """Mark every task in *stage_key* as completed."""
    if not job.progress_detail:
        job.progress_detail = init_progress_state()
    state = job.progress_detail
    for st in state["stages"]:
        if st["key"] == stage_key:
            for t in st["tasks"]:
                if t["status"] not in ("skipped", "failed"):
                    t["status"] = "completed"
            state["stage"] = stage_key
            state["stage_name"] = message or st["title"]
            job.stage_index = st["index"]
            job.stage = state["stage_name"]
            break
    _recompute_counts(state)
    state["progress"] = 100
    if message:
        state["message"] = message
    if current_file is not None:
        state["current_file"] = current_file
    job.progress = state["overall_progress"]
    job_store.save(job)
