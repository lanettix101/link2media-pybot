from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from pathlib import Path

from telegram import (
    Bot,
    InputFile,
    InputMediaDocument,
    InputMediaPhoto,
    InputMediaVideo,
)
from telegram.error import BadRequest, NetworkError, RetryAfter, TimedOut

from .compression import (
    TELEGRAM_UPLOAD_LIMIT,
    CompressionError,
    compress_image,
    compress_video,
)
from .errors import MediaError
from .models import MediaItem, PostMedia

logger = logging.getLogger(__name__)

CAPTION_LIMIT = 1024
MEDIA_GROUP_LIMIT = 10


def _u16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _truncate_utf16(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if _u16_len(text) <= limit:
        return text
    encoded = text.encode("utf-16-le")[: limit * 2]
    return encoded.decode("utf-16-le", errors="ignore")


def chunk_items(items: list[MediaItem], size: int = MEDIA_GROUP_LIMIT) -> list[list[MediaItem]]:
    return [items[index : index + size] for index in range(0, len(items), size)]


def _format_mb(size: int) -> str:
    return f"{size / 1_000_000:.1f}"


def _input_file(path: Path) -> InputFile:
    with path.open("rb") as handle:
        return InputFile(handle, filename=path.name)


def build_caption(post: PostMedia, notes: list[str]) -> str:
    header = f"@{post.author} · {post.platform}" if post.author else post.platform
    note_block = "\n".join(dict.fromkeys(note for note in notes if note))
    suffix = f"\n\n{post.url}"

    prefix_parts = [part for part in (note_block, header) if part]
    prefix = "\n\n".join(prefix_parts)
    available = CAPTION_LIMIT - _u16_len(prefix) - _u16_len(suffix) - 4

    body = (post.caption or "").strip()
    if body and available > 0:
        original_body = body
        body = _truncate_utf16(body, available).rstrip()
        if _u16_len(original_body) > available:
            body = body.rstrip(" .") + "…"
    else:
        body = ""

    parts = [part for part in (note_block, header, body) if part]
    text = "\n\n".join(parts) + suffix
    return _truncate_utf16(text.replace("\x00", ""), CAPTION_LIMIT)


async def _retry(factory, attempts: int = 3):
    delay = 1.0
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            return await factory()
        except RetryAfter as exc:
            retry_after = exc.retry_after
            seconds = (
                retry_after.total_seconds()
                if hasattr(retry_after, "total_seconds")
                else float(retry_after)
            )
            logger.warning("Telegram flood control: esperando %.0f s", seconds)
            await asyncio.sleep(seconds + 1)
            last_error = exc
        except (TimedOut, NetworkError) as exc:
            last_error = exc
            if attempt == attempts - 1:
                break
            logger.warning("Error de red con Telegram, reintentando: %s", exc)
            await asyncio.sleep(delay)
            delay *= 2
    if last_error is not None:
        raise last_error
    raise RuntimeError("La llamada a Telegram falló sin error registrado.")


def _input_media(item: MediaItem, caption: str | None):
    file = _input_file(item.path)
    if item.send_as == "photo":
        return InputMediaPhoto(media=file, caption=caption)
    if item.send_as == "video":
        kwargs = {"supports_streaming": True}
        if item.duration:
            kwargs["duration"] = int(item.duration)
        if item.width and item.height:
            kwargs["width"] = item.width
            kwargs["height"] = item.height
        return InputMediaVideo(media=file, caption=caption, **kwargs)
    return InputMediaDocument(media=file, caption=caption)


async def _send_single(bot: Bot, chat_id: int, item: MediaItem, caption: str) -> None:
    file = _input_file(item.path)
    if item.send_as == "photo":
        await _retry(
            lambda: bot.send_photo(
                chat_id=chat_id,
                photo=file,
                caption=caption or None,
            )
        )
        return

    if item.send_as == "video":
        kwargs = {"supports_streaming": True}
        if item.duration:
            kwargs["duration"] = int(item.duration)
        if item.width and item.height:
            kwargs["width"] = item.width
            kwargs["height"] = item.height
        await _retry(
            lambda: bot.send_video(
                chat_id=chat_id,
                video=file,
                caption=caption or None,
                **kwargs,
            )
        )
        return

    await _retry(
        lambda: bot.send_document(
            chat_id=chat_id,
            document=file,
            caption=caption or None,
        )
    )


async def _send_chunk(bot: Bot, chat_id: int, items: list[MediaItem], caption: str) -> None:
    if len(items) == 1:
        await _send_single(bot, chat_id, items[0], caption)
        return

    media = [
        _input_media(item, caption if index == 0 else None)
        for index, item in enumerate(items)
    ]
    await _retry(lambda: bot.send_media_group(chat_id=chat_id, media=media))


def _is_too_large(exc: BadRequest) -> bool:
    text = str(exc).lower()
    return any(
        marker in text
        for marker in ("too large", "too big", "entity too large", "file is too")
    )


async def _compress_for_delivery(item: MediaItem, work_dir: Path) -> MediaItem:
    if item.kind == "photo":
        target = work_dir / f"{item.path.stem}_compressed.jpg"
        path = await asyncio.to_thread(compress_image, item.path, target)
        return replace(
            item,
            path=path,
            size=path.stat().st_size,
            compressed=True,
            send_as="photo",
        )

    target = work_dir / f"{item.path.stem}_compressed.mp4"
    path = await asyncio.to_thread(compress_video, item.path, target)
    return replace(
        item,
        path=path,
        size=path.stat().st_size,
        compressed=True,
        send_as="video",
    )


async def deliver(
    bot: Bot,
    chat_id: int,
    post: PostMedia,
    work_dir: Path,
) -> int:
    prepared: list[MediaItem] = []
    notes: list[str] = list(post.warnings)
    oversized: list[MediaItem] = []
    failed: list[MediaItem] = []

    for item in post.items:
        if item.size <= TELEGRAM_UPLOAD_LIMIT:
            prepared.append(item)
            continue

        oversized.append(item)
        try:
            compressed = await _compress_for_delivery(item, work_dir)
        except CompressionError as exc:
            logger.error("No pude comprimir %s: %s", item.path, exc)
            failed.append(item)
            continue
        prepared.append(compressed)

    if oversized:
        count = len(oversized)
        if count == 1:
            notes.insert(
                0,
                "⚠️ El archivo original pesaba "
                f"{_format_mb(oversized[0].size)} MB (más de 50 MB); "
                "se envió por el canal multimedia de Telegram con compresión.",
            )
        else:
            notes.insert(
                0,
                f"⚠️ {count} archivos originales superaban los 50 MB; "
                "se enviaron por el canal multimedia de Telegram con compresión.",
            )

    if failed:
        notes.append(
            f"No se pudieron preparar {len(failed)} archivo(s) por tamaño. "
            f"Descárgalos desde el enlace original: {post.url}"
        )

    if not prepared:
        raise MediaError(
            "No pude preparar ningún archivo para enviarlo por Telegram."
        )

    caption = build_caption(post, notes)
    sent = 0
    chunks = chunk_items(prepared)

    for chunk_index, chunk in enumerate(chunks):
        chunk_caption = caption if chunk_index == 0 else ""
        try:
            await _send_chunk(bot, chat_id, chunk, chunk_caption)
            sent += len(chunk)
            continue
        except BadRequest as exc:
            if not _is_too_large(exc):
                logger.exception("Telegram rechazó un grupo de archivos")
            else:
                logger.warning("Telegram rechazó un archivo por tamaño: %s", exc)

        for item_index, item in enumerate(chunk):
            item_caption = chunk_caption if item_index == 0 else ""
            try:
                await _send_single(bot, chat_id, item, item_caption)
                sent += 1
            except BadRequest as exc:
                if not _is_too_large(exc):
                    raise
                logger.warning(
                    "Reintentando %s con compresión forzada por tamaño", item.path
                )
                compressed = await _compress_for_delivery(item, work_dir)
                await _send_single(bot, chat_id, compressed, item_caption)
                sent += 1

    return sent
