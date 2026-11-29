# Deployment Guide (GitHub Actions)

## 1. Required GitHub Secrets
Set under **Settings → Secrets and variables → Actions**:
- `TG_API_ID`
- `TG_API_HASH`
- `TG_SESSION_STRING`
- `ARCHIVE_ACCESS_KEY`
- `ARCHIVE_SECRET_KEY`

## 2. Generating `TG_SESSION_STRING` (Zero Local Data Overhead Option)
Run in Google Colab (recommended on slow mobile networks so pip downloads happen on Google servers) or locally:
```bash
pip install telethon
python -c "from telethon.sync import TelegramClient; from telethon.sessions import StringSession; print(TelegramClient(StringSession(), int(input('API_ID: ')), input('API_HASH: ')).start().session.save())"
```
Log in with your Telegram phone number + OTP code once, copy the generated string, and paste it into the `TG_SESSION_STRING` GitHub Secret.

## 3. Quota & Scheduling Notes
- Scheduled cron: `0,30 * * * *` (~48 runs/day ≈ 1,440 runs/month, within GitHub's 2,000 free private-repo minutes/month).
- For large initial historical backfills, trigger **Run workflow** manually (`mode=auto`, `max_audios_per_channel=60`).
