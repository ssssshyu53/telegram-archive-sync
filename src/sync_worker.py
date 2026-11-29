"""Resumable Telethon -> Archive.org sync engine for GitHub Actions & VPS."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Set

from telethon import TelegramClient
from telethon.errors import FloodWaitError
from telethon.sessions import StringSession

from .archiver import ArchiveOrgUploader
from .title_parser import is_audio_message, parse_audio_metadata

ROOT_DIR = Path(__file__).resolve().parent.parent
CHANNELS_PATH = ROOT_DIR / "channels.json"
STATE_PATH = ROOT_DIR / "state" / "sync_state.json"
CATALOG_DIR = ROOT_DIR / "catalog"


def load_json(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return default


def save_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


async def process_single_message(
    client: TelegramClient,
    uploader: ArchiveOrgUploader,
    msg,
    channel_cfg: dict,
    catalog_entries: Dict[int, dict],
    neighbor_caption: str = "",
) -> bool:
    """Download one Telegram audio via MTProto and stream-upload it to Archive.org."""
    if int(msg.id) in catalog_entries:
        return False
    if not is_audio_message(msg):
        return False

    username = channel_cfg["username"]
    prefix = f"{username}_audio"
    parsed = parse_audio_metadata(msg, prefix, neighbor_caption=neighbor_caption)

    item_id = uploader.monthly_bucket_id(channel_cfg["bucket_prefix"], msg.date)
    month_label = msg.date.strftime("%Y-%m") if msg.date else ""
    item_meta = {
        "creator": channel_cfg.get("creator", username),
        "subject": channel_cfg.get("subject", "دروس علمية; صوتيات"),
        "description": channel_cfg.get("description", ""),
        "item_title": f"{channel_cfg.get('creator', username)} - أرشيف {month_label}".strip(" -"),
    }

    with tempfile.NamedTemporaryFile(suffix=f".{parsed['ext']}", delete=False) as tmp:
        tmp_path = tmp.name

    try:
        print(f"⬇️ [{username}] Downloading #{msg.id}: {parsed['title']} ({round(parsed['file_size'] / 1048576, 2)} MB)")
        await client.download_media(msg, file=tmp_path)
        if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) < 256:
            print(f"⚠️ [{username}] Empty download for #{msg.id}, skipping.")
            return False

        up = await asyncio.to_thread(
            uploader.upload_file,
            tmp_path,
            item_id,
            parsed["s3_filename"],
            item_meta,
        )
        if not up["success"]:
            print(f"❌ [{username}] Upload failed for #{msg.id}: {up['error']}")
            return False

        catalog_entries[int(msg.id)] = {
            "message_id": int(msg.id),
            "date": msg.date.isoformat() if msg.date else "",
            "title": parsed["title"],
            "episode_number": parsed["episode_number"],
            "duration": parsed["duration"],
            "file_size": os.path.getsize(tmp_path),
            "archive_item": item_id,
            "archive_filename": parsed["s3_filename"],
            "archive_url": up["url"],
            "telegram_url": f"https://t.me/{username}/{msg.id}",
        }
        print(f"✅ [{username}] Archived #{msg.id} -> {up['url']}")
        return True
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


async def sync_channel(
    client: TelegramClient,
    uploader: ArchiveOrgUploader,
    channel_cfg: dict,
    ch_state: dict,
    mode: str,
    max_uploads: int,
    deadline_ts: float,
) -> dict:
    """Sync newest posts first, then continue resumable historical backfill."""
    username = channel_cfg["username"]
    catalog_path = CATALOG_DIR / f"{username}.json"
    raw_catalog: List[dict] = load_json(catalog_path, [])
    catalog_map: Dict[int, dict] = {int(item["message_id"]): item for item in raw_catalog if "message_id" in item}

    try:
        entity = await client.get_entity(username)
    except Exception as exc:
        print(f"❌ [{username}] Could not resolve channel/group: {exc}")
        return ch_state

    latest_seen_id = int(ch_state.get("latest_msg_id", 0) or 0)
    backfill_cursor = int(ch_state.get("backfill_last_id", 0) or 0)
    backfill_done = bool(ch_state.get("backfill_done", False))

    uploaded_count = 0
    recent_msgs: List = []

    # 1. Always scan newest messages above latest_seen_id first (unless backfill-only requested)
    if mode in ("auto", "latest"):
        min_id = latest_seen_id if latest_seen_id > 0 else 0
        limit_val = None if min_id > 0 else 40
        async for msg in client.iter_messages(entity, limit=limit_val, min_id=min_id):
            recent_msgs.append(msg)
        if recent_msgs:
            # Map neighbors for context-aware fallback titles, then iterate oldest->newest
            recent_msgs.sort(key=lambda m: m.id)
            text_map = {m.id: (m.message or "").strip() for m in recent_msgs if m.message}
            for msg in recent_msgs:
                if msg.id > latest_seen_id:
                    latest_seen_id = msg.id
                if time.monotonic() >= deadline_ts or uploaded_count >= max_uploads:
                    break
                nb = text_map.get(msg.id - 1, "") or text_map.get(msg.id + 1, "")
                try:
                    ok = await process_single_message(client, uploader, msg, channel_cfg, catalog_map, neighbor_caption=nb)
                    if ok:
                        uploaded_count += 1
                except FloodWaitError as fw:
                    print(f"⏳ Telegram FloodWait {fw.seconds}s on @{username}, saving state cleanly.")
                    break
                except Exception as exc:
                    print(f"⚠️ [{username}] Error on #{msg.id}: {exc}")

    # 2. Resumable historical backfill (walks upwards from message #1 to latest_seen_id)
    if mode in ("auto", "backfill") and not backfill_done and uploaded_count < max_uploads and time.monotonic() < deadline_ts:
        print(f"📚 [{username}] Continuing historical backfill after msg #{backfill_cursor}...")
        prev_text = ""
        scanned = 0
        async for msg in client.iter_messages(entity, reverse=True, min_id=backfill_cursor):
            if time.monotonic() >= deadline_ts or uploaded_count >= max_uploads:
                break
            scanned += 1
            if latest_seen_id > 0 and msg.id > latest_seen_id:
                latest_seen_id = msg.id
            if (msg.message or "").strip():
                prev_text = (msg.message or "").strip()

            if is_audio_message(msg) and int(msg.id) not in catalog_map:
                try:
                    ok = await process_single_message(client, uploader, msg, channel_cfg, catalog_map, neighbor_caption=prev_text)
                    if ok:
                        uploaded_count += 1
                    else:
                        # Do not advance cursor past a failed download/upload so next run retries it
                        break
                except FloodWaitError as fw:
                    print(f"⏳ Telegram FloodWait {fw.seconds}s during backfill on @{username}.")
                    break
                except Exception as exc:
                    print(f"⚠️ [{username}] Backfill error on #{msg.id}: {exc}")
                    break

            backfill_cursor = msg.id
            if scanned % 200 == 0:
                print(f"   [{username}] Scanned {scanned} messages (cursor #{backfill_cursor})...")
        else:
            # Iterator exhausted without break -> reached newest message!
            backfill_done = True
            print(f"🎉 [{username}] Full historical backfill complete at #{backfill_cursor}!")

    sorted_catalog = sorted(catalog_map.values(), key=lambda x: int(x["message_id"]))
    save_json(catalog_path, sorted_catalog)

    return {
        "latest_msg_id": latest_seen_id,
        "backfill_last_id": backfill_cursor,
        "backfill_done": backfill_done,
        "total_archived": len(sorted_catalog),
        "last_run_uploaded": uploaded_count,
    }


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
    max_per_channel = max(1, int(os.environ.get("MAX_AUDIOS_PER_CHANNEL", "35")))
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
            new_state = await sync_channel(
                client,
                uploader,
                ch_cfg,
                ch_state,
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
