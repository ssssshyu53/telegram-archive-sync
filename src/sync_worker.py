"""Scheduled / manual batch worker for GitHub Actions & cron."""

from __future__ import annotations

import asyncio
import os
import time

from telethon import TelegramClient
from telethon.sessions import StringSession

from .archiver import ArchiveOrgUploader
from .pipeline import CHANNELS_PATH, STATE_PATH, load_json, save_json, sync_channel_once


async def run() -> None:
    api_id_raw = os.environ.get("TG_API_ID", "").strip()
    api_hash = os.environ.get("TG_API_HASH", "").strip()
    session_str = os.environ.get("TG_SESSION_STRING", "").strip()

    if not api_id_raw or not api_hash or not session_str:
        raise RuntimeError("Missing TG_API_ID, TG_API_HASH, or TG_SESSION_STRING")

    channels = load_json(CHANNELS_PATH, [])
    state = load_json(STATE_PATH, {"channels": {}})
    uploader = ArchiveOrgUploader()

    mode = os.environ.get("SYNC_MODE", "auto").strip().lower()
    if mode not in ("auto", "latest", "backfill"):
        mode = "auto"
    max_per_channel = max(1, int(os.environ.get("MAX_FILES_PER_CHANNEL", os.environ.get("MAX_AUDIOS_PER_CHANNEL", "35"))))
    max_runtime_sec = max(60, int(os.environ.get("MAX_RUNTIME_SECONDS", "1200")))
    deadline_ts = time.monotonic() + max_runtime_sec

    client = TelegramClient(StringSession(session_str), int(api_id_raw), api_hash)
    await client.connect()
    if not await client.is_user_authorized():
        raise RuntimeError("TG_SESSION_STRING is invalid or expired; regenerate via tools/gen_session.py")

    try:
        for ch_cfg in channels:
            if not ch_cfg.get("enabled", True):
                continue
            if time.monotonic() >= deadline_ts:
                break
            uname = ch_cfg["username"]
            ch_state = state.setdefault("channels", {}).get(uname, {})
            new_state = await sync_channel_once(
                client=client,
                uploader=uploader,
                channel_cfg=ch_cfg,
                ch_state=ch_state,
                mode=mode,
                max_uploads=max_per_channel,
                deadline_ts=deadline_ts,
            )
            state["channels"][uname] = new_state
            save_json(STATE_PATH, state)
    finally:
        await client.disconnect()


if __name__ == "__main__":
    asyncio.run(run())
