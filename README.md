# Telegram-to-Archive.org Unified Series Cloud Archiver

Zero-local-bandwidth automated archiving system using **Telethon (MTProto)** and **Archive.org S3 + Metadata Write API** for `@alsherbeni` and `@alrabani`.

```mermaid
flowchart LR
    TG["Telegram Channels<br/>(@alsherbeni / @alrabani)"] -->|MTProto Video + Audio + Books| RUNNER["Cloud Runner / 24x7 Daemon<br/>(src.daemon_worker or src.sync_worker)"]
    RUNNER -->|Grouped by Series| IA["Archive.org Unified Series Item<br/>(videos/ + audios/ + books/)"]
    RUNNER -->|UTF-8 JSON Patch| META["Archive.org Metadata API<br/>(Clean Arabic Index)"]
    RUNNER -->|Commit cursors & tree| REPO["GitHub Repo<br/>(state/ & catalog/*_series.json)"]
```

## Key Features
- **Unified Series Grouping:** Videos (`videos/`), audios (`audios/`), and books/PDFs (`books/`) belonging to the same topic, album (`grouped_id`), reply thread (`reply_to_msg_id`), hashtag, or channel regex rule (`channels.json`) are archived inside **one unified Archive.org Series item**.
- **Clean UTF-8 Arabic Metadata:** Uses both `uri(...)` S3 headers and Archive.org Metadata Write API (`POST /metadata/{id}`) so Arabic titles, creators, subjects, and series file indexes render properly without percent-encoding glitches.
- **24/7 Cloud Operation:**
  - **Real-time 24/7 Daemon (`python -m src.daemon_worker`):** Listens continuously via Telethon `NewMessage` events + concurrent historical backfill, bundled with `Dockerfile`, `docker-compose.yml`, `deploy/telegram-archive.service`, and a built-in `/health` endpoint on `$PORT`.
  - **GitHub Actions Scheduled Worker (`python -m src.sync_worker`):** Runs every 30 minutes (`cron: "0,30 * * * *"`) and on manual `workflow_dispatch`.
- **No 20 MB Bot Limit:** Direct MTProto downloads up to **2 GB** per file.

## Environment Variables / Secrets
- `TG_API_ID`
- `TG_API_HASH`
- `TG_SESSION_STRING`
- `ARCHIVE_ACCESS_KEY`
- `ARCHIVE_SECRET_KEY`
