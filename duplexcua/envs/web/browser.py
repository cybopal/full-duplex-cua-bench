"""The Chromium a Web trial runs in: fixed viewport, tab tracking, network settle, screenshots, native dialogs.

One :class:`Browser` serves one trial. It launches a persistent context that the browser-tool server
(playwright-mcp) shares over the DevTools protocol (CDP), so both sides see the same pages. The kernel chooses
the DevTools port, so browsers that share a host never compete for one.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
import time
from typing import Any, Callable

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

CHROME_ENV = "DUPLEXCUA_WEB_CHROME"  # path of the Chromium executable
DEFAULT_CHROME_PATH = "/ms-playwright/chromium-1246/chrome-linux64/chrome"
WIDTH, HEIGHT = 1280, 800
LOCALE = "en-US"
TIMEZONE = "UTC"
DEVICE_SCALE_FACTOR = 1
PROFILE_DIR_PREFIX = "duplexcua-chrome-"
PORT_FILE = "DevToolsActivePort"  # Chromium writes the port of its DevTools endpoint here, inside the profile
PORT_FILE_TIMEOUT_S = 30.0

SETTLE_CAP_S = 1.5  # wait for network idle after an action, at most this long
IDLE_WINDOW_S = 0.5  # "network idle": no request in flight for this long
SETTLE_POLL_S = 0.05
STALE_REQUEST_S = 5.0  # a request in flight longer than this never reports completion (redirects, iframes)
LOAD_TIMEOUT_MS = 15000  # wait_loaded: how long to wait for the page's "load" event
UNSYNCED_MAX_S = 10.0  # an unmatched tab switch makes the active page unknown for at most this long

SCREENSHOT_TRIES = 3
SCREENSHOT_RETRY_S = 0.3

# Long-lived requests that never finish and must not count as network activity (an event stream served
# through a shared worker never reports the completion of the worker's script request to the page).
IGNORED_RESOURCE_TYPES = frozenset({"eventsource", "websocket"})
IGNORED_URL_PARTS = ("/user/events", "sharedworker")

# Reads the one visible video player of the page without touching it.
MEDIA_STATE_JS = """() => {
            const videos = [...document.querySelectorAll('video')].filter(v => {
                const r = v.getBoundingClientRect(), s = getComputedStyle(v);
                return r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden';
            });
            const base = {page_url: location.href, document_title: document.title,
                          player_count: videos.length};
            if (videos.length !== 1) return {...base, error: 'expected one visible video player'};
            const v = videos[0], player = v.closest('.video-js')?.player;
            const tracks = Array.from(player?.textTracks?.() || v.textTracks).map(t => ({
                kind: t.kind, label: t.label, language: t.language, mode: t.mode
            }));
            return {...base, currentTime: v.currentTime, paused: v.paused, ended: v.ended,
                readyState: v.readyState, currentSrc: v.currentSrc,
                player_source: player?.currentSource?.()?.src || null,
                text_tracks: tracks,
                selected_subtitle_tracks: tracks.filter(t =>
                    ['subtitles', 'captions'].includes(t.kind) && t.mode === 'showing')};
        }"""


def chrome_path() -> str:
    """The Chromium executable: ``DUPLEXCUA_WEB_CHROME``, else the path inside the evaluation image."""
    return os.environ.get(CHROME_ENV, DEFAULT_CHROME_PATH)


class Browser:
    """Headless Chromium for one trial.

    ``page`` is the tab the agent works in: the newest tab opened, or the newest one still open after the
    current tab closed; a browser-tool executor may point it at another tab. ``gate`` is the action gate: every
    agent action holds it while it runs, and so does the user simulator's last check before speaking, so no
    action runs between that check and its decision.
    """

    def __init__(self) -> None:
        self._pw = self.context = self.page = None
        self._profile_dir: str | None = None  # the browser profile of this start, removed in close()
        self.cdp_port = 0  # the DevTools port, known after start()
        self.inflight: dict[Any, float] = {}  # request -> monotonic start
        self.last_activity = time.monotonic()
        # (monotonic time, {"type", "message", "url", "accepted"}) of every native dialog
        self.dialog_events: list[tuple[float, dict[str, Any]]] = []
        self.on_dialog: Callable[[dict[str, Any]], None] | None = None  # called with each dialog event
        self.gate = asyncio.Lock()
        self.unsynced: float | None = None  # since when the active tab is unknown (monotonic)
        self._ids: dict[Any, int] = {}  # page -> stable id
        self._navs: dict[Any, int] = {}  # page -> main-frame navigation count

    async def start(self) -> Any:
        """Launch Chromium, install the accessibility helpers and return the first page."""
        from duplexcua.envs.web.apps.accessibility import install as install_accessibility

        self._pw = await async_playwright().start()
        # A CDP client works in the browser's default context, so ours must be that one.
        self._profile_dir = tempfile.mkdtemp(prefix=PROFILE_DIR_PREFIX)
        self.context = await self._pw.chromium.launch_persistent_context(
            self._profile_dir, headless=True, executable_path=chrome_path(), args=["--remote-debugging-port=0"],
            viewport={"width": WIDTH, "height": HEIGHT}, device_scale_factor=DEVICE_SCALE_FACTOR, locale=LOCALE,
            timezone_id=TIMEZONE)
        self.cdp_port = await self._devtools_port(self._profile_dir)
        await install_accessibility(self.context)
        self.context.on("page", self._on_page)
        self._watch(self.context.pages[0])
        return self.page

    @staticmethod
    async def _devtools_port(profile_dir: str) -> int:
        """The port Chromium's DevTools endpoint listens on."""
        deadline = time.monotonic() + PORT_FILE_TIMEOUT_S
        while True:
            try:
                with open(os.path.join(profile_dir, PORT_FILE)) as handle:
                    return int(handle.readline())
            except (OSError, ValueError):
                if time.monotonic() > deadline:
                    raise RuntimeError("Chromium did not open its DevTools endpoint") from None
            await asyncio.sleep(SETTLE_POLL_S)

    def _on_page(self, page: Any) -> None:
        # A link that opens a new tab: continue in the newest tab.
        self._watch(page)

    def _watch(self, page: Any) -> None:
        self.page = page
        self._ids.setdefault(page, len(self._ids) + 1)
        self._navs.setdefault(page, 0)
        page.on("framenavigated", lambda frame: self._navigated(page, frame))
        page.on("close", self._on_close)
        page.on("request", self._req_start)
        page.on("requestfinished", self._req_end)
        page.on("requestfailed", self._req_end)
        page.on("dialog", self._on_dialog)

    def _navigated(self, page: Any, frame: Any) -> None:
        if frame == page.main_frame:  # also same-document navigations and reloads
            self._navs[page] += 1

    def _on_close(self, page: Any) -> None:
        """The current tab closed: continue in the newest tab still open."""
        if page is self.page:
            still_open = [p for p in self.context.pages if not p.is_closed()]
            if still_open:
                self.page = still_open[-1]

    def active_page(self) -> Any | None:
        """The page the agent works in now, or None while that is not known: the page is closed, or a tab
        switch could not be matched to one page less than ``UNSYNCED_MAX_S`` ago (after that the best guess,
        ``page``, is used again)."""
        page = self.page
        if self.unsynced is not None and time.monotonic() - self.unsynced < UNSYNCED_MAX_S:
            return None
        return None if page is None or page.is_closed() else page

    def set_synced(self, ok: bool) -> None:
        """Record whether the last browser-tool result named exactly one tab. The unknown period starts at
        the first unmatched result and ends with the next matched one."""
        if ok:
            self.unsynced = None
        elif self.unsynced is None:
            self.unsynced = time.monotonic()

    def page_key(self, page: Any) -> tuple[int | None, int | None]:
        """``(page id, main-frame navigation count)``: changes with a tab switch, a navigation or a reload."""
        return self._ids.get(page), self._navs.get(page)

    def _on_dialog(self, dialog: Any) -> None:
        """Record a native dialog and decide who answers it.

        A "Leave site?" (``beforeunload``) dialog is accepted here, because the browser-tool server does not
        race a navigation against it and would wait for its timeout; every other dialog is left to the agent.
        """
        accept = dialog.type == "beforeunload"
        try:
            url = dialog.page.url if dialog.page else None
        except Exception:
            url = None
        event = {"type": dialog.type, "message": dialog.message, "url": url, "accepted": accept}
        self.dialog_events.append((time.monotonic(), event))
        if self.on_dialog:
            self.on_dialog(event)
        if accept:
            asyncio.ensure_future(dialog.accept())

    def _req_start(self, request: Any) -> None:
        if (request.resource_type not in IGNORED_RESOURCE_TYPES
                and not any(part in request.url for part in IGNORED_URL_PARTS)):
            self.inflight[request] = self.last_activity = time.monotonic()

    def _req_end(self, request: Any) -> None:
        if self.inflight.pop(request, None) is not None:
            self.last_activity = time.monotonic()

    async def settle(self) -> None:
        """Return at network idle (no request in flight for ``IDLE_WINDOW_S``) or after ``SETTLE_CAP_S``,
        whichever comes first."""
        start = time.monotonic()
        await asyncio.sleep(SETTLE_POLL_S)
        while time.monotonic() - start < SETTLE_CAP_S:
            now = time.monotonic()
            busy = any(now - began < STALE_REQUEST_S for began in self.inflight.values())
            if not busy and now - self.last_activity >= IDLE_WINDOW_S:
                return
            await asyncio.sleep(SETTLE_POLL_S)

    async def wait_loaded(self, timeout_ms: int = LOAD_TIMEOUT_MS) -> None:
        """Wait for the page's "load" event (at most ``timeout_ms``), then :meth:`settle`. Playwright's own
        network-idle state is not used: some applications keep a connection open forever."""
        try:
            await self.page.wait_for_load_state("load", timeout=timeout_ms)
        except PlaywrightError:
            pass
        await self.settle()

    async def screenshot_png(self) -> bytes:
        """A PNG of the current page's viewport."""
        for attempt in range(SCREENSHOT_TRIES):
            try:
                return await self.page.screenshot(type="png")
            except PlaywrightError:
                if attempt == SCREENSHOT_TRIES - 1:
                    raise
                await asyncio.sleep(SCREENSHOT_RETRY_S)
        raise AssertionError("unreachable")

    async def screenshot(self, path: str) -> str:
        """Save a PNG of the current page's viewport to ``path`` and return ``path``."""
        data = await self.screenshot_png()
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    async def media_state(self) -> dict[str, Any]:
        """The state of the current page's visible video player, read in one script run; it never plays,
        pauses, seeks or selects a track.

        Reads the current tab, or the newest open tab when that one was closed. Several visible players are
        ambiguous and reported as an error. For a Video.js player the logical source and subtitle tracks are
        reported, also for blob media.
        """
        page = self.page
        if page is None or page.is_closed():
            pages = [p for p in self.context.pages if not p.is_closed()] if self.context else []
            page = pages[-1] if pages else None
        if page is None:
            return {"error": "no open page"}
        return await page.evaluate(MEDIA_STATE_JS)

    async def close(self) -> None:
        """Close the browser and Playwright and remove the browser profile; errors while closing are ignored."""
        for closer in (self.context and self.context.close, self._pw and self._pw.stop):
            if closer:
                try:
                    await closer()
                except Exception:
                    pass
        if self._profile_dir is not None:
            # one profile per trial: a process that runs many trials must not leave them behind
            shutil.rmtree(self._profile_dir, ignore_errors=True)
            self._profile_dir = None
