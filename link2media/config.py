from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent


class ConfigError(Exception):
    pass


def _parse_int(value: str, name: str) -> int:
    try:
        return int(value.strip())
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} debe ser un número entero.") from exc


def _parse_ids(value: str, name: str) -> frozenset[int]:
    ids: set[int] = set()
    for chunk in value.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            ids.add(int(chunk))
        except ValueError as exc:
            raise ConfigError(f"{name} contiene un ID inválido: {chunk!r}") from exc
    return frozenset(ids)


def _resolve_path(value: str, default: str) -> Path:
    raw = value.strip() or default
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = BASE_DIR / path
    return path.resolve()


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str
    telegram_chat_id: int
    allowed_user_ids: frozenset[int]
    instagram_accounts: tuple[str, ...]
    instagram_session_dir: Path
    tiktok_cookies_file: Path | None
    download_dir: Path
    max_download_mb: int
    max_urls_per_message: int
    request_timeout: float


def load_settings() -> Settings:
    load_dotenv(dotenv_path=BASE_DIR / ".env")

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise ConfigError("Falta TELEGRAM_BOT_TOKEN en .env o en el entorno.")

    chat_id_raw = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not chat_id_raw:
        raise ConfigError("Falta TELEGRAM_CHAT_ID en .env o en el entorno.")

    accounts = tuple(
        account.strip().lstrip("@")
        for account in os.getenv("INSTAGRAM_ACCOUNTS", "").split(",")
        if account.strip()
    )

    cookies_raw = os.getenv("TIKTOK_COOKIES_FILE", "").strip()
    cookies_path = _resolve_path(cookies_raw, "") if cookies_raw else None
    if cookies_path is not None and not cookies_path.is_file():
        cookies_path = None

    max_download_mb = _parse_int(os.getenv("MAX_DOWNLOAD_MB", "500"), "MAX_DOWNLOAD_MB")
    max_urls = _parse_int(os.getenv("MAX_URLS_PER_MESSAGE", "5"), "MAX_URLS_PER_MESSAGE")
    timeout_raw = os.getenv("REQUEST_TIMEOUT", "30").strip()
    try:
        request_timeout = float(timeout_raw)
    except ValueError as exc:
        raise ConfigError("REQUEST_TIMEOUT debe ser un número.") from exc

    download_dir = _resolve_path(os.getenv("DOWNLOAD_DIR", "temp"), "temp")
    download_dir.mkdir(parents=True, exist_ok=True)

    session_dir = _resolve_path(
        os.getenv("INSTAGRAM_SESSION_DIR", "sessions"), "sessions"
    )
    session_dir.mkdir(parents=True, exist_ok=True)

    return Settings(
        telegram_bot_token=token,
        telegram_chat_id=_parse_int(chat_id_raw, "TELEGRAM_CHAT_ID"),
        allowed_user_ids=_parse_ids(
            os.getenv("TELEGRAM_ALLOWED_USER_IDS", ""), "TELEGRAM_ALLOWED_USER_IDS"
        ),
        instagram_accounts=accounts,
        instagram_session_dir=session_dir,
        tiktok_cookies_file=cookies_path,
        download_dir=download_dir,
        max_download_mb=max(1, max_download_mb),
        max_urls_per_message=max(1, min(20, max_urls)),
        request_timeout=max(5.0, request_timeout),
    )
