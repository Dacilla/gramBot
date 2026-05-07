import sqlite3
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .config import get_settings
from .models import MonitoredProfile, StoredPost

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS monitored_profiles (
    username TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    display_name TEXT,
    main_webhook_url TEXT,
    test_webhook_url TEXT,
    last_seen_shortcode TEXT,
    last_seen_taken_at TEXT,
    last_checked_at TEXT,
    last_success_at TEXT,
    last_error TEXT,
    added_at TEXT NOT NULL,
    added_by_discord_id TEXT
);

CREATE TABLE IF NOT EXISTS posts (
    shortcode TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    post_url TEXT NOT NULL,
    taken_at TEXT,
    caption TEXT,
    media_type TEXT,
    thumbnail_url TEXT,
    is_video INTEGER,
    first_seen_at TEXT NOT NULL,
    notified_main_at TEXT,
    notified_test_at TEXT,
    FOREIGN KEY(username) REFERENCES monitored_profiles(username)
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _parse_dt(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            dt = datetime.strptime(value, fmt)
            return dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _fmt_dt(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def get_db_path() -> str:
    settings = get_settings()
    db_path = settings.database_path
    if not os.path.isabs(db_path):
        db_path = str(Path(__file__).resolve().parent.parent / db_path)
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    return db_path


def get_connection() -> sqlite3.Connection:
    db_path = get_db_path()
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    conn = get_connection()
    try:
        conn.executescript(SCHEMA_SQL)
        conn.commit()
    finally:
        conn.close()


def add_profile(
    username: str,
    baseline_shortcode: Optional[str] = None,
    display_name: Optional[str] = None,
    added_by_discord_id: Optional[str] = None,
) -> None:
    username = username.strip().lower()
    now = _fmt_dt(datetime.now(timezone.utc))
    conn = get_connection()
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO monitored_profiles
                (username, enabled, display_name, last_seen_shortcode,
                 added_at, added_by_discord_id)
            VALUES (?, 1, ?, ?, ?, ?)
            """,
            (username, display_name, baseline_shortcode, now, added_by_discord_id),
        )
        conn.commit()
    finally:
        conn.close()


def get_enabled_profiles() -> list[MonitoredProfile]:
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM monitored_profiles WHERE enabled = 1"
        ).fetchall()
        return [_row_to_monitored_profile(r) for r in rows]
    finally:
        conn.close()


def get_all_profiles() -> list[MonitoredProfile]:
    conn = get_connection()
    try:
        rows = conn.execute("SELECT * FROM monitored_profiles ORDER BY username").fetchall()
        return [_row_to_monitored_profile(r) for r in rows]
    finally:
        conn.close()


def get_profile(username: str) -> Optional[MonitoredProfile]:
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT * FROM monitored_profiles WHERE username = ?",
            (username.strip().lower(),),
        ).fetchone()
        if row is None:
            return None
        return _row_to_monitored_profile(row)
    finally:
        conn.close()


def update_profile_check(
    username: str,
    last_seen_shortcode: Optional[str] = None,
    last_seen_taken_at: Optional[datetime] = None,
    last_error: Optional[str] = None,
    success: bool = False,
) -> None:
    username = username.strip().lower()
    now = _fmt_dt(datetime.now(timezone.utc))
    conn = get_connection()
    try:
        if success:
            conn.execute(
                """
                UPDATE monitored_profiles
                SET last_seen_shortcode = COALESCE(?, last_seen_shortcode),
                    last_seen_taken_at = COALESCE(?, last_seen_taken_at),
                    last_checked_at = ?,
                    last_success_at = ?,
                    last_error = NULL
                WHERE username = ?
                """,
                (last_seen_shortcode, _fmt_dt(last_seen_taken_at), now, now, username),
            )
        else:
            conn.execute(
                """
                UPDATE monitored_profiles
                SET last_checked_at = ?,
                    last_error = ?
                WHERE username = ?
                """,
                (now, last_error, username),
            )
        conn.commit()
    finally:
        conn.close()


def disable_profile(username: str) -> None:
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE monitored_profiles SET enabled = 0 WHERE username = ?",
            (username.strip().lower(),),
        )
        conn.commit()
    finally:
        conn.close()


def enable_profile(username: str) -> None:
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE monitored_profiles SET enabled = 1 WHERE username = ?",
            (username.strip().lower(),),
        )
        conn.commit()
    finally:
        conn.close()


def delete_profile(username: str) -> None:
    conn = get_connection()
    try:
        conn.execute(
            "DELETE FROM posts WHERE username = ?",
            (username.strip().lower(),),
        )
        conn.execute(
            "DELETE FROM monitored_profiles WHERE username = ?",
            (username.strip().lower(),),
        )
        conn.commit()
    finally:
        conn.close()


def post_exists(shortcode: str) -> bool:
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT 1 FROM posts WHERE shortcode = ?", (shortcode,)
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def insert_post(stored: StoredPost) -> None:
    conn = get_connection()
    try:
        conn.execute(
            """
            INSERT OR IGNORE INTO posts
                (shortcode, username, post_url, taken_at, caption, media_type,
                 thumbnail_url, is_video, first_seen_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                stored.shortcode,
                stored.username,
                stored.post_url,
                _fmt_dt(stored.taken_at),
                stored.caption,
                stored.media_type,
                stored.thumbnail_url,
                1 if stored.is_video else 0,
                _fmt_dt(stored.first_seen_at or datetime.now(timezone.utc)),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def mark_notified_main(shortcode: str) -> None:
    now = _fmt_dt(datetime.now(timezone.utc))
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE posts SET notified_main_at = ? WHERE shortcode = ?",
            (now, shortcode),
        )
        conn.commit()
    finally:
        conn.close()


def mark_notified_test(shortcode: str) -> None:
    now = _fmt_dt(datetime.now(timezone.utc))
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE posts SET notified_test_at = ? WHERE shortcode = ?",
            (now, shortcode),
        )
        conn.commit()
    finally:
        conn.close()


def was_notified_main(shortcode: str) -> bool:
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT notified_main_at FROM posts WHERE shortcode = ?",
            (shortcode,),
        ).fetchone()
        return row is not None and row["notified_main_at"] is not None
    finally:
        conn.close()


def get_pending_notifications(username: str) -> list[StoredPost]:
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT * FROM posts
            WHERE username = ? AND notified_main_at IS NULL
            ORDER BY taken_at DESC
            """,
            (username.strip().lower(),),
        ).fetchall()
        return [_row_to_stored_post(r) for r in rows]
    finally:
        conn.close()


def get_recent_posts(username: str, limit: int = 10) -> list[StoredPost]:
    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT * FROM posts
            WHERE username = ?
            ORDER BY taken_at DESC
            LIMIT ?
            """,
            (username.strip().lower(), limit),
        ).fetchall()
        return [_row_to_stored_post(r) for r in rows]
    finally:
        conn.close()


def _row_to_monitored_profile(row: sqlite3.Row) -> MonitoredProfile:
    return MonitoredProfile(
        username=row["username"],
        enabled=bool(row["enabled"]),
        display_name=row["display_name"],
        main_webhook_url=row["main_webhook_url"],
        test_webhook_url=row["test_webhook_url"],
        last_seen_shortcode=row["last_seen_shortcode"],
        last_seen_taken_at=_parse_dt(row["last_seen_taken_at"]),
        last_checked_at=_parse_dt(row["last_checked_at"]),
        last_success_at=_parse_dt(row["last_success_at"]),
        last_error=row["last_error"],
        added_at=_parse_dt(row["added_at"]),
        added_by_discord_id=row["added_by_discord_id"],
    )


def _row_to_stored_post(row: sqlite3.Row) -> StoredPost:
    return StoredPost(
        shortcode=row["shortcode"],
        username=row["username"],
        post_url=row["post_url"],
        taken_at=_parse_dt(row["taken_at"]),
        caption=row["caption"],
        media_type=row["media_type"],
        thumbnail_url=row["thumbnail_url"],
        is_video=bool(row["is_video"]),
        first_seen_at=_parse_dt(row["first_seen_at"]),
        notified_main_at=_parse_dt(row["notified_main_at"]),
        notified_test_at=_parse_dt(row["notified_test_at"]),
    )
