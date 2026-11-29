"""Smart Arabic title, episode number, and filename extraction for Telegram audios."""

from __future__ import annotations

import os
import re
from datetime import datetime
from typing import Optional

from telethon.tl.types import DocumentAttributeAudio, DocumentAttributeFilename


MIME_EXT_MAP = {
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/mp4": "m4a",
    "audio/x-m4a": "m4a",
    "audio/aac": "aac",
    "audio/ogg": "ogg",
    "audio/opus": "opus",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/flac": "flac",
}

GENERIC_FILENAMES = re.compile(r"^(?:audio|voice|record|track|file|sound)?[_\-\s]*\d*$", re.IGNORECASE)


def smart_truncate(text: str, max_chars: int = 100) -> str:
    """Truncate text cleanly on word boundaries without cutting Arabic words mid-way."""
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if len(clean) <= max_chars:
        return clean
    window = clean[:max_chars]
    last_space = window.rfind(" ")
    if last_space > 25:
        window = window[:last_space]
    return window.rstrip(" -–—،,:;/") + "…"


def clean_s3_filename(name: str, max_len: int = 75) -> str:
    """Sanitize a filename fragment for safe Archive.org S3 object keys."""
    safe = re.sub(r"[^\w\.\-\(\)]+", "_", name or "", flags=re.UNICODE)
    safe = re.sub(r"_+", "_", safe).strip("._-")
    if len(safe) > max_len:
        safe = safe[:max_len].rstrip("._-")
    return safe


def detect_audio_extension(msg, raw_filename: str) -> str:
    """Resolve the true audio extension from filename or MIME type."""
    if raw_filename:
        ext = os.path.splitext(raw_filename)[1].lstrip(".").lower()
        if ext in {"mp3", "m4a", "aac", "ogg", "opus", "wav", "flac"}:
            return ext
    doc = getattr(msg, "document", None)
    mime = (getattr(doc, "mime_type", "") or "").lower()
    if mime in MIME_EXT_MAP:
        return MIME_EXT_MAP[mime]
    if getattr(msg, "voice", None):
        return "ogg"
    return "mp3"


def extract_episode_number(text: str) -> Optional[int]:
    """Extract lesson/episode number if present in Arabic or numeric patterns."""
    if not text:
        return None
    patterns = [
        r"(?:المجلس|الدرس|الحلقة|الحلقه|الجزء|رقم|الباب)\s*(?:رقم)?\s*[:\-ـ\s]*[\(\[]?(\d{1,5})[\)\]]?",
        r"\[\s*(\d{1,5})\s*\]",
        r"\(\(\s*(\d{1,5})\s*\)\)",
        r"(?:^|\s)(\d{1,4})\s*$",
    ]
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            try:
                return int(m.group(1))
            except ValueError:
                pass
    return None


def is_audio_message(msg) -> bool:
    """Return True if a Telethon Message carries an audio file or voice note."""
    if getattr(msg, "audio", None) or getattr(msg, "voice", None):
        return True
    doc = getattr(msg, "document", None)
    if not doc:
        return False
    mime = (getattr(doc, "mime_type", "") or "").lower()
    if mime.startswith("audio/"):
        return True
    for attr in getattr(doc, "attributes", []) or []:
        if isinstance(attr, DocumentAttributeAudio):
            return True
        if isinstance(attr, DocumentAttributeFilename):
            ext = os.path.splitext(attr.file_name or "")[1].lower()
            if ext in {".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".flac"}:
                return True
    return False


def parse_audio_metadata(msg, channel_prefix: str, neighbor_caption: str = "") -> dict:
    """Extract title, duration, file extension, episode number, and S3 filename."""
    duration = 0
    tag_title = ""
    raw_filename = ""

    doc = getattr(msg, "document", None)
    for attr in getattr(doc, "attributes", []) or []:
        if isinstance(attr, DocumentAttributeAudio):
            duration = int(getattr(attr, "duration", 0) or 0)
            t = (getattr(attr, "title", None) or "").strip()
            if t and not GENERIC_FILENAMES.match(t):
                tag_title = t
        elif isinstance(attr, DocumentAttributeFilename):
            fn = (getattr(attr, "file_name", None) or "").strip()
            if fn:
                raw_filename = fn

    caption = (getattr(msg, "message", None) or "").strip()
    caption_clean = re.sub(r"#[\w\u0600-\u06FF_]+", "", caption).strip()
    caption_first_line = next((ln.strip() for ln in caption_clean.splitlines() if ln.strip()), "")

    file_stem = os.path.splitext(raw_filename)[0].strip() if raw_filename else ""
    if file_stem and GENERIC_FILENAMES.match(file_stem):
        file_stem = ""

    if tag_title:
        title = smart_truncate(tag_title, 100)
    elif caption_first_line:
        title = smart_truncate(caption_first_line, 100)
    elif file_stem:
        title = smart_truncate(file_stem.replace("_", " "), 100)
    elif neighbor_caption:
        first_nb = next((ln.strip() for ln in neighbor_caption.splitlines() if ln.strip()), "")
        title = smart_truncate(first_nb, 100) if first_nb else f"درس صوتي #{msg.id}"
    else:
        dt = msg.date.strftime("%Y-%m-%d") if isinstance(msg.date, datetime) else ""
        title = f"درس صوتي #{msg.id}" + (f" ({dt})" if dt else "")

    ext = detect_audio_extension(msg, raw_filename)
    episode_num = extract_episode_number(f"{title} {caption}")

    safe_slug = clean_s3_filename(title)
    if safe_slug:
        s3_filename = f"{channel_prefix}_{msg.id}_{safe_slug}.{ext}"
    else:
        s3_filename = f"{channel_prefix}_{msg.id}.{ext}"

    if len(s3_filename.encode("utf-8")) > 160:
        s3_filename = f"{channel_prefix}_{msg.id}.{ext}"

    return {
        "title": title,
        "caption": caption,
        "duration": duration,
        "episode_number": episode_num,
        "ext": ext,
        "s3_filename": s3_filename,
        "raw_filename": raw_filename,
        "file_size": int(getattr(doc, "size", 0) or 0) if doc else 0,
    }
