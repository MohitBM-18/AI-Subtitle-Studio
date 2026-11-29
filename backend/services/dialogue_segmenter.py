"""
Dialogue Segmenter – converts matched & aligned dialogue blocks into
validated cut specifications with duration bounds and deduplication.
"""
from __future__ import annotations
from dataclasses import dataclass
from typing import List, Optional, Tuple

from backend.services.speech_matcher import DialogueMatch


@dataclass
class CutSpec:
    segment_number: int
    speaker: str
    source_video: str
    source_video_id: str
    start: float
    end: float
    duration: float
    dialogue_text: str
    subtitle_text: Optional[str]
    matched_transcription: str
    confidence: float
    status: str
    alignment_method: str
    detected_language: Optional[str]
    words: list
    notes: Optional[str]
    included: bool


def build_cut_specs(
    matches: List[DialogueMatch],
    creator_duration: float = 0.0,
    ai_duration: float = 0.0,
    min_clip_duration: float = 0.35,
    max_clip_duration: float = 120.0,
) -> List[CutSpec]:
    """
    Convert DialogueMatch items into CutSpecs.
    - Missing segments are kept in the list with included=False (never guessed).
    - Enforces min_clip_duration and max_clip_duration.
    - Avoids accidental exact-duplicate cuts unless explicitly required by script.
    """
    specs: List[CutSpec] = []
    seen_ranges: set[Tuple[str, float, float]] = set()

    for m in matches:
        src_dur = creator_duration if m.speaker == "creator" else ai_duration
        alignment_method = getattr(m, "_alignment_method", "whisper_word_energy")

        if m.status == "missing" or m.end <= m.start:
            specs.append(
                CutSpec(
                    segment_number=m.order,
                    speaker=m.speaker,
                    source_video=m.source_video,
                    source_video_id=m.source_video_id,
                    start=0.0,
                    end=0.0,
                    duration=0.0,
                    dialogue_text=m.script_dialogue,
                    subtitle_text=m.overlay_text or m.script_dialogue,
                    matched_transcription=m.matched_transcription,
                    confidence=m.confidence,
                    status="missing",
                    alignment_method=alignment_method,
                    detected_language=m.detected_language,
                    words=m.words,
                    notes=m.notes or "Missing dialogue – excluded until timestamps are provided.",
                    included=False,
                )
            )
            continue

        start = max(0.0, round(m.start, 3))
        end = round(m.end, 3)
        if src_dur > 0.0:
            end = min(round(src_dur, 3), end)

        dur = round(end - start, 3)
        note = m.notes

        if dur < min_clip_duration:
            needed = min_clip_duration - dur
            new_end = end + needed
            if src_dur > 0.0:
                new_end = min(round(src_dur, 3), new_end)
            end = round(new_end, 3)
            dur = round(end - start, 3)

        if dur > max_clip_duration:
            end = round(start + max_clip_duration, 3)
            dur = round(end - start, 3)
            extra = f"Clamped to max_clip_duration ({max_clip_duration}s)."
            note = f"{note} {extra}".strip() if note else extra

        range_key = (m.source_video_id, start, end)
        if range_key in seen_ranges:
            extra = "Identical source range as an earlier segment; verify if repetition is intentional."
            note = f"{note} {extra}".strip() if note else extra
        seen_ranges.add(range_key)

        specs.append(
            CutSpec(
                segment_number=m.order,
                speaker=m.speaker,
                source_video=m.source_video,
                source_video_id=m.source_video_id,
                start=start,
                end=end,
                duration=max(0.05, dur),
                dialogue_text=m.script_dialogue,
                subtitle_text=m.overlay_text or m.script_dialogue,
                matched_transcription=m.matched_transcription,
                confidence=m.confidence,
                status=m.status,
                alignment_method=alignment_method,
                detected_language=m.detected_language,
                words=m.words,
                notes=note,
                included=True,
            )
        )

    return specs
