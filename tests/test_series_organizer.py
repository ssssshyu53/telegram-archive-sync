"""Unit tests for unified multi-media classification & Arabic series grouping."""

from __future__ import annotations

import json
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

# Allow running tests without requiring Telethon installed locally
if "telethon" not in sys.modules:
    tl_mod = types.ModuleType("telethon")
    tl_types = types.ModuleType("telethon.tl.types")

    class _AttrBase:
        def __init__(self, **kw):
            for k, v in kw.items():
                setattr(self, k, v)

    class DocumentAttributeAudio(_AttrBase):
        pass

    class DocumentAttributeVideo(_AttrBase):
        pass

    class DocumentAttributeFilename(_AttrBase):
        pass

    class DocumentAttributeAnimated(_AttrBase):
        pass

    tl_types.DocumentAttributeAudio = DocumentAttributeAudio
    tl_types.DocumentAttributeVideo = DocumentAttributeVideo
    tl_types.DocumentAttributeFilename = DocumentAttributeFilename
    tl_types.DocumentAttributeAnimated = DocumentAttributeAnimated
    sys.modules["telethon"] = tl_mod
    sys.modules["telethon.tl"] = types.ModuleType("telethon.tl")
    sys.modules["telethon.tl.types"] = tl_types

from telethon.tl.types import (  # noqa: E402
    DocumentAttributeAnimated,
    DocumentAttributeAudio,
    DocumentAttributeFilename,
    DocumentAttributeVideo,
)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src.series_organizer import (  # noqa: E402
    SeriesResolver,
    classify_message_media,
    parse_media_metadata,
)


class FakeDoc:
    def __init__(self, mime_type: str, size: int, attributes: list):
        self.mime_type = mime_type
        self.size = size
        self.attributes = attributes


class FakeMsg:
    def __init__(
        self,
        msg_id: int,
        message: str = "",
        audio=None,
        voice=None,
        video=None,
        video_note=None,
        document=None,
        grouped_id=None,
        reply_to_msg_id=None,
    ):
        self.id = msg_id
        self.message = message
        self.audio = audio
        self.voice = voice
        self.video = video
        self.video_note = video_note
        self.document = document
        self.grouped_id = grouped_id
        self.reply_to_msg_id = reply_to_msg_id
        self.date = datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc)


def test_classification_and_unified_series():
    channels = json.loads((Path(__file__).resolve().parent.parent / "channels.json").read_text(encoding="utf-8"))
    cfg = channels[0]  # alsherbeni
    registry = {}
    resolver = SeriesResolver(cfg, registry)
    msg_series_map = {}
    album_series_map = {}

    # 1. Video lesson in series "تفسير سورة الإسراء"
    vid = FakeMsg(
        101,
        message="تفسير سورة الإسراء - الدرس ٢ مقاصد السورة",
        video=True,
        document=FakeDoc("video/mp4", 50_000_000, [DocumentAttributeVideo(duration=1800), DocumentAttributeFilename(file_name="israa_2.mp4")]),
        grouped_id=999,
    )
    assert classify_message_media(vid) == "video"
    p_vid = parse_media_metadata(vid, "video")
    s_vid = resolver.resolve(p_vid, vid.date, grouped_id=999, album_series_map=album_series_map, msg_series_map=msg_series_map)
    msg_series_map["101"] = s_vid["series_key"]
    album_series_map["999"] = s_vid["series_key"]

    # 2. Audio lesson in SAME album without repeating full title
    aud = FakeMsg(
        102,
        message="",
        audio=True,
        document=FakeDoc("audio/mp4", 12_000_000, [DocumentAttributeAudio(duration=1800, title="الدرس 2")]),
        grouped_id=999,
    )
    assert classify_message_media(aud) == "audio"
    p_aud = parse_media_metadata(aud, "audio", neighbor_caption=vid.message)
    s_aud = resolver.resolve(p_aud, aud.date, grouped_id=999, album_series_map=album_series_map, msg_series_map=msg_series_map)
    assert s_aud["archive_item"] == s_vid["archive_item"]
    assert p_aud["s3_filename"].startswith("audios/002_")

    # 3. PDF book posted later as a reply to msg 101
    book = FakeMsg(
        150,
        message="مذكرة الدرس مفرغة PDF",
        document=FakeDoc("application/pdf", 2_000_000, [DocumentAttributeFilename(file_name="مذكرة_الإسراء.pdf")]),
        reply_to_msg_id=101,
    )
    assert classify_message_media(book) == "book"
    p_book = parse_media_metadata(book, "book")
    s_book = resolver.resolve(p_book, book.date, reply_to_id=101, album_series_map=album_series_map, msg_series_map=msg_series_map)
    assert s_book["archive_item"] == s_vid["archive_item"]
    assert p_book["s3_filename"].startswith("books/")

    # 4. GIF reaction must be ignored
    gif = FakeMsg(
        200,
        document=FakeDoc("video/mp4", 500_000, [DocumentAttributeAnimated(), DocumentAttributeFilename(file_name="meme.mp4")]),
    )
    assert classify_message_media(gif) is None

    # 5. Another lesson in same series by text similarity (no reply, no album)
    aud2 = FakeMsg(
        300,
        message="سورة الإسراء الدرس ٣",
        audio=True,
        document=FakeDoc("audio/mpeg", 8_000_000, [DocumentAttributeAudio(duration=900)]),
    )
    p_aud2 = parse_media_metadata(aud2, "audio")
    s_aud2 = resolver.resolve(p_aud2, aud2.date)
    assert s_aud2["archive_item"] == s_vid["archive_item"]
    assert p_aud2["episode_number"] == 3

    # 6. Trailing range/number series titles normalize cleanly ("سورة الحديد 1-6" -> "سورة الحديد")
    h1 = FakeMsg(401, message="سورة الحديد 1-6", audio=True, document=FakeDoc("audio/mpeg", 1_000_000, []))
    h2 = FakeMsg(402, message="سورة الحديد 7-11", audio=True, document=FakeDoc("audio/mpeg", 1_000_000, []))
    sh1 = resolver.resolve(parse_media_metadata(h1, "audio"), h1.date)
    sh2 = resolver.resolve(parse_media_metadata(h2, "audio"), h2.date)
    assert sh1["archive_item"] == sh2["archive_item"]
    assert sh1["series_title"] == "سورة الحديد"

    print("ALL SERIES ORGANIZER TESTS PASSED! Series item:", s_vid["archive_item"])


if __name__ == "__main__":
    test_classification_and_unified_series()
