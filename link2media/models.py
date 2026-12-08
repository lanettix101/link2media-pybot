from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

MediaKind = Literal["photo", "video"]
SendAs = Literal["document", "photo", "video"]


@dataclass
class MediaItem:
    path: Path
    kind: MediaKind
    size: int
    width: int | None = None
    height: int | None = None
    duration: float | None = None
    compressed: bool = False
    send_as: SendAs | None = None

    def __post_init__(self) -> None:
        if self.send_as is None:
            self.send_as = "document" if self.kind == "photo" else "video"

    @classmethod
    def from_path(
        cls,
        path: Path,
        kind: MediaKind,
        *,
        width: int | None = None,
        height: int | None = None,
        duration: float | None = None,
    ) -> MediaItem:
        return cls(
            path=path,
            kind=kind,
            size=path.stat().st_size,
            width=width,
            height=height,
            duration=duration,
        )


@dataclass
class PostMedia:
    platform: str
    url: str
    author: str | None
    caption: str
    items: list[MediaItem]
    warnings: list[str] = field(default_factory=list)
