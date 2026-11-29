"""Backwards-compatible re-exports from src.series_organizer."""

from .series_organizer import (
    clean_s3_filename,
    extract_episode_number,
    parse_media_metadata,
    smart_truncate,
)


def is_audio_message(msg) -> bool:
    from .series_organizer import classify_message_media

    return classify_message_media(msg) == "audio"


def parse_audio_metadata(msg, channel_prefix: str, neighbor_caption: str = "") -> dict:
    return parse_media_metadata(msg, "audio", neighbor_caption=neighbor_caption)


__all__ = [
    "clean_s3_filename",
    "extract_episode_number",
    "is_audio_message",
    "parse_audio_metadata",
    "smart_truncate",
]
