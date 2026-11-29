# Modules Guide

- **`channels.json`:** Declarative registry of monitored Telegram channels (`username`, `bucket_prefix`, `creator`, `subject`, `description`, `enabled`).
- **`src/title_parser.py`:**
  - `is_audio_message(msg)`: Detects audio documents, voice messages, and audio extensions.
  - `parse_audio_metadata(msg, prefix, neighbor_caption)`: Extracts title, duration, episode number, and S3-safe filename.
- **`src/archiver.py`:**
  - `ArchiveOrgUploader.monthly_bucket_id()`: Computes `{bucket_prefix}_{YYYY}_{MM}` buckets.
  - `ArchiveOrgUploader.list_existing_files()`: Queries `archive.org/metadata/{item}/files` for idempotent deduplication.
  - `ArchiveOrgUploader.upload_file()`: Performs streaming S3 PUT with exponential backoff.
- **`src/sync_worker.py`:** Orchestrates `sync_channel()` across enabled entries in `channels.json` within `MAX_AUDIOS_PER_CHANNEL` and `MAX_RUNTIME_SECONDS` limits.
- **`tools/gen_session.py`:** Interactive CLI utility to create `TG_SESSION_STRING` once.
