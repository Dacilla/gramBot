import sqlite3
from datetime import datetime, timezone

from app import db as db_module


class TestInitDb:
    def test_creates_tables(self, mock_settings, temp_db: str) -> None:
        db_module.init_db()
        conn = sqlite3.connect(temp_db)
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        table_names = {r[0] for r in tables}
        assert "monitored_profiles" in table_names
        assert "posts" in table_names
        assert "settings" in table_names
        conn.close()


class TestProfileOperations:
    def test_add_and_get_profile(self, mock_settings, temp_db: str) -> None:
        db_module.init_db()
        db_module.add_profile("test_user", baseline_shortcode="xyz", display_name="Test")
        profiles = db_module.get_all_profiles()
        assert len(profiles) == 1
        p = profiles[0]
        assert p.username == "test_user"
        assert p.enabled is True
        assert p.display_name == "Test"
        assert p.last_seen_shortcode == "xyz"

    def test_get_profile_by_username(self, mock_settings, temp_db: str) -> None:
        db_module.init_db()
        db_module.add_profile("test_user")
        p = db_module.get_profile("test_user")
        assert p is not None
        assert p.username == "test_user"
        assert db_module.get_profile("nonexistent") is None

    def test_enabled_profiles_filter(self, mock_settings, temp_db: str) -> None:
        db_module.init_db()
        db_module.add_profile("user1")
        db_module.add_profile("user2")
        db_module.disable_profile("user2")
        enabled = db_module.get_enabled_profiles()
        assert len(enabled) == 1
        assert enabled[0].username == "user1"

    def test_disable_and_enable(self, mock_settings, temp_db: str) -> None:
        db_module.init_db()
        db_module.add_profile("user1")
        db_module.disable_profile("user1")
        assert db_module.get_profile("user1").enabled is False
        db_module.enable_profile("user1")
        assert db_module.get_profile("user1").enabled is True

    def test_delete_profile_removes_posts(self, mock_settings, temp_db: str) -> None:
        db_module.init_db()
        db_module.add_profile("user1")

        from app.models import StoredPost
        post = StoredPost(
            shortcode="abc", username="user1",
            post_url="https://www.instagram.com/p/abc/",
            first_seen_at=datetime.now(timezone.utc),
        )
        db_module.insert_post(post)
        assert db_module.post_exists("abc") is True

        db_module.delete_profile("user1")
        assert db_module.get_profile("user1") is None
        assert db_module.post_exists("abc") is False


class TestPostOperations:
    def test_insert_and_exists(self, mock_settings, temp_db: str) -> None:
        db_module.init_db()
        db_module.add_profile("user1")
        from app.models import StoredPost
        post = StoredPost(
            shortcode="xyz", username="user1",
            post_url="https://www.instagram.com/p/xyz/",
            caption="hello", media_type="image",
            thumbnail_url="http://example.com/thumb.jpg",
            is_video=False,
            first_seen_at=datetime.now(timezone.utc),
        )
        db_module.insert_post(post)
        assert db_module.post_exists("xyz") is True
        assert db_module.post_exists("nonexistent") is False

    def test_duplicate_insert_ignored(self, mock_settings, temp_db: str) -> None:
        db_module.init_db()
        db_module.add_profile("user1")
        from app.models import StoredPost
        post = StoredPost(
            shortcode="dup", username="user1",
            post_url="https://www.instagram.com/p/dup/",
            first_seen_at=datetime.now(timezone.utc),
        )
        db_module.insert_post(post)
        db_module.insert_post(post)
        assert db_module.post_exists("dup") is True

    def test_mark_notified_main(self, mock_settings, temp_db: str) -> None:
        db_module.init_db()
        db_module.add_profile("user1")
        from app.models import StoredPost
        post = StoredPost(
            shortcode="noti", username="user1",
            post_url="https://www.instagram.com/p/noti/",
            first_seen_at=datetime.now(timezone.utc),
        )
        db_module.insert_post(post)
        assert db_module.was_notified_main("noti") is False
        db_module.mark_notified_main("noti")
        assert db_module.was_notified_main("noti") is True

    def test_mark_notified_test(self, mock_settings, temp_db: str) -> None:
        db_module.init_db()
        db_module.add_profile("user1")
        from app.models import StoredPost
        post = StoredPost(
            shortcode="testp", username="user1",
            post_url="https://www.instagram.com/p/testp/",
            first_seen_at=datetime.now(timezone.utc),
        )
        db_module.insert_post(post)
        db_module.mark_notified_test("testp")

    def test_get_pending_notifications(self, mock_settings, temp_db: str) -> None:
        db_module.init_db()
        db_module.add_profile("user1")
        from app.models import StoredPost
        now = datetime.now(timezone.utc)
        for sc in ["p1", "p2", "p3"]:
            p = StoredPost(
                shortcode=sc, username="user1",
                post_url=f"https://www.instagram.com/p/{sc}/",
                first_seen_at=now,
            )
            db_module.insert_post(p)
        db_module.mark_notified_main("p2")
        pending = db_module.get_pending_notifications("user1")
        assert len(pending) == 2
        shortcodes = {p.shortcode for p in pending}
        assert "p1" in shortcodes
        assert "p3" in shortcodes

    def test_get_recent_posts(self, mock_settings, temp_db: str) -> None:
        db_module.init_db()
        db_module.add_profile("user1")
        from app.models import StoredPost
        now = datetime.now(timezone.utc)
        for sc in ["a", "b", "c", "d", "e"]:
            p = StoredPost(
                shortcode=sc, username="user1",
                post_url=f"https://www.instagram.com/p/{sc}/",
                taken_at=now,
                first_seen_at=now,
            )
            db_module.insert_post(p)
        recent = db_module.get_recent_posts("user1", limit=3)
        assert len(recent) == 3


class TestUpdateProfileCheck:
    def test_update_success(self, mock_settings, temp_db: str) -> None:
        db_module.init_db()
        db_module.add_profile("user1")
        ts = datetime(2026, 1, 1, tzinfo=timezone.utc)
        db_module.update_profile_check(
            "user1",
            last_seen_shortcode="new_sc",
            last_seen_taken_at=ts,
            success=True,
        )
        p = db_module.get_profile("user1")
        assert p.last_seen_shortcode == "new_sc"
        assert p.last_success_at is not None

    def test_update_error(self, mock_settings, temp_db: str) -> None:
        db_module.init_db()
        db_module.add_profile("user1")
        db_module.update_profile_check("user1", last_error="Test error", success=False)
        p = db_module.get_profile("user1")
        assert p.last_error == "Test error"
        assert p.last_checked_at is not None
