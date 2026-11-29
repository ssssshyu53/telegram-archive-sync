"""24/7 continuous real-time Telethon listener + historical backfill daemon."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import time
from typing import Dict

from telethon import TelegramClient, events
from telethon.errors import FloodWaitError
from telethon.sessions import StringSession

from .archiver import ArchiveOrgUploader
from .pipeline import (
    CHANNELS_PATH,
    STATE_PATH,
    ChannelRuntimeContext,
    flush_dirty_series_metadata,
    load_json,
    process_single_message,
    save_json,
)
from .series_organizer import classify_message_media


class ArchiveDaemon24x7:
    """Runs 24/7: listens for new posts in real time while finishing historical backfill."""

    def __init__(self) -> None:
        self.api_id = int(os.environ.get("TG_API_ID", "").strip())
        self.api_hash = os.environ.get("TG_API_HASH", "").strip()
        self.session_str = os.environ.get("TG_SESSION_STRING", "").strip()
        if not self.api_id or not self.api_hash or not self.session_str:
            raise RuntimeError("Missing TG_API_ID, TG_API_HASH, or TG_SESSION_STRING")

        self.channels = [c for c in load_json(CHANNELS_PATH, []) if c.get("enabled", True)]
        self.state = load_json(STATE_PATH, {"channels": {}})
        self.uploader = ArchiveOrgUploader()
        self.client = TelegramClient(StringSession(self.session_str), self.api_id, self.api_hash)

        self.contexts: Dict[str, ChannelRuntimeContext] = {}
        self.entities: Dict[str, object] = {}
        self.entity_id_to_username: Dict[int, str] = {}
        self.channel_locks: Dict[str, asyncio.Lock] = {}
        self.stop_event = asyncio.Event()
        self.started_at = time.time()

    def _persist_channel_state(self, uname: str, uploaded_delta: int = 0, latest_id: int = 0, cursor_id: int = -1, backfill_done: bool | None = None) -> None:
        ctx = self.contexts[uname]
        cur = self.state.setdefault("channels", {}).get(uname, {})
        cur_latest = max(int(cur.get("latest_msg_id", 0) or 0), latest_id)
        cur_cursor = cursor_id if cursor_id >= 0 else int(cur.get("backfill_last_id", 0) or 0)
        cur_done = bool(cur.get("backfill_done", False)) if backfill_done is None else backfill_done
        prev_up = int(cur.get("last_run_uploaded", 0) or 0)
        ctx.save_catalogs()
        self.state["channels"][uname] = ctx.export_state(
            latest_seen_id=cur_latest,
            backfill_cursor=cur_cursor,
            backfill_done=cur_done,
            uploaded_count=prev_up + uploaded_delta,
        )
        save_json(STATE_PATH, self.state)

    async def start_health_server(self) -> None:
        """Minimal HTTP /health server so PaaS containers (HF Spaces, Render, Railway) stay up 24/7."""
        port_raw = os.environ.get("PORT", "").strip()
        enabled = bool(port_raw) or os.environ.get("ENABLE_HEALTH_SERVER", "").strip() == "1"
        if not enabled:
            return
        port = int(port_raw or "8080")

        async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                await asyncio.wait_for(reader.read(1024), timeout=2.0)
                payload = {
                    "status": "running",
                    "uptime_seconds": int(time.time() - self.started_at),
                    "channels": {
                        u: {
                            "total_archived": len(c.catalog_map),
                            "total_series": len(c.series_registry),
                            "backfill_done": bool(self.state.get("channels", {}).get(u, {}).get("backfill_done", False)),
                        }
                        for u, c in self.contexts.items()
                    },
                }
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                headers = (
                    "HTTP/1.1 200 OK\r\n"
                    "Content-Type: application/json; charset=utf-8\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii")
                writer.write(headers + body)
                await writer.drain()
            except Exception:
                pass
            finally:
                writer.close()

        server = await asyncio.start_server(handle_client, "0.0.0.0", port)
        print(f"🩺 Health endpoint listening on 0.0.0.0:{port}")
        async with server:
            await self.stop_event.wait()

    async def backfill_loop(self) -> None:
        """Continuously walk historical channel messages until all channels are 100% archived."""
        while not self.stop_event.is_set():
            pending_any = False
            for ch_cfg in self.channels:
                if self.stop_event.is_set():
                    break
                uname = ch_cfg["username"]
                if uname not in self.entities:
                    continue
                ch_state = self.state.get("channels", {}).get(uname, {})
                if ch_state.get("backfill_done", False):
                    continue

                pending_any = True
                ctx = self.contexts[uname]
                entity = self.entities[uname]
                cursor = int(ch_state.get("backfill_last_id", 0) or 0)
                prev_text = ""
                print(f"📚 [{uname}] 24/7 backfill resuming from #{cursor}...")

                try:
                    async for msg in self.client.iter_messages(entity, reverse=True, min_id=cursor):
                        if self.stop_event.is_set():
                            break
                        if (msg.message or "").strip():
                            prev_text = (msg.message or "").strip()
                            if getattr(msg, "grouped_id", None):
                                ctx.album_captions[str(msg.grouped_id)] = prev_text

                        if classify_message_media(msg) and int(msg.id) not in ctx.catalog_map:
                            async with self.channel_locks[uname]:
                                ok = await process_single_message(
                                    self.client,
                                    self.uploader,
                                    entity,
                                    msg,
                                    ctx,
                                    neighbor_caption=prev_text,
                                    sync_meta_immediately=True,
                                )
                                if ok:
                                    self._persist_channel_state(uname, uploaded_delta=1, latest_id=int(msg.id), cursor_id=int(msg.id))
                                else:
                                    await asyncio.sleep(15)
                                    break
                        else:
                            cursor = int(msg.id)
                            if cursor % 250 == 0:
                                self._persist_channel_state(uname, cursor_id=cursor)

                        cursor = int(msg.id)
                    else:
                        await flush_dirty_series_metadata(self.uploader, ctx)
                        self._persist_channel_state(uname, cursor_id=cursor, backfill_done=True)
                        print(f"🎉 [{uname}] Full historical backfill finished at #{cursor}!")
                except FloodWaitError as fw:
                    wait_s = min(3600, int(fw.seconds) + 5)
                    print(f"⏳ [{uname}] Telegram FloodWait {wait_s}s; sleeping cleanly...")
                    await asyncio.sleep(wait_s)
                except Exception as exc:
                    print(f"⚠️ [{uname}] Backfill pause after error: {exc}")
                    await asyncio.sleep(30)

            # Once all historical backfills are done, wake periodically only as safety check
            await asyncio.sleep(300 if not pending_any else 10)

    async def run(self) -> None:
        await self.client.connect()
        if not await self.client.is_user_authorized():
            raise RuntimeError("TG_SESSION_STRING is invalid or expired")

        for ch_cfg in self.channels:
            uname = ch_cfg["username"]
            ch_state = self.state.setdefault("channels", {}).get(uname, {})
            self.contexts[uname] = ChannelRuntimeContext(ch_cfg, ch_state)
            self.channel_locks[uname] = asyncio.Lock()
            try:
                ent = await self.client.get_entity(uname)
                self.entities[uname] = ent
                self.entity_id_to_username[int(ent.id)] = uname
                print(f"📡 Subscribed 24/7 to @{uname} (entity id={ent.id})")
            except Exception as exc:
                print(f"❌ Could not resolve @{uname}: {exc}")

        if not self.entities:
            raise RuntimeError("No Telegram channels could be resolved.")

        @self.client.on(events.NewMessage(chats=list(self.entities.values())))
        async def on_new_post(event) -> None:
            msg = event.message
            chat = await event.get_chat()
            uname = getattr(chat, "username", None) or self.entity_id_to_username.get(int(getattr(chat, "id", 0)))
            if not uname or uname not in self.contexts:
                return
            if not classify_message_media(msg):
                return
            ctx = self.contexts[uname]
            entity = self.entities[uname]
            async with self.channel_locks[uname]:
                try:
                    ok = await process_single_message(
                        self.client,
                        self.uploader,
                        entity,
                        msg,
                        ctx,
                        sync_meta_immediately=True,
                    )
                    if ok:
                        self._persist_channel_state(uname, uploaded_delta=1, latest_id=int(msg.id))
                except FloodWaitError as fw:
                    await asyncio.sleep(min(1800, int(fw.seconds) + 5))
                except Exception as exc:
                    print(f"⚠️ [{uname}] Live event error on #{msg.id}: {exc}")

        loop = asyncio.get_running_loop()
        for sig_name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                try:
                    loop.add_signal_handler(sig, self.stop_event.set)
                except NotImplementedError:
                    pass

        async def watch_stop() -> None:
            await self.stop_event.wait()
            await self.client.disconnect()

        print("🚀 24/7 Telegram -> Archive.org Series Daemon is LIVE!")
        await asyncio.gather(
            watch_stop(),
            self.start_health_server(),
            self.backfill_loop(),
            self.client.run_until_disconnected(),
        )


if __name__ == "__main__":
    asyncio.run(ArchiveDaemon24x7().run())
