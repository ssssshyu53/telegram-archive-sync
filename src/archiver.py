"""Archive.org S3-compatible uploader with monthly item sharding and backoff."""

from __future__ import annotations

import os
import time
import urllib.parse
from datetime import datetime
from typing import Dict, Optional, Set

import requests


MIME_BY_EXT = {
    "mp3": "audio/mpeg",
    "m4a": "audio/mp4",
    "aac": "audio/aac",
    "ogg": "audio/ogg",
    "opus": "audio/opus",
    "wav": "audio/wav",
    "flac": "audio/flac",
}


class ArchiveOrgUploader:
    """Uploads audio files directly to Archive.org S3 API via streaming PUT."""

    def __init__(self, access_key: Optional[str] = None, secret_key: Optional[str] = None) -> None:
        self.access_key = (access_key or os.environ.get("ARCHIVE_ACCESS_KEY", "")).strip()
        self.secret_key = (secret_key or os.environ.get("ARCHIVE_SECRET_KEY", "")).strip()
        self._item_files_cache: Dict[str, Set[str]] = {}
        if not self.access_key or not self.secret_key:
            raise RuntimeError("Missing ARCHIVE_ACCESS_KEY or ARCHIVE_SECRET_KEY")

    @staticmethod
    def monthly_bucket_id(bucket_prefix: str, msg_date: Optional[datetime]) -> str:
        """Shard items cleanly by YYYY_MM so no Archive.org item gets bloated."""
        clean_prefix = "".join(c if (c.isalnum() or c in "_-") else "_" for c in bucket_prefix.lower()).strip("_-")
        if msg_date is not None:
            return f"{clean_prefix}_{msg_date.strftime('%Y_%m')}"[:80]
        return f"{clean_prefix}_general"[:80]

    def list_existing_files(self, item_id: str) -> Set[str]:
        """Fetch existing file names in an Archive.org item to prevent duplicates."""
        if item_id in self._item_files_cache:
            return self._item_files_cache[item_id]
        names: Set[str] = set()
        try:
            resp = requests.get(f"https://archive.org/metadata/{item_id}/files", timeout=20)
            if resp.status_code == 200:
                data = resp.json()
                for entry in data.get("result", []) or []:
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
        meta: Optional[dict] = None,
        max_retries: int = 4,
    ) -> dict:
        """Stream-upload a local file to https://s3.us.archive.org/{item_id}/{remote_filename}."""
        if not os.path.exists(local_path) or os.path.getsize(local_path) == 0:
            return {"success": False, "url": "", "error": "Local file missing or empty"}

        meta = meta or {}
        ext = os.path.splitext(remote_filename)[1].lstrip(".").lower()
        mime_type = MIME_BY_EXT.get(ext, "application/octet-stream")

        encoded_name = urllib.parse.quote(remote_filename, safe="")
        s3_url = f"https://s3.us.archive.org/{item_id}/{encoded_name}"
        download_url = f"https://archive.org/download/{item_id}/{encoded_name}"

        # Skip upload if this exact message file already exists in the item metadata
        existing = self.list_existing_files(item_id)
        if remote_filename in existing:
            return {"success": True, "url": download_url, "skipped_existing": True, "error": None}

        headers = {
            "Authorization": f"LOW {self.access_key}:{self.secret_key}",
            "x-amz-auto-make-bucket": "1",
            "x-archive-meta-collection": "opensource_audio",
            "x-archive-meta-mediatype": "audio",
            "x-archive-meta-creator": f"uri({urllib.parse.quote(meta.get('creator', 'Islamic Audio Archive'))})",
            "x-archive-meta-title": f"uri({urllib.parse.quote(meta.get('item_title', item_id))})",
            "x-archive-meta-subject": f"uri({urllib.parse.quote(meta.get('subject', 'دروس علمية; صوتيات'))})",
            "x-archive-meta-description": f"uri({urllib.parse.quote(meta.get('description', ''))})",
            "x-archive-queue-derive": "0",
            "Content-Type": mime_type,
        }
        file_size = os.path.getsize(local_path)
        headers["Content-Length"] = str(file_size)

        last_err = ""
        for attempt in range(1, max_retries + 1):
            try:
                with open(local_path, "rb") as fh:
                    resp = requests.put(s3_url, data=fh, headers=headers, timeout=900)
                if resp.status_code in (200, 201):
                    existing.add(remote_filename)
                    return {"success": True, "url": download_url, "skipped_existing": False, "error": None}
                last_err = f"HTTP {resp.status_code}: {resp.text[:240]}"
                if resp.status_code in (429, 500, 502, 503, 504):
                    time.sleep(min(60, 10 * attempt))
                    continue
                break
            except Exception as exc:
                last_err = str(exc)
                time.sleep(min(60, 10 * attempt))

        return {"success": False, "url": "", "skipped_existing": False, "error": last_err}
