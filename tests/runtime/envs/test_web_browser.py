"""The trial browser's bookkeeping, without a real browser."""
import asyncio
import time
from types import SimpleNamespace

import pytest

from duplexcua.envs.web import browser as B


class Page:
    def __init__(self, url="http://notes.test/"):
        self.url, self.closed = url, False
        self.main_frame = object()
        self.handlers = {}

    def on(self, event, handler):
        self.handlers[event] = handler

    def is_closed(self):
        return self.closed


def browser_with(*pages):
    browser = B.Browser()
    browser.context = SimpleNamespace(pages=list(pages))
    for page in pages:
        browser._watch(page)
    return browser


def test_chrome_path_from_environment(monkeypatch):
    monkeypatch.delenv(B.CHROME_ENV, raising=False)
    assert B.chrome_path() == "/ms-playwright/chromium-1246/chrome-linux64/chrome"
    monkeypatch.setenv("DUPLEXCUA_WEB_CHROME", "/opt/chrome")
    assert B.chrome_path() == "/opt/chrome"


def test_newest_tab_is_current_and_a_closed_tab_falls_back():
    first, second = Page("http://notes.test/a"), Page("http://notes.test/b")
    browser = browser_with(first, second)
    assert browser.page is second and browser.active_page() is second
    assert browser.page_key(first) == (1, 0) and browser.page_key(second) == (2, 0)
    second.handlers["framenavigated"](second.main_frame)
    second.handlers["framenavigated"](object())  # a child frame does not count
    assert browser.page_key(second) == (2, 1) and browser.page_key(Page()) == (None, None)
    second.closed = True
    assert browser.active_page() is None
    second.handlers["close"](second)
    assert browser.page is first and browser.active_page() is first


def test_unmatched_tab_makes_the_active_page_unknown_for_a_while(monkeypatch):
    browser = browser_with(Page())
    browser.set_synced(False)
    since = browser.unsynced
    browser.set_synced(False)
    assert browser.unsynced == since and browser.active_page() is None
    monkeypatch.setattr(B.time, "monotonic", lambda: since + B.UNSYNCED_MAX_S + 0.1)
    assert browser.active_page() is browser.page
    browser.set_synced(True)
    assert browser.unsynced is None


def dialog(kind, page):
    accepted = []

    async def accept():
        accepted.append(kind)
    return SimpleNamespace(type=kind, message="Sure?", page=page, accept=accept), accepted


@pytest.mark.parametrize("kind, accepts", [("beforeunload", True), ("confirm", False), ("alert", False)])
def test_dialogs(kind, accepts):
    page = Page()
    browser = browser_with(page)
    seen = []
    browser.on_dialog = seen.append

    async def go():
        box, accepted = dialog(kind, page)
        page.handlers["dialog"](box)
        await asyncio.sleep(0)
        return accepted

    accepted = asyncio.run(go())
    event = {"type": kind, "message": "Sure?", "url": page.url, "accepted": accepts}
    assert seen == [event] and [e for _, e in browser.dialog_events] == [event]
    assert accepted == ([kind] if accepts else [])


class Request:
    def __init__(self, url="http://notes.test/api", kind="fetch"):
        self.url, self.resource_type = url, kind




def test_settle_waits_for_requests_but_not_for_event_streams():
    page = Page()
    browser = browser_with(page)
    page.handlers["request"](Request(kind="eventsource"))
    page.handlers["request"](Request("http://notes.test/user/events"))
    assert browser.inflight == {}
    browser.last_activity -= 10

    async def idle():
        start = time.monotonic()
        await browser.settle()
        return time.monotonic() - start

    assert asyncio.run(idle()) < 0.3
    pending = Request()
    page.handlers["request"](pending)

    async def busy_then_done():
        start = time.monotonic()
        asyncio.get_running_loop().call_later(0.2, page.handlers["requestfinished"], pending)
        await browser.settle()
        return time.monotonic() - start

    assert 0.2 + B.IDLE_WINDOW_S <= asyncio.run(busy_then_done()) < B.SETTLE_CAP_S
    page.handlers["request"](Request())
    assert asyncio.run(idle()) >= B.SETTLE_CAP_S  # a request that never ends: the cap


def test_screenshot_retries(tmp_path):
    page = Page()
    attempts = []

    async def screenshot(type):
        attempts.append(type)
        if len(attempts) < 3:
            raise B.PlaywrightError("page is navigating")
        return b"png"
    page.screenshot = screenshot
    browser = browser_with(page)
    path = asyncio.run(browser.screenshot(str(tmp_path / "shot.png")))
    assert open(path, "rb").read() == b"png" and attempts == ["png"] * 3


def test_media_state_without_a_page():
    page = Page()
    page.closed = True
    assert asyncio.run(browser_with(page).media_state()) == {"error": "no open page"}
