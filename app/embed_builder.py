from typing import Optional

from .models import InstagramPost

MAX_CAPTION_LENGTH = 500


def build_embed(post: InstagramPost) -> dict:
    description = _format_caption(post.caption)

    timestamp_str: Optional[str] = None
    if post.taken_at is not None:
        timestamp_str = post.taken_at.isoformat()

    embed: dict = {
        "author": {
            "name": f"@{post.username}",
            "url": f"https://www.instagram.com/{post.username}/",
        },
        "title": "New Instagram upload",
        "url": post.url,
        "footer": {
            "text": "Instagram monitor",
        },
    }

    if description:
        embed["description"] = description

    if timestamp_str:
        embed["timestamp"] = timestamp_str

    media_type_label = post.media_type or ("video" if post.is_video else "image")
    embed["footer"]["text"] = f"Instagram monitor | {media_type_label}"

    if post.thumbnail_url:
        embed["thumbnail"] = {"url": post.thumbnail_url}

    return {
        "content": None,
        "embeds": [embed],
    }


def _format_caption(caption: Optional[str]) -> Optional[str]:
    if not caption:
        return None

    text = " ".join(caption.split())
    if len(text) > MAX_CAPTION_LENGTH:
        text = text[: MAX_CAPTION_LENGTH - 1].rstrip() + "\u2026"
    return text
