from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

logger = logging.getLogger(__name__)

TELEGRAM_UPLOAD_LIMIT = 50_000_000
TELEGRAM_VIDEO_TARGET = 47_000_000
TELEGRAM_PHOTO_TARGET = 9_000_000


class CompressionError(Exception):
    pass


def ffmpeg_path() -> str | None:
    configured = os.getenv("FFMPEG_BINARY", "").strip()
    if configured:
        path = Path(configured).expanduser()
        if path.is_file():
            return str(path)
        logger.warning("FFMPEG_BINARY apunta a un archivo inexistente: %s", path)

    system = shutil.which("ffmpeg")
    if system:
        return system

    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, OSError, RuntimeError):
        return None


def ffmpeg_available() -> bool:
    path = ffmpeg_path()
    if not path:
        return False
    try:
        subprocess.run(
            [path, "-hide_banner", "-version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=True,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def _run(command: list[str], timeout: int) -> None:
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise CompressionError("La compresión tardó demasiado.") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()[-500:]
        raise CompressionError(f"ffmpeg falló: {detail}")


def _probe_duration(ffmpeg: str, source: Path) -> float | None:
    try:
        completed = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", str(source)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(
        r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", completed.stderr or ""
    )
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def compress_video(
    source: Path,
    destination: Path,
    *,
    target_bytes: int = TELEGRAM_VIDEO_TARGET,
    max_bytes: int = TELEGRAM_UPLOAD_LIMIT,
    timeout: int = 900,
) -> Path:
    if not source.is_file():
        raise CompressionError("El video de origen no existe.")

    ffmpeg = ffmpeg_path()
    if not ffmpeg:
        raise CompressionError("ffmpeg no está disponible.")

    duration = _probe_duration(ffmpeg, source)
    destination.parent.mkdir(parents=True, exist_ok=True)

    if duration and duration > 0:
        total_bitrate = max(120_000, int(target_bytes * 8 / duration))
        audio_bitrate = min(96_000, max(48_000, int(total_bitrate * 0.12)))
        video_bitrate = max(80_000, int((total_bitrate - audio_bitrate) * 0.92))

        for _ in range(4):
            command = [
                ffmpeg,
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(source),
                "-map",
                "0:v:0",
                "-map",
                "0:a:0?",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-b:v",
                str(video_bitrate),
                "-maxrate",
                str(int(video_bitrate * 1.3)),
                "-bufsize",
                str(video_bitrate * 2),
                "-vf",
                "scale='min(1280,iw)':-2",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                str(audio_bitrate),
                "-movflags",
                "+faststart",
                str(destination),
            ]
            _run(command, timeout=timeout)
            if destination.is_file() and destination.stat().st_size <= max_bytes:
                logger.info(
                    "Video comprimido: %.1f MB -> %.1f MB",
                    source.stat().st_size / 1_000_000,
                    destination.stat().st_size / 1_000_000,
                )
                return destination
            video_bitrate = max(60_000, int(video_bitrate * 0.72))

    for crf in (28, 32, 36, 40):
        command = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(source),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            str(crf),
            "-vf",
            "scale='min(1280,iw)':-2",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-movflags",
            "+faststart",
            str(destination),
        ]
        _run(command, timeout=timeout)
        if destination.is_file() and destination.stat().st_size <= max_bytes:
            logger.info(
                "Video comprimido con CRF %d: %.1f MB -> %.1f MB",
                crf,
                source.stat().st_size / 1_000_000,
                destination.stat().st_size / 1_000_000,
            )
            return destination

    raise CompressionError("No se pudo reducir el video por debajo del límite de Telegram.")


def compress_image(
    source: Path,
    destination: Path,
    *,
    target_bytes: int = TELEGRAM_PHOTO_TARGET,
    max_bytes: int = TELEGRAM_UPLOAD_LIMIT,
) -> Path:
    if not source.is_file():
        raise CompressionError("La imagen de origen no existe.")

    Image.MAX_IMAGE_PIXELS = None
    try:
        with Image.open(source) as opened:
            image = ImageOps.exif_transpose(opened)
            if image.mode in {"RGBA", "LA"} or (
                image.mode == "P" and "transparency" in image.info
            ):
                rgba = image.convert("RGBA")
                background = Image.new("RGB", rgba.size, (255, 255, 255))
                background.paste(rgba, mask=rgba.getchannel("A"))
                image = background
            else:
                image = image.convert("RGB")

            destination.parent.mkdir(parents=True, exist_ok=True)
            for max_dimension in (4096, 3072, 2048, 1600, 1280, 1024):
                resized = image.copy()
                resized.thumbnail(
                    (max_dimension, max_dimension), Image.Resampling.LANCZOS
                )
                for quality in (88, 80, 72, 64, 56):
                    resized.save(
                        destination,
                        format="JPEG",
                        quality=quality,
                        optimize=True,
                        progressive=True,
                    )
                    if (
                        destination.stat().st_size <= max_bytes
                        and destination.stat().st_size <= target_bytes
                    ):
                        logger.info(
                            "Imagen comprimida: %.1f MB -> %.1f MB",
                            source.stat().st_size / 1_000_000,
                            destination.stat().st_size / 1_000_000,
                        )
                        return destination
    except (UnidentifiedImageError, OSError) as exc:
        raise CompressionError(f"No pude abrir la imagen: {exc}") from exc

    raise CompressionError("No se pudo reducir la imagen por debajo del límite de Telegram.")
