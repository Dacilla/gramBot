from typing import Optional

from .models import InstagramPost

MAX_CAPTION_LENGTH = 500
MAX_EMBEDS_PER_MESSAGE = 10


def build_embeds(post: InstagramPost) -> list[dict]:
    """Return one or more webhook payloads for this post.

    Carousels with >10 images are split across multiple messages so
    every image gets sent. Each payload is a complete webhook body
    (``{"content": None, "embeds": [...]}``).
    """
    description = _format_caption(post.caption)

    timestamp_str: Optional[str] = None
    if post.taken_at is not None:
        timestamp_str = post.taken_at.isoformat()

    children = post.children
    if not children:
        return [_single_payload(post, description, timestamp_str)]

    total = len(children)
    payloads: list[dict] = []

    for offset in range(0, total, MAX_EMBEDS_PER_MESSAGE):
        chunk = children[offset : offset + MAX_EMBEDS_PER_MESSAGE]
        embeds: list[dict] = []

        for i, child in enumerate(chunk):
            idx = offset + i + 1
            embed = _base_embed(post, idx, total)
            if child_url := child.get("display_url"):
                embed["image"] = {"url": child_url}

            child_type = "video" if child.get("is_video") else "image"
            embed["footer"]["text"] = f"Instagram monitor | {child_type}"

            if idx == 1 and description:
                embed["description"] = description
            if idx == 1 and timestamp_str:
                embed["timestamp"] = timestamp_str

            embeds.append(embed)

        # If more images remain after this chunk, note it on the last embed
        remaining = total - (offset + len(chunk))
        if remaining > 0 and embeds:
            embeds[-1]["footer"]["text"] += (
                f" | +{remaining} more on Instagram"
            )

        payloads.append({"content": None, "embeds": embeds})

    return payloads


def _single_payload(
    post: InstagramPost,
    description: Optional[str],
    timestamp_str: Optional[str],
) -> dict:
    media_type_label = "video" if post.is_video else "image"

    embed = _base_embed(post, 1, 1)
    if post.is_video:
        embed["title"] = "New Instagram video"
    if post.thumbnail_url:
        embed["image"] = {"url": post.thumbnail_url}

    if description:
        embed["description"] = description
    if timestamp_str:
        embed["timestamp"] = timestamp_str
    embed["footer"]["text"] = f"Instagram monitor | {media_type_label}"

    return {"content": None, "embeds": [embed]}


def _base_embed(post: InstagramPost, idx: int, total: int) -> dict:
    if total > 1:
        title = f"New {total}-image album"
    else:
        title = "New Instagram upload"
    return {
        "author": {
            "name": f"@{post.username}",
            "url": f"https://www.instagram.com/{post.username}/",
        },
        "title": title,
        "url": post.url,
        "footer": {
            "text": "Instagram monitor",
        },
    }


def _format_caption(caption: Optional[str]) -> Optional[str]:
    if not caption:
        return None

    text = " ".join(caption.split())
    if len(text) > MAX_CAPTION_LENGTH:
        text = text[: MAX_CAPTION_LENGTH - 1].rstrip() + "\u2026"
    return text
