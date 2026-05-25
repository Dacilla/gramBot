from types import SimpleNamespace

import pytest

from app.instagram_client import InstagramClient, _launch_browser_context
from app.models import MonitoredProfile, Settings
from app.monitor import check_all_profiles


class FakeLocator:
    def __init__(self, count: int) -> None:
        self._count = count

    async def count(self) -> int:
        return self._count


class FakePage:
    def __init__(self, login_count: int = 0) -> None:
        self._login_count = login_count
        self.closed = False

    async def goto(self, *_args, **_kwargs) -> None:
        return None

    async def wait_for_timeout(self, *_args, **_kwargs) -> None:
        return None

    def locator(self, _selector: str) -> FakeLocator:
        return FakeLocator(self._login_count)

    async def close(self) -> None:
        self.closed = True


class FakeContext:
    def __init__(self) -> None:
        self.closed = False
        self.pages: list[FakePage] = []

    async def new_page(self) -> FakePage:
        page = FakePage()
        self.pages.append(page)
        return page

    async def close(self) -> None:
        self.closed = True


class FakeChromium:
    def __init__(
        self,
        context: FakeContext | None = None,
        error: Exception | None = None,
        errors: list[Exception] | None = None,
    ) -> None:
        self._context = context
        self._error = error
        self._errors = errors or []
        self.launch_calls: list[dict] = []

    async def launch_persistent_context(self, **kwargs) -> FakeContext:
        self.launch_calls.append(kwargs)
        if self._errors:
            raise self._errors.pop(0)
        if self._error is not None:
            raise self._error
        assert self._context is not None
        return self._context


class FakePlaywright:
    def __init__(self, chromium: FakeChromium) -> None:
        self.chromium = chromium
        self.stopped = False

    async def stop(self) -> None:
        self.stopped = True


class FakeStarter:
    def __init__(self, playwright: FakePlaywright) -> None:
        self._playwright = playwright

    async def start(self) -> FakePlaywright:
        return self._playwright


@pytest.mark.asyncio
async def test_instagram_client_closes_context_and_playwright(monkeypatch, temp_db: str) -> None:
    fake_context = FakeContext()
    fake_playwright = FakePlaywright(FakeChromium(context=fake_context))
    settings = Settings(database_path=temp_db, instagram_login_username="tester")

    monkeypatch.setattr("app.instagram_client.get_settings", lambda: settings)
    monkeypatch.setattr(
        "app.instagram_client.async_playwright",
        lambda: FakeStarter(fake_playwright),
    )

    client = InstagramClient()
    ctx = await client._get_ctx()

    assert ctx is fake_context
    assert fake_playwright.chromium.launch_calls

    await client.close()

    assert fake_context.closed is True
    assert fake_playwright.stopped is True
    assert client._ctx is None
    assert client._playwright is None


@pytest.mark.asyncio
async def test_instagram_client_stops_playwright_when_launch_fails(monkeypatch, temp_db: str) -> None:
    fake_playwright = FakePlaywright(FakeChromium(error=RuntimeError("boom")))
    settings = Settings(database_path=temp_db)

    monkeypatch.setattr("app.instagram_client.get_settings", lambda: settings)
    monkeypatch.setattr(
        "app.instagram_client.async_playwright",
        lambda: FakeStarter(fake_playwright),
    )

    client = InstagramClient()

    with pytest.raises(RuntimeError, match="boom"):
        await client._get_ctx()

    assert fake_playwright.stopped is True
    assert client._ctx is None
    assert client._playwright is None


@pytest.mark.asyncio
async def test_launch_browser_context_falls_back_to_cached_executable(monkeypatch) -> None:
    fake_context = FakeContext()
    fake_playwright = FakePlaywright(
        FakeChromium(
            context=fake_context,
            errors=[RuntimeError("Executable doesn't exist at /missing/chrome")],
        )
    )

    monkeypatch.setattr(
        "app.instagram_client._find_fallback_chromium_executable",
        lambda: "/home/alex/.cache/ms-playwright/chromium-1217/chrome-linux64/chrome",
    )

    ctx = await _launch_browser_context(
        fake_playwright,
        "/tmp/browser-data",
        args=["--no-sandbox"],
    )

    assert ctx is fake_context
    assert len(fake_playwright.chromium.launch_calls) == 2
    assert "executable_path" not in fake_playwright.chromium.launch_calls[0]
    assert fake_playwright.chromium.launch_calls[1]["executable_path"] == (
        "/home/alex/.cache/ms-playwright/chromium-1217/chrome-linux64/chrome"
    )


@pytest.mark.asyncio
async def test_check_all_profiles_closes_instagram_client(monkeypatch) -> None:
    class FakeClient:
        instances: list["FakeClient"] = []

        def __init__(self) -> None:
            self.entered = False
            self.exited = False
            self.fetch_calls: list[tuple[str, int]] = []
            self.__class__.instances.append(self)

        async def __aenter__(self) -> "FakeClient":
            self.entered = True
            return self

        async def __aexit__(self, exc_type, exc, tb) -> None:
            self.exited = True

        async def fetch_latest_posts(self, username: str, count: int = 3) -> list:
            self.fetch_calls.append((username, count))
            return []

    updates: list[dict] = []
    monkeypatch.setattr("app.monitor.get_settings", lambda: SimpleNamespace(
        max_posts_per_profile_check=2,
        max_notifications_per_profile_per_check=1,
    ))
    monkeypatch.setattr(
        "app.monitor.get_enabled_profiles",
        lambda: [MonitoredProfile(username="testuser")],
    )
    monkeypatch.setattr("app.monitor.update_profile_check", lambda username, **kwargs: updates.append({
        "username": username,
        **kwargs,
    }))
    monkeypatch.setattr("app.monitor.InstagramClient", FakeClient)

    results = await check_all_profiles()

    assert results == {"testuser": "ok (0 new)"}
    assert FakeClient.instances[0].entered is True
    assert FakeClient.instances[0].exited is True
    assert FakeClient.instances[0].fetch_calls == [("testuser", 2)]
    assert updates == [{"username": "testuser", "last_error": "No posts returned"}]
