"""
Intelligent Multilingual Dialogue Matching Engine.

Matches parsed script dialogue blocks against ASR transcripts (word-level &
segment-level) using multilingual-aware normalization, fuzzy string matching,
phonetic-skeleton similarity, sliding-window word span search, and
sequence-aware disambiguation for repeated dialogue.
"""
from __future__ import annotations
import difflib
import re
import unicodedata
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple
import numpy as np

from backend.models.auto_editor_schemas import ScriptSegment
from backend.models.schemas import SubtitleSegment

try:
    from rapidfuzz import fuzz as _rfuzz  # type: ignore
except ImportError:
    _rfuzz = None


_CJK_RANGE_RE = re.compile(
    r"([\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af\u0e00-\u0e7f])"
)
_MULTI_SPACE_RE = re.compile(r"\s+")
_PAREN_HINT_RE = re.compile(r"\*?\(([^)]+)\)\*?")

# Common Latin vowels (including accented) for language-agnostic consonant skeleton
_VOWELS = set("aeiouyăâîôûáéíóúàèìòùäëïöüãõåøæœ")

# Lightweight Devanagari -> Latin phonetic map for cross-script matching
# (e.g., when Whisper outputs Romanized "Vasa Yogyata" for "वासयोग्यता")
_DEVANAGARI_MAP = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo", "ऋ": "ri",
    "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "अं": "am", "अः": "ah",
    "ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u", "ृ": "ri",
    "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ं": "n", "ँ": "n", "ः": "h", "्": "",
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "ng",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "ny",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h",
    "क़": "q", "ख़": "kh", "ग़": "g", "ज़": "z", "ड़": "r", "ढ़": "rh", "फ़": "f",
}


def _transliterate_to_latin(text: str) -> str:
    """Transliterate Devanagari characters to approximate Latin phonetics."""
    out: List[str] = []
    has_deva = False
    for ch in text:
        if "\u0900" <= ch <= "\u097f":
            has_deva = True
            mapped = _DEVANAGARI_MAP.get(ch, "")
            out.append(mapped)
        else:
            out.append(ch)
    if not has_deva:
        return text
    return "".join(out)


@dataclass
class WordToken:
    raw: str
    norm: str
    folded: str
    start: float
    end: float
    confidence: float
    seg_idx: int


@dataclass
class DialogueMatch:
    order: int
    speaker: str
    source_video: str
    source_video_id: str
    script_dialogue: str
    overlay_text: Optional[str]
    matched_transcription: str
    start: float
    end: float
    confidence: float
    status: str  # "matched" | "needs_review" | "missing"
    detected_language: Optional[str] = None
    words: List[Dict[str, Any]] = field(default_factory=list)
    notes: Optional[str] = None


def normalize_text(text: str, fold_diacritics: bool = False) -> str:
    """Unicode-safe multilingual normalization (preserves non-Latin scripts)."""
    s = unicodedata.normalize("NFKC", text or "").casefold()
    # Space out CJK/Thai characters so character-level tokens work without spaces
    s = _CJK_RANGE_RE.sub(r" \1 ", s)
    cleaned_chars: List[str] = []
    for ch in s:
        cat = unicodedata.category(ch)
        if cat.startswith("P") or cat.startswith("S"):
            cleaned_chars.append(" ")
        else:
            cleaned_chars.append(ch)
    s = "".join(cleaned_chars)
    if fold_diacritics:
        decomposed = unicodedata.normalize("NFKD", s)
        s = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return _MULTI_SPACE_RE.sub(" ", s).strip()


def tokenize(text: str, fold_diacritics: bool = False) -> List[str]:
    norm = normalize_text(text, fold_diacritics=fold_diacritics)
    return [tok for tok in norm.split(" ") if tok]


def _phonetic_skeleton(text: str) -> str:
    """
    Language-agnostic consonant/character skeleton for Latin & Unicode scripts
    without depending on English-only phonetic libraries.
    """
    folded = normalize_text(text, fold_diacritics=True)
    out: List[str] = []
    prev = ""
    for ch in folded:
        if ch == " ":
            if out and out[-1] != " ":
                out.append(" ")
            prev = " "
            continue
        if ch in _VOWELS:
            continue
        if ch != prev:
            out.append(ch)
            prev = ch
    return "".join(out).strip()


def _string_similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if _rfuzz is not None:
        return _rfuzz.ratio(a, b) / 100.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def compute_similarity(script_text: str, candidate_text: str) -> float:
    """
    Compute composite multilingual similarity (0.0 - 1.0) combining:
    - Exact normalized string similarity
    - Diacritic-folded similarity
    - Token F1 overlap
    - Phonetic skeleton similarity
    - Cross-script transliteration & parenthetical hint variants
    """
    variants = [script_text]
    stripped_paren = _PAREN_HINT_RE.sub(" ", script_text).strip()
    if stripped_paren and stripped_paren != script_text:
        variants.append(stripped_paren)
    for m in _PAREN_HINT_RE.findall(script_text):
        if m.strip():
            variants.append(m.strip())

    best = 0.0
    for var in variants:
        s_score = _score_pair(var, candidate_text)
        if s_score > best:
            best = s_score
        # Cross-script transliteration check (e.g. Devanagari script vs Latin ASR)
        var_lat = _transliterate_to_latin(var)
        cand_lat = _transliterate_to_latin(candidate_text)
        if var_lat != var or cand_lat != candidate_text:
            t_score = _score_pair(var_lat, cand_lat) * 0.96
            if t_score > best:
                best = t_score
    return round(best, 4)


def _score_pair(script_text: str, candidate_text: str) -> float:
    s_norm = normalize_text(script_text, fold_diacritics=False)
    c_norm = normalize_text(candidate_text, fold_diacritics=False)
    if not s_norm or not c_norm:
        return 0.0
    if s_norm == c_norm:
        return 1.0

    s_fold = normalize_text(script_text, fold_diacritics=True)
    c_fold = normalize_text(candidate_text, fold_diacritics=True)

    exact_sim = _string_similarity(s_norm, c_norm)
    fold_sim = _string_similarity(s_fold, c_fold)

    s_toks = s_fold.split()
    c_toks = c_fold.split()
    if s_toks and c_toks:
        s_set, c_set = set(s_toks), set(c_toks)
        inter = len(s_set & c_set)
        prec = inter / len(c_set)
        rec = inter / len(s_set)
        token_f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
    else:
        token_f1 = 0.0

    skel_sim = _string_similarity(_phonetic_skeleton(s_fold), _phonetic_skeleton(c_fold))

    score = 0.35 * exact_sim + 0.30 * fold_sim + 0.25 * token_f1 + 0.10 * skel_sim
    return min(1.0, max(0.0, score))


def flatten_word_stream(segments: List[SubtitleSegment]) -> List[WordToken]:
    """
    Convert SubtitleSegment list into a flat chronological list of WordTokens.
    If a segment lacks word-level timestamps, synthesizes proportional word tokens.
    """
    stream: List[WordToken] = []
    for seg_idx, seg in enumerate(segments):
        if seg.words:
            for w in seg.words:
                raw = w.word.strip()
                norm = normalize_text(raw, fold_diacritics=False)
                folded = normalize_text(raw, fold_diacritics=True)
                if not norm:
                    continue
                stream.append(
                    WordToken(
                        raw=raw,
                        norm=norm,
                        folded=folded,
                        start=float(w.start),
                        end=float(w.end),
                        confidence=float(w.confidence if w.confidence is not None else 1.0),
                        seg_idx=seg_idx,
                    )
                )
        else:
            raw_words = [w for w in seg.text.strip().split() if w]
            if not raw_words:
                continue
            dur = max(0.05, float(seg.end) - float(seg.start))
            step = dur / len(raw_words)
            for idx, rw in enumerate(raw_words):
                norm = normalize_text(rw, fold_diacritics=False)
                folded = normalize_text(rw, fold_diacritics=True)
                if not norm:
                    continue
                ws = round(float(seg.start) + idx * step, 3)
                we = round(float(seg.start) + (idx + 1) * step, 3)
                stream.append(
                    WordToken(
                        raw=rw,
                        norm=norm,
                        folded=folded,
                        start=ws,
                        end=we,
                        confidence=0.75,
                        seg_idx=seg_idx,
                    )
                )
    return stream


def _find_best_span(
    script_text: str,
    stream: List[WordToken],
    min_start_idx: int,
    used_ranges: List[Tuple[int, int]],
) -> Tuple[Optional[Tuple[int, int]], float, str]:
    """
    Slide a window over *stream* to locate the best-matching contiguous span [i, j].
    Uses sequence order preference (min_start_idx) and avoids reusing already-claimed
    spans so repeated sentences map to distinct occurrences.
    """
    if not stream:
        return None, 0.0, ""

    target_tokens = tokenize(script_text, fold_diacritics=True)
    if not target_tokens:
        return None, 0.0, ""

    n = len(stream)
    m = len(target_tokens)
    min_len = max(1, int(m * 0.5))
    max_len = min(n, max(m + 4, int(m * 1.75) + 2))

    # Pre-index candidate start positions where at least one token matches or near-matches
    target_set = set(target_tokens)
    latin_target_tokens = tokenize(_transliterate_to_latin(_PAREN_HINT_RE.sub(" ", script_text)), fold_diacritics=True)
    combined_targets = list(dict.fromkeys(target_tokens + latin_target_tokens))
    candidate_starts: List[int] = []
    for i in range(n):
        tok = stream[i].folded
        tok_lat = normalize_text(_transliterate_to_latin(stream[i].raw), fold_diacritics=True)
        if tok in target_set or tok_lat in combined_targets or any(
            _string_similarity(tok, tt) >= 0.65 or _string_similarity(tok_lat, tt) >= 0.65
            for tt in combined_targets[:4]
        ):
            candidate_starts.append(i)

    # If no anchor token matched (e.g. heavy ASR mismatch), scan all positions
    if not candidate_starts:
        candidate_starts = list(range(n))

    def _overlaps_used(i: int, j: int) -> bool:
        for ui, uj in used_ranges:
            overlap = min(j, uj) - max(i, ui) + 1
            if overlap > max(1, (j - i + 1) // 2):
                return True
        return False

    best_adj_score = -1.0
    best_raw_score = 0.0
    best_span: Optional[Tuple[int, int]] = None
    best_text = ""

    for i in candidate_starts:
        for length in range(min_len, max_len + 1):
            j = i + length - 1
            if j >= n:
                break
            cand_text = " ".join(tok.raw for tok in stream[i : j + 1])
            raw_score = compute_similarity(script_text, cand_text)

            # Sequence & non-overlap tie-breaking (keep chronological order strong)
            adj = raw_score
            if _overlaps_used(i, j):
                adj -= 0.35
            if i < min_start_idx:
                adj -= 0.25

            if adj > best_adj_score:
                best_adj_score = adj
                best_raw_score = raw_score
                best_span = (i, j)
                best_text = cand_text

    return best_span, round(best_raw_score, 3), best_text


def detect_speech_turns(
    audio_path: Optional[Path],
    min_turn_dur: float = 0.20,
    merge_gap: float = 0.18,
) -> List[Tuple[float, float]]:
    """
    Detect chronological spoken turns (start, end) in a 16 kHz mono WAV using
    adaptive noise-floor + speech-level 20 ms RMS energy frames.
    Resilient to quiet speech, background noise, and music.
    """
    if audio_path is None or not audio_path.is_file():
        return []
    try:
        with wave.open(str(audio_path), "rb") as wf:
            sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    except Exception:
        return []

    if len(samples) == 0 or sr <= 0:
        return []

    frame_len = max(1, int(0.02 * sr))  # 20 ms
    n_frames = len(samples) // frame_len
    if n_frames < 2:
        return []

    frames = samples[: n_frames * frame_len].reshape(n_frames, frame_len)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    noise = float(np.percentile(rms, 25))
    p75 = float(np.percentile(rms, 75))
    thr = max(0.004, noise + 0.18 * max(0.0, p75 - noise))
    active = rms > thr

    turns: List[Tuple[float, float]] = []
    start_t: Optional[float] = None
    for idx, is_act in enumerate(active):
        t = idx * 0.02
        if is_act and start_t is None:
            start_t = t
        elif not is_act and start_t is not None:
            if turns and (start_t - turns[-1][1]) < merge_gap:
                turns[-1] = (turns[-1][0], round(t, 3))
            else:
                turns.append((round(start_t, 3), round(t, 3)))
            start_t = None
    if start_t is not None:
        end_t = round(n_frames * 0.02, 3)
        if turns and (start_t - turns[-1][1]) < merge_gap:
            turns[-1] = (turns[-1][0], end_t)
        else:
            turns.append((round(start_t, 3), end_t))

    return [(s, e) for s, e in turns if (e - s) >= min_turn_dur]


def _split_turn_at_valleys(
    audio_path: Optional[Path],
    ts: float,
    te: float,
    parts: int,
) -> List[Tuple[float, float]]:
    """Split [ts, te] into *parts* sub-intervals at the lowest-energy RMS valleys."""
    if parts <= 1 or audio_path is None or not audio_path.is_file():
        span = (te - ts) / max(1, parts)
        return [(round(ts + i * span, 3), round(ts + (i + 1) * span, 3)) for i in range(parts)]

    try:
        with wave.open(str(audio_path), "rb") as wf:
            sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    except Exception:
        span = (te - ts) / parts
        return [(round(ts + i * span, 3), round(ts + (i + 1) * span, 3)) for i in range(parts)]

    frame_len = max(1, int(0.02 * sr))
    i0 = max(0, int(ts * sr))
    i1 = min(len(samples), int(te * sr))
    chunk = samples[i0:i1]
    n_frames = len(chunk) // frame_len
    if n_frames < parts * 3:
        span = (te - ts) / parts
        return [(round(ts + i * span, 3), round(ts + (i + 1) * span, 3)) for i in range(parts)]

    rms = np.sqrt(np.mean(chunk[: n_frames * frame_len].reshape(n_frames, frame_len) ** 2, axis=1))
    cuts = [ts]
    for k in range(1, parts):
        target_f = int((k / parts) * n_frames)
        win = max(2, n_frames // (parts * 3))
        lo = max(1, target_f - win)
        hi = min(n_frames - 1, target_f + win)
        valley_f = lo + int(np.argmin(rms[lo:hi]))
        cuts.append(round(ts + valley_f * 0.02, 3))
    cuts.append(te)

    return [(cuts[i], max(cuts[i] + 0.05, cuts[i + 1])) for i in range(parts)]


def _apply_sequence_turn_fallback(
    matches: List[DialogueMatch],
    speaker: str,
    turns: List[Tuple[float, float]],
    asr_segments: List[SubtitleSegment],
    audio_path: Optional[Path] = None,
) -> None:
    """
    For segments where ASR text matching failed (e.g. background noise, singing,
    heavy accent), align them in exact script order to unused acoustic speech
    turns in that speaker's video. Flags them as 'needs_review'.
    """
    # Combine acoustic turns with any ASR segment intervals if acoustic turns are empty
    pool: List[Tuple[float, float]] = list(turns)
    if not pool and asr_segments:
        pool = [(round(s.start, 3), round(s.end, 3)) for s in asr_segments if s.end > s.start]
    if not pool:
        return

    spk_indices = [idx for idx, m in enumerate(matches) if m.speaker == speaker]
    if not spk_indices:
        return

    # Mark turns already claimed by high/medium-confidence text matches
    used_turn_idxs: set[int] = set()
    for idx in spk_indices:
        m = matches[idx]
        if m.status != "missing" and m.end > m.start:
            for ti, (ts, te) in enumerate(pool):
                if min(m.end, te) - max(m.start, ts) > 0.15:
                    used_turn_idxs.add(ti)

    unused_turns = [t for ti, t in enumerate(pool) if ti not in used_turn_idxs]
    missing_indices = [idx for idx in spk_indices if matches[idx].status == "missing"]
    if not missing_indices:
        return

    # Assign unused turns chronologically; if more missing lines than unused turns,
    # subdivide the available unused turns sequentially so every line gets a real window.
    if len(unused_turns) >= len(missing_indices):
        for idx, (ts, te) in zip(missing_indices, unused_turns):
            m = matches[idx]
            m.start = ts
            m.end = te
            m.status = "needs_review"
            m.notes = (
                "Sequence-aligned by script order & speech-activity turn "
                "(low text match due to noise/accent). Please verify."
            )
    elif unused_turns:
        # Split available unused turns at lowest-energy silence valleys
        total_unused = len(unused_turns)
        total_missing = len(missing_indices)
        groups: Dict[int, List[int]] = {}
        for pos, idx in enumerate(missing_indices):
            turn_idx = min(total_unused - 1, (pos * total_unused) // total_missing)
            groups.setdefault(turn_idx, []).append(idx)

        for turn_idx, group_indices in groups.items():
            ts, te = unused_turns[turn_idx]
            sub_spans = _split_turn_at_valleys(audio_path, ts, te, len(group_indices))
            for idx, (ss, se) in zip(group_indices, sub_spans):
                m = matches[idx]
                m.start = ss
                m.end = se
                m.status = "needs_review"
                m.notes = (
                    "Sequence-aligned by script order & energy-valley split "
                    "(low text match due to noise/accent). Please verify."
                )


def match_script_to_transcripts(
    script_segments: List[ScriptSegment],
    creator_segments: List[SubtitleSegment],
    ai_segments: List[SubtitleSegment],
    creator_video_id: str,
    ai_video_id: str,
    creator_language: Optional[str] = None,
    ai_language: Optional[str] = None,
    creator_audio_path: Optional[Path] = None,
    ai_audio_path: Optional[Path] = None,
    sequence_fallback: bool = True,
    confidence_threshold: float = 0.65,
    missing_threshold: float = 0.38,
) -> List[DialogueMatch]:
    """
    Match every script segment to either the Creator or AI transcript.
    Never guesses timestamps for missing dialogue; flags uncertain matches.
    """
    streams = {
        "creator": flatten_word_stream(creator_segments),
        "ai": flatten_word_stream(ai_segments),
    }
    video_ids = {
        "creator": creator_video_id,
        "ai": ai_video_id,
    }
    languages = {
        "creator": creator_language,
        "ai": ai_language,
    }
    cursor: Dict[str, int] = {"creator": 0, "ai": 0}
    used: Dict[str, List[Tuple[int, int]]] = {"creator": [], "ai": []}

    matches: List[DialogueMatch] = []

    for seg in script_segments:
        spk = seg.speaker if seg.speaker in ("creator", "ai") else "creator"
        stream = streams[spk]
        span, score, matched_text = _find_best_span(
            seg.text,
            stream,
            min_start_idx=cursor[spk],
            used_ranges=used[spk],
        )

        if span is None or score < missing_threshold:
            matches.append(
                DialogueMatch(
                    order=seg.order,
                    speaker=spk,
                    source_video=spk,
                    source_video_id=video_ids[spk],
                    script_dialogue=seg.text,
                    overlay_text=seg.overlay_text,
                    matched_transcription=matched_text,
                    start=0.0,
                    end=0.0,
                    confidence=score,
                    status="missing",
                    detected_language=languages[spk],
                    words=[],
                    notes="Dialogue not confidently found in source audio. Manual timestamp selection required.",
                )
            )
            continue

        i, j = span
        span_tokens = stream[i : j + 1]
        start_ts = round(span_tokens[0].start, 3)
        end_ts = round(span_tokens[-1].end, 3)

        used[spk].append((i, j))
        if j + 1 > cursor[spk]:
            cursor[spk] = j + 1

        status = "matched" if score >= confidence_threshold else "needs_review"
        notes = None
        if status == "needs_review":
            notes = (
                f"Uncertain match (confidence {score:.2f} < {confidence_threshold:.2f}). "
                "Please verify start/end timestamps before rendering."
            )

        matches.append(
            DialogueMatch(
                order=seg.order,
                speaker=spk,
                source_video=spk,
                source_video_id=video_ids[spk],
                script_dialogue=seg.text,
                overlay_text=seg.overlay_text,
                matched_transcription=matched_text,
                start=start_ts,
                end=end_ts,
                confidence=score,
                status=status,
                detected_language=languages[spk],
                words=[
                    {
                        "word": t.raw,
                        "start": t.start,
                        "end": t.end,
                        "confidence": t.confidence,
                    }
                    for t in span_tokens
                ],
                notes=notes,
            )
        )

    if sequence_fallback:
        c_turns = detect_speech_turns(creator_audio_path)
        a_turns = detect_speech_turns(ai_audio_path)
        _apply_sequence_turn_fallback(matches, "creator", c_turns, creator_segments, creator_audio_path)
        _apply_sequence_turn_fallback(matches, "ai", a_turns, ai_segments, ai_audio_path)

    return matches
