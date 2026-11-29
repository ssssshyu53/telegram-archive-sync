# Developer Handover

## Adding a New Channel
Append an entry to `channels.json` and commit/push:
```json
{
  "username": "example_channel",
  "bucket_prefix": "example_audios",
  "creator": "اسم الشيخ",
  "subject": "دروس علمية; صوتيات",
  "description": "وصف الأرشيف",
  "enabled": true
}
```

## Troubleshooting
- **Missing `TG_SESSION_STRING`:** Workflow exits cleanly with a warning until the secret is added.
- **FloodWaitError from Telegram:** Caught gracefully; progress saved in `state/sync_state.json` and resumes on next scheduled run.
- **Archive.org `403`/`503`:** Check `ARCHIVE_ACCESS_KEY` / `ARCHIVE_SECRET_KEY` validity at `archive.org/account/s3.php`; transient `503 SlowDown` retries automatically up to 4 attempts.
