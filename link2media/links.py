from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from urllib.parse import urlsplit, urlunsplit

URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
BARE_RE = re.compile(
    r"(?<![\w@])(?:www\.)?(?:instagram\.com|instagr\.am|tiktok\.com|"
    r"vm\.tiktok\.com|vt\.tiktok\.com|m\.tiktok\.com)/[^\s<>\"']+",
    re.IGNORECASE,
)

INSTAGRAM_POST_RE = re.compile(
    r"/(?:share/)?(?:[^/]+/)?(p|reel|reels|tv)/([A-Za-z0-9_-]+)", re.IGNORECASE
)
TIKTOK_POST_RE = re.compile(
    r"/@([^/]+)/(video|photo)/(\d+)", re.IGNORECASE
)
TIKTOK_SHORT_RE = re.compile(r"/t/([A-Za-z0-9]+)", re.IGNORECASE)


class Platform(str, Enum):
    INSTAGRAM = "instagram"
    TIKTOK = "tiktok"


@dataclass(frozen=True)
class ParsedLink:
    platform: Platform
    url: str
    shortcode: str | None = None
    needs_resolution: bool = False
    media_hint: str | None = None


def _clean_url(url: str) -> str:
    url = url.strip().replace("&amp;", "&")
    url = url.rstrip(".,;:!?)]}…\"'")
    url = url.removeprefix("(")
    if not re.match(r"^https?://", url, re.IGNORECASE):
        url = "https://" + url.lstrip("/")
    return url


def extract_urls(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()

    for match in URL_RE.finditer(text):
        url = _clean_url(match.group(0))
        if url not in seen:
            seen.add(url)
            found.append(url)

    remainder = URL_RE.sub(" ", text)
    for match in BARE_RE.finditer(remainder):
        url = _clean_url(match.group(0))
        if url not in seen:
            seen.add(url)
            found.append(url)

    return found


def _normalise_host(netloc: str) -> str:
    host = netloc.lower().split("@")[-1].split(":")[0].strip(".")
    for prefix in ("www.", "m."):
        host = host.removeprefix(prefix)
    return host


def parse_link(raw_url: str) -> ParsedLink | None:
    try:
        parts = urlsplit(_clean_url(raw_url))
    except ValueError:
        return None

    host = _normalise_host(parts.netloc)
    if not host:
        return None

    path = parts.path or "/"

    if host in {"instagram.com", "instagr.am"}:
        match = INSTAGRAM_POST_RE.search(path)
        if not match:
            return None
        kind = match.group(1).lower()
        if kind == "reels":
            kind = "reel"
        if kind not in {"p", "reel", "tv"}:
            return None
        shortcode = match.group(2)
        canonical = f"https://www.instagram.com/{kind}/{shortcode}/"
        return ParsedLink(
            platform=Platform.INSTAGRAM,
            url=canonical,
            shortcode=shortcode,
        )

    if host == "tiktok.com" or host.endswith(".tiktok.com") or host == "tiktokv.com":
        match = TIKTOK_POST_RE.search(path)
        if match:
            user, kind, post_id = match.groups()
            canonical = f"https://www.tiktok.com/@{user}/{kind.lower()}/{post_id}"
            return ParsedLink(
                platform=Platform.TIKTOK,
                url=canonical,
                shortcode=post_id,
                media_hint=kind.lower(),
            )

        if host in {"vm.tiktok.com", "vt.tiktok.com"} or TIKTOK_SHORT_RE.search(path):
            short = urlunsplit(("https", parts.netloc, path, "", ""))
            return ParsedLink(
                platform=Platform.TIKTOK,
                url=short,
                needs_resolution=True,
            )

    return None


def supported_hosts_help() -> str:
    return (
        "Instagram: /p/, /reel/, /reels/ y /tv/\n"
        "TikTok: /video/, /photo/ y enlaces cortos vm./vt./t/"
    )
