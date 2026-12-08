from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests
from instaloader import Instaloader, Post
from instaloader.exceptions import (
    ConnectionException,
    LoginRequiredException,
    PrivateProfileNotFollowedException,
    QueryReturnedForbiddenException,
    QueryReturnedNotFoundException,
    TooManyRequestsException,
)

from .config import Settings
from .errors import MediaError
from .links import ParsedLink
from .models import MediaItem, PostMedia

logger = logging.getLogger(__name__)

BLOCK_COOLDOWN_SECONDS = 15 * 60


class _SessionUnavailable(Exception):
    pass


class _Blocked(Exception):
    pass


class InstagramDownloader:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.accounts = list(settings.instagram_accounts)
        self._loaders: dict[str, Instaloader] = {}
        self._cooldowns: dict[str, float] = {}
        self._cursor = 0
        self._lock = threading.Lock()

        if self.accounts:
            missing = [
                account
                for account in self.accounts
                if not (settings.instagram_session_dir / account).is_file()
            ]
            if missing:
                logger.warning(
                    "Faltan archivos de sesión de Instagram en %s: %s",
                    settings.instagram_session_dir,
                    ", ".join(missing),
                )

    def download(self, parsed: ParsedLink, dest: Path) -> PostMedia:
        if not parsed.shortcode:
            raise MediaError("No pude identificar el código de la publicación de Instagram.")
        if not self.accounts:
            raise MediaError(
                "Instagram no está configurado. Añade INSTAGRAM_ACCOUNTS y copia "
                "los archivos de sesión de instaloader en la carpeta de sesiones."
            )

        candidates = self._candidates()
        if not candidates:
            raise MediaError(
                "Todas las sesiones de Instagram están en pausa por límites de la "
                "plataforma. Inténtalo de nuevo en unos minutos."
            )

        last_error: Exception | None = None
        for account in candidates:
            attempt_dir = dest / account
            attempt_dir.mkdir(parents=True, exist_ok=True)
            try:
                loader = self._get_loader(account)
                return self._extract(loader, account, parsed, attempt_dir)
            except _SessionUnavailable as exc:
                logger.warning("Sesión de Instagram no disponible (%s): %s", account, exc)
                last_error = exc
                continue
            except _Blocked as exc:
                logger.warning("Sesión de Instagram limitada (%s): %s", account, exc)
                self._set_cooldown(account)
                last_error = exc
                continue
            except LoginRequiredException as exc:
                logger.warning("Instagram pidió login con la sesión %s", account)
                self._set_cooldown(account)
                last_error = exc
                continue
            except (QueryReturnedForbiddenException, TooManyRequestsException) as exc:
                logger.warning("Instagram bloqueó la sesión %s: %s", account, exc)
                self._set_cooldown(account)
                last_error = exc
                continue
            except PrivateProfileNotFollowedException as exc:
                raise MediaError(
                    "La cuenta de Instagram es privada y la sesión configurada no la sigue."
                ) from exc
            except QueryReturnedNotFoundException as exc:
                raise MediaError(
                    "La publicación de Instagram no existe, fue eliminada o el enlace es inválido."
                ) from exc
            except ConnectionException as exc:
                if self._is_block_error(exc):
                    self._set_cooldown(account)
                    last_error = exc
                    continue
                logger.warning("Error de conexión con Instagram (%s): %s", account, exc)
                last_error = exc
                continue
            except MediaError:
                raise
            except Exception as exc:
                logger.exception("Error inesperado extrayendo Instagram con %s", account)
                raise MediaError(
                    "No pude descargar la publicación de Instagram. "
                    "Revisa que la sesión siga siendo válida."
                ) from exc

        detail = f" Último error: {last_error}" if last_error else ""
        raise MediaError(
            "No hay sesiones de Instagram válidas disponibles." + detail
        )

    def _candidates(self) -> list[str]:
        now = time.monotonic()
        with self._lock:
            ordered: list[str] = []
            total = len(self.accounts)
            for offset in range(total):
                account = self.accounts[(self._cursor + offset) % total]
                if self._cooldowns.get(account, 0.0) <= now:
                    ordered.append(account)
            if ordered:
                self._cursor = (self.accounts.index(ordered[0]) + 1) % total
            return ordered

    def _set_cooldown(self, account: str) -> None:
        with self._lock:
            self._cooldowns[account] = time.monotonic() + BLOCK_COOLDOWN_SECONDS

    def _get_loader(self, account: str) -> Instaloader:
        cached = self._loaders.get(account)
        if cached is not None:
            return cached

        session_path = self.settings.instagram_session_dir / account
        if not session_path.is_file():
            raise _SessionUnavailable(f"no existe {session_path}")

        loader = Instaloader(
            quiet=True,
            max_connection_attempts=1,
            request_timeout=self.settings.request_timeout,
            save_metadata=False,
            download_pictures=False,
            download_videos=False,
            download_video_thumbnails=False,
            iphone_support=False,
        )
        try:
            loader.load_session_from_file(account, str(session_path))
        except Exception as exc:
            raise _SessionUnavailable(f"no se pudo cargar {session_path.name}") from exc

        self._loaders[account] = loader
        return loader

    def _extract(
        self,
        loader: Instaloader,
        account: str,
        parsed: ParsedLink,
        dest: Path,
    ) -> PostMedia:
        try:
            post = Post.from_shortcode(loader.context, parsed.shortcode or "")
        except ConnectionException as exc:
            if self._is_block_error(exc):
                raise _Blocked(str(exc)) from exc
            raise

        author = post.owner_username
        caption = post.caption or ""
        canonical_url = f"https://www.instagram.com/p/{post.shortcode}/"
        items: list[MediaItem] = []

        if post.typename == "GraphSidecar":
            nodes = list(post.get_sidecar_nodes())
            if not nodes:
                raise MediaError("El carrusel de Instagram no tiene elementos descargables.")
            for index, node in enumerate(nodes, start=1):
                kind = "video" if node.is_video else "photo"
                media_url = node.video_url if node.is_video else node.display_url
                if not media_url:
                    raise MediaError(
                        "Instagram no devolvió la URL de uno de los elementos del carrusel."
                    )
                suffix = self._media_suffix(media_url, kind)
                target = dest / f"instagram_{post.shortcode}_{index:02d}{suffix}"
                self._download(loader, media_url, target)
                items.append(MediaItem.from_path(target, kind))
        elif post.is_video:
            if not post.video_url:
                raise MediaError("Instagram no devolvió la URL del video.")
            suffix = self._media_suffix(post.video_url, "video")
            target = dest / f"instagram_{post.shortcode}{suffix}"
            self._download(loader, post.video_url, target)
            items.append(
                MediaItem.from_path(
                    target,
                    "video",
                    duration=float(post.video_duration or 0) or None,
                )
            )
        else:
            suffix = self._media_suffix(post.url, "photo")
            target = dest / f"instagram_{post.shortcode}{suffix}"
            self._download(loader, post.url, target)
            items.append(MediaItem.from_path(target, "photo"))

        logger.info(
            "Instagram %s: %d archivo(s) descargados con la sesión %s",
            post.shortcode,
            len(items),
            account,
        )
        return PostMedia(
            platform="Instagram",
            url=canonical_url,
            author=author,
            caption=caption,
            items=items,
        )

    def _download(self, loader: Instaloader, url: str, target: Path) -> None:
        headers = {
            "User-Agent": loader.context.user_agent,
            "Referer": "https://www.instagram.com/",
        }
        session = getattr(loader.context, "_session", None)
        response: requests.Response | None = None
        try:
            response = requests.get(
                url,
                stream=True,
                timeout=self.settings.request_timeout,
                headers=headers,
                cookies=session.cookies if session is not None else None,
            )

            if response.status_code in {401, 403, 429}:
                raise _Blocked(
                    f"Instagram respondió {response.status_code} al descargar el medio"
                )
            if response.status_code in {404, 410}:
                raise MediaError(
                    "Instagram rechazó la descarga del archivo (404). "
                    "Puede que el enlace haya caducado; vuelve a intentarlo."
                )
            response.raise_for_status()

            with target.open("wb") as handle:
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    if chunk:
                        handle.write(chunk)
        except _Blocked:
            raise
        except requests.RequestException as exc:
            raise MediaError(
                "Instagram interrumpió la descarga del archivo. Inténtalo de nuevo."
            ) from exc
        finally:
            if response is not None:
                response.close()

        if not target.is_file() or target.stat().st_size == 0:
            raise MediaError("Instagram devolvió un archivo vacío.")

    @staticmethod
    def _media_suffix(url: str, kind: str) -> str:
        suffix = Path(urlsplit(url).path).suffix.lower()
        if kind == "video":
            return ".mp4" if suffix not in {".mp4", ".mov", ".m4v"} else suffix
        if suffix in {".jpg", ".jpeg", ".png", ".webp"}:
            return suffix
        return ".jpg"

    @staticmethod
    def _is_block_error(exc: Exception) -> bool:
        text = str(exc).lower()
        markers = (
            "401",
            "429",
            "login required",
            "too many requests",
            "rate limit",
            "checkpoint",
            "please wait",
        )
        return any(marker in text for marker in markers)
