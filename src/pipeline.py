"""Shared series-aware Telegram -> Archive.org archiving pipeline (video + audio + books)."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Set

from telethon import TelegramClient
from telethon.errors import FloodWaitError

from .archiver import ArchiveOrgUploader
from .series_organizer import (
    MEDIA_ARABIC_LABEL,
    SeriesResolver,
    classify_message_media,
    parse_media_metadata,
)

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


def _get_reply_to_id(msg) -> Optional[int]:
    rid = getattr(msg, "reply_to_msg_id", None)
    if rid:
        return int(rid)
    reply_obj = getattr(msg, "reply_to", None)
    if reply_obj and getattr(reply_obj, "reply_to_msg_id", None):
        return int(reply_obj.reply_to_msg_id)
    return None


def _sort_media_entries(entries: List[dict]) -> List[dict]:
    return sorted(
        entries,
        key=lambda x: (
            0 if x.get("episode_number") is not None else 1,
            int(x.get("episode_number") or 0),
            int(x.get("message_id") or 0),
        ),
    )


def build_series_description(channel_cfg: dict, series_entry: dict, catalog_map: Dict[int, dict]) -> str:
    """Render an organized Arabic description listing videos, audios, and books in this series."""
    base_desc = (channel_cfg.get("description") or "").strip()
    s_title = series_entry.get("series_title", "")
    grouped: Dict[str, List[dict]] = {"video": [], "audio": [], "book": []}

    for item in catalog_map.values():
        if item.get("series_key") == series_entry.get("series_key"):
            kind = item.get("media_kind", "audio")
            grouped.setdefault(kind, []).append(item)

    lines = [
        f"السلسلة: {s_title}",
        base_desc,
        "",
    ]
    for kind, emoji in (("video", "🎥 المرئيات"), ("audio", "🎧 الصوتيات"), ("book", "📚 الكتب والمرفقات")):
        items = _sort_media_entries(grouped.get(kind, []))
        if not items:
            continue
        lines.append(f"{emoji} ({len(items)}):")
        for idx, it in enumerate(items[:40], 1):
            lines.append(f"{idx}. {it['title']} — {it['archive_url']}")
        if len(items) > 40:
            lines.append(f"... و{len(items) - 40} مادة أخرى داخل صفحة السلسلة.")
        lines.append("")

    return "\n".join(lines).strip()[:7500]


def build_series_catalog_export(series_registry: Dict[str, dict], catalog_map: Dict[int, dict]) -> List[dict]:
    """Export a structured series-grouped index for catalog/<channel>_series.json."""
    by_series: Dict[str, dict] = {}
    for sk, meta in series_registry.items():
        by_series[sk] = {
            "series_key": sk,
            "series_title": meta.get("series_title", sk),
            "archive_item": meta.get("archive_item", ""),
            "archive_details_url": f"https://archive.org/details/{meta.get('archive_item', '')}",
            "videos": [],
            "audios": [],
            "books": [],
        }

    for entry in catalog_map.values():
        sk = entry.get("series_key", "")
        if sk not in by_series:
            item_id = entry.get("archive_item", "")
            by_series[sk] = {
                "series_key": sk,
                "series_title": entry.get("series_title", sk),
                "archive_item": item_id,
                "archive_details_url": f"https://archive.org/details/{item_id}" if item_id else "",
                "videos": [],
                "audios": [],
                "books": [],
            }
        kind = entry.get("media_kind", "audio")
        bucket_key = {"video": "videos", "audio": "audios", "book": "books"}.get(kind, "audios")
        by_series[sk][bucket_key].append(entry)

    result: List[dict] = []
    for s_obj in by_series.values():
        s_obj["videos"] = _sort_media_entries(s_obj["videos"])
        s_obj["audios"] = _sort_media_entries(s_obj["audios"])
        s_obj["books"] = _sort_media_entries(s_obj["books"])
        s_obj["video_count"] = len(s_obj["videos"])
        s_obj["audio_count"] = len(s_obj["audios"])
        s_obj["book_count"] = len(s_obj["books"])
        s_obj["total_count"] = s_obj["video_count"] + s_obj["audio_count"] + s_obj["book_count"]
        if s_obj["total_count"] > 0:
            result.append(s_obj)

    return sorted(result, key=lambda s: (-s["total_count"], s["series_title"]))


class ChannelRuntimeContext:
    """In-memory state & caches for one Telegram channel across sync passes."""

    def __init__(self, channel_cfg: dict, ch_state: dict) -> None:
        self.cfg = channel_cfg
        self.username = channel_cfg["username"]
        self.ch_state = dict(ch_state or {})
        self.catalog_path = CATALOG_DIR / f"{self.username}.json"
        self.series_catalog_path = CATALOG_DIR / f"{self.username}_series.json"

        raw_catalog: List[dict] = load_json(self.catalog_path, [])
        self.catalog_map: Dict[int, dict] = {
            int(item["message_id"]): item for item in raw_catalog if "message_id" in item
        }
        self.series_registry: Dict[str, dict] = dict(self.ch_state.get("series_registry", {}) or {})
        self.msg_series_map: Dict[str, str] = dict(self.ch_state.get("msg_series_map", {}) or {})
        self.album_series_map: Dict[str, str] = dict(self.ch_state.get("album_series_map", {}) or {})
        self.album_captions: Dict[str, str] = {}
        self.parent_text_cache: Dict[int, str] = {}
        self.dirty_series_keys: Set[str] = set()
        self.resolver = SeriesResolver(channel_cfg, self.series_registry)

    def save_catalogs(self) -> None:
        sorted_catalog = sorted(self.catalog_map.values(), key=lambda x: int(x["message_id"]))
        save_json(self.catalog_path, sorted_catalog)
        series_tree = build_series_catalog_export(self.series_registry, self.catalog_map)
        save_json(self.series_catalog_path, series_tree)

    def export_state(self, latest_seen_id: int, backfill_cursor: int, backfill_done: bool, uploaded_count: int) -> dict:
        # Bound lookup maps cleanly to keep state JSON compact over years of operation
        msg_items = list(self.msg_series_map.items())[-5000:]
        alb_items = list(self.album_series_map.items())[-1500:]
        return {
            "latest_msg_id": latest_seen_id,
            "backfill_last_id": backfill_cursor,
            "backfill_done": backfill_done,
            "total_archived": len(self.catalog_map),
            "total_series": len(self.series_registry),
            "last_run_uploaded": uploaded_count,
            "series_registry": self.series_registry,
            "msg_series_map": dict(msg_items),
            "album_series_map": dict(alb_items),
        }


async def _get_neighbor_context(
    client: TelegramClient,
    entity,
    msg,
    ctx: ChannelRuntimeContext,
    fallback_text: str = "",
) -> str:
    """Resolve caption context from album siblings or replied-to parent posts."""
    grouped_id = getattr(msg, "grouped_id", None)
    if (msg.message or "").strip() and grouped_id is not None:
        ctx.album_captions.setdefault(str(grouped_id), (msg.message or "").strip())

    if grouped_id is not None and not (msg.message or "").strip():
        alb_txt = ctx.album_captions.get(str(grouped_id), "")
        if alb_txt:
            return alb_txt

    reply_id = _get_reply_to_id(msg)
    if reply_id:
        if reply_id in ctx.parent_text_cache:
            return ctx.parent_text_cache[reply_id] or fallback_text
        try:
            parent = await client.get_messages(entity, ids=reply_id)
            p_txt = (getattr(parent, "message", None) or "").strip() if parent else ""
            ctx.parent_text_cache[reply_id] = p_txt
            if p_txt:
                return p_txt
        except Exception:
            ctx.parent_text_cache[reply_id] = ""

    return fallback_text


async def process_single_message(
    client: TelegramClient,
    uploader: ArchiveOrgUploader,
    entity,
    msg,
    ctx: ChannelRuntimeContext,
    neighbor_caption: str = "",
    sync_meta_immediately: bool = False,
) -> bool:
    """Classify, group into series, download via MTProto, and upload to Archive.org."""
    if int(msg.id) in ctx.catalog_map:
        return False

    media_kind = classify_message_media(msg)
    if not media_kind:
        return False

    context_txt = await _get_neighbor_context(client, entity, msg, ctx, fallback_text=neighbor_caption)
    parsed = parse_media_metadata(msg, media_kind, neighbor_caption=context_txt)

    grouped_id = getattr(msg, "grouped_id", None)
    reply_id = _get_reply_to_id(msg)

    series_entry = ctx.resolver.resolve(
        parsed=parsed,
        msg_date=msg.date,
        grouped_id=grouped_id,
        reply_to_id=reply_id,
        album_series_map=ctx.album_series_map,
        msg_series_map=ctx.msg_series_map,
    )

    series_key = series_entry["series_key"]
    series_title = series_entry["series_title"]
    item_id = series_entry["archive_item"]
    creator = ctx.cfg.get("creator", ctx.username)

    item_meta = {
        "creator": creator,
        "item_title": f"{series_title} — {creator}".strip(" —"),
        "subject": f"{creator}; {series_title}; {MEDIA_ARABIC_LABEL[media_kind]}; دروس علمية",
        "description": build_series_description(ctx.cfg, series_entry, ctx.catalog_map),
    }

    with tempfile.NamedTemporaryFile(suffix=f".{parsed['ext']}", delete=False) as tmp:
        tmp_path = tmp.name

    try:
        size_mb = round(parsed["file_size"] / 1048576, 2)
        print(f"⬇️ [{ctx.username}] [{media_kind}] #{msg.id} -> [{series_title}] ({size_mb} MB)")
        await client.download_media(msg, file=tmp_path)
        if not os.path.exists(tmp_path) or os.path.getsize(tmp_path) < 128:
            print(f"⚠️ [{ctx.username}] Empty download for #{msg.id}, skipping.")
            return False

        up = await asyncio.to_thread(
            uploader.upload_file,
            tmp_path,
            item_id,
            parsed["s3_filename"],
            media_kind,
            item_meta,
        )
        if not up["success"]:
            print(f"❌ [{ctx.username}] Upload failed for #{msg.id}: {up['error']}")
            return False

        entry = {
            "message_id": int(msg.id),
            "media_kind": media_kind,
            "date": msg.date.isoformat() if msg.date else "",
            "title": parsed["title"],
            "episode_number": parsed["episode_number"],
            "duration": parsed["duration"],
            "file_size": os.path.getsize(tmp_path),
            "series_key": series_key,
            "series_title": series_title,
            "archive_item": item_id,
            "archive_filename": parsed["s3_filename"],
            "archive_url": up["url"],
            "archive_details_url": up["details_url"],
            "telegram_url": f"https://t.me/{ctx.username}/{msg.id}",
        }
        ctx.catalog_map[int(msg.id)] = entry
        ctx.msg_series_map[str(msg.id)] = series_key
        if grouped_id is not None:
            ctx.album_series_map[str(grouped_id)] = series_key
        ctx.dirty_series_keys.add(series_key)

        if sync_meta_immediately:
            await flush_dirty_series_metadata(uploader, ctx)

        print(f"✅ [{ctx.username}] Archived #{msg.id} ({media_kind}) -> {up['url']}")
        return True
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


async def flush_dirty_series_metadata(uploader: ArchiveOrgUploader, ctx: ChannelRuntimeContext) -> None:
    """Sync rich UTF-8 series descriptions & clean titles to Archive.org Metadata Write API."""
    if not ctx.dirty_series_keys:
        return
    creator = ctx.cfg.get("creator", ctx.username)
    for sk in list(ctx.dirty_series_keys):
        series_entry = ctx.series_registry.get(sk)
        if not series_entry:
            continue
        item_id = series_entry["archive_item"]
        series_title = series_entry["series_title"]
        meta = {
            "creator": creator,
            "item_title": f"{series_title} — {creator}".strip(" —"),
            "subject": f"{creator}; {series_title}; مرئيات; صوتيات; كتب",
            "description": build_series_description(ctx.cfg, series_entry, ctx.catalog_map),
        }
        await asyncio.to_thread(uploader.patch_item_metadata, item_id, meta)
        ctx.dirty_series_keys.discard(sk)


async def sync_channel_once(
    client: TelegramClient,
    uploader: ArchiveOrgUploader,
    channel_cfg: dict,
    ch_state: dict,
    mode: str,
    max_uploads: int,
    deadline_ts: float,
) -> dict:
    """Run one resumable sync pass (newest posts + historical backfill) for one channel."""
    ctx = ChannelRuntimeContext(channel_cfg, ch_state)
    username = ctx.username

    try:
        entity = await client.get_entity(username)
    except Exception as exc:
        print(f"❌ [{username}] Could not resolve channel/group: {exc}")
        return ch_state

    latest_seen_id = int(ctx.ch_state.get("latest_msg_id", 0) or 0)
    backfill_cursor = int(ctx.ch_state.get("backfill_last_id", 0) or 0)
    backfill_done = bool(ctx.ch_state.get("backfill_done", False))

    uploaded_count = 0

    # 1. Newest posts first (above latest_seen_id, or last 40 messages on very first run)
    if mode in ("auto", "latest") and time.monotonic() < deadline_ts:
        recent_msgs = []
        min_id = latest_seen_id if latest_seen_id > 0 else 0
        limit_val = None if min_id > 0 else 40
        async for msg in client.iter_messages(entity, limit=limit_val, min_id=min_id):
            recent_msgs.append(msg)

        if recent_msgs:
            recent_msgs.sort(key=lambda m: m.id)
            text_map = {m.id: (m.message or "").strip() for m in recent_msgs if m.message}
            for m in recent_msgs:
                if getattr(m, "grouped_id", None) and (m.message or "").strip():
                    ctx.album_captions[str(m.grouped_id)] = (m.message or "").strip()

            for msg in recent_msgs:
                if msg.id > latest_seen_id:
                    latest_seen_id = msg.id
                if time.monotonic() >= deadline_ts or uploaded_count >= max_uploads:
                    break
                nb = text_map.get(msg.id - 1, "") or text_map.get(msg.id + 1, "")
                try:
                    ok = await process_single_message(client, uploader, entity, msg, ctx, neighbor_caption=nb)
                    if ok:
                        uploaded_count += 1
                except FloodWaitError as fw:
                    print(f"⏳ Telegram FloodWait {fw.seconds}s on @{username}, saving state cleanly.")
                    break
                except Exception as exc:
                    print(f"⚠️ [{username}] Error on #{msg.id}: {exc}")

    # 2. Resumable historical backfill (message #1 upwards -> latest)
    if mode in ("auto", "backfill") and not backfill_done and uploaded_count < max_uploads and time.monotonic() < deadline_ts:
        print(f"📚 [{username}] Continuing historical backfill (videos/audios/books) after msg #{backfill_cursor}...")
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
                if getattr(msg, "grouped_id", None):
                    ctx.album_captions[str(msg.grouped_id)] = prev_text

            if classify_message_media(msg) and int(msg.id) not in ctx.catalog_map:
                try:
                    ok = await process_single_message(client, uploader, entity, msg, ctx, neighbor_caption=prev_text)
                    if ok:
                        uploaded_count += 1
                    else:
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
            backfill_done = True
            print(f"🎉 [{username}] Full historical backfill complete at #{backfill_cursor}!")

    await flush_dirty_series_metadata(uploader, ctx)
    ctx.save_catalogs()
    return ctx.export_state(latest_seen_id, backfill_cursor, backfill_done, uploaded_count)
