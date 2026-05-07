from datetime import datetime, timezone

from app.embed_builder import build_embeds, _format_caption, MAX_CAPTION_LENGTH
from app.models import InstagramPost


class TestFormatCaption:
    def test_empty_caption_returns_none(self) -> None:
        assert _format_caption(None) is None
        assert _format_caption("") is None

    def test_whitespace_normalised(self) -> None:
        result = _format_caption("  hello   world  ")
        assert result == "hello world"

    def test_long_caption_truncated(self) -> None:
        long_text = "x" * (MAX_CAPTION_LENGTH + 100)
        result = _format_caption(long_text)
        assert result is not None
        assert len(result) <= MAX_CAPTION_LENGTH

    def test_short_caption_unchanged(self) -> None:
        result = _format_caption("short caption here")
        assert result == "short caption here"


class TestBuildEmbed:
    def _make_post(self, **kwargs) -> InstagramPost:
        defaults = {
            "username": "testuser",
            "shortcode": "abc123",
            "url": "https://www.instagram.com/p/abc123/",
            "taken_at": datetime(2026, 5, 7, 10, 30, 0, tzinfo=timezone.utc),
            "caption": "my test caption",
            "media_type": "image",
            "thumbnail_url": None,
            "is_video": False,
        }
        defaults.update(kwargs)
        return InstagramPost(**defaults)

    def test_embed_structure(self) -> None:
        post = self._make_post()
        payloads = build_embeds(post)
        payload = payloads[0]
        assert payload["content"] is None
        assert len(payload["embeds"]) == 1
        embed = payload["embeds"][0]
        assert embed["title"] == "New Instagram upload"
        assert embed["url"] == "https://www.instagram.com/p/abc123/"
        assert embed["author"]["name"] == "@testuser"
        assert embed["author"]["url"] == "https://www.instagram.com/testuser/"
        assert embed["description"] == "my test caption"

    def test_embed_timestamp(self) -> None:
        post = self._make_post()
        payloads = build_embeds(post)
        payload = payloads[0]
        assert "timestamp" in payload["embeds"][0]

    def test_embed_no_timestamp_when_none(self) -> None:
        post = self._make_post(taken_at=None)
        payloads = build_embeds(post)
        payload = payloads[0]
        assert "timestamp" not in payload["embeds"][0]

    def test_embed_image(self) -> None:
        post = self._make_post(thumbnail_url="https://example.com/thumb.jpg")
        payloads = build_embeds(post)
        payload = payloads[0]
        assert payload["embeds"][0]["image"]["url"] == "https://example.com/thumb.jpg"

    def test_embed_no_image_when_none(self) -> None:
        post = self._make_post(thumbnail_url=None)
        payloads = build_embeds(post)
        payload = payloads[0]
        assert "image" not in payload["embeds"][0]

    def test_embed_media_type_in_footer(self) -> None:
        post = self._make_post(media_type="video", is_video=True)
        payloads = build_embeds(post)
        payload = payloads[0]
        assert "video" in payload["embeds"][0]["footer"]["text"]

    def test_embed_caption_none(self) -> None:
        post = self._make_post(caption=None)
        payloads = build_embeds(post)
        payload = payloads[0]
        assert "description" not in payload["embeds"][0]
