from __future__ import annotations

import asyncio
import logging
import shutil
import tempfile
import time
from datetime import datetime
from pathlib import Path

import httpx
from telegram import Update
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from link2media.compression import ffmpeg_available
from link2media.config import ConfigError, Settings, load_settings
from link2media.errors import MediaError
from link2media.instagram_dl import InstagramDownloader
from link2media.links import (
    ParsedLink,
    Platform,
    extract_urls,
    parse_link,
    supported_hosts_help,
)
from link2media.telegram_delivery import deliver
from link2media.tiktok_dl import TikTokDownloader

logger = logging.getLogger(__name__)

STATUS_DOWNLOAD_URLS = (
    "https://speed.cloudflare.com/__down?bytes=25000000",
    "https://ash-speed.hetzner.com/10MB.bin",
)
STATUS_MAX_SECONDS = 8.0


async def _post_init(application: Application) -> None:
    application.bot_data["lock"] = asyncio.Lock()
    settings: Settings = application.bot_data["settings"]
    try:
        await application.bot.send_message(
            chat_id=settings.telegram_chat_id,
            text=(
                "✅ link2media-bot en línea.\n\n"
                "Envíame enlaces de Instagram o TikTok."
            ),
            disable_web_page_preview=True,
        )
    except Exception:
        logger.exception("No pude enviar el aviso de inicio a Telegram")
    logger.info("Bot listo; esperando enlaces.")


def _settings(context: ContextTypes.DEFAULT_TYPE) -> Settings:
    return context.application.bot_data["settings"]


def _is_authorized(update: Update, settings: Settings) -> bool:
    if update.effective_user is None:
        return False
    return update.effective_user.id in settings.allowed_user_ids


async def _deny(update: Update) -> None:
    if update.effective_chat is None:
        return
    if update.effective_chat.type == "private":
        await update.effective_chat.send_message("Este bot es privado.")


def _format_uptime(seconds: float) -> str:
    total = int(seconds)
    days, remainder = divmod(total, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, secs = divmod(remainder, 60)

    parts: list[str] = []
    if days:
        parts.append(f"{days} d")
    if days or hours:
        parts.append(f"{hours} h")
    if days or hours or minutes:
        parts.append(f"{minutes} min")
    parts.append(f"{secs} s")
    return " ".join(parts)


def _host_uptime_seconds() -> float | None:
    try:
        with open("/proc/uptime", encoding="ascii") as handle:
            return float(handle.read().split()[0])
    except (OSError, ValueError, IndexError):
        return None


async def _measure_download() -> tuple[float, float, int, float] | None:
    """Devuelve (Mbps, MB/s, bytes, segundos) de la primera URL que responda."""
    timeout = httpx.Timeout(connect=5.0, read=STATUS_MAX_SECONDS, write=5.0, pool=5.0)

    for url in STATUS_DOWNLOAD_URLS:
        received = 0
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(
                timeout=timeout, follow_redirects=True
            ) as client, client.stream("GET", url) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes(64 * 1024):
                    received += len(chunk)
                    if time.monotonic() - started >= STATUS_MAX_SECONDS:
                        break
        except (httpx.HTTPError, OSError) as exc:
            logger.warning("No pude medir la descarga con %s: %s", url, exc)
            continue

        elapsed = time.monotonic() - started
        if received <= 0 or elapsed <= 0:
            continue
        return (
            received * 8 / elapsed / 1_000_000,
            received / elapsed / 1_000_000,
            received,
            elapsed,
        )
    return None


def _usage_text() -> str:
    return (
        "Envíame un enlace de Instagram o TikTok y te devuelvo sus archivos multimedia.\n\n"
        f"Enlaces admitidos:\n{supported_hosts_help()}\n\n"
        "Puedes enviar varios enlaces en un mismo mensaje. Las fotos y carruseles "
        "llegan como documentos sin recomprimir; los videos, como video de Telegram.\n\n"
        "Límites: 5 enlaces por mensaje. Si un archivo supera los 50 MB, se envía "
        "comprimido por el canal multimedia convencional de Telegram y se avisa en el mensaje.\n\n"
        "Comandos: /status muestra hora, uptime y velocidad de conexión."
    )


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings = _settings(context)
    if not _is_authorized(update, settings):
        await _deny(update)
        return
    await update.effective_message.reply_text(_usage_text(), disable_web_page_preview=True)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await start_command(update, context)


async def id_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings = _settings(context)
    if not _is_authorized(update, settings):
        await _deny(update)
        return
    chat_id = update.effective_chat.id if update.effective_chat else "?"
    user_id = update.effective_user.id if update.effective_user else "?"
    await update.effective_message.reply_text(
        f"Chat ID: {chat_id}\nUser ID: {user_id}"
    )


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings = _settings(context)
    if not _is_authorized(update, settings):
        await _deny(update)
        return

    message = update.effective_message
    if message is None:
        return

    status = await message.reply_text(
        "⏳ Midiendo estado y velocidad de conexión...",
        disable_web_page_preview=True,
    )

    now = datetime.now().astimezone()
    uptime = _host_uptime_seconds()
    speed = await _measure_download()

    lines = [
        "🖥️ Estado de link2media-bot",
        f"🕒 Hora del sistema: {now.strftime('%Y-%m-%d %H:%M:%S %Z')}",
        (
            f"⏱️ Host encendido: {_format_uptime(uptime)}"
            if uptime is not None
            else "⏱️ Host encendido: no disponible"
        ),
    ]
    if speed is None:
        lines.append("⬇️ Descarga: no se pudo medir")
    else:
        mbps, mb_s, received, elapsed = speed
        lines.append(
            f"⬇️ Descarga: {mbps:.1f} Mbps ({mb_s:.1f} MB/s) — "
            f"{received / 1_000_000:.1f} MB en {elapsed:.1f} s"
        )

    try:
        await status.edit_text("\n".join(lines), disable_web_page_preview=True)
    except BadRequest:
        await message.reply_text("\n".join(lines), disable_web_page_preview=True)


async def _download_link(
    context: ContextTypes.DEFAULT_TYPE, parsed: ParsedLink, dest: Path
):
    if parsed.platform is Platform.INSTAGRAM:
        downloader: InstagramDownloader = context.application.bot_data["instagram"]
        return await asyncio.to_thread(downloader.download, parsed, dest)

    if parsed.platform is Platform.TIKTOK:
        downloader = context.application.bot_data["tiktok"]
        return await asyncio.to_thread(downloader.download, parsed, dest)

    raise MediaError("Plataforma no soportada.")


async def _edit_status(status, text: str) -> None:
    try:
        await status.edit_text(text, disable_web_page_preview=True)
    except BadRequest:
        pass
    except Exception:
        logger.debug("No pude actualizar el mensaje de progreso", exc_info=True)


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings = _settings(context)
    if not _is_authorized(update, settings):
        await _deny(update)
        return

    message = update.effective_message
    if message is None:
        return

    text = message.text or message.caption or ""
    raw_urls = extract_urls(text)
    if not raw_urls:
        return

    parsed_links: list[ParsedLink] = []
    unsupported: list[str] = []
    seen: set[str] = set()
    for raw_url in raw_urls:
        parsed = parse_link(raw_url)
        if parsed is None:
            unsupported.append(raw_url)
            continue
        if parsed.url in seen:
            continue
        seen.add(parsed.url)
        parsed_links.append(parsed)

    if not parsed_links:
        await message.reply_text(
            "No reconozco ese enlace.\n\n" + _usage_text(),
            disable_web_page_preview=True,
        )
        return

    if len(parsed_links) > settings.max_urls_per_message:
        await message.reply_text(
            f"Has enviado {len(parsed_links)} enlaces; procesaré los primeros "
            f"{settings.max_urls_per_message}."
        )
        parsed_links = parsed_links[: settings.max_urls_per_message]

    status = await message.reply_text(
        f"⏳ En cola: {len(parsed_links)} enlace(s)…",
        disable_web_page_preview=True,
    )

    lock: asyncio.Lock = context.application.bot_data["lock"]
    chat_id = update.effective_chat.id

    async with lock:
        for index, parsed in enumerate(parsed_links, start=1):
            await _edit_status(
                status,
                f"⏳ Procesando {index}/{len(parsed_links)}…\n{parsed.url}",
            )
            work_dir = Path(
                tempfile.mkdtemp(prefix="req_", dir=str(settings.download_dir))
            )
            try:
                post = await _download_link(context, parsed, work_dir)
                await deliver(context.bot, chat_id, post, work_dir)
                logger.info("Enlace completado: %s", post.url)
            except MediaError as exc:
                logger.warning("No se pudo procesar %s: %s", parsed.url, exc)
                await message.reply_text(
                    f"❌ {parsed.url}\n{exc.message}",
                    disable_web_page_preview=True,
                )
            except Exception:
                logger.exception("Error inesperado procesando %s", parsed.url)
                await message.reply_text(
                    f"❌ {parsed.url}\nError inesperado al procesar el enlace.",
                    disable_web_page_preview=True,
                )
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)

        if unsupported:
            await message.reply_text(
                f"Ignoré {len(unsupported)} enlace(s) no soportado(s)."
            )

    try:
        await status.delete()
    except BadRequest:
        pass


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    try:
        settings = load_settings()
    except ConfigError as exc:
        logger.error("Configuración inválida: %s", exc)
        return 1

    if not settings.allowed_user_ids:
        logger.warning(
            "TELEGRAM_ALLOWED_USER_IDS está vacío: el bot ignorará a todos los "
            "usuarios. Añade al menos un ID para poder usarlo."
        )

    if not settings.instagram_accounts:
        logger.warning(
            "INSTAGRAM_ACCOUNTS está vacío: los enlaces de Instagram fallarán. "
            "TikTok seguirá funcionando."
        )

    if not ffmpeg_available():
        logger.warning(
            "ffmpeg no está disponible: los archivos que superen 50 MB no se "
            "podrán comprimir y se responderá con el enlace."
        )

    application = (
        Application.builder()
        .token(settings.telegram_bot_token)
        .concurrent_updates(True)
        .connect_timeout(30)
        .read_timeout(60)
        .write_timeout(300)
        .media_write_timeout(300)
        .post_init(_post_init)
        .build()
    )

    application.bot_data["settings"] = settings
    application.bot_data["instagram"] = InstagramDownloader(settings)
    application.bot_data["tiktok"] = TikTokDownloader(settings)

    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("id", id_command))
    application.add_handler(CommandHandler("status", status_command))
    application.add_handler(
        MessageHandler(
            (filters.TEXT & ~filters.COMMAND) | filters.CAPTION,
            handle_message,
        )
    )

    logger.info(
        "Iniciando link2media-bot (chat autorizado: %s, cuentas IG: %d)",
        settings.telegram_chat_id,
        len(settings.instagram_accounts),
    )
    application.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
