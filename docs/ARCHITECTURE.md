# System Architecture

## Topology
The system runs as a stateless ephemeral worker inside GitHub Actions with Git-backed persistent state:
1. **Control & Scheduling:** `.github/workflows/sync-audios.yml` runs on cron (`0,30 * * * *`) or manual `workflow_dispatch` with `concurrency` locking (`cancel-in-progress: false`).
2. **Ingestion (`src/sync_worker.py`):** Connects via `Telethon` (`StringSession`) over MTProto, reads newest messages (`min_id=latest_msg_id`) and historical messages (`reverse=True, min_id=backfill_last_id`).
3. **Metadata Parser (`src/title_parser.py`):** Extracts clean Arabic lesson titles (ID3 tag -> caption -> filename -> neighbor message context), episode numbers, and sanitized S3 filenames while preserving native audio extensions.
4. **Cloud Storage (`src/archiver.py`):** Streams downloaded audio files from runner `/tmp` to `https://s3.us.archive.org/{bucket_prefix}_{YYYY}_{MM}/{filename}` with retry/backoff on `429`/`5xx`, then deletes local temp files immediately.
5. **Catalog & State Persistence (`state/`, `catalog/`):** Saves cursor positions (`latest_msg_id`, `backfill_last_id`, `backfill_done`) and indexed Archive.org URLs back to the private repository using `[skip ci]`.
