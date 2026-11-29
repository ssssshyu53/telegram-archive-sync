# Deployment Guide (GitHub Actions & 24/7 Cloud Container)

## 1. Required Secrets
Configure these 5 variables (in GitHub **Settings → Secrets and variables → Actions** or in a server `.env` file):
- `TG_API_ID`
- `TG_API_HASH`
- `TG_SESSION_STRING`
- `ARCHIVE_ACCESS_KEY`
- `ARCHIVE_SECRET_KEY`

## 2. Option A: 24/7 Real-Time Cloud Container (`Dockerfile` / `systemd`)
For true 24/7/365 real-time archiving without monthly minute caps, deploy the repo using Docker on any free/cloud Linux server (e.g., Oracle Cloud Always Free ARM VPS, Google Cloud `e2-micro` Always Free VPS, or Hugging Face Spaces Docker SDK):

```bash
docker compose up -d --build
```

Or via `systemd`:
1. Copy repository to `/opt/telegram-archive-sync` and fill `.env` from `.env.example`.
2. Install dependencies into `/opt/telegram-archive-sync/.venv`.
3. Enable `deploy/telegram-archive.service` (`systemctl enable --now telegram-archive`).

The daemon exposes `GET /health` on `0.0.0.0:$PORT` (default `8080` when `PORT` or `ENABLE_HEALTH_SERVER=1` is set).

## 3. Option B: GitHub Actions Scheduled Sync
- Runs automatically on GitHub's cloud servers every 30 minutes (`0,30 * * * *`) with `SYNC_MODE=auto`.
- **Quota Note:** GitHub Free gives **2,000 minutes/month** on **Private** repositories (sufficient for ongoing updates once historical backfill finishes, since quick no-op checks take ~30s), while **Public** repositories receive unlimited standard runner minutes (GitHub Secrets remain encrypted and hidden).
