"""
Comprehensive Automated Tests for AI Script-Based Auto Video Editor.
Run with:
    python -m unittest discover -s tests -v
or:
    pytest -v
"""
from __future__ import annotations
import subprocess
import tempfile
import unittest
import wave
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient

from backend.main import app
from backend.models.auto_editor_schemas import (
    AutoEditorRenderRequest,
    ScriptSegment,
    TimelineData,
    TimelineSegment,
)
from backend.models.schemas import SubtitleSegment, WordTimestamp
from backend.services.auto_video_editor import (
    apply_clip_volume,
    mix_outro_sound_effect,
    render_auto_edited_video,
    resolve_target_dimensions,
    validate_rendered_video,
)
from backend.services.clip_extractor import filter_repeated_subclips, probe_video
from backend.services.dialogue_duration_calculator import (
    calculate_duration_summary,
    format_duration_hms,
)
from backend.services.dialogue_segmenter import build_cut_specs
from backend.services.forced_aligner import align_matches
from backend.services.job_progress_tracker import init_progress_state
from backend.services.language_registry import LanguageSpec, language_registry
from backend.services.script_parser import parse_script_file, parse_script_text
from backend.services.silence_detector import (
    SilenceInterval,
    detect_silence_ffmpeg,
    trim_dialogue_with_silence,
)
from backend.services.speech_matcher import match_script_to_transcripts
from backend.services.timeline_builder import (
    build_timeline,
    final_checkup_timeline,
    recalculate_timeline,
    timeline_to_subtitle_segments,
)


SAMPLE_AIRLEARN_SCRIPT = """# salvotorelearners

## Slot 1 · alex

Persistent Hook: Româna e ușoară

Creator Speech: Engleză. Do, does, did, done. Română.

Text Overlay: Engleză. Do, does, did, done. Română.

AI Speech: A face, fac, faci, face, facem, faceți, fac, am făcut, vei face, și multe alte forme verbale care nu trebuie trunchiate niciodată.

Text Overlay: A face, fac, faci...

Creator Speech: Mulțumesc, Airlearn.

Text Overlay: Mulțumesc, Airlearn.

AI Speech: Cu plăcere.

Text Overlay: Cu plăcere.
"""


class TestScriptParser(unittest.TestCase):
    def test_airlearn_script_parsing(self):
        parsed = parse_script_text(SAMPLE_AIRLEARN_SCRIPT)
        self.assertEqual(parsed.title, "salvotorelearners")
        self.assertEqual(parsed.hooks, ["Româna e ușoară"])
        self.assertEqual(len(parsed.slots), 1)
        self.assertEqual(parsed.slots[0]["slot"], 1)
        self.assertEqual(parsed.slots[0]["creator_name"], "alex")
        self.assertEqual(len(parsed.segments), 4)

        self.assertEqual(parsed.segments[0].speaker, "creator")
        self.assertEqual(parsed.segments[0].text, "Engleză. Do, does, did, done. Română.")
        self.assertEqual(parsed.segments[0].overlay_text, "Engleză. Do, does, did, done. Română.")

        self.assertEqual(parsed.segments[1].speaker, "ai")
        self.assertIn("nu trebuie trunchiate niciodată", parsed.segments[1].text)
        self.assertEqual(parsed.segments[2].speaker, "creator")
        self.assertEqual(parsed.segments[3].speaker, "ai")

    def test_docx_xml_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            docx_path = Path(tmp) / "test.docx"
            xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body>"
                "<w:p><w:r><w:t>Creator Speech: Hello world.</w:t></w:r></w:p>"
                "<w:p><w:r><w:t>AI Speech: Namaste.</w:t></w:r></w:p>"
                "</w:body></w:document>"
            )
            with zipfile.ZipFile(docx_path, "w") as zf:
                zf.writestr("word/document.xml", xml)

            parsed = parse_script_file(docx_path)
            self.assertEqual(len(parsed.segments), 2)
            self.assertEqual(parsed.segments[0].speaker, "creator")
            self.assertEqual(parsed.segments[1].speaker, "ai")


class TestLanguageRegistry(unittest.TestCase):
    def test_extensible_100_languages(self):
        langs = language_registry.list_all()
        codes = {l["code"] for l in langs}
        self.assertGreaterEqual(len(codes), 95)
        for required in ("en", "hi", "kn", "ta", "te", "ml", "ro", "ja", "ko", "zh", "ar", "sw"):
            self.assertIn(required, codes)
        self.assertTrue(language_registry.is_whisperx_supported("ro"))
        self.assertFalse(language_registry.is_whisperx_supported("kn"))

        language_registry.register(LanguageSpec(code="xx", name="TestLang", whisperx_supported=False))
        self.assertEqual(language_registry.get("TestLang").code, "xx")


class TestDialogueMatcherAndAligner(unittest.TestCase):
    def _make_seg(self, words_with_times):
        text = " ".join(w for w, _, _ in words_with_times)
        words = [WordTimestamp(word=w, start=s, end=e, confidence=0.95) for w, s, e in words_with_times]
        return SubtitleSegment(text=text, start=words[0].start, end=words[-1].end, words=words)

    def test_multilingual_repeated_and_missing_matching(self):
        script_segs = [
            ScriptSegment(order=1, speaker="creator", text="Engleză. Do, does, did, done. Română."),
            ScriptSegment(order=2, speaker="ai", text="Cu plăcere."),
            ScriptSegment(order=3, speaker="creator", text="Mulțumesc, Airlearn."),
            ScriptSegment(order=4, speaker="creator", text="Mulțumesc, Airlearn."),  # repeated!
            ScriptSegment(order=5, speaker="ai", text="This sentence is completely missing from audio."),
        ]

        creator_asr = [
            self._make_seg([("Engleza", 1.0, 1.4), ("Do", 1.45, 1.7), ("does", 1.75, 2.0), ("did", 2.05, 2.3), ("done", 2.35, 2.6), ("Romana", 2.65, 3.1)]),
            self._make_seg([("Multumesc", 4.0, 4.5), ("Airlearn", 4.55, 5.0)]),
            self._make_seg([("Multumesc", 7.0, 7.5), ("Airlearn", 7.55, 8.0)]),
        ]
        ai_asr = [
            self._make_seg([("Cu", 2.0, 2.3), ("placere", 2.35, 2.9)]),
        ]

        matches = match_script_to_transcripts(
            script_segs,
            creator_asr,
            ai_asr,
            creator_video_id="c.mp4",
            ai_video_id="a.mp4",
            creator_language="ro",
            ai_language="ro",
        )
        self.assertEqual(matches[0].status, "matched")
        self.assertAlmostEqual(matches[0].start, 1.0, places=2)
        self.assertAlmostEqual(matches[0].end, 3.1, places=2)

        # Repeated dialogue must map to two distinct timestamps!
        self.assertAlmostEqual(matches[2].start, 4.0, places=2)
        self.assertAlmostEqual(matches[3].start, 7.0, places=2)

        # Missing dialogue must never be guessed
        self.assertEqual(matches[4].status, "missing")
        self.assertEqual(matches[4].start, 0.0)
        self.assertEqual(matches[4].end, 0.0)

    def test_forced_aligner_preserves_first_and_last_syllable(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "speech.wav"
            sr = 16000
            total = np.zeros(sr * 4, dtype=np.float32)
            # Active speech energy from 0.90s to 2.15s
            t = np.linspace(0, 1.25, int(1.25 * sr), endpoint=False)
            total[int(0.90 * sr) : int(2.15 * sr)] = 0.4 * np.sin(2 * np.pi * 300 * t)
            pcm16 = (total * 32767).astype(np.int16)
            with wave.open(str(wav_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(pcm16.tobytes())

            script_segs = [ScriptSegment(order=1, speaker="creator", text="Hello world")]
            creator_asr = [
                self._make_seg([("Hello", 0.95, 1.4), ("world", 1.45, 2.10)])
            ]
            matches = match_script_to_transcripts(script_segs, creator_asr, [], "c.mp4", "a.mp4")
            aligned = align_matches(
                matches,
                creator_audio_path=wav_path,
                ai_audio_path=None,
                creator_language="kn",  # tests non-WhisperX fallback path
                padding_start=0.10,
                padding_end=0.10,
            )
            # Boundaries must include the entire [0.95, 2.10] speech without clipping
            self.assertLessEqual(aligned[0].start, 0.90)
            self.assertGreaterEqual(aligned[0].end, 2.15)


class TestEndToEndFFmpegAndAPI(unittest.TestCase):
    def _create_synthetic_mp4(self, out_path: Path, color: str, freq: int, duration: float = 4.0):
        cmd = [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s=640x360:r=24:d={duration}",
            "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=48000:duration={duration}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", "-ac", "2",
            str(out_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(res.stderr)

    def test_clip_extraction_timeline_merge_and_subtitles(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            c_vid = tmp_dir / "creator.mp4"
            a_vid = tmp_dir / "ai.mp4"
            self._create_synthetic_mp4(c_vid, "blue", 440, 4.0)
            self._create_synthetic_mp4(a_vid, "green", 660, 4.0)

            script_segs = [
                ScriptSegment(order=1, speaker="creator", text="Engleză salut"),
                ScriptSegment(order=2, speaker="ai", text="Bună ziua"),
                ScriptSegment(order=3, speaker="creator", text="Mulțumesc"),
            ]
            c_asr = [
                SubtitleSegment(
                    text="Engleză salut",
                    start=0.5,
                    end=1.5,
                    words=[
                        WordTimestamp(word="Engleză", start=0.5, end=0.95),
                        WordTimestamp(word="salut", start=1.0, end=1.5),
                    ],
                ),
                SubtitleSegment(
                    text="Mulțumesc",
                    start=2.2,
                    end=3.2,
                    words=[WordTimestamp(word="Mulțumesc", start=2.2, end=3.2)],
                ),
            ]
            a_asr = [
                SubtitleSegment(
                    text="Bună ziua",
                    start=1.0,
                    end=2.2,
                    words=[
                        WordTimestamp(word="Bună", start=1.0, end=1.55),
                        WordTimestamp(word="ziua", start=1.6, end=2.2),
                    ],
                ),
            ]

            matches = match_script_to_transcripts(script_segs, c_asr, a_asr, "c.mp4", "a.mp4")
            specs = build_cut_specs(matches, creator_duration=4.0, ai_duration=4.0)
            timeline = build_timeline("test_job", specs)
            self.assertEqual(len(timeline.segments), 3)
            self.assertEqual([s.speaker for s in timeline.segments], ["creator", "ai", "creator"])

            # Verify timeline editing & recalculation
            reordered = [timeline.segments[1], timeline.segments[0], timeline.segments[2]]
            updated_tl = recalculate_timeline(timeline, reordered, approved=True)
            self.assertTrue(updated_tl.approved)
            self.assertEqual(updated_tl.segments[0].speaker, "ai")

            # Verify subtitle projection
            sub_segs = timeline_to_subtitle_segments(timeline)
            self.assertEqual(len(sub_segs), 3)
            self.assertAlmostEqual(sub_segs[0].start, 0.0, places=2)

            # Verify aspect ratio resolution math (never stretches)
            self.assertEqual(resolve_target_dimensions(640, 360, "720p", "9:16"), (720, 1280))

            # Render final 9:16 portrait MP4 with karaoke subtitles burned in
            out_mp4 = tmp_dir / "final_auto_edited.mp4"
            req = AutoEditorRenderRequest(
                resolution="720p",
                aspect_ratio="9:16",
                aspect_fit_mode="blur",
                subtitle_mode="karaoke",
                subtitle_output="original",
            )
            res = render_auto_edited_video(
                timeline=timeline,
                creator_video_path=c_vid,
                ai_video_path=a_vid,
                work_dir=tmp_dir / "work",
                output_mp4_path=out_mp4,
                req=req,
            )
            self.assertTrue(out_mp4.is_file())
            self.assertIsNotNone(res["srt_path"])
            meta = probe_video(out_mp4)
            self.assertEqual(meta["width"], 720)
            self.assertEqual(meta["height"], 1280)
            self.assertTrue(meta["has_audio"])
            self.assertGreater(meta["duration"], 2.8)

    def test_fastapi_endpoints_and_existing_health(self):
        client = TestClient(app)
        self.assertEqual(client.get("/health").status_code, 200)
        self.assertEqual(client.get("/auto-editor.html").status_code, 200)
        langs = client.get("/api/auto-editor/languages")
        self.assertEqual(langs.status_code, 200)
        self.assertGreaterEqual(len(langs.json()["languages"]), 95)

        up_script = client.post(
            "/api/auto-editor/upload-script",
            files={"file": ("script.md", SAMPLE_AIRLEARN_SCRIPT.encode("utf-8"), "text/markdown")},
        )
        self.assertEqual(up_script.status_code, 200)
        jid = up_script.json()["job_id"]
        self.assertEqual(len(up_script.json()["parsed_script"]["segments"]), 4)
        self.assertEqual(client.get(f"/api/auto-editor/jobs/{jid}").status_code, 200)

        direct_script = client.post(
            "/api/auto-editor/upload-script",
            data={"script_text": SAMPLE_AIRLEARN_SCRIPT},
        )
        self.assertEqual(direct_script.status_code, 200)
        self.assertEqual(len(direct_script.json()["parsed_script"]["segments"]), 4)
        self.assertEqual(client.get("/auto-processing.html").status_code, 200)


class TestDurationSilenceAndTracker(unittest.TestCase):
    def test_silence_detector_and_duration_calculator(self):
        # 1. Test FFmpeg silence detection on synthetic audio with 1.0s silence gap
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = Path(tmp) / "gap.wav"
            sr = 16000
            total = np.zeros(sr * 4, dtype=np.float32)
            t1 = np.linspace(0, 1.0, sr, endpoint=False)
            total[0:sr] = 0.4 * np.sin(2 * np.pi * 440 * t1)
            # 1.0s .. 2.2s is 1.2s silence
            t2 = np.linspace(0, 1.0, sr, endpoint=False)
            total[int(2.2 * sr) : int(3.2 * sr)] = 0.4 * np.sin(2 * np.pi * 440 * t2)
            pcm16 = (total * 32767).astype(np.int16)
            with wave.open(str(wav_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(pcm16.tobytes())

            silences = detect_silence_ffmpeg(wav_path, silence_threshold_db=-35.0, min_silence_duration=0.5, total_duration=4.0)
            self.assertGreaterEqual(len(silences), 1)

            # Long gap (>=0.5s) is split out, short natural pause (<0.5s) preserved
            spans, removed = trim_dialogue_with_silence(
                start=0.0,
                end=3.2,
                silence_intervals=[SilenceInterval(1.0, 2.2, 1.2), SilenceInterval(2.5, 2.75, 0.25)],
                boundary_padding=0.05,
                min_silence_duration=0.5,
                preserve_short_pauses=True,
                remove_long_gaps=True,
                protect_before_ts=0.0,
                total_duration=4.0,
            )
            self.assertEqual(len(spans), 2)
            self.assertGreater(removed, 0.8)

        # 2. Test Duration Calculator math (Creator + AI + 2s Intro)
        from backend.models.auto_editor_schemas import TimelineSegment

        segs = [
            TimelineSegment(
                segment_number=1, speaker="creator", source_video="creator", source_video_id="c.mp4",
                original_start=0.0, original_end=2.0, output_start=0.0, output_end=2.0, duration=2.0,
                dialogue_text="[Creator Intro]", alignment_method="camera_intro", included=True,
            ),
            TimelineSegment(
                segment_number=2, speaker="ai", source_video="ai", source_video_id="a.mp4",
                original_start=8.0, original_end=17.5, output_start=2.0, output_end=11.5, duration=9.5,
                dialogue_text="AI line 1", included=True,
            ),
            TimelineSegment(
                segment_number=3, speaker="creator", source_video="creator", source_video_id="c.mp4",
                original_start=3.2, original_end=6.8, output_start=11.5, output_end=15.1, duration=3.6,
                dialogue_text="Creator line 1", included=True,
            ),
            TimelineSegment(
                segment_number=4, speaker="creator", source_video="creator", source_video_id="c.mp4",
                original_start=21.0, original_end=25.0, output_start=15.1, output_end=19.1, duration=4.0,
                dialogue_text="[Creator Outro]", alignment_method="camera_outro", included=True,
            ),
        ]
        summary = calculate_duration_summary(segs, creator_original_duration=25.0, ai_original_duration=30.0, removed_silence_total=8.4)
        self.assertAlmostEqual(summary.creator_introduction, 2.0, places=2)
        self.assertAlmostEqual(summary.creator_outro, 4.0, places=2)
        self.assertAlmostEqual(summary.creator_dialogue_duration, 3.6, places=2)
        self.assertAlmostEqual(summary.ai_dialogue_duration, 9.5, places=2)
        self.assertAlmostEqual(summary.final_estimated_duration, 19.1, places=2)
        self.assertEqual(format_duration_hms(19.6), "00:00:19.60")

        # 3. Test 12-stage progress tracker initialization
        pd = init_progress_state()
        self.assertEqual(len(pd["stages"]), 12)
        self.assertGreater(pd["total_tasks"], 40)

    def test_outro_sound_effect_upload_and_mix(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            sfx_wav = tmp_dir / "whoosh.wav"
            outro_mp4 = tmp_dir / "outro.mp4"
            mixed_mp4 = tmp_dir / "outro_mixed.mp4"

            # Create 2s WAV SFX and 2s MP4 outro
            subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000:duration=3", str(sfx_wav)],
                capture_output=True, check=True,
            )
            subprocess.run(
                [
                    "ffmpeg", "-y",
                    "-f", "lavfi", "-i", "color=c=black:s=640x360:r=24:d=2",
                    "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=2",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    str(outro_mp4),
                ],
                capture_output=True, check=True,
            )

            mix_outro_sound_effect(
                outro_clip_path=outro_mp4,
                sfx_path=sfx_wav,
                out_path=mixed_mp4,
                outro_duration=2.0,
                sfx_volume=0.8,
                orig_volume=0.5,
                fade_in=0.1,
                fade_out=0.3,
            )
            self.assertTrue(mixed_mp4.is_file())
            meta = probe_video(mixed_mp4)
            self.assertTrue(meta["has_audio"])
            self.assertAlmostEqual(meta["duration"], 2.0, delta=0.25)

            client = TestClient(app)
            up_sfx = client.post(
                "/api/auto-editor/upload-sfx",
                files={"file": ("whoosh.wav", sfx_wav.read_bytes(), "audio/wav")},
            )
            self.assertEqual(up_sfx.status_code, 200)
            sfx_id = up_sfx.json()["sfx_id"]
            self.assertEqual(client.get("/api/auto-editor/sfx").status_code, 200)
            self.assertEqual(client.get(f"/api/auto-editor/sfx/{sfx_id}").status_code, 200)
            self.assertEqual(client.get("/manual-editor.html").status_code, 200)

            vol_mp4 = tmp_dir / "muted.mp4"
            apply_clip_volume(outro_mp4, vol_mp4, volume=0.0, muted=True)
            self.assertTrue(vol_mp4.is_file())
            self.assertTrue(probe_video(vol_mp4)["has_audio"])


class TestGapCutAndFinalCheckup(unittest.TestCase):
    def test_filter_repeated_subclips_removes_stutter_and_retake(self):
        # 1. False-start stutter: "wha" (1.0-1.25) followed by "what" (1.8-2.4)
        sub_ranges = [(1.0, 1.25), (1.8, 2.4)]
        words = [
            {"word": "wha", "start": 1.02, "end": 1.22},
            {"word": "what", "start": 1.82, "end": 2.35},
        ]
        cleaned = filter_repeated_subclips(sub_ranges, words=words, dialogue_text="What")
        self.assertEqual(cleaned, [(1.8, 2.4)])

        # 2. Exact duplicate retake: "what" twice
        words_dup = [
            {"word": "what", "start": 1.02, "end": 1.24},
            {"word": "what", "start": 1.82, "end": 2.35},
        ]
        cleaned_dup = filter_repeated_subclips(sub_ranges, words=words_dup, dialogue_text="What")
        self.assertEqual(cleaned_dup, [(1.8, 2.4)])

        # 3. Intentional repeat in script ("What, what") keeps both
        cleaned_intent = filter_repeated_subclips(sub_ranges, words=words_dup, dialogue_text="What, what")
        self.assertEqual(cleaned_intent, sub_ranges)

        # 4. Distinct words split by pause ("Hello" ... "world") keeps both
        words_distinct = [
            {"word": "Hello", "start": 1.02, "end": 1.24},
            {"word": "world", "start": 1.82, "end": 2.35},
        ]
        cleaned_distinct = filter_repeated_subclips(sub_ranges, words=words_distinct, dialogue_text="Hello world")
        self.assertEqual(cleaned_distinct, sub_ranges)

    def test_final_checkup_timeline_removes_overlaps_and_duplicates(self):
        segs = [
            TimelineSegment(
                segment_number=1,
                speaker="creator",
                source_video="creator",
                source_video_id="c.mp4",
                original_start=0.0,
                original_end=2.0,
                output_start=0.0,
                output_end=2.0,
                duration=2.0,
                dialogue_text="[Creator Intro]",
                alignment_method="camera_intro",
                included=True,
            ),
            TimelineSegment(
                segment_number=2,
                speaker="creator",
                source_video="creator",
                source_video_id="c.mp4",
                original_start=1.8,
                original_end=3.0,
                output_start=2.0,
                output_end=3.2,
                duration=1.2,
                dialogue_text="What",
                included=True,
            ),
            TimelineSegment(
                segment_number=3,
                speaker="creator",
                source_video="creator",
                source_video_id="c.mp4",
                original_start=2.0,
                original_end=3.0,
                output_start=3.2,
                output_end=4.2,
                duration=1.0,
                dialogue_text="What",
                included=True,
            ),
        ]
        tl = TimelineData(job_id="chk1", total_duration=4.2, segments=segs)
        checked = final_checkup_timeline(tl, remove_gaps=True)

        # Intro untouched, seg 2 trimmed from 1.8 -> 2.0, seg 3 excluded as duplicate
        self.assertTrue(checked.segments[0].included)
        self.assertTrue(checked.segments[1].included)
        self.assertAlmostEqual(checked.segments[1].original_start, 2.0, places=3)
        self.assertAlmostEqual(checked.segments[1].duration, 1.0, places=3)
        self.assertFalse(checked.segments[2].included)
        self.assertAlmostEqual(checked.total_duration, 3.0, places=3)
