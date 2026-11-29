"""
Script Parsing Engine – parses TXT, MD, DOCX, and PDF scripts into structured
Creator / AI dialogue blocks while preserving order, slots, hooks, overlays,
and multilingual text without truncation.
"""
from __future__ import annotations
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import List, Optional, Dict, Any

from backend.models.auto_editor_schemas import ParsedScript, ScriptSegment


# ── Regexes for structured Airlearn / creator-AI scripts ──────────────────────
_HEADING_TITLE_RE = re.compile(r"^\s*#\s+(.+?)\s*$")
_SLOT_HEADING_RE = re.compile(
    r"^\s*#{2,6}\s*Slot\s*(\d+)\s*(?:[·•\-:|–—]\s*(.+?))?\s*$",
    re.IGNORECASE,
)
_SLOT_INLINE_RE = re.compile(
    r"^\s*Slot\s*(\d+)\s*(?:[·•\-:|–—]\s*(.+?))?\s*$",
    re.IGNORECASE,
)
_HOOK_RE = re.compile(r"^\s*(?:Persistent\s+Hook|Hook)\s*:\s*(.*)$", re.IGNORECASE)
_CREATOR_RE = re.compile(
    r"^\s*(?:Creator\s+Speech|Creator\s+Dialogue|Creator|Host|Human)\s*:\s*(.*)$",
    re.IGNORECASE,
)
_AI_RE = re.compile(
    r"^\s*(?:AI\s+Speech|AI\s+Dialogue|AI\s+Voice|AI|Assistant|Bot)\s*:\s*(.*)$",
    re.IGNORECASE,
)
_OVERLAY_RE = re.compile(
    r"^\s*(?:Text\s+Overlay|Overlay|On-?Screen\s+Text)\s*:\s*(.*)$",
    re.IGNORECASE,
)


def extract_text_from_file(file_path: Path) -> str:
    """
    Extract UTF-8 text from .txt, .md, .markdown, .docx, or .pdf.
    Uses python-docx / pypdf when available, with a zero-dependency XML fallback
    for .docx and pdftotext fallback for .pdf.
    """
    suffix = file_path.suffix.lower()
    if suffix in {".txt", ".md", ".markdown"}:
        for enc in ("utf-8-sig", "utf-8", "utf-16", "cp1252", "latin-1"):
            try:
                return file_path.read_text(encoding=enc)
            except UnicodeDecodeError:
                continue
        return file_path.read_text(encoding="utf-8", errors="replace")

    if suffix == ".docx":
        try:
            import docx  # type: ignore

            doc = docx.Document(str(file_path))
            parts = [p.text for p in doc.paragraphs]
            for table in doc.tables:
                for row in table.rows:
                    row_text = " ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                    if row_text:
                        parts.append(row_text)
            return "\n".join(parts)
        except ImportError:
            return _extract_docx_xml_fallback(file_path)

    if suffix == ".pdf":
        try:
            from pypdf import PdfReader  # type: ignore

            reader = PdfReader(str(file_path))
            pages = [page.extract_text() or "" for page in reader.pages]
            return "\n".join(pages)
        except ImportError:
            try:
                import fitz  # type: ignore

                doc = fitz.open(str(file_path))
                return "\n".join(page.get_text("text") for page in doc)
            except ImportError:
                import subprocess

                res = subprocess.run(
                    ["pdftotext", str(file_path), "-"],
                    capture_output=True,
                    text=True,
                )
                if res.returncode == 0:
                    return res.stdout
                raise RuntimeError(
                    "PDF parsing requires 'pypdf' (pip install pypdf) or 'pdftotext'."
                )

    raise ValueError(f"Unsupported script file extension: {suffix}")


def _extract_docx_xml_fallback(file_path: Path) -> str:
    """Zero-dependency DOCX text extractor reading word/document.xml."""
    with zipfile.ZipFile(file_path, "r") as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    paragraphs: List[str] = []
    for p in root.findall(".//w:p", ns):
        texts = [t.text for t in p.findall(".//w:t", ns) if t.text]
        paragraphs.append("".join(texts))
    return "\n".join(paragraphs)


def parse_script_text(raw_text: str) -> ParsedScript:
    """
    Parse structured script text into a ParsedScript model.
    Maintains exact script order and preserves all multilingual text & punctuation
    without truncation.
    """
    lines = raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")

    title: Optional[str] = None
    hooks: List[str] = []
    slots: List[Dict[str, Any]] = []
    segments: List[ScriptSegment] = []

    current_slot: Optional[int] = None
    current_creator: Optional[str] = None
    current_hook: Optional[str] = None

    # Active multi-line block state: ("creator"|"ai"|"overlay"|"hook", buffer_lines)
    active_kind: Optional[str] = None
    active_lines: List[str] = []

    def _flush_active() -> None:
        nonlocal active_kind, active_lines, current_hook
        if not active_kind:
            return
        joined = "\n".join(active_lines).strip()
        active_lines = []
        kind = active_kind
        active_kind = None

        if not joined:
            return

        if kind == "hook":
            current_hook = joined
            if joined not in hooks:
                hooks.append(joined)
        elif kind in ("creator", "ai"):
            segments.append(
                ScriptSegment(
                    order=len(segments) + 1,
                    speaker=kind,
                    text=joined,
                    slot=current_slot,
                    creator_name=current_creator,
                    hook=current_hook,
                    language="auto",
                )
            )
        elif kind == "overlay":
            if segments and segments[-1].overlay_text is None:
                segments[-1].overlay_text = joined
            elif segments:
                # Append if multiple overlay lines belong to the same segment
                segments[-1].overlay_text = f"{segments[-1].overlay_text}\n{joined}"

    for line in lines:
        stripped = line.strip()

        # Heading 1 (# title)
        m_title = _HEADING_TITLE_RE.match(line)
        if m_title and not stripped.startswith("##"):
            _flush_active()
            if title is None:
                title = m_title.group(1).strip()
            continue

        # Slot heading (## Slot 1 · alex)
        m_slot = _SLOT_HEADING_RE.match(line) or _SLOT_INLINE_RE.match(line)
        if m_slot:
            _flush_active()
            current_slot = int(m_slot.group(1))
            current_creator = m_slot.group(2).strip() if m_slot.group(2) else None
            slots.append({"slot": current_slot, "creator_name": current_creator})
            continue

        # Hook
        m_hook = _HOOK_RE.match(line)
        if m_hook:
            _flush_active()
            active_kind = "hook"
            if m_hook.group(1).strip():
                active_lines.append(m_hook.group(1).strip())
            continue

        # Creator Speech
        m_creator = _CREATOR_RE.match(line)
        if m_creator:
            _flush_active()
            active_kind = "creator"
            if m_creator.group(1).strip():
                active_lines.append(m_creator.group(1).strip())
            continue

        # AI Speech
        m_ai = _AI_RE.match(line)
        if m_ai:
            _flush_active()
            active_kind = "ai"
            if m_ai.group(1).strip():
                active_lines.append(m_ai.group(1).strip())
            continue

        # Text Overlay
        m_overlay = _OVERLAY_RE.match(line)
        if m_overlay:
            _flush_active()
            active_kind = "overlay"
            if m_overlay.group(1).strip():
                active_lines.append(m_overlay.group(1).strip())
            continue

        # Other markdown subheadings reset active block
        if stripped.startswith("##"):
            _flush_active()
            continue

        # Continuation line for multi-line dialogue/overlay blocks
        if active_kind is not None:
            if stripped:
                active_lines.append(stripped)
            elif active_lines:
                # Preserve paragraph break inside a long multi-line block
                active_lines.append("")

    _flush_active()

    return ParsedScript(
        title=title,
        hooks=hooks,
        slots=slots,
        segments=segments,
        raw_text=raw_text,
    )


def parse_script_file(file_path: Path) -> ParsedScript:
    """Extract text from *file_path* and parse into a ParsedScript."""
    raw_text = extract_text_from_file(file_path)
    return parse_script_text(raw_text)
