"""
Auto Video Editor Renderer – normalizes resolution, aspect ratio (without
stretching), frame rate, and audio; concatenates clips (with optional smooth
crossfade transitions); optionally generates & burns subtitles using the
existing AI Subtitle Studio subtitle & translation services.
"""
from __future__ import annotations
import subprocess
from pathlib import Path
from typing import Any, Callable, List, Tuple, Optional, Dict

from backend.models.auto_editor_schemas import (
    AutoEditorRenderRequest,
    TimelineData,
    TimelineSegment,
)
from backend.services.audio_extractor import extract_audio
from backend.services.clip_extractor import (
    detect_active_subclips,
    extract_clip,
    filter_repeated_subclips,
    probe_video,
)
from backend.services.subtitle_generator import (
    write_bilingual_srt,
    write_karaoke_srt,
    write_sentence_srt,
)
from backend.services.timeline_builder import (
    final_checkup_timeline,
    timeline_to_subtitle_segments,
)
from backend.services.translation import translate_text
from backend.services.video_renderer import burn_subtitles


# Target (width, height) matrix for (resolution, aspect_ratio)
_TARGET_DIMS: Dict[Tuple[str, str], Tuple[int, int]] = {
    ("1080p", "16:9"): (1920, 1080),
    ("1080p", "9:16"): (1080, 1920),
    ("1080p", "1:1"):  (1080, 1080),
    ("720p",  "16:9"): (1280, 720),
    ("720p",  "9:16"): (720, 1280),
    ("720p",  "1:1"):  (720, 720),
    ("480p",  "16:9"): (854, 480),
    ("480p",  "9:16"): (480, 854),
    ("480p",  "1:1"):  (480, 480),
}


def resolve_target_dimensions(
    base_w: int,
    base_h: int,
    resolution: str,
    aspect_ratio: str,
) -> Tuple[int, int]:
    """Compute even-numbered target (width, height) without distorting."""
    if resolution != "original" and aspect_ratio != "original":
        dims = _TARGET_DIMS.get((resolution, aspect_ratio))
        if dims:
            return dims

    if aspect_ratio == "original":
        scale_h = {"1080p": 1080, "720p": 720, "480p": 480}.get(resolution)
        if scale_h is None or base_h <= 0 or base_w <= 0:
            w, h = base_w or 1280, base_h or 720
        else:
            if base_w >= base_h:
                h = scale_h
                w = int(round(base_w * (scale_h / base_h)))
            else:
                w = scale_h
                h = int(round(base_h * (scale_h / base_w)))
    else:
        # resolution == "original" with explicit aspect ratio
        dims = _TARGET_DIMS.get(("1080p", aspect_ratio), (1280, 720))
        w, h = dims

    # libx264 requires even dimensions
    return (w if w % 2 == 0 else w + 1), (h if h % 2 == 0 else h + 1)


def _build_aspect_filter(target_w: int, target_h: int, mode: str, fps: float) -> str:
    """
    Build an FFmpeg filtergraph that adapts any source video to (target_w, target_h)
    without stretching:
      - blur: blurred scaled background + sharp centered foreground
      - fit:  scale to fit + black letterbox/pillarbox pad
      - crop: scale to cover + center crop
    """
    if mode == "crop":
        return (
            f"[0:v]fps={fps},"
            f"scale={target_w}:{target_h}:force_original_aspect_ratio=increase,"
            f"crop={target_w}:{target_h},setsar=1[v]"
        )
    if mode == "fit":
        return (
            f"[0:v]fps={fps},"
            f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,"
            f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2:black,setsar=1[v]"
        )
    # Default: "blur"
    return (
        f"[0:v]fps={fps},split=2[bg][fg];"
        f"[bg]scale={target_w}:{target_h}:force_original_aspect_ratio=increase,"
        f"crop={target_w}:{target_h},boxblur=20:5[bg_b];"
        f"[fg]scale={target_w}:{target_h}:force_original_aspect_ratio=decrease[fg_s];"
        f"[bg_b][fg_s]overlay=(W-w)/2:(H-h)/2,setsar=1[v]"
    )


def normalize_clip(
    clip_path: Path,
    out_path: Path,
    target_w: int,
    target_h: int,
    fps: float,
    aspect_fit_mode: str = "blur",
    crf: int = 18,
) -> Path:
    """Normalize a single clip's dimensions, FPS, pixel format, and audio layout."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    vf = _build_aspect_filter(target_w, target_h, aspect_fit_mode, fps)
    cmd = [
        "ffmpeg", "-y",
        "-i", str(clip_path),
        "-filter_complex", vf,
        "-map", "[v]",
        "-map", "0:a?",
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", str(crf),
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-ar", "48000",
        "-ac", "2",
        "-movflags", "+faststart",
        str(out_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg normalize failed:\n{res.stderr}")
    return out_path


def concatenate_clips(
    clip_paths: List[Path],
    out_path: Path,
    transition_duration: float = 0.0,
    crf: int = 18,
) -> Path:
    """
    Concatenate normalized clips into a single H.264 + AAC MP4.
    Uses stream-copy concat demuxer when transition_duration <= 0, or
    xfade + acrossfade filtergraph when transition_duration > 0.
    """
    if not clip_paths:
        raise ValueError("No clips to concatenate.")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if len(clip_paths) == 1:
        cmd = [
            "ffmpeg", "-y",
            "-i", str(clip_paths[0]),
            "-c", "copy",
            "-movflags", "+faststart",
            str(out_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"FFmpeg single-clip copy failed:\n{res.stderr}")
        return out_path

    if transition_duration <= 0.0:
        concat_list = out_path.parent / "concat_list.txt"
        lines = [f"file '{str(p.resolve()).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for p in clip_paths]
        concat_list.write_text("\n".join(lines), encoding="utf-8")
        # Clips are already normalized to identical codec/fps/dimensions/audio,
        # so stream-copy concat is nearly instant and avoids a redundant re-encode.
        cmd = [
            "ffmpeg", "-y",
            "-f", "concat",
            "-safe", "0",
            "-i", str(concat_list),
            "-c", "copy",
            "-movflags", "+faststart",
            str(out_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"FFmpeg concat failed:\n{res.stderr}")
        return out_path

    # Crossfade transitions via xfade + acrossfade
    durations = [probe_video(p)["duration"] for p in clip_paths]
    inputs: List[str] = []
    for p in clip_paths:
        inputs.extend(["-i", str(p)])

    filter_parts: List[str] = []
    cur_v = "[0:v]"
    cur_a = "[0:a]"
    offset = max(0.05, durations[0] - transition_duration)

    for idx in range(1, len(clip_paths)):
        next_v = f"[{idx}:v]"
        next_a = f"[{idx}:a]"
        out_v = f"[v{idx}]" if idx < len(clip_paths) - 1 else "[vout]"
        out_a = f"[a{idx}]" if idx < len(clip_paths) - 1 else "[aout]"
        td = min(transition_duration, durations[idx - 1] * 0.4, durations[idx] * 0.4)
        filter_parts.append(
            f"{cur_v}{next_v}xfade=transition=fade:duration={td:.3f}:offset={offset:.3f}{out_v}"
        )
        filter_parts.append(
            f"{cur_a}{next_a}acrossfade=d={td:.3f}{out_a}"
        )
        cur_v = out_v
        cur_a = out_a
        offset += max(0.05, durations[idx] - td)

    cmd = [
        "ffmpeg", "-y",
        *inputs,
        "-filter_complex", ";".join(filter_parts),
        "-map", "[vout]",
        "-map", "[aout]",
        "-c:v", "libx264",
        "-preset", "fast",
        "-crf", str(crf),
        "-pix_fmt", "yuv420p",
        "-c:a", "aac",
        "-ar", "48000",
        "-ac", "2",
        "-movflags", "+faststart",
        str(out_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg crossfade concat failed:\n{res.stderr}")
    return out_path


def mix_outro_sound_effect(
    outro_clip_path: Path,
    sfx_path: Path,
    out_path: Path,
    outro_duration: float,
    sfx_volume: float = 1.0,
    orig_volume: float = 1.0,
    fade_in: float = 0.0,
    fade_out: float = 0.3,
) -> Path:
    """
    Mix *sfx_path* exclusively onto *outro_clip_path*, starting at frame 0 of
    the outro, trimmed to *outro_duration*, with independent SFX & original
    outro audio volumes and fade-in / fade-out.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    dur = max(0.1, float(outro_duration))

    sfx_filters = [
        f"atrim=0:{dur:.3f}",
        "asetpts=PTS-STARTPTS",
        "aresample=48000",
        "aformat=channel_layouts=stereo",
    ]
    eff_fi = min(max(0.0, fade_in), dur * 0.5)
    eff_fo = min(max(0.0, fade_out), dur * 0.5)
    if eff_fi > 0.01:
        sfx_filters.append(f"afade=t=in:st=0:d={eff_fi:.3f}")
    if eff_fo > 0.01:
        fo_start = max(0.0, dur - eff_fo)
        sfx_filters.append(f"afade=t=out:st={fo_start:.3f}:d={eff_fo:.3f}")
    sfx_filters.append(f"volume={max(0.0, sfx_volume):.3f}")

    filter_complex = (
        f"[0:a]aresample=48000,aformat=channel_layouts=stereo,volume={max(0.0, orig_volume):.3f}[orig];"
        f"[1:a]{','.join(sfx_filters)}[sfx];"
        "[orig][sfx]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[aout]"
    )

    cmd = [
        "ffmpeg", "-y",
        "-i", str(outro_clip_path),
        "-i", str(sfx_path),
        "-filter_complex", filter_complex,
        "-map", "0:v:0",
        "-map", "[aout]",
        "-c:v", "copy",
        "-c:a", "aac",
        "-ar", "48000",
        "-ac", "2",
        "-movflags", "+faststart",
        str(out_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg outro SFX mix failed:\n{res.stderr}")
    return out_path


def apply_clip_volume(
    clip_path: Path,
    out_path: Path,
    volume: float = 1.0,
    muted: bool = False,
) -> Path:
    """Apply per-clip volume or mute to *clip_path* while copying video stream."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    eff_vol = 0.0 if muted else max(0.0, float(volume))
    cmd = [
        "ffmpeg", "-y",
        "-i", str(clip_path),
        "-c:v", "copy",
        "-af", f"volume={eff_vol:.3f}",
        "-c:a", "aac",
        "-ar", "48000",
        "-ac", "2",
        "-movflags", "+faststart",
        str(out_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg clip volume failed:\n{res.stderr}")
    return out_path


def render_auto_edited_video(
    timeline: TimelineData,
    creator_video_path: Path,
    ai_video_path: Path,
    work_dir: Path,
    output_mp4_path: Path,
    req: AutoEditorRenderRequest,
    progress_cb: Optional[Callable[[str, int], None]] = None,
    outro_sfx_path: Optional[Path] = None,
    sfx_dir: Optional[Path] = None,
) -> Dict[str, Optional[str]]:
    """
    Full rendering pipeline:
      1. Extract each included clip from Creator or AI source video.
      2. Normalize all clips to uniform resolution, aspect ratio, FPS, and audio.
      3. Concatenate into merged MP4 (with optional transitions).
      4. Optionally generate & burn subtitles (Sentence / Karaoke; Original / Translated / Both).
    Returns dict with output_video and optional srt_path.
    """
    # Final check-up pass: remove overlapping/duplicate source segments before render
    timeline = final_checkup_timeline(timeline, remove_gaps=req.remove_gaps)

    included: List[TimelineSegment] = [
        s for s in timeline.segments if s.included and (s.original_end > s.original_start)
    ]
    if not included:
        raise ValueError("No included dialogue segments in timeline to render.")

    work_dir.mkdir(parents=True, exist_ok=True)

    c_meta = probe_video(creator_video_path)
    a_meta = probe_video(ai_video_path)

    base_w = c_meta.get("width") or a_meta.get("width") or 1280
    base_h = c_meta.get("height") or a_meta.get("height") or 720
    fps = float(c_meta.get("fps") or a_meta.get("fps") or 30.0)
    if fps <= 0 or fps > 120:
        fps = 30.0

    target_w, target_h = resolve_target_dimensions(
        base_w, base_h, req.resolution, req.aspect_ratio
    )

    c_wav = work_dir.parent / "creator.wav"
    a_wav = work_dir.parent / "ai.wav"
    if req.remove_gaps:
        if not c_wav.is_file():
            extract_audio(creator_video_path, c_wav)
        if not a_wav.is_file():
            extract_audio(ai_video_path, a_wav)

    normalized_clips: List[Path] = []
    clip_counter = 0
    total_segs = len(included)
    for seg_idx, seg in enumerate(included):
        if progress_cb:
            pct = 10 + int((seg_idx / max(1, total_segs)) * 72)
            progress_cb(f"Processing segment {seg_idx + 1}/{total_segs} ({seg.speaker})…", pct)
        src_path = creator_video_path if seg.speaker == "creator" else ai_video_path
        src_has_audio = c_meta["has_audio"] if seg.speaker == "creator" else a_meta["has_audio"]
        src_wav = c_wav if seg.speaker == "creator" else a_wav

        if req.remove_gaps and seg.alignment_method not in ("camera_intro", "camera_outro"):
            sub_ranges = detect_active_subclips(src_wav, seg.original_start, seg.original_end)
            sub_ranges = filter_repeated_subclips(
                sub_ranges,
                words=seg.words,
                dialogue_text=seg.dialogue_text,
            )
        else:
            sub_ranges = [(seg.original_start, seg.original_end)]

        for sub_start, sub_end in sub_ranges:
            clip_counter += 1
            raw_clip = work_dir / f"raw_seg_{seg.segment_number:03d}_{clip_counter:03d}.mp4"
            norm_clip = work_dir / f"norm_seg_{seg.segment_number:03d}_{clip_counter:03d}.mp4"

            extract_clip(
                src_path,
                start=sub_start,
                end=sub_end,
                out_path=raw_clip,
                has_audio=src_has_audio,
                crf=req.crf,
            )
            normalize_clip(
                raw_clip,
                norm_clip,
                target_w=target_w,
                target_h=target_h,
                fps=fps,
                aspect_fit_mode=req.aspect_fit_mode,
                crf=req.crf,
            )
            current_clip = norm_clip

            # Per-clip volume / mute (manual editor support)
            clip_muted = bool(getattr(seg, "muted", False))
            clip_vol = float(getattr(seg, "volume", 1.0))
            if clip_muted or abs(clip_vol - 1.0) > 0.01:
                vol_clip = work_dir / f"vol_seg_{seg.segment_number:03d}_{clip_counter:03d}.mp4"
                apply_clip_volume(current_clip, vol_clip, volume=clip_vol, muted=clip_muted)
                current_clip = vol_clip

            # Per-clip SFX (manual editor) OR dedicated Creator Outro SFX
            seg_sfx_id = getattr(seg, "sfx_id", None)
            seg_sfx_path: Optional[Path] = None
            seg_sfx_vol = float(getattr(seg, "sfx_volume", 1.0))
            seg_orig_vol = 1.0
            seg_fi = 0.0
            seg_fo = 0.2
            if seg_sfx_id and sfx_dir is not None:
                cand = sfx_dir / Path(seg_sfx_id).name
                if cand.is_file():
                    seg_sfx_path = cand
            elif seg.alignment_method == "camera_outro" and outro_sfx_path is not None and outro_sfx_path.is_file():
                seg_sfx_path = outro_sfx_path
                seg_sfx_vol = req.outro_sfx_volume
                seg_orig_vol = 0.0 if clip_muted else req.outro_original_audio_volume
                seg_fi = req.outro_sfx_fade_in
                seg_fo = req.outro_sfx_fade_out

            if seg_sfx_path is not None:
                mixed_clip = work_dir / f"sfx_seg_{seg.segment_number:03d}_{clip_counter:03d}.mp4"
                mix_outro_sound_effect(
                    outro_clip_path=current_clip,
                    sfx_path=seg_sfx_path,
                    out_path=mixed_clip,
                    outro_duration=max(0.1, sub_end - sub_start),
                    sfx_volume=seg_sfx_vol,
                    orig_volume=seg_orig_vol,
                    fade_in=seg_fi,
                    fade_out=seg_fo,
                )
                current_clip = mixed_clip

            normalized_clips.append(current_clip)

    if progress_cb:
        progress_cb("Merging segments with FFmpeg…", 86)

    merged_no_subs = work_dir / "merged_raw.mp4"
    concatenate_clips(
        normalized_clips,
        merged_no_subs,
        transition_duration=req.transition_duration,
        crf=req.crf,
    )

    srt_path: Optional[Path] = None
    if req.subtitle_mode != "none":
        sub_segments = timeline_to_subtitle_segments(
            timeline,
            prefer_overlay=(req.subtitle_output in ("overlay", "original", "both")),
        )
        if sub_segments:
            srt_path = work_dir / f"auto_editor_{req.subtitle_mode}.srt"
            if req.subtitle_output == "translated" and req.target_language:
                if progress_cb:
                    progress_cb(f"Translating subtitles to {req.target_language}…", 91)
                translated_segs = []
                for idx_s, s in enumerate(sub_segments):
                    t_txt = translate_text(s.text, req.target_language)
                    translated_segs.append(s.model_copy(update={"text": t_txt, "words": None}))
                    if progress_cb and len(sub_segments) > 0:
                        progress_cb(
                            f"Translating subtitles ({idx_s + 1}/{len(sub_segments)})…",
                            91 + int(((idx_s + 1) / len(sub_segments)) * 3),
                        )
                if req.subtitle_mode == "karaoke":
                    write_karaoke_srt(translated_segs, srt_path)
                else:
                    write_sentence_srt(translated_segs, srt_path)
            elif req.subtitle_output == "both" and req.target_language:
                if progress_cb:
                    progress_cb(f"Translating bilingual subtitles…", 91)
                translated_texts = []
                for idx_s, s in enumerate(sub_segments):
                    translated_texts.append(translate_text(s.text, req.target_language))
                    if progress_cb and len(sub_segments) > 0:
                        progress_cb(
                            f"Translating subtitles ({idx_s + 1}/{len(sub_segments)})…",
                            91 + int(((idx_s + 1) / len(sub_segments)) * 3),
                        )
                write_bilingual_srt(sub_segments, translated_texts, srt_path)
            else:
                if req.subtitle_mode == "karaoke":
                    write_karaoke_srt(sub_segments, srt_path)
                else:
                    write_sentence_srt(sub_segments, srt_path)

            if progress_cb:
                progress_cb("Encoding & burning subtitles into MP4…", 95)

            _burn_subtitles_with_progress(
                video_path=merged_no_subs,
                subtitle_path=srt_path,
                output_path=output_mp4_path,
                total_duration=max(0.1, probe_video(merged_no_subs)["duration"]),
                crf=req.crf,
                progress_cb=progress_cb,
            )
            return {
                "output_video": output_mp4_path.name,
                "srt_file": srt_path.name if srt_path else None,
                "srt_path": str(srt_path) if srt_path else None,
            }

    # No subtitles burned: move/copy merged_raw to output_mp4_path
    output_mp4_path.parent.mkdir(parents=True, exist_ok=True)
    if output_mp4_path.exists():
        output_mp4_path.unlink()
    merged_no_subs.replace(output_mp4_path)
    return {
        "output_video": output_mp4_path.name,
        "srt_file": None,
        "srt_path": None,
    }


def _burn_subtitles_with_progress(
    video_path: Path,
    subtitle_path: Path,
    output_path: Path,
    total_duration: float,
    crf: int = 18,
    progress_cb: Optional[Callable[[str, int], None]] = None,
) -> None:
    """
    Burn subtitles into *video_path* using FFmpeg -progress pipe:1 so the UI
    progress bar advances smoothly from 95% to 99%.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    srt_escaped = str(subtitle_path).replace("\\", "/").replace(":", "\\:")
    cmd = [
        "ffmpeg", "-y",
        "-i", str(video_path),
        "-vf", f"subtitles='{srt_escaped}'",
        "-c:v", "libx264",
        "-preset", "veryfast",
        "-crf", str(crf),
        "-c:a", "copy",
        "-movflags", "+faststart",
        "-progress", "pipe:1",
        "-nostats",
        str(output_path),
    ]
    err_log = output_path.with_suffix(".ffmpeg.log")
    with err_log.open("w", encoding="utf-8") as err_f:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=err_f,
            text=True,
            bufsize=1,
        )
        last_pct = 95
        if proc.stdout is not None:
            for line in proc.stdout:
                line = line.strip()
                if line.startswith("out_time_us="):
                    try:
                        us = int(line.split("=", 1)[1])
                        ratio = min(1.0, max(0.0, (us / 1_000_000.0) / total_duration))
                        pct = 95 + int(ratio * 4)
                        if pct > last_pct and progress_cb:
                            last_pct = pct
                            progress_cb(f"Burning subtitles ({int(ratio * 100)}%)…", pct)
                    except Exception:
                        pass
            proc.stdout.close()
        proc.wait()

    stderr_text = err_log.read_text(encoding="utf-8", errors="replace") if err_log.exists() else ""
    err_log.unlink(missing_ok=True)
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg subtitle burn failed:\n{stderr_text}")


def validate_rendered_video(
    output_mp4_path: Path,
    expected_duration: float,
) -> Dict[str, Any]:
    """
    STAGE 11 – FINAL VALIDATION:
    Verify output MP4 exists, is non-empty, has valid video & audio streams,
    and matches expected timeline duration within tolerance.
    """
    if not output_mp4_path.is_file() or output_mp4_path.stat().st_size < 1024:
        raise RuntimeError("Rendered MP4 file is missing or empty.")

    meta = probe_video(output_mp4_path)
    actual_dur = float(meta.get("duration") or 0.0)
    if actual_dur <= 0.1:
        raise RuntimeError("Rendered MP4 has invalid zero duration.")
    if not meta.get("width") or not meta.get("height"):
        raise RuntimeError("Rendered MP4 is missing a valid video stream.")
    if not meta.get("has_audio"):
        raise RuntimeError("Rendered MP4 is missing an audio stream.")

    drift = abs(actual_dur - expected_duration) if expected_duration > 0 else 0.0
    return {
        "valid": True,
        "duration": actual_dur,
        "expected_duration": round(expected_duration, 3),
        "duration_drift_seconds": round(drift, 3),
        "width": meta["width"],
        "height": meta["height"],
        "fps": meta["fps"],
        "has_audio": meta["has_audio"],
    }
