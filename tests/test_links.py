from __future__ import annotations

from link2media.links import Platform, extract_urls, parse_link


def test_instagram_post_urls() -> None:
    cases = {
        "https://www.instagram.com/p/ABC123/?igsh=xyz": "https://www.instagram.com/p/ABC123/",
        "https://instagram.com/reel/XYZ789/": "https://www.instagram.com/reel/XYZ789/",
        "https://www.instagram.com/reels/XYZ789/": "https://www.instagram.com/reel/XYZ789/",
        "https://www.instagram.com/tv/TV123/": "https://www.instagram.com/tv/TV123/",
        "https://www.instagram.com/example_account/p/ABC123/": "https://www.instagram.com/p/ABC123/",
        "https://www.instagram.com/share/reel/ABC123/": "https://www.instagram.com/reel/ABC123/",
    }
    for raw, expected in cases.items():
        parsed = parse_link(raw)
        assert parsed is not None, raw
        assert parsed.platform is Platform.INSTAGRAM
        assert parsed.url == expected
        assert parsed.shortcode


def test_tiktok_post_urls() -> None:
    video = parse_link("https://www.tiktok.com/@user/video/1234567890?is_from_webapp=1")
    assert video is not None
    assert video.platform is Platform.TIKTOK
    assert video.url == "https://www.tiktok.com/@user/video/1234567890"
    assert video.media_hint == "video"

    photo = parse_link("https://m.tiktok.com/@user/photo/9876543210/")
    assert photo is not None
    assert photo.url == "https://www.tiktok.com/@user/photo/9876543210"
    assert photo.media_hint == "photo"


def test_tiktok_short_urls() -> None:
    for raw in (
        "https://vm.tiktok.com/ZMABC123/",
        "https://vt.tiktok.com/ZSABC123/",
        "https://www.tiktok.com/t/ZTABC123/",
    ):
        parsed = parse_link(raw)
        assert parsed is not None
        assert parsed.needs_resolution is True


def test_rejects_profiles_and_foreign_hosts() -> None:
    assert parse_link("https://www.instagram.com/example_account/") is None
    assert parse_link("https://www.tiktok.com/@user") is None
    assert parse_link("https://example.com/p/ABC123/") is None


def test_extract_urls_with_scheme_bare_and_punctuation() -> None:
    text = (
        "Mira https://www.instagram.com/p/ABC123/, y también "
        "tiktok.com/@user/video/1234567890. Repetido: "
        "https://www.instagram.com/p/ABC123/"
    )
    urls = extract_urls(text)
    assert urls == [
        "https://www.instagram.com/p/ABC123/",
        "https://tiktok.com/@user/video/1234567890",
    ]
