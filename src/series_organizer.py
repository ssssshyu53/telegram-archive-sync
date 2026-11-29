"""Unified multi-media classifier and Arabic series grouping engine."""

from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime
from difflib import SequenceMatcher
from typing import Dict, List, Optional, Tuple

from telethon.tl.types import (
    DocumentAttributeAnimated,
    DocumentAttributeAudio,
    DocumentAttributeFilename,
    DocumentAttributeVideo,
)

AUDIO_EXTS = {"mp3", "m4a", "aac", "ogg", "opus", "wav", "flac"}
VIDEO_EXTS = {"mp4", "mkv", "webm", "mov", "avi", "m4v"}
BOOK_EXTS = {"pdf", "epub", "djvu", "docx", "doc", "rtf", "txt", "pptx", "ppt"}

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
    "video/mp4": "mp4",
    "video/x-matroska": "mkv",
    "video/webm": "webm",
    "video/quicktime": "mov",
    "video/x-msvideo": "avi",
    "application/pdf": "pdf",
    "application/epub+zip": "epub",
    "application/msword": "doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.ms-powerpoint": "ppt",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "text/plain": "txt",
}

MEDIA_FOLDER = {
    "audio": "audios",
    "video": "videos",
    "book": "books",
}

MEDIA_ARABIC_LABEL = {
    "audio": "صوتيات",
    "video": "مرئيات",
    "book": "كتب ومرفقات",
}

GENERIC_FILENAMES = re.compile(
    r"^(?:audio|voice|record|track|file|sound|video|vid|doc|document|img|media|telegram)[_\-\s]*\d*$",
    re.IGNORECASE,
)

ARABIC_TRANSLIT = {
    "ا": "a", "أ": "a", "إ": "i", "آ": "a", "ى": "a", "ء": "",
    "ب": "b", "ت": "t", "ث": "th", "ج": "j", "ح": "h", "خ": "kh",
    "د": "d", "ذ": "dh", "ر": "r", "ز": "z", "س": "s", "ش": "sh",
    "ص": "s", "ض": "d", "ط": "t", "ظ": "z", "ع": "a", "غ": "gh",
    "ف": "f", "ق": "q", "ك": "k", "ل": "l", "م": "m", "ن": "n",
    "ه": "h", "ة": "h", "و": "w", "ؤ": "w", "ي": "y", "ئ": "y",
}

ARABIC_DIGITS_MAP = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")

NOISE_TOKENS = {
    "الشيخ", "فضيلة", "الدكتور", "الاستاذ", "الأستاذ", "أبو", "ابو",
    "درس", "الدرس", "مجلس", "المجلس", "حلقة", "الحلقة", "الحلقه",
    "محاضرة", "المحاضرة", "خطبة", "الخطبة", "كلمة", "فائدة", "فوائد",
    "رقم", "جزء", "الجزء", "باب", "الباب", "حديث", "رقم", "جديد",
    "صوتي", "صوتية", "صوتيات", "مرئي", "مرئية", "مرئيات", "فيديو",
    "كتاب", "ملف", "مقروء", "نسخة", "pdf", "mp3", "mp4", "m4a",
    "تطبيقي", "عملي", "مقاصدي", "مختصر", "كامل", "كاملا", "الأول",
    "الاول", "الثاني", "الثالث", "الرابع", "الخامس", "السادس",
    "السابع", "الثامن", "التاسع", "العاشر",
}


def normalize_digits(text: str) -> str:
    """Convert Arabic-Indic digits to standard ASCII digits."""
    return (text or "").translate(ARABIC_DIGITS_MAP)


def normalize_arabic_letters(text: str) -> str:
    """Normalize Alef/Teh Marbuta/Ya variants and remove diacritics for matching."""
    t = normalize_digits(text)
    t = re.sub(r"[\u064B-\u065F\u0670\u0640]", "", t)
    t = re.sub(r"[أإآ]", "ا", t)
    t = t.replace("ى", "ي").replace("ة", "ه")
    return t


def smart_truncate(text: str, max_chars: int = 110) -> str:
    """Truncate text cleanly on word boundaries without cutting Arabic words."""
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


def transliterate_slug(text: str, max_len: int = 32) -> str:
    """Convert Arabic/Unicode text into a readable lowercase ASCII slug."""
    norm = normalize_arabic_letters(text or "").lower()
    out: List[str] = []
    for ch in norm:
        if "a" <= ch <= "z" or "0" <= ch <= "9":
            out.append(ch)
        elif ch in ARABIC_TRANSLIT:
            out.append(ARABIC_TRANSLIT[ch])
        else:
            out.append("_")
    slug = re.sub(r"_+", "_", "".join(out)).strip("_")
    return slug[:max_len].strip("_")


def make_series_item_id(username: str, series_key: str) -> str:
    """Build a deterministic, collision-free ASCII Archive.org item identifier."""
    clean_user = re.sub(r"[^a-z0-9_]", "_", username.lower()).strip("_") or "ch"
    slug = transliterate_slug(series_key, max_len=28) or "series"
    digest = hashlib.sha1(f"{clean_user}:{series_key}".encode("utf-8")).hexdigest()[:6]
    item_id = f"{clean_user}_s_{slug}_{digest}"
    return item_id[:80].strip("_-")


def extract_document_info(msg) -> Tuple[str, str]:
    """Return (raw_filename, mime_type) from a Telethon message."""
    doc = getattr(msg, "document", None)
    if not doc:
        return "", ""
    mime = (getattr(doc, "mime_type", "") or "").lower()
    raw_filename = ""
    for attr in getattr(doc, "attributes", []) or []:
        if isinstance(attr, DocumentAttributeFilename):
            fn = (getattr(attr, "file_name", None) or "").strip()
            if fn:
                raw_filename = fn
                break
    return raw_filename, mime


def classify_message_media(msg) -> Optional[str]:
    """Return 'audio', 'video', 'book', or None for non-archivable messages."""
    if getattr(msg, "audio", None) or getattr(msg, "voice", None):
        return "audio"

    doc = getattr(msg, "document", None)
    if not doc:
        return None

    attrs = getattr(doc, "attributes", []) or []
    is_animated = any(isinstance(a, DocumentAttributeAnimated) for a in attrs)
    raw_filename, mime = extract_document_info(msg)
    ext = os.path.splitext(raw_filename)[1].lstrip(".").lower() if raw_filename else ""

    if ext in AUDIO_EXTS or mime.startswith("audio/"):
        return "audio"
    if any(isinstance(a, DocumentAttributeAudio) for a in attrs):
        return "audio"

    if is_animated:
        # Ignore silent looping Telegram reaction GIFs
        return None

    if getattr(msg, "video", None) or getattr(msg, "video_note", None):
        return "video"
    if ext in VIDEO_EXTS or mime.startswith("video/"):
        return "video"
    if any(isinstance(a, DocumentAttributeVideo) for a in attrs):
        return "video"

    if ext in BOOK_EXTS or mime in MIME_EXT_MAP:
        return "book"

    return None


def detect_extension(msg, media_kind: str, raw_filename: str, mime: str) -> str:
    """Resolve true file extension based on filename, MIME type, or media kind."""
    if raw_filename:
        ext = os.path.splitext(raw_filename)[1].lstrip(".").lower()
        if ext in (AUDIO_EXTS | VIDEO_EXTS | BOOK_EXTS):
            return ext
    if mime in MIME_EXT_MAP:
        return MIME_EXT_MAP[mime]
    if getattr(msg, "voice", None):
        return "ogg"
    return {"audio": "mp3", "video": "mp4", "book": "pdf"}.get(media_kind, "bin")


def extract_episode_number(text: str) -> Optional[int]:
    """Extract episode/lesson/hadith number if present in Arabic or numeric patterns."""
    norm = normalize_digits(text or "")
    if not norm:
        return None
    patterns = [
        r"(?:المجلس|الدرس|الحلقة|الحلقه|الجزء|رقم|الباب|حديث|محاضرة|فصل)\s*(?:رقم)?\s*[:\-ـ\s]*[\(\[]?(\d{1,5})[\)\]]?",
        r"\[\s*(\d{1,5})\s*\]",
        r"\(\(\s*(\d{1,5})\s*\)\)",
        r"(?:^|\s)(\d{1,4})(?:\s|$)",
    ]
    for pat in patterns:
        m = re.search(pat, norm)
        if m:
            try:
                val = int(m.group(1))
                # Avoid treating calendar years (e.g., 2026 or 1447) as episode numbers
                if 1 <= val <= 999 or (val > 1000 and val not in range(1400, 1500) and val not in range(1990, 2100)):
                    return val
            except ValueError:
                pass
    return None


def parse_media_metadata(msg, media_kind: str, neighbor_caption: str = "") -> dict:
    """Extract clean Arabic title, hashtags, episode number, and file metadata."""
    duration = 0
    tag_title = ""
    raw_filename, mime = extract_document_info(msg)
    doc = getattr(msg, "document", None)

    for attr in getattr(doc, "attributes", []) or []:
        if isinstance(attr, DocumentAttributeAudio):
            duration = int(getattr(attr, "duration", 0) or 0)
            t = (getattr(attr, "title", None) or "").strip()
            if t and not GENERIC_FILENAMES.match(t):
                tag_title = t
        elif isinstance(attr, DocumentAttributeVideo):
            duration = int(getattr(attr, "duration", 0) or 0)

    caption = (getattr(msg, "message", None) or "").strip()
    combined_caption = caption or neighbor_caption or ""
    hashtags = re.findall(r"#([\w\u0600-\u06FF_]+)", combined_caption)

    caption_clean = re.sub(r"#[\w\u0600-\u06FF_]+", "", caption).strip()
    caption_first_line = next((ln.strip() for ln in caption_clean.splitlines() if ln.strip()), "")

    file_stem = os.path.splitext(raw_filename)[0].strip() if raw_filename else ""
    if file_stem and GENERIC_FILENAMES.match(file_stem):
        file_stem = ""

    if caption_first_line:
        title = smart_truncate(caption_first_line, 110)
    elif tag_title:
        title = smart_truncate(tag_title, 110)
    elif file_stem:
        title = smart_truncate(file_stem.replace("_", " "), 110)
    elif neighbor_caption:
        nb_clean = re.sub(r"#[\w\u0600-\u06FF_]+", "", neighbor_caption).strip()
        first_nb = next((ln.strip() for ln in nb_clean.splitlines() if ln.strip()), "")
        title = smart_truncate(first_nb, 110) if first_nb else f"مادة #{msg.id}"
    else:
        dt = msg.date.strftime("%Y-%m-%d") if isinstance(msg.date, datetime) else ""
        prefix_word = {"audio": "درس صوتي", "video": "مقطع مرئي", "book": "كتاب/ملف"}[media_kind]
        title = f"{prefix_word} #{msg.id}" + (f" ({dt})" if dt else "")

    ext = detect_extension(msg, media_kind, raw_filename, mime)
    episode_num = extract_episode_number(f"{title} {caption} {file_stem}")

    ep_prefix = f"{episode_num:03d}_" if episode_num is not None else ""
    safe_slug = clean_s3_filename(title, max_len=65)
    folder = MEDIA_FOLDER[media_kind]
    if safe_slug:
        base_name = f"{ep_prefix}{safe_slug}__{msg.id}.{ext}"
    else:
        base_name = f"{ep_prefix}item_{msg.id}.{ext}"

    if len(base_name.encode("utf-8")) > 155:
        base_name = f"{ep_prefix}item_{msg.id}.{ext}"

    return {
        "media_kind": media_kind,
        "title": title,
        "caption": combined_caption,
        "hashtags": hashtags,
        "duration": duration,
        "episode_number": episode_num,
        "ext": ext,
        "s3_filename": f"{folder}/{base_name}",
        "raw_filename": raw_filename,
        "file_size": int(getattr(doc, "size", 0) or 0) if doc else 0,
    }


def _topic_tokens(text: str) -> List[str]:
    """Extract normalized meaningful topic tokens for series grouping."""
    norm = normalize_arabic_letters(text)
    norm = re.sub(r"#[\w\u0600-\u06FF_]+", " ", norm)
    norm = re.sub(r"https?://\S+", " ", norm)
    norm = re.sub(r"[^\w\u0600-\u06FF\s]", " ", norm)
    tokens: List[str] = []
    for tok in norm.split():
        if tok.isdigit() or len(tok) < 2:
            continue
        if tok in NOISE_TOKENS:
            continue
        tokens.append(tok)
    return tokens


def _extract_explicit_series(text: str, hashtags: List[str]) -> Optional[str]:
    """Detect explicit Arabic series markers or descriptive hashtags."""
    clean = re.sub(r"https?://\S+", "", text or "").strip()
    patterns = [
        r"(?:سلسلة|دورة|برنامج)\s*[:\-ـ]?\s*([^\n#،؛|]{3,65})",
        r"(?:شرح\s+كتاب|شرح\s+متن|شرح\s+صحيح|تفسير\s+سورة)\s+([^\n#،؛|]{2,55})",
    ]
    for pat in patterns:
        m = re.search(pat, clean)
        if m:
            candidate = smart_truncate(m.group(0).strip(" :-–—"), 65)
            # Strip trailing episode markers from explicit series phrase
            candidate = re.sub(r"\s+(?:الدرس|المجلس|الحلقة|رقم)\s*\d+.*$", "", normalize_digits(candidate)).strip()
            if len(_topic_tokens(candidate)) >= 1:
                return candidate

    priority_prefixes = ("سلسلة_", "شرح_", "تفسير_", "كتاب_", "مجالس_", "دورة_")
    for tag in hashtags:
        if tag.startswith(priority_prefixes) and len(tag) >= 5:
            return tag.replace("_", " ").strip()

    for tag in hashtags:
        # Use standalone descriptive hashtag if meaningful and >= 4 chars
        cleaned_tag = tag.replace("_", " ").strip()
        if len(_topic_tokens(cleaned_tag)) >= 2:
            return cleaned_tag

    return None


class SeriesResolver:
    """Resolves Telegram posts (video/audio/book) into unified Archive.org series."""

    def __init__(self, channel_cfg: dict, series_registry: Dict[str, dict]) -> None:
        self.channel_cfg = channel_cfg
        self.username = channel_cfg["username"]
        self.series_registry = series_registry  # keyed by series_key -> metadata dict
        self.rules = channel_cfg.get("series_rules", []) or []

    def _register_or_get(self, series_title: str, forced_key: Optional[str] = None) -> dict:
        key = forced_key or normalize_arabic_letters(series_title).strip().lower()
        key = re.sub(r"\s+", " ", key)
        if key in self.series_registry:
            return self.series_registry[key]

        item_id = make_series_item_id(self.username, key)
        entry = {
            "series_key": key,
            "series_title": smart_truncate(series_title, 85),
            "archive_item": item_id,
            "tokens": _topic_tokens(series_title),
            "mediatype": "",
            "collection": "",
            "items_by_kind": {"video": [], "audio": [], "book": []},
        }
        self.series_registry[key] = entry
        return entry

    def resolve(
        self,
        parsed: dict,
        msg_date: Optional[datetime],
        grouped_id: Optional[int] = None,
        reply_to_id: Optional[int] = None,
        album_series_map: Optional[Dict[str, str]] = None,
        msg_series_map: Optional[Dict[str, str]] = None,
    ) -> dict:
        """Assign or create the unified series entry for a parsed Telegram media item."""
        album_series_map = album_series_map or {}
        msg_series_map = msg_series_map or {}

        # 1. Inherit from same Telegram media album (grouped_id)
        if grouped_id is not None:
            gk = str(grouped_id)
            if gk in album_series_map and album_series_map[gk] in self.series_registry:
                return self.series_registry[album_series_map[gk]]

        # 2. Inherit from replied-to message chain (e.g., PDF/audio/video posted in same thread)
        if reply_to_id is not None:
            rk = str(reply_to_id)
            if rk in msg_series_map and msg_series_map[rk] in self.series_registry:
                return self.series_registry[msg_series_map[rk]]

        combined_text = f"{parsed.get('title', '')}\n{parsed.get('caption', '')}\n{parsed.get('raw_filename', '')}"

        # 3. Check explicit channel regex series_rules in channels.json
        norm_combined = normalize_arabic_letters(combined_text)
        for rule in self.rules:
            pat = rule.get("pattern", "")
            s_title = rule.get("title", "")
            if pat and s_title and re.search(normalize_arabic_letters(pat), norm_combined, re.IGNORECASE):
                return self._register_or_get(s_title)

        # 4. Detect explicit Arabic series header or descriptive hashtag
        explicit = _extract_explicit_series(combined_text, parsed.get("hashtags", []))
        if explicit:
            # Check if explicit phrase closely matches an existing series first
            matched = self._find_best_existing_match(_topic_tokens(explicit), explicit)
            if matched:
                return matched
            return self._register_or_get(explicit)

        # 5. Match normalized topic tokens against existing series in registry
        tokens = _topic_tokens(parsed.get("title", "") or parsed.get("caption", ""))
        matched = self._find_best_existing_match(tokens, parsed.get("title", ""))
        if matched:
            return matched

        # 6. Create a new named topic series if >= 2 meaningful topic words exist
        if len(tokens) >= 2:
            # Build clean series title by stripping trailing episode/number from item title
            cand_title = normalize_digits(parsed.get("title", ""))
            cand_title = re.sub(
                r"\s*[-–—:]?\s*(?:المجلس|الدرس|الحلقة|الحلقه|حديث|رقم|ج)\s*\d+.*$",
                "",
                cand_title,
            )
            cand_title = re.sub(r"\s+\d+(?:\s*[-–—]\s*\d+)?$", "", cand_title).strip(" -–—:،")
            if len(_topic_tokens(cand_title)) >= 2:
                return self._register_or_get(cand_title)

        # 7. Fallback: monthly miscellaneous bucket for ungrouped single items
        ym = msg_date.strftime("%Y-%m") if msg_date else "general"
        misc_title = f"متفرقات وفوائد ({ym})"
        return self._register_or_get(misc_title, forced_key=f"__misc_{ym}")

    def _find_best_existing_match(self, tokens: List[str], raw_title: str) -> Optional[dict]:
        if not tokens or not self.series_registry:
            return None
        tok_set = set(tokens)
        best_entry = None
        best_score = 0.0
        norm_raw = " ".join(tokens)

        for key, entry in self.series_registry.items():
            if key.startswith("__misc_"):
                continue
            e_tokens = entry.get("tokens") or _topic_tokens(entry.get("series_title", ""))
            if not e_tokens:
                continue
            e_set = set(e_tokens)
            inter = tok_set & e_set
            if len(inter) < 2 and not (len(e_set) == 1 and e_set <= tok_set and len(e_tokens[0]) >= 5):
                continue
            union_len = len(tok_set | e_set)
            jaccard = len(inter) / union_len if union_len else 0.0
            seq_ratio = SequenceMatcher(None, norm_raw, " ".join(e_tokens)).ratio()
            score = max(jaccard, seq_ratio)
            # Strong boost when series tokens are an exact subset of post tokens
            if e_set <= tok_set and len(e_set) >= 2:
                score = max(score, 0.85)
            if score >= 0.68 and score > best_score:
                best_score = score
                best_entry = entry

        return best_entry
