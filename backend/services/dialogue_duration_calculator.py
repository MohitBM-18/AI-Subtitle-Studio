"""
Real-Time Dialogue Duration Calculator.

Computes exact durations from matched dialogue segments (never from full
source video lengths), tracks Creator & AI dialogue totals, removed silence,
intentional Creator introduction duration, and estimated final video duration.
"""
from __future__ import annotations
from typing import List

from backend.models.auto_editor_schemas import DurationSummary, TimelineSegment


def format_duration_hms(seconds: float) -> str:
    """Format seconds as HH:MM:SS.mm (e.g. 00:00:19.60)."""
    s = max(0.0, float(seconds))
    h = int(s // 3600)
    m = int((s % 3600) // 60)
    rem = s % 60
    return f"{h:02d}:{m:02d}:{rem:05.2f}"


def calculate_duration_summary(
    segments: List[TimelineSegment],
    creator_original_duration: float = 0.0,
    ai_original_duration: float = 0.0,
    removed_silence_total: float = 0.0,
    transition_duration: float = 0.0,
) -> DurationSummary:
    """
    Compute real-time DurationSummary directly from the current timeline segments.
    Updates dynamically whenever any segment or timestamp is edited.
    """
    creator_intro_dur = 0.0
    creator_outro_dur = 0.0
    creator_dialogue_dur = 0.0
    ai_dialogue_dur = 0.0
    creator_segs = 0
    ai_segs = 0
    matched_count = 0
    unmatched_count = 0
    warnings_count = 0

    included_count = 0
    for seg in segments:
        if seg.status == "missing":
            unmatched_count += 1
        elif seg.status == "needs_review":
            matched_count += 1
            warnings_count += 1
        else:
            matched_count += 1

        if not seg.included or seg.original_end <= seg.original_start:
            continue

        included_count += 1
        dur = round(max(0.0, seg.original_end - seg.original_start), 3)

        if seg.alignment_method == "camera_intro":
            creator_intro_dur += dur
        elif seg.alignment_method == "camera_outro":
            creator_outro_dur += dur
        elif seg.speaker == "creator":
            creator_dialogue_dur += dur
            creator_segs += 1
        else:
            ai_dialogue_dur += dur
            ai_segs += 1

    # Overlap adjustment if crossfade transitions are enabled
    overlap_total = 0.0
    if transition_duration > 0 and included_count > 1:
        overlap_total = round((included_count - 1) * transition_duration, 3)

    final_estimated = max(
        0.0,
        round(
            creator_intro_dur
            + creator_outro_dur
            + creator_dialogue_dur
            + ai_dialogue_dur
            - overlap_total,
            3,
        ),
    )

    # If removed_silence_total wasn't explicitly passed, estimate un-used source duration
    eff_removed = round(max(0.0, removed_silence_total), 3)
    if eff_removed == 0.0 and (creator_original_duration + ai_original_duration) > final_estimated:
        eff_removed = round(
            max(0.0, (creator_original_duration + ai_original_duration) - final_estimated),
            3,
        )

    return DurationSummary(
        creator_original_duration=round(creator_original_duration, 3),
        ai_original_duration=round(ai_original_duration, 3),
        creator_dialogue_duration=round(creator_dialogue_dur, 3),
        ai_dialogue_duration=round(ai_dialogue_dur, 3),
        removed_silence=eff_removed,
        creator_introduction=round(creator_intro_dur, 3),
        creator_outro=round(creator_outro_dur, 3),
        final_estimated_duration=final_estimated,
        creator_segments=creator_segs,
        ai_segments=ai_segs,
        matched_dialogues=matched_count,
        unmatched_dialogues=unmatched_count,
        sync_warnings=warnings_count,
    )
