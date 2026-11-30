"""
Automatic Timeline Builder – arranges dialogue segments in exact script order,
computes output timeline timestamps, supports user edits, and projects word
timestamps onto the final output timeline for synchronized subtitle generation.
"""
from __future__ import annotations
from typing import List, Optional

from backend.models.auto_editor_schemas import (
    DurationSummary,
    SyncReport,
    TimelineData,
    TimelineSegment,
)
from backend.models.schemas import SubtitleSegment, WordTimestamp
from backend.services.dialogue_duration_calculator import calculate_duration_summary
from backend.services.dialogue_segmenter import CutSpec


def build_timeline(
    job_id: str,
    cut_specs: List[CutSpec],
    sync_report: Optional[SyncReport] = None,
    transition_duration: float = 0.0,
    creator_original_duration: float = 0.0,
    ai_original_duration: float = 0.0,
    removed_silence_total: float = 0.0,
) -> TimelineData:
    """Build an ordered TimelineData from CutSpecs."""
    segments: List[TimelineSegment] = []
    cursor = 0.0

    for idx, spec in enumerate(cut_specs, start=1):
        dur = round(max(0.0, spec.end - spec.start), 3) if spec.included else 0.0
        if spec.included and dur > 0.0:
            out_start = round(cursor, 3)
            out_end = round(out_start + dur, 3)
            overlap = min(transition_duration, dur * 0.4) if transition_duration > 0 else 0.0
            cursor = max(0.0, round(out_end - overlap, 3))
        else:
            out_start = round(cursor, 3)
            out_end = round(cursor, 3)

        segments.append(
            TimelineSegment(
                segment_number=idx,
                speaker=spec.speaker,  # type: ignore[arg-type]
                source_video=spec.source_video,
                source_video_id=spec.source_video_id,
                original_start=spec.start,
                original_end=spec.end,
                output_start=out_start,
                output_end=out_end,
                duration=dur,
                dialogue_text=spec.dialogue_text,
                subtitle_text=spec.subtitle_text,
                matched_transcription=spec.matched_transcription,
                confidence=spec.confidence,
                status=spec.status,  # type: ignore[arg-type]
                alignment_method=spec.alignment_method,
                detected_language=spec.detected_language,
                words=spec.words,
                notes=spec.notes,
                included=spec.included,
            )
        )

    total_dur = max((s.output_end for s in segments if s.included), default=0.0)
    dur_summary = calculate_duration_summary(
        segments,
        creator_original_duration=creator_original_duration,
        ai_original_duration=ai_original_duration,
        removed_silence_total=removed_silence_total,
        transition_duration=transition_duration,
    )
    return TimelineData(
        job_id=job_id,
        approved=False,
        total_duration=round(total_dur, 3),
        transition_duration=transition_duration,
        segments=segments,
        sync_report=sync_report,
        duration_summary=dur_summary,
    )


def recalculate_timeline(
    timeline: TimelineData,
    updated_segments: List[TimelineSegment],
    approved: Optional[bool] = None,
    transition_duration: Optional[float] = None,
) -> TimelineData:
    """
    Re-index segments and recompute output_start / output_end / total_duration
    after user edits (timestamp changes, reordering, inclusions).
    """
    eff_trans = (
        transition_duration
        if transition_duration is not None
        else timeline.transition_duration
    )
    cursor = 0.0
    rebuilt: List[TimelineSegment] = []

    for idx, seg in enumerate(updated_segments, start=1):
        seg_copy = seg.model_copy(deep=True)
        seg_copy.segment_number = idx
        dur = round(max(0.0, seg_copy.original_end - seg_copy.original_start), 3)
        seg_copy.duration = dur if seg_copy.included else 0.0

        if seg_copy.included and dur > 0.0:
            seg_copy.output_start = round(cursor, 3)
            seg_copy.output_end = round(cursor + dur, 3)
            overlap = min(eff_trans, dur * 0.4) if eff_trans > 0 else 0.0
            cursor = max(0.0, round(seg_copy.output_end - overlap, 3))
        else:
            seg_copy.output_start = round(cursor, 3)
            seg_copy.output_end = round(cursor, 3)

        rebuilt.append(seg_copy)

    total_dur = max((s.output_end for s in rebuilt if s.included), default=0.0)
    prev_sum = timeline.duration_summary
    dur_summary = calculate_duration_summary(
        rebuilt,
        creator_original_duration=prev_sum.creator_original_duration if prev_sum else 0.0,
        ai_original_duration=prev_sum.ai_original_duration if prev_sum else 0.0,
        removed_silence_total=prev_sum.removed_silence if prev_sum else 0.0,
        transition_duration=eff_trans,
    )
    return TimelineData(
        job_id=timeline.job_id,
        approved=approved if approved is not None else timeline.approved,
        total_duration=round(total_dur, 3),
        transition_duration=eff_trans,
        segments=rebuilt,
        sync_report=timeline.sync_report,
        duration_summary=dur_summary,
    )


def timeline_to_subtitle_segments(
    timeline: TimelineData,
    prefer_overlay: bool = True,
) -> List[SubtitleSegment]:
    """
    Project each included timeline segment onto the merged output timeline so
    Sentence/Karaoke subtitles stay in sync.
    When *prefer_overlay* is True (default), uses the script's Text Overlay
    (subtitle_text) words for both Sentence and Karaoke modes so raw ASR
    misrecognitions never appear in the burned subtitles.
    """
    sub_segments: List[SubtitleSegment] = []
    for seg in timeline.segments:
        if not seg.included or seg.duration <= 0.0:
            continue
        if seg.subtitle_text is not None:
            text = seg.subtitle_text.strip()
        else:
            text = (seg.dialogue_text or "").strip()
        if not text:
            continue

        mapped_words: List[WordTimestamp] = []
        raw_tokens = [tok for tok in text.split() if tok]

        if prefer_overlay and raw_tokens:
            # Distribute the exact Text Overlay / script words evenly across
            # [output_start, output_end] (or across detected word span if available)
            span_start = seg.output_start
            span_end = seg.output_end
            step = max(0.02, (span_end - span_start) / len(raw_tokens))
            for idx, tok in enumerate(raw_tokens):
                ws = round(span_start + idx * step, 3)
                we = round(min(span_end, span_start + (idx + 1) * step), 3)
                mapped_words.append(
                    WordTimestamp(
                        word=tok,
                        start=ws,
                        end=max(ws + 0.02, we),
                        confidence=1.0,
                    )
                )
        else:
            offset = seg.output_start - seg.original_start
            for w in seg.words or []:
                ws = float(w.get("start", seg.original_start)) + offset
                we = float(w.get("end", seg.original_end)) + offset
                ws = max(seg.output_start, min(seg.output_end, round(ws, 3)))
                we = max(ws + 0.02, min(seg.output_end, round(we, 3)))
                mapped_words.append(
                    WordTimestamp(
                        word=str(w.get("word", "")).strip(),
                        start=ws,
                        end=we,
                        confidence=w.get("confidence"),
                    )
                )

        sub_segments.append(
            SubtitleSegment(
                text=text,
                start=seg.output_start,
                end=seg.output_end,
                words=mapped_words or None,
            )
        )

    return sub_segments


def final_checkup_timeline(
    timeline: TimelineData,
    remove_gaps: bool = True,
) -> TimelineData:
    """
    Final pre-render check-up on the timeline:
      1. Prevents same-source timestamp overlaps (including overlapping with
         Creator Intro) so no spoken phrase is played twice.
      2. Excludes accidental duplicate/contained segments on the same source video.
      3. Recomputes output timestamps and duration summary so subtitles stay in sync.
    """
    checked: List[TimelineSegment] = []
    last_by_source: dict[str, TimelineSegment] = {}
    last_included: Optional[TimelineSegment] = None

    for raw_seg in timeline.segments:
        seg = raw_seg.model_copy(deep=True)
        if not seg.included or seg.original_end <= seg.original_start:
            checked.append(seg)
            continue

        src_key = seg.source_video_id or seg.source_video
        is_special = seg.alignment_method in ("camera_intro", "camera_outro")

        if not is_special:
            prev_src = last_by_source.get(src_key)
            if prev_src is not None and seg.original_start < prev_src.original_end:
                if seg.original_end <= prev_src.original_end + 0.05:
                    seg.included = False
                    extra = "Excluded by final check-up: duplicate/overlapping source range."
                    seg.notes = f"{seg.notes} {extra}".strip() if seg.notes else extra
                    checked.append(seg)
                    continue

                seg.original_start = round(prev_src.original_end, 3)
                if seg.words:
                    seg.words = [
                        w
                        for w in seg.words
                        if ((float(w.get("start", 0.0)) + float(w.get("end", 0.0))) * 0.5)
                        >= (seg.original_start - 0.04)
                    ]
                if (seg.original_end - seg.original_start) < 0.08:
                    seg.included = False
                    extra = "Excluded by final check-up: too short after overlap trim."
                    seg.notes = f"{seg.notes} {extra}".strip() if seg.notes else extra
                    checked.append(seg)
                    continue

            if (
                remove_gaps
                and last_included is not None
                and last_included.alignment_method not in ("camera_intro", "camera_outro")
                and last_included.speaker == seg.speaker
                and (last_included.source_video_id or last_included.source_video) == src_key
                and abs(seg.original_start - last_included.original_start) < 0.15
                and abs(seg.original_end - last_included.original_end) < 0.15
            ):
                seg.included = False
                extra = "Excluded by final check-up: duplicate consecutive segment."
                seg.notes = f"{seg.notes} {extra}".strip() if seg.notes else extra
                checked.append(seg)
                continue

        last_by_source[src_key] = seg
        last_included = seg
        checked.append(seg)

    return recalculate_timeline(timeline, checked)
