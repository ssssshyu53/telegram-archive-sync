# Telegram-to-Archive.org Cloud Audio Archiver

Zero-local-bandwidth automated archiving system running 100% on **GitHub Actions** using **Telethon (MTProto)** and **Archive.org S3 API** for `@alsherbeni` and `@alrabani`.

```mermaid
flowchart LR
    TG["Telegram Channels<br/>(@alsherbeni / @alrabani)"] -->|MTProto up to 2GB| GH["GitHub Actions Runner<br/>(Every 30 min / Manual)"]
    GH -->|Streaming PUT S3 API| IA["Archive.org Buckets<br/>(Monthly YYYY_MM Shards)"]
    GH -->|Commit JSON cursors| REPO["Private GitHub Repo<br/>(state/ & catalog/)"]
```

## Key Features
- **Zero User Internet Usage:** Runs completely inside GitHub Actions runners (`ubuntu-latest`); only one initial `TG_SESSION_STRING` generation is needed.
- **No 20 MB Bot Limit:** Uses Telegram MTProto directly via Telethon (`StringSession`), supporting large audio lessons up to **2 GB**.
- **No Channel Membership/Admin Required:** Works with any public channel without needing bot admin access.
- **Resumable Hybrid Sync:** Checks newest posts first on every run, while progressively backfilling full channel history (`reverse=True`) across batches without timing out.
- **Clean Archive.org Sharding:** Automatically organizes audio files into monthly items (`{bucket_prefix}_{YYYY}_{MM}`) and checks item metadata + `catalog/*.json` to prevent duplicate uploads.

## Quick Setup
1. Verify repository secrets in **Settings → Secrets and variables → Actions**:
   - `TG_API_ID`
   - `TG_API_HASH`
   - `TG_SESSION_STRING`
   - `ARCHIVE_ACCESS_KEY`
   - `ARCHIVE_SECRET_KEY`
2. Configure target channels in `channels.json`.
3. Trigger **Actions → Sync Telegram Audios to Archive.org → Run workflow**, or let the 30-minute schedule run automatically.

## Security Policy
All credentials are injected exclusively via GitHub Actions Secrets (`${{ secrets.* }}`) or local `.env` (gitignored). Never commit `.env` or `.session` files.
