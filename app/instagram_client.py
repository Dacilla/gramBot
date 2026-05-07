import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from instaloader import Instaloader, Profile, Post, ProfileNotExistsException

from .config import get_settings
from .models import InstagramPost

logger = logging.getLogger("igmonitor.instagram")


class InstagramClient:
    def __init__(self) -> None:
        settings = get_settings()
        self._loader = Instaloader(
            download_pictures=False,
            download_videos=False,
            download_video_thumbnails=False,
            download_geotags=False,
            download_comments=False,
            save_metadata=False,
            compress_json=False,
            max_connection_attempts=3,
        )
        self._session_file = settings.session_file_path
        self._try_login(settings.instagram_login_username)

    def _try_login(self, username: str) -> None:
        if not username:
            return
        session_path = Path(self._session_file)
        if session_path.exists():
            try:
                self._loader.load_session_from_file(username, str(session_path))
                logger.info("Loaded Instaloader session for %s", username)
                return
            except Exception:
                logger.warning("Failed to load session file, will use anonymous access")

    def fetch_latest_posts(
        self, username: str, count: int = 3
    ) -> list[InstagramPost]:
        username = username.strip().lower()
        logger.debug("Fetching up to %d posts for @%s", count, username)

        try:
            profile = Profile.from_username(self._loader.context, username)
        except ProfileNotExistsException:
            logger.warning("Profile @%s does not exist", username)
            return []

        posts: list[InstagramPost] = []
        for idx, post in enumerate(profile.get_posts()):
            if idx >= count:
                break
            try:
                posts.append(self._post_to_dataclass(post, username))
            except Exception:
                logger.exception("Failed to parse post %s for @%s", post.shortcode, username)
        return posts

    def _post_to_dataclass(self, post: Post, username: str) -> InstagramPost:
        taken_at: Optional[datetime] = None
        if post.date_utc is not None:
            taken_at = post.date_utc.replace(tzinfo=timezone.utc)

        caption: Optional[str] = None
        if post.caption:
            caption = post.caption[:2000]

        thumbnail_url: Optional[str] = None
        if post.url:
            thumbnail_url = post.url

        is_video = post.is_video

        media_type = "video" if is_video else "image"
        if post.typename == "GraphSidecar":
            media_type = "carousel"

        return InstagramPost(
            username=username,
            shortcode=post.shortcode,
            url=f"https://www.instagram.com/p/{post.shortcode}/",
            taken_at=taken_at,
            caption=caption,
            media_type=media_type,
            thumbnail_url=thumbnail_url,
            is_video=is_video,
        )
