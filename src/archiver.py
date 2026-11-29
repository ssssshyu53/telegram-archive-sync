"""Archive.org S3-compatible uploader with UTF-8 Metadata Write API sync."""

from __future__ import annotations

import json
import os
import time
import urllib.parse
from typing import Dict, List, Optional, Set

import requests

MIME_BY_EXT = {
    "mp3": "audio/mpeg",
    "m4a": "audio/mp4",
    "aac": "audio/aac",
    "ogg": "audio/ogg",
    "opus": "audio/opus",
    "wav": "audio/wav",
    "flac": "audio/flac",
    "mp4": "video/mp4",
    "mkv": "video/x-matroska",
    "webm": "video/webm",
    "mov": "video/quicktime",
    "avi": "video/x-msvideo",
    "m4v": "video/mp4",
    "pdf": "application/pdf",
    "epub": "application/epub+zip",
    "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "ppt": "application/vnd.ms-powerpoint",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "txt": "text/plain; charset=utf-8",
}

ARCHIVE_DEFAULTS_BY_KIND = {
    "video": ("movies", "opensource_movies"),
    "audio": ("audio", "opensource_audio"),
    "book": ("texts", "opensource"),
}


class ArchiveOrgUploader:
    """Uploads audio/video/book files to Archive.org S3 and maintains clean UTF-8 metadata."""

    def __init__(self, access_key: Optional[str] = None, secret_key: Optional[str] = None) -> None:
        self.access_key = (access_key or os.environ.get("ARCHIVE_ACCESS_KEY", "")).strip()
        self.secret_key = (secret_key or os.environ.get("ARCHIVE_SECRET_KEY", "")).strip()
        self._item_files_cache: Dict[str, Set[str]] = {}
        self._item_meta_cache: Dict[str, dict] = {}
        self.new_buckets_created: int = 0
        self._bucket_window_start: float = time.monotonic()
        self.max_new_buckets_per_window = max(1, int(os.environ.get("MAX_NEW_BUCKETS_PER_RUN", "6")))
        self.upload_delay_sec = max(0.0, float(os.environ.get("ARCHIVE_UPLOAD_DELAY_SEC", "3.0")))
        if not self.access_key or not self.secret_key:
            raise RuntimeError("Missing ARCHIVE_ACCESS_KEY or ARCHIVE_SECRET_KEY")

    def list_existing_files(self, item_id: str) -> Set[str]:
        """Fetch existing file names in an Archive.org item to prevent duplicates."""
        if item_id in self._item_files_cache:
            return self._item_files_cache[item_id]
        names: Set[str] = set()
        try:
            resp = requests.get(f"https://archive.org/metadata/{item_id}", timeout=20)
            if resp.status_code == 200:
                data = resp.json()
                self._item_meta_cache[item_id] = data.get("metadata", {}) or {}
                for entry in data.get("files", []) or []:
                    fname = entry.get("name")
                    if fname:
                        names.add(fname)
        except Exception:
            pass
        self._item_files_cache[item_id] = names
        return names

    def upload_file(
        self,
        local_path: str,
        item_id: str,
        remote_filename: str,
        media_kind: str = "audio",
        meta: Optional[dict] = None,
        max_retries: int = 4,
    ) -> dict:
        """Stream-upload a local file to https://s3.us.archive.org/{item_id}/{remote_filename}."""
        if not os.path.exists(local_path) or os.path.getsize(local_path) == 0:
            return {"success": False, "url": "", "error": "Local file missing or empty"}

        meta = meta or {}
        ext = os.path.splitext(remote_filename)[1].lstrip(".").lower()
        mime_type = MIME_BY_EXT.get(ext, "application/octet-stream")

        # Keep '/' unescaped for S3 folder paths (videos/, audios/, books/)
        encoded_name = "/".join(urllib.parse.quote(seg, safe="") for seg in remote_filename.split("/"))
        s3_url = f"https://s3.us.archive.org/{item_id}/{encoded_name}"
        download_url = f"https://archive.org/download/{item_id}/{encoded_name}"

        existing = self.list_existing_files(item_id)
        if remote_filename in existing:
            return {
                "success": True,
                "url": download_url,
                "details_url": f"https://archive.org/details/{item_id}",
                "skipped_existing": True,
                "error": None,
            }

        # Reset bucket creation window every 30 min (supports both 24/7 daemon & batch runs)
        if time.monotonic() - self._bucket_window_start > 1800:
            self.new_buckets_created = 0
            self._bucket_window_start = time.monotonic()

        is_new_bucket = not bool(self._item_meta_cache.get(item_id))
        if is_new_bucket:
            if self.new_buckets_created >= self.max_new_buckets_per_window:
                return {
                    "success": False,
                    "url": "",
                    "details_url": f"https://archive.org/details/{item_id}",
                    "skipped_existing": False,
                    "rate_limited": True,
                    "error": "New bucket creation paused to avoid Archive.org SlowDown anti-spam",
                }
            if self.new_buckets_created > 0:
                time.sleep(10)
        elif self.upload_delay_sec > 0:
            time.sleep(self.upload_delay_sec)

        mediatype, collection = ARCHIVE_DEFAULTS_BY_KIND.get(media_kind, ("audio", "opensource_audio"))
        headers = {
            "Authorization": f"LOW {self.access_key}:{self.secret_key}",
            "x-amz-auto-make-bucket": "1",
            "x-archive-meta-collection": collection,
            "x-archive-meta-mediatype": mediatype,
            "x-archive-meta-creator": f"uri({urllib.parse.quote(meta.get('creator', 'Islamic Archive'))})",
            "x-archive-meta-title": f"uri({urllib.parse.quote(meta.get('item_title', item_id))})",
            "x-archive-meta-subject": f"uri({urllib.parse.quote(meta.get('subject', 'دروس علمية; سلاسل'))})",
            "x-archive-meta-description": f"uri({urllib.parse.quote(meta.get('description', ''))})",
            "x-archive-queue-derive": "0",
            "Content-Type": mime_type,
            "Content-Length": str(os.path.getsize(local_path)),
        }

        last_err = ""
        rate_limited = False
        for attempt in range(1, max_retries + 1):
            try:
                with open(local_path, "rb") as fh:
                    resp = requests.put(s3_url, data=fh, headers=headers, timeout=1200)
                if resp.status_code in (200, 201):
                    existing.add(remote_filename)
                    if is_new_bucket:
                        self.new_buckets_created += 1
                        self._item_meta_cache.setdefault(item_id, {})["title"] = meta.get("item_title", item_id)
                    return {
                        "success": True,
                        "url": download_url,
                        "details_url": f"https://archive.org/details/{item_id}",
                        "skipped_existing": False,
                        "error": None,
                    }
                last_err = f"HTTP {resp.status_code}: {resp.text[:240]}"
                if "SlowDown" in resp.text or "spam" in resp.text.lower():
                    rate_limited = True
                    if attempt >= 2:
                        break
                    time.sleep(45 * attempt)
                    continue
                if resp.status_code in (429, 500, 502, 503, 504):
                    time.sleep(min(60, 15 * attempt))
                    continue
                break
            except Exception as exc:
                last_err = str(exc)
                time.sleep(min(60, 10 * attempt))

        return {
            "success": False,
            "url": "",
            "details_url": f"https://archive.org/details/{item_id}",
            "skipped_existing": False,
            "rate_limited": rate_limited,
            "error": last_err,
        }

    def patch_item_metadata(self, item_id: str, meta: dict) -> bool:
        """Update Archive.org item metadata using UTF-8 JSON Patch (guarantees clean Arabic)."""
        existing_meta = self._item_meta_cache.get(item_id, {})
        patch_ops: List[dict] = []
        for field, key in (
            ("title", "item_title"),
            ("creator", "creator"),
            ("subject", "subject"),
            ("description", "description"),
        ):
            val = (meta.get(key) or "").strip()
            if not val:
                continue
            op = "replace" if field in existing_meta else "add"
            patch_ops.append({"op": op, "path": f"/{field}", "value": val})

        if not patch_ops:
            return True

        try:
            resp = requests.post(
                f"https://archive.org/metadata/{item_id}",
                headers={"Authorization": f"LOW {self.access_key}:{self.secret_key}"},
                data={
                    "-target": "metadata",
                    "-patch": json.dumps(patch_ops, ensure_ascii=False),
                },
                timeout=30,
            )
            if resp.status_code == 200 and resp.json().get("success"):
                for op in patch_ops:
                    existing_meta[op["path"].lstrip("/")] = op["value"]
                self._item_meta_cache[item_id] = existing_meta
                return True
        except Exception:
            pass
        return False
