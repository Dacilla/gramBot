from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_db_path() -> str:
    return str(Path(__file__).resolve().parent.parent / "data" / "monitor.sqlite3")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_path: str = Field(default_factory=_default_db_path)
    discord_main_webhook_url: str = Field(default="")
    discord_test_webhook_url: str = Field(default="")
    discord_alert_webhook_url: str = Field(default="")
    check_interval_minutes: int = Field(default=45)
    check_jitter_minutes: int = Field(default=10)
    max_posts_per_profile_check: int = Field(default=3)
    max_notifications_per_profile_per_check: int = Field(default=2)
    log_level: str = Field(default="INFO")
    instagram_login_username: str = Field(default="")
    instagram_login_password: str = Field(default="")
    instagram_headless: bool = Field(default=True)
    instagram_proxy_url: str = Field(default="")

    @property
    def has_login_credentials(self) -> bool:
        return bool(self.instagram_login_username and self.instagram_login_password)


@dataclass
class InstagramPost:
    username: str
    shortcode: str
    url: str
    taken_at: Optional[datetime] = None
    caption: Optional[str] = None
    media_type: Optional[str] = None
    thumbnail_url: Optional[str] = None
    is_video: bool = False
    video_url: Optional[str] = None
    children: Optional[list[dict]] = None


@dataclass
class MonitoredProfile:
    username: str
    enabled: bool = True
    display_name: Optional[str] = None
    main_webhook_url: Optional[str] = None
    test_webhook_url: Optional[str] = None
    last_seen_shortcode: Optional[str] = None
    last_seen_taken_at: Optional[datetime] = None
    last_checked_at: Optional[datetime] = None
    last_success_at: Optional[datetime] = None
    last_error: Optional[str] = None
    added_at: Optional[datetime] = None
    added_by_discord_id: Optional[str] = None


@dataclass
class StoredPost:
    shortcode: str
    username: str
    post_url: str
    taken_at: Optional[datetime] = None
    caption: Optional[str] = None
    media_type: Optional[str] = None
    thumbnail_url: Optional[str] = None
    is_video: bool = False
    first_seen_at: Optional[datetime] = None
    notified_main_at: Optional[datetime] = None
    notified_test_at: Optional[datetime] = None
