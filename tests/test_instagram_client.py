from types import SimpleNamespace

import pytest

from app.instagram_client import (
    InstagramAuthError,
    InstagramClient,
    InstagramNotFoundError,
    InstagramPrivateError,
    _is_pinned,
    _parse_node,
    _pick_image_url,
)
from app.models import InstagramPost, MonitoredProfile, Settings
from app.monitor import (
    _alerted_errors,
    _try_fetch_with_auto_login,
    check_all_profiles,
)


def _profile_settings(**overrides):
    base = dict(
        max_posts_per_profile_check=2,
        max_notifications_per_profile_per_check=1,
        discord_alert_webhook_url="",
        has_login_credentials=False,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


class _FakeClient:
    """Minimal async-context-manager client used by monitor tests."""

    def __init__(self, fetch_impl) -> None:
        self._fetch = fetch_impl
        self.auto_login_calls = 0
        self.entered = False
        self.exited = False
        self.fetch_calls: list[tuple[str, int]] = []

    async def __aenter__(self) -> "_FakeClient":
        self.entered = True
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        self.exited = True

    async def fetch_latest_posts(self, username: str, count: int = 3, backfill_to=None, **kwargs):
        self.fetch_calls.append((username, count))
        return await self._fetch(username, count, backfill_to=backfill_to)

    async def auto_login(self) -> bool:
        self.auto_login_calls += 1
        return True


def _enable_profile(monkeypatch, username: str) -> None:
    monkeypatch.setattr(
        "app.monitor.get_enabled_profiles",
        lambda: [MonitoredProfile(username=username)],
    )


def _track_updates(monkeypatch) -> list[dict]:
    updates: list[dict] = []
    monkeypatch.setattr(
        "app.monitor.update_profile_check",
        lambda username, **kwargs: updates.append({"username": username, **kwargs}),
    )
    return updates


async def _always_empty_posts(_username, _count, **_kw):
    return []


@pytest.mark.asyncio
async def test_check_all_profiles_returns_ok_on_not_found(monkeypatch) -> None:
    async def raise_not_found(_u, _c, **_kw):
        raise InstagramNotFoundError("Profile @nobody not found (no user in response)")

    _enable_profile(monkeypatch, "nobody")
    monkeypatch.setattr("app.monitor.get_settings", lambda: _profile_settings())
    updates = _track_updates(monkeypatch)
    monkeypatch.setattr(
        "app.monitor.InstagramClient",
        lambda: _FakeClient(raise_not_found),
    )

    _alerted_errors.clear()
    results = await check_all_profiles()

    assert results == {"nobody": "ok (0 new)"}
    assert updates[0]["last_error"] == "Profile @nobody not found (no user in response)"
    assert updates[0]["success"] is False


@pytest.mark.asyncio
async def test_check_all_profiles_writes_real_error_on_401(monkeypatch) -> None:
    async def raise_auth(_u, _c, **_kw):
        raise InstagramAuthError(
            "HTTP 401 from Instagram — session expired or revoked; "
            "re-inject cookies via login.py"
        )

    _enable_profile(monkeypatch, "xombrav")
    monkeypatch.setattr("app.monitor.get_settings", lambda: _profile_settings())
    updates = _track_updates(monkeypatch)
    monkeypatch.setattr(
        "app.monitor.InstagramClient",
        lambda: _FakeClient(raise_auth),
    )

    _alerted_errors.clear()
    results = await check_all_profiles()

    assert results == {"xombrav": "ok (0 new)"}
    assert updates[0]["username"] == "xombrav"
    assert updates[0]["last_error"].startswith("HTTP 401 from Instagram")
    assert updates[0]["success"] is False


@pytest.mark.asyncio
async def test_check_all_profiles_sends_alert_on_401_when_webhook_configured(monkeypatch) -> None:
    async def raise_auth(_u, _c, **_kw):
        raise InstagramAuthError("HTTP 401 from Instagram — session expired")

    alerts: list[dict] = []

    async def fake_send(payload, target="main"):
        alerts.append({"payload": payload, "target": target})
        return True

    _enable_profile(monkeypatch, "xombrav")
    monkeypatch.setattr(
        "app.monitor.get_settings",
        lambda: _profile_settings(discord_alert_webhook_url="https://discord.example/alert"),
    )
    _track_updates(monkeypatch)
    monkeypatch.setattr("app.monitor.send_webhook", fake_send)
    monkeypatch.setattr(
        "app.monitor.InstagramClient",
        lambda: _FakeClient(raise_auth),
    )

    _alerted_errors.clear()
    results = await check_all_profiles()

    assert results == {"xombrav": "ok (0 new)"}
    assert len(alerts) == 1
    assert alerts[0]["target"] == "alert"
    assert "@xombrav" in alerts[0]["payload"]["content"]
    assert "HTTP 401" in alerts[0]["payload"]["content"]


@pytest.mark.asyncio
async def test_check_all_profiles_dedupes_alert(monkeypatch) -> None:
    call_count = {"n": 0}

    async def raise_auth(_u, _c, **_kw):
        call_count["n"] += 1
        raise InstagramAuthError("HTTP 401 from Instagram — session expired")

    alerts: list[dict] = []

    async def fake_send(payload, target="main"):
        alerts.append({"target": target})
        return True

    _enable_profile(monkeypatch, "xombrav")
    monkeypatch.setattr(
        "app.monitor.get_settings",
        lambda: _profile_settings(discord_alert_webhook_url="https://discord.example/alert"),
    )
    monkeypatch.setattr("app.monitor.update_profile_check", lambda *a, **k: None)
    monkeypatch.setattr("app.monitor.send_webhook", fake_send)
    monkeypatch.setattr(
        "app.monitor.InstagramClient",
        lambda: _FakeClient(raise_auth),
    )

    _alerted_errors.clear()
    await check_all_profiles()
    await check_all_profiles()
    await check_all_profiles()

    assert len(alerts) == 1


@pytest.mark.asyncio
async def test_check_all_profiles_writes_error_for_private(monkeypatch) -> None:
    async def raise_private(username, _c, **_kw):
        raise InstagramPrivateError(f"Profile @{username} is private")

    _enable_profile(monkeypatch, "locked")
    monkeypatch.setattr("app.monitor.get_settings", lambda: _profile_settings())
    updates = _track_updates(monkeypatch)
    monkeypatch.setattr(
        "app.monitor.InstagramClient",
        lambda: _FakeClient(raise_private),
    )

    _alerted_errors.clear()
    results = await check_all_profiles()

    assert results == {"locked": "ok (0 new)"}
    assert updates[0]["last_error"] == "Profile @locked is private"


@pytest.mark.asyncio
async def test_check_all_profiles_passes_through_to_client_with_count(monkeypatch) -> None:
    _enable_profile(monkeypatch, "testuser")
    monkeypatch.setattr("app.monitor.get_settings", lambda: _profile_settings())
    updates = _track_updates(monkeypatch)
    client = _FakeClient(_always_empty_posts)
    monkeypatch.setattr("app.monitor.InstagramClient", lambda: client)

    await check_all_profiles()

    assert client.entered is True
    assert client.exited is True
    assert client.fetch_calls == [("testuser", 2)]
    # No posts -> "last_error: No posts returned", but no panic.
    assert updates == [{"username": "testuser", "last_error": "No posts returned"}]


# --- New auto-login behaviour ----------------------------------------------


@pytest.mark.asyncio
async def test_try_fetch_with_auto_login_attempts_once_then_retries(monkeypatch) -> None:
    """On auth failure with credentials configured, auto_login is invoked
    exactly once and the fetch is retried at most once. State reset happens
    at the start of each check_all_profiles cycle.
    """
    import app.monitor as monitor_mod

    state = {"calls": 0}

    async def fetch(_u, _c, **_kw):
        state["calls"] += 1
        if state["calls"] == 1:
            raise InstagramAuthError("HTTP 401")
        return [InstagramPost(username="feed", shortcode="ABC", url="https://ig/p/ABC/")]

    client = _FakeClient(fetch)

    monkeypatch.setattr(
        "app.monitor.get_settings",
        lambda: _profile_settings(has_login_credentials=True),
    )
    # Reset global for hermetic test
    monitor_mod._auto_login_attempted = False

    posts = await _try_fetch_with_auto_login(client, "feed", 3)

    assert len(posts) == 1
    assert client.auto_login_calls == 1
    assert client.fetch_calls == [("feed", 3), ("feed", 3)]
    assert monitor_mod._auto_login_attempted is True


@pytest.mark.asyncio
async def test_try_fetch_with_auto_login_skipped_without_credentials(monkeypatch) -> None:
    import app.monitor as monitor_mod

    async def fetch(_u, _c, **_kw):
        raise InstagramAuthError("HTTP 401")

    client = _FakeClient(fetch)

    monkeypatch.setattr(
        "app.monitor.get_settings",
        lambda: _profile_settings(has_login_credentials=False),
    )
    monitor_mod._auto_login_attempted = False

    with pytest.raises(InstagramAuthError):
        await _try_fetch_with_auto_login(client, "feed", 3)

    assert client.auto_login_calls == 0


@pytest.mark.asyncio
async def test_try_fetch_with_auto_login_only_attempts_once_per_cycle(monkeypatch) -> None:
    """Second consecutive auth failure within the same cycle should NOT
    trigger another auto_login attempt — it just re-raises.
    """
    import app.monitor as monitor_mod

    client = _FakeClient(lambda _u, _c, **_kw: (_ for _ in ()).throw(
        InstagramAuthError("HTTP 401")
    ))

    monkeypatch.setattr(
        "app.monitor.get_settings",
        lambda: _profile_settings(has_login_credentials=True),
    )
    monitor_mod._auto_login_attempted = False

    with pytest.raises(InstagramAuthError):
        await _try_fetch_with_auto_login(client, "u1", 3)
    with pytest.raises(InstagramAuthError):
        await _try_fetch_with_auto_login(client, "u2", 3)

    assert client.auto_login_calls == 1


@pytest.mark.asyncio
async def test_check_all_profiles_resets_auto_login_attempted_each_cycle(monkeypatch) -> None:
    """A second call to check_all_profiles attempts auto_login again."""

    async def fetch(_u, _c, **_kw):
        # Fail auth on every call.
        raise InstagramAuthError("HTTP 401 — expired")

    _enable_profile(monkeypatch, "xombrav")
    monkeypatch.setattr(
        "app.monitor.get_settings",
        lambda: _profile_settings(
            has_login_credentials=True,
            discord_alert_webhook_url="https://example/x",
        ),
    )
    monkeypatch.setattr("app.monitor.update_profile_check", lambda *a, **k: None)

    async def fake_send(payload, target="main"):
        return True
    monkeypatch.setattr("app.monitor.send_webhook", fake_send)

    client = _FakeClient(fetch)
    monkeypatch.setattr("app.monitor.InstagramClient", lambda: client)

    _alerted_errors.clear()
    await check_all_profiles()
    first_attempts = client.auto_login_calls
    await check_all_profiles()
    second_attempts = client.auto_login_calls

    assert first_attempts == 1, "auto_login should fire once per cycle"
    assert second_attempts == 2


# --- InstagramClient construction & lifecycle --------------------------------


@pytest.mark.asyncio
async def test_instagram_client_uses_crawlee_pool(monkeypatch, temp_db: str) -> None:
    """InstagramClient builds a crawlee BrowserPool lazily inside __aenter__,
    persists cookies to data/browser-data/, and tears down on __aexit__.
    """
    pool_events: list[str] = []

    class FakePool:
        def __init__(self) -> None:
            pool_events.append("init")
            self.entered = False
            self.exited = False

        async def __aenter__(self):
            self.entered = True
            pool_events.append("enter")
            return self

        async def __aexit__(self, *exc):
            self.exited = True
            pool_events.append("exit")

        @staticmethod
        def post_page_create_hook(hook):
            return hook

        async def new_page(self):
            raise AssertionError("new_page not exercised in this test")

    def fake_with_default_plugin(**_kwargs):
        return FakePool()

    settings = Settings(database_path=temp_db, instagram_login_username="tester")
    monkeypatch.setattr("app.instagram_client.get_settings", lambda: settings)
    monkeypatch.setattr("app.instagram_client._CRAWLEE_AVAILABLE", True)
    monkeypatch.setattr("app.instagram_client.BrowserPool", type("B", (), {
        "with_default_plugin": staticmethod(fake_with_default_plugin),
    }))

    async with InstagramClient() as client:
        assert pool_events == ["init", "enter"]
        # Closing the user-installed close() should propagate to pool.__aexit__
        await client.close()
        assert "exit" in pool_events
        assert client._pool is None


def test_settings_drops_dead_session_file(tmp_path, monkeypatch) -> None:
    # Force credentials empty so the assertion is hermetic regardless of .env
    monkeypatch.setenv("INSTAGRAM_LOGIN_USERNAME", "")
    monkeypatch.setenv("INSTAGRAM_LOGIN_PASSWORD", "")
    s = Settings(database_path=str(tmp_path / "monitor.sqlite3"))
    assert not hasattr(s, "session_file_path")
    assert not hasattr(s, "instagram_session_file")
    assert s.has_login_credentials is False
    assert s.instagram_headless is True
    assert s.instagram_proxy_url == ""

# --- Instagram v1-shape response parser --------------------------------------


def _v1_video_node():
    return {
        "code": "Da_83C2i-_V",
        "taken_at": 1784517817,
        "media_type": 2,
        "product_type": "clips",
        "caption": {"text": "Witnessing history. \n\n#FIFAWorldCup @oakleymeta"},
        "image_versions2": {
            "candidates": [
                {"url": "https://cdn/low.jpg", "width": 480, "height": 854},
                {"url": "https://cdn/high.jpg", "width": 720, "height": 1279},
            ]
        },
        "video_versions": [
            {"url": "https://cdn/high.mp4", "width": 720, "height": 1279},
            {"url": "https://cdn/low.mp4", "width": 480, "height": 854},
        ],
        "timeline_pinned_user_ids": [],
    }


def _v1_image_node():
    return {
        "code": "Da_IMG123",
        "taken_at": 1784517900,
        "media_type": 1,
        "caption": None,
        "image_versions2": {
            "candidates": [
                {"url": "https://cdn/img.jpg", "width": 1080, "height": 1920},
            ]
        },
        "timeline_pinned_user_ids": [],
    }


def _v1_carousel_node():
    return {
        "code": "Da_CARA456",
        "taken_at": 1784518000,
        "media_type": 8,
        "caption": {"text": "Album"},
        "image_versions2": {"candidates": [{"url": "https://cdn/cover.jpg", "width": 1080, "height": 1080}]},
        "carousel_media": [
            {"media_type": 1, "image_versions2": {"candidates": [{"url": "https://cdn/c1.jpg", "width": 1080, "height": 1080}]}},
            {"media_type": 2, "image_versions2": {"candidates": [{"url": "https://cdn/c2.jpg", "width": 720, "height": 1080}]}, "video_versions": [{"url": "https://cdn/c2.mp4"}]},
        ],
        "timeline_pinned_user_ids": [],
    }


def test_parse_node_v1_video():
    node = _v1_video_node()
    post = _parse_node(node, "instagram")
    assert post.shortcode == "Da_83C2i-_V"
    assert post.url == "https://www.instagram.com/p/Da_83C2i-_V/"
    assert post.media_type == "video"
    assert post.is_video is True
    assert post.video_url == "https://cdn/high.mp4"
    # Picks highest-resolution candidate
    assert post.thumbnail_url == "https://cdn/high.jpg"
    assert post.taken_at is not None
    assert post.taken_at.year == 2026
    assert post.caption == "Witnessing history. \n\n#FIFAWorldCup @oakleymeta"
    assert post.children is None


def test_parse_node_v1_image_no_caption():
    node = _v1_image_node()
    post = _parse_node(node, "feed")
    assert post.shortcode == "Da_IMG123"
    assert post.media_type == "image"
    assert post.is_video is False
    assert post.video_url is None
    assert post.thumbnail_url == "https://cdn/img.jpg"
    assert post.caption is None


def test_parse_node_v1_carousel_builds_children():
    node = _v1_carousel_node()
    post = _parse_node(node, "feed")
    assert post.media_type == "carousel"
    assert post.children is not None
    assert len(post.children) == 2
    assert post.children[0]["display_url"] == "https://cdn/c1.jpg"
    assert post.children[0]["is_video"] is False
    assert post.children[1]["display_url"] == "https://cdn/c2.jpg"
    assert post.children[1]["is_video"] is True
    assert post.children[1]["video_url"] == "https://cdn/c2.mp4"


def test_parse_node_legacy_shortcode_fallback():
    # If only legacy `shortcode` + `edge_media_to_caption` are present, parse still works.
    node = {
        "shortcode": "LegAcY123",
        "taken_at_timestamp": 1784517000,
        "__typename": "GraphVideo",
        "is_video": True,
        "display_url": "https://cdn/legacy.jpg",
        "video_url": "https://cdn/legacy.mp4",
        "edge_media_to_caption": {"edges": [{"node": {"text": "old shape"}}]},
        "pinned_for_users": [],
    }
    post = _parse_node(node, "user")
    assert post.shortcode == "LegAcY123"
    assert post.media_type == "video"
    assert post.is_video is True
    assert post.thumbnail_url == "https://cdn/legacy.jpg"
    assert post.video_url == "https://cdn/legacy.mp4"
    assert post.caption == "old shape"


def test_is_pinned_v1_and_legacy():
    assert _is_pinned({"timeline_pinned_user_ids": [123456]}) is True
    assert _is_pinned({"timeline_pinned_user_ids": []}) is False
    assert _is_pinned({"pinned_for_users": [{"id": 1}]}) is True
    assert _is_pinned({"pinned_for_users": []}) is False
    assert _is_pinned({}) is False


def test_pick_image_url_picks_highest_resolution():
    iv = {
        "image_versions2": {
            "candidates": [
                {"url": "https://cdn/lo.jpg", "width": 480, "height": 854},
                {"url": "https://cdn/hi.jpg", "width": 1080, "height": 1920},
                {"url": "https://cdn/mid.jpg", "width": 720, "height": 1280},
            ]
        }
    }
    assert _pick_image_url(iv) == "https://cdn/hi.jpg"


def test_pick_image_url_legacy_fallback():
    assert _pick_image_url({"display_url": "https://cdn/x.jpg"}) == "https://cdn/x.jpg"
    assert _pick_image_url({"thumbnail_src": "https://cdn/y.jpg"}) == "https://cdn/y.jpg"
    assert _pick_image_url({}) is None


# --- Backfill behaviour -------------------------------------------------------


@pytest.mark.asyncio
async def test_check_all_profiles_first_cycle_passes_backfill_to(monkeypatch) -> None:
    """First call to check_all_profiles passes the profile's last_seen_shortcode
    as backfill_to; subsequent calls pass None instead."""
    import app.monitor as monitor_mod

    _enable_profile(monkeypatch, "feed")
    monkeypatch.setattr("app.monitor.get_settings", lambda: _profile_settings())
    _track_updates(monkeypatch)

    received: list[tuple[str, int, object]] = []

    async def fetch(username, count, backfill_to=None):
        received.append((username, count, backfill_to))
        return []

    client = _FakeClient(fetch)
    monkeypatch.setattr("app.monitor.InstagramClient", lambda: client)
    monkeypatch.setattr(
        "app.monitor.get_enabled_profiles",
        lambda: [MonitoredProfile(username="feed", last_seen_shortcode="OLDPOST")],
    )

    monitor_mod._backfill_done = False
    await check_all_profiles()
    # First cycle: backfill_to should be "OLDPOST"
    assert received[0] == ("feed", 2, "OLDPOST")
    # After the first cycle completes, _backfill_done should now be True
    assert monitor_mod._backfill_done is True
    # Second call: steady-state, backfill_to should be None
    await check_all_profiles()
    assert received[1] == ("feed", 2, None)
    # Cleanup for other tests
    monitor_mod._backfill_done = False


@pytest.mark.asyncio
async def test_check_all_profiles_later_cycles_dont_backfill(monkeypatch) -> None:
    """When _backfill_done is True on entry, cycles pass backfill_to=None."""
    import app.monitor as monitor_mod

    _enable_profile(monkeypatch, "u")
    monkeypatch.setattr("app.monitor.get_settings", lambda: _profile_settings())
    _track_updates(monkeypatch)

    received: list[object] = []

    async def fetch(_u, _c, backfill_to=None):
        received.append(backfill_to)
        return []

    client = _FakeClient(fetch)
    monkeypatch.setattr("app.monitor.InstagramClient", lambda: client)
    monkeypatch.setattr(
        "app.monitor.get_enabled_profiles",
        lambda: [MonitoredProfile(username="u", last_seen_shortcode="OLD")],
    )

    monitor_mod._backfill_done = True
    await check_all_profiles()
    assert received == [None]
    # backfill_done stays True for subsequent cycles
    await check_all_profiles()
    assert received == [None, None]
