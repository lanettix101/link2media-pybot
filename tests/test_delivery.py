from __future__ import annotations

from pathlib import Path

from link2media.models import MediaItem, PostMedia
from link2media.telegram_delivery import (
    CAPTION_LIMIT,
    _truncate_utf16,
    _u16_len,
    build_caption,
    chunk_items,
)


def _item(index: int) -> MediaItem:
    return MediaItem(path=Path(f"file_{index}.jpg"), kind="photo", size=100)


def test_chunk_items_respects_telegram_limit() -> None:
    chunks = chunk_items([_item(index) for index in range(23)])
    assert [len(chunk) for chunk in chunks] == [10, 10, 3]


def test_build_caption_keeps_url_and_respects_limit() -> None:
    post = PostMedia(
        platform="Instagram",
        url="https://www.instagram.com/p/ABC123/",
        author="example_account",
        caption="x" * 3000,
        items=[_item(0)],
    )
    caption = build_caption(post, ["⚠️ Archivo comprimido por tamaño."])
    assert _u16_len(caption) <= CAPTION_LIMIT
    assert post.url in caption
    assert caption.startswith("⚠️ Archivo comprimido")


def test_truncate_utf16_handles_emoji() -> None:
    text = "a" + "😀" * 20
    truncated = _truncate_utf16(text, 10)
    assert _u16_len(truncated) <= 10
    assert truncated.startswith("a")
