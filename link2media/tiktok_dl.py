from __future__ import annotations

import http.cookiejar
import logging
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import yt_dlp
from yt_dlp.utils import DownloadError

from .config import Settings
from .errors import MediaError
from .links import ParsedLink, Platform, parse_link
from .models import MediaItem, PostMedia

logger = logging.getLogger(__name__)

DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/140.0.0.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": DESKTOP_UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.tiktok.com/",
}


class _YdlLogger:
    def debug(self, message: str) -> None:
        logger.debug("yt-dlp: %s", message)

    def info(self, message: str) -> None:
        logger.debug("yt-dlp: %s", message)

    def warning(self, message: str) -> None:
        logger.warning("yt-dlp: %s", message)

    def error(self, message: str) -> None:
        logger.error("yt-dlp: %s", message)


class TikTokDownloader:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._cookies = self._load_cookies()

    def download(self, parsed: ParsedLink, dest: Path) -> PostMedia:
        canonical = parsed.url
        if parsed.needs_resolution:
            canonical = self._resolve_short_link(parsed.url)

        canonical_parsed = parse_link(canonical)
        if (
            canonical_parsed is None
            or canonical_parsed.platform is not Platform.TIKTOK
            or canonical_parsed.needs_resolution
        ):
            raise MediaError(
                "No pude resolver el enlace de TikTok. Comprueba que apunte a un "
                "video o a una publicación de fotos."
            )

        canonical = canonical_parsed.url
        post_id = canonical_parsed.shortcode or self._post_id_from_url(canonical)
        item = self._fetch_item(canonical, post_id)

        images = ((item or {}).get("imagePost") or {}).get("images") or []
        video_duration = ((item or {}).get("video") or {}).get("duration") or 0
        is_photo_post = bool(images) and not video_duration

        if is_photo_post:
            with self._client() as client:
                return self._photo_post(client, canonical, item or {}, post_id, dest)

        if "/photo/" in urlsplit(canonical).path and not item:
            raise MediaError(
                "TikTok no devolvió las imágenes de esta publicación. "
                "Puede ser privada, haber sido eliminada o requerir cookies."
            )

        return self._video_post(canonical, item, post_id, dest)

    def _resolve_short_link(self, url: str) -> str:
        try:
            with self._client() as client:
                response = client.get(url, headers=HEADERS)
                response.raise_for_status()
                final_url = str(response.url)
        except httpx.HTTPError:
            final_url = ""

        parsed = parse_link(final_url)
        if parsed and parsed.platform is Platform.TIKTOK and not parsed.needs_resolution:
            return parsed.url
        try:
            info = self._extract_info(url, download=False)
            webpage = info.get("webpage_url") or info.get("original_url") or ""
            parsed = parse_link(webpage)
            if parsed and parsed.platform is Platform.TIKTOK and not parsed.needs_resolution:
                return parsed.url

            post_id = info.get("id")
            author = info.get("uploader_id") or info.get("uploader")
            if post_id and author:
                return f"https://www.tiktok.com/@{author}/video/{post_id}"
        except Exception as exc:
            logger.warning("No pude resolver el enlace corto de TikTok: %s", exc)

        raise MediaError(
            "El enlace corto de TikTok no llevó a una publicación válida. "
            "Abre el enlace en el navegador y copia la URL completa."
        )

    def _client(self) -> httpx.Client:
        return httpx.Client(
            follow_redirects=True,
            timeout=httpx.Timeout(self.settings.request_timeout),
            headers=HEADERS,
            cookies=self._cookies,
        )

    def _load_cookies(self) -> http.cookiejar.CookieJar | None:
        path = self.settings.tiktok_cookies_file
        if path is None:
            return None
        jar = http.cookiejar.MozillaCookieJar(str(path))
        try:
            jar.load(ignore_discard=True, ignore_expires=True)
        except (OSError, http.cookiejar.LoadError) as exc:
            logger.warning("No pude cargar las cookies de TikTok (%s): %s", path, exc)
            return None
        logger.info("Cookies de TikTok cargadas desde %s", path)
        return jar

    def _ydl_options(self, *, download: bool, dest: Path | None = None) -> dict:
        options: dict = {
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "skip_download": not download,
            "cachedir": False,
            "socket_timeout": self.settings.request_timeout,
            "logger": _YdlLogger(),
        }
        if download:
            if dest is None:
                raise ValueError("dest es obligatorio para descargar")
            options.update(
                {
                    "outtmpl": str(dest / "tiktok_%(id)s.%(ext)s"),
                    "format": "best[ext=mp4]/best",
                    "noplaylist": True,
                    "retries": 2,
                    "fragment_retries": 2,
                    "max_filesize": self.settings.max_download_mb * 1024 * 1024,
                    "overwrites": True,
                    "http_headers": HEADERS,
                }
            )
        if self.settings.tiktok_cookies_file is not None:
            options["cookiefile"] = str(self.settings.tiktok_cookies_file)
        return options

    def _extract_info(
        self, url: str, *, download: bool, dest: Path | None = None
    ) -> dict:
        try:
            with yt_dlp.YoutubeDL(
                self._ydl_options(download=download, dest=dest)
            ) as ydl:
                return ydl.extract_info(url, download=download) or {}
        except DownloadError as exc:
            raise MediaError(self._translate_ytdlp_error(str(exc))) from exc
        except MediaError:
            raise
        except Exception as exc:
            logger.exception("Error inesperado con yt-dlp para TikTok")
            raise MediaError(
                "No pude extraer el material de TikTok. Inténtalo de nuevo."
            ) from exc

    def _fetch_item(self, canonical: str, post_id: str) -> dict | None:
        parsed = parse_link(canonical)
        username = self._username_from_url(canonical) or "_"
        if parsed is None:
            return None

        try:
            with yt_dlp.YoutubeDL(self._ydl_options(download=False)) as ydl:
                extractor = ydl.get_info_extractor("TikTok")
                if extractor is None:
                    return None
                page_url = extractor._create_url(username, post_id)
                data, status = extractor._extract_web_data_and_status(page_url, post_id)
        except Exception as exc:  # noqa: BLE001 - API interna de yt-dlp
            logger.warning("No pude leer los metadatos de TikTok %s: %s", post_id, exc)
            return None

        self._raise_for_status_code(status)
        if not data:
            return None
        return data

    @staticmethod
    def _raise_for_status_code(status: object) -> None:
        if status in (None, 0, "0", -1):
            return
        try:
            code = int(status)
        except (TypeError, ValueError):
            return
        if code in {10216, 10222}:
            raise MediaError(
                "TikTok pide iniciar sesión para ver esta publicación. "
                "Configura TIKTOK_COOKIES_FILE con cookies de una cuenta con acceso."
            )
        if code == 10204:
            raise MediaError(
                "TikTok bloqueó la descarga desde esta IP o la publicación no está disponible."
            )
        if code == 10231:
            raise MediaError(
                "La publicación de TikTok está bloqueada por región. "
                "No se puede descargar desde esta conexión."
            )
        raise MediaError(f"TikTok devolvió un error inesperado (código {code}).")

    def _photo_post(
        self,
        client: httpx.Client,
        canonical: str,
        item: dict,
        post_id: str,
        dest: Path,
    ) -> PostMedia:
        image_post = item.get("imagePost") or {}
        images = image_post.get("images") or []
        image_urls: list[str] = []
        for image in images:
            url_list = ((image.get("imageURL") or {}).get("urlList")) or []
            chosen = next(
                (url for url in url_list if ".heic" not in str(url).lower()), None
            )
            if chosen is None and url_list:
                chosen = url_list[0]
            if chosen:
                image_urls.append(str(chosen))

        if not image_urls:
            raise MediaError("TikTok no devolvió imágenes para esta publicación.")

        items: list[MediaItem] = []
        failed = 0
        for index, image_url in enumerate(image_urls, start=1):
            suffix = self._image_suffix(image_url)
            target = dest / f"tiktok_{post_id}_{index:02d}{suffix}"
            try:
                self._download_image(client, image_url, target)
                items.append(MediaItem.from_path(target, "photo"))
            except MediaError as exc:
                failed += 1
                logger.warning(
                    "No pude descargar la imagen %d de TikTok %s: %s",
                    index,
                    post_id,
                    exc,
                )

        if not items:
            raise MediaError("No pude descargar ninguna imagen de esta publicación de TikTok.")

        warnings: list[str] = []
        if failed:
            warnings.append(
                f"No se pudieron descargar {failed} de {len(image_urls)} imágenes."
            )

        author = ((item.get("author") or {}).get("uniqueId")) or None
        caption = item.get("desc") or ""
        logger.info(
            "TikTok %s: %d imagen(es) descargadas (%d fallidas)",
            post_id,
            len(items),
            failed,
        )
        return PostMedia(
            platform="TikTok",
            url=canonical,
            author=author,
            caption=caption,
            items=items,
            warnings=warnings,
        )

    def _video_post(
        self,
        canonical: str,
        item: dict | None,
        post_id: str,
        dest: Path,
    ) -> PostMedia:
        info = self._extract_info(canonical, download=True, dest=dest)
        if not info:
            raise MediaError("TikTok no devolvió información del video.")

        if info.get("_type") == "playlist":
            entries = info.get("entries") or []
            if not entries:
                raise MediaError("TikTok no devolvió ningún video para este enlace.")
            info = entries[0]

        media_path = self._find_video_file(info, dest)
        if media_path is None:
            raise MediaError(
                "No se generó el archivo de video. Puede que supere el límite de "
                f"descarga de {self.settings.max_download_mb} MB."
            )

        size = media_path.stat().st_size
        if size == 0:
            media_path.unlink(missing_ok=True)
            raise MediaError("TikTok devolvió un archivo de video vacío.")

        author = (
            info.get("uploader")
            or info.get("uploader_id")
            or ((item or {}).get("author") or {}).get("uniqueId")
        )
        caption = (
            info.get("description")
            or info.get("title")
            or (item or {}).get("desc")
            or ""
        )
        duration = info.get("duration")
        logger.info("TikTok %s: video descargado (%.1f MB)", post_id, size / 1_000_000)
        return PostMedia(
            platform="TikTok",
            url=canonical,
            author=author,
            caption=caption,
            items=[
                MediaItem.from_path(
                    media_path,
                    "video",
                    duration=float(duration) if duration else None,
                )
            ],
        )

    @staticmethod
    def _find_video_file(info: dict, dest: Path) -> Path | None:
        requested = info.get("requested_downloads") or []
        if requested:
            filepath = requested[0].get("filepath")
            if filepath and Path(filepath).is_file():
                return Path(filepath)

        for key in ("_filename", "filename"):
            filepath = info.get(key)
            if filepath and Path(filepath).is_file():
                return Path(filepath)

        candidates = [
            path
            for path in dest.glob("tiktok_*")
            if path.is_file() and path.suffix.lower() in {".mp4", ".mov", ".m4v", ".webm"}
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda path: path.stat().st_mtime)

    def _download_image(self, client: httpx.Client, url: str, target: Path) -> None:
        headers = dict(HEADERS)
        headers["Accept"] = "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"
        try:
            with client.stream("GET", url, headers=headers) as response:
                if response.status_code in {401, 403, 404, 429}:
                    raise MediaError(
                        f"TikTok respondió {response.status_code} al descargar una imagen."
                    )
                response.raise_for_status()
                with target.open("wb") as handle:
                    for chunk in response.iter_bytes(256 * 1024):
                        if chunk:
                            handle.write(chunk)
        except httpx.HTTPError as exc:
            raise MediaError("TikTok interrumpió la descarga de una imagen.") from exc

        if not target.is_file() or target.stat().st_size == 0:
            raise MediaError("TikTok devolvió una imagen vacía.")

    @staticmethod
    def _image_suffix(url: str) -> str:
        suffix = Path(urlsplit(url).path).suffix.lower()
        if suffix in {".jpg", ".jpeg", ".png", ".webp"}:
            return suffix
        return ".jpg"

    @staticmethod
    def _username_from_url(url: str) -> str | None:
        match = re.search(r"/@([^/]+)/", url)
        return match.group(1) if match else None

    @staticmethod
    def _post_id_from_url(url: str) -> str:
        match = re.search(r"/(?:video|photo)/(\d+)", url)
        return match.group(1) if match else "post"

    @staticmethod
    def _translate_ytdlp_error(message: str) -> str:
        text = message.lower()
        if "private" in text or "login" in text:
            return (
                "El video de TikTok es privado o requiere iniciar sesión. "
                "Configura TIKTOK_COOKIES_FILE con cookies de una cuenta con acceso."
            )
        if "404" in text or "not available" in text or "unable to find" in text:
            return "La publicación de TikTok no existe, fue eliminada o no está disponible."
        if "region" in text or "geo" in text or "blocked" in text:
            return "La publicación de TikTok está bloqueada por región o por la IP actual."
        if "max-filesize" in text or "larger than" in text:
            return "El video de TikTok supera el límite de descarga configurado."
        if "unsupported url" in text:
            return (
                "TikTok no devolvió un video para este enlace. "
                "Si es un carrusel, comprueba que el enlace sea el de la publicación."
            )
        return "No pude descargar el video de TikTok. Comprueba que el enlace sea público."
