"""The browser-tool executor: model tool calls run by playwright-mcp on the trial's own Chromium.

playwright-mcp attaches to the browser the benchmark started (over CDP), so screenshots, page conditions and
state samples see the page the agent works on. :class:`BrowserTools` offers the tools of one interface
profile, runs one model call at a time under the action gate, and returns the text the model gets: the call's
result followed by the page snapshot, expanded, settled and capped.

Around the bare tool call the executor adds a few fixes a person at the browser would not need: a navigation
that never finishes is cleared, a file chooser is closed (no task uploads files), a "Leave site?" dialog the
browser accepted is mentioned in the result, a click its own label intercepts is made with the mouse, and the
browser's current page follows the tab the tool server reports as current.
"""
from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Sequence

from duplexcua.api import ToolSpec
from duplexcua.envs.web import snapshot as S
from duplexcua.envs.web.click_fallback import INTERCEPTED, click_fallback
from duplexcua.envs.web.interface import DEFAULT_PROFILE, GENERIC_LOADING_MARKERS, PROFILES, Interface
from duplexcua.envs.web.snapshot import MODAL_STATE, observation_fields, page_state

__all__ = ["BrowserTools", "CallResult", "DEFAULT_PROFILE", "MODAL_STATE", "PROFILES", "STATE_CHANGING",
           "call_tool", "observation_fields", "page_state"]

SERVER_COMMAND = "playwright-mcp"
SERVER_LOG = "playwright-mcp.log"  # the server's stderr, inside the work directory
CDP_PORT = 9222
TOOL_TIMEOUT_S = 60.0
INITIAL_SETTLE_S = 10.0  # how long the start page may keep loading
NAVIGATE_ERROR_CHARS = 500

NAVIGATE_TOOL = "browser_navigate"
CLICK_TOOL = "browser_click"
EVALUATE_TOOL = "browser_evaluate"
FILE_UPLOAD_TOOL = "browser_file_upload"

FILE_CHOOSER = "[File chooser]"  # modal-state line of an open file chooser
STUCK_NAVIGATION = "waiting for navigation to finish"  # an action waits for a navigation that never ends
ENTER_TIMEOUT = 'press("Enter")'  # the submitting key press itself timed out (same cause)
# Clears the pending-navigation flag without touching the page (a same-document history update).
CLEAR_NAVIGATION = {"function": "() => history.replaceState(history.state, '', location.href)"}
FILE_CHOOSER_NOTE = "### Note\n- A file chooser opened and was closed by the harness: file upload is not available.\n"
LEAVE_NOTE = ("### Note\n- The page asked \"Leave site? Changes you made may not be saved.\" and the harness accepted it: "
              "the page was left.\n")
PAGE_URL = re.compile(r"^- Page URL: (\S+)", re.M)
CURRENT_TAB = re.compile(r"^- \d+: \(current\) \[.*\]\((\S+)\)\s*$", re.M)  # the current row of a tab listing
TAB_ROW = re.compile(r"^- (\d+): (\(current\) )?\[.*\]\((\S+)\)\s*$", re.M)  # every row of a tab listing

# Tools that may change page or application state (an upper bound). Navigation, hover, waiting and reading are
# not counted. Tools no profile offers are listed for completeness.
STATE_CHANGING = frozenset({
    "browser_click", "browser_type", "browser_fill_form", "browser_select_option", "browser_press_key",
    "browser_handle_dialog", "browser_drag", "browser_drop", "browser_file_upload", "browser_evaluate",
    "browser_run_code_unsafe"})


@dataclass(frozen=True)
class CallResult:
    """What one model tool call produced.

    ``text`` is the tool message the model gets. ``rejected`` is true when the call never reached the browser
    (arguments that are not a JSON object, an unknown tool); ``text`` is then the error. ``arguments`` are the
    decoded arguments, or the raw text when they could not be decoded or are empty.
    """

    text: str
    rejected: bool
    arguments: Any = None


async def call_tool(session: Any, timeout: float, name: str, args: dict) -> tuple[str, bool]:
    """Call one tool on an MCP session; returns ``(result text, is error)``. A protocol error becomes an error
    text, except a closed connection, which is raised."""
    from mcp import MCPError
    from mcp.types import CONNECTION_CLOSED

    try:
        result = await session.call_tool(name, args, read_timeout_seconds=timeout)
    except MCPError as exc:
        if exc.code == CONNECTION_CLOSED:
            raise
        return f"{S.ERROR_HEADER}\n{exc.error.message}", True
    text = "\n".join(c.text for c in (result.content or []) if getattr(c, "text", None))
    if getattr(result, "is_error", False) and not S.is_error_text(text):
        text = f"{S.ERROR_HEADER}\n" + text
    return text, S.is_error_text(text)


class BrowserTools:
    """Browser tools for one trial.

    Use :meth:`session` around the trial; inside it ``specs``, ``start_url`` and ``start_text`` are set and
    :meth:`run_call` executes model calls. Set ``on_click_fallback`` to receive a report of every click
    fallback check; the fallback runs only when it is set.
    """

    STATE_CHANGING = STATE_CHANGING

    def __init__(self, profile: str = DEFAULT_PROFILE, *, cdp_port: int = CDP_PORT,
                 server_args: Sequence[str] = (), server_log: str | Path | None = None) -> None:
        """``cdp_port``: the DevTools port when the browser given to :meth:`session` does not know its own.
        ``server_args``: extra command-line arguments for playwright-mcp. ``server_log``: where its stderr
        is appended, instead of ``playwright-mcp.log`` in the work directory."""
        if profile not in PROFILES:
            raise ValueError(f"unknown interface profile {profile!r}")
        self.profile = profile
        self.click_fallback: bool = PROFILES[profile].click_fallback
        self.cdp_port = cdp_port
        self.server_args = tuple(server_args)
        self.server_log = server_log
        self.tool_timeout = TOOL_TIMEOUT_S
        self.on_click_fallback: Callable[[dict], None] | None = None
        self.specs: tuple[ToolSpec, ...] = ()
        self.start_url = ""
        self.start_text = ""
        self._names: frozenset[str] = frozenset()
        self._iface: Interface | None = None
        self._browser: Any = None
        self._mcp: Any = None
        self._work: Path | None = None

    # ------------------------------------------------------------------ session

    @contextlib.asynccontextmanager
    async def session(self, browser: Any, work_dir: str | Path, app: Any = None) -> AsyncIterator["BrowserTools"]:
        """Run playwright-mcp attached to ``browser`` for the whole trial.

        ``work_dir`` is the directory the server works in and writes its snapshot files to; it is created when
        missing. ``app`` may define ``LOADING_MARKERS`` and ``is_loading(snapshot)`` (see :class:`Interface`).
        On entry the server navigates to the URL the browser is at, and the first snapshot is settled.
        """
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        # Absolute: the server runs inside this directory and would take a relative path for one below it.
        work = Path(work_dir).absolute()
        work.mkdir(parents=True, exist_ok=True)
        port = getattr(browser, "cdp_port", None) or self.cdp_port
        params = StdioServerParameters(command=SERVER_COMMAND, cwd=str(work), args=[
            "--cdp-endpoint", f"http://127.0.0.1:{port}", "--output-dir", str(work), *self.server_args])
        with open(self.server_log or work / SERVER_LOG, "a") as errlog:
            async with stdio_client(params, errlog=errlog) as (read, write), ClientSession(read, write) as mcp:
                async with self.attached(mcp, browser, work, app):
                    yield self

    @contextlib.asynccontextmanager
    async def attached(self, mcp: Any, browser: Any, work_dir: str | Path,
                       app: Any = None) -> AsyncIterator["BrowserTools"]:
        """:meth:`session` on an MCP client session that is already connected to a tool server."""
        markers = getattr(app, "LOADING_MARKERS", GENERIC_LOADING_MARKERS)
        self._iface = Interface(self.profile, app, markers)
        self._browser = browser
        self._work = Path(work_dir)
        await mcp.initialize()
        listed = (await mcp.list_tools()).tools
        self.specs = self._iface.filter_tools(
            [ToolSpec(tool.name, tool.description or "", tool.input_schema) for tool in listed])
        self._names = frozenset(spec.name for spec in self.specs)
        self._mcp = mcp
        self.start_url = browser.page.url
        text, failed = await self._call(NAVIGATE_TOOL, {"url": self.start_url})
        if failed:
            raise RuntimeError(f"navigate to {self.start_url} failed: {text[:NAVIGATE_ERROR_CHARS]}")
        self.start_text = await self._iface.settle(self._iface.inline_snapshot(text, self._work), self._call,
                                                   self._work, INITIAL_SETTLE_S)
        await browser.wait_loaded()
        try:
            yield self
        finally:
            self._mcp = None

    # ------------------------------------------------------------------ calls

    async def run_call(self, name: str, arguments: str, started: Callable[[str, dict], None],
                       finished: Callable[[str, str | None, bool, str | None], Awaitable[bool]]) -> CallResult:
        """Run one model tool call and return what the model gets.

        A call with arguments that are not a JSON object, or for a tool that is not offered, is rejected
        without reaching the browser and without ``started`` / ``finished``. Any other call is announced with
        ``started(name, args)`` and then runs holding the browser's action gate, which is released only after
        ``await finished(name, error, dialog_open, locator)`` returned; ``error`` is the result text of a failed
        call, else None; ``locator`` is how the tool server addressed the element of a successful click. A call whose element target is not a snapshot reference is announced and finished like a
        failed call, although the browser never sees it. After the gate is released, a snapshot is taken when
        the result has none, a loading page is given time to render, and the caps are applied. The return
        value of ``finished`` does not change any of this.
        """
        reached: list[dict] = []

        async def act(args: dict) -> str:
            reached.append(args)
            started(name, args)
            async with self._browser.gate:
                text, failed = await self._call(name, args)
                locator = S.clicked_locator(text) if name == CLICK_TOOL and not failed else None
                await finished(name, text if failed else None, MODAL_STATE in text, locator)
            return text

        text = await self._iface.run_call(name, arguments, self._names, act, self._call, self._work)
        return CallResult(text, rejected=not reached, arguments=_decoded(arguments) or arguments)

    async def _transport(self, name: str, args: dict) -> tuple[str, bool]:
        return await call_tool(self._mcp, self.tool_timeout, name, args)

    async def _call(self, name: str, args: dict) -> tuple[str, bool]:
        """One tool call with the target check and the fixes of the profile; ``(result text, is error)``."""
        profile = self._iface.profile
        rejected = self._iface.check_targets(args)
        if rejected:
            return rejected, True
        seen_dialogs = len(self._browser.dialog_events)
        text, failed = await self._transport(name, args)
        left = [event for _, event in self._browser.dialog_events[seen_dialogs:]
                if event["type"] == "beforeunload" and event["accepted"]]
        if left:  # the browser accepted it: say so, before the page state
            head, sep, rest = text.partition(S.PAGE_HEADER)
            text = f"{head.rstrip()}\n{LEAVE_NOTE}" + (sep + rest if sep else "")
        if profile.harness_fixes:
            if failed and STUCK_NAVIGATION in text:  # clear, then retry once: the model sees a single call
                await self._transport(EVALUATE_TOOL, CLEAR_NAVIGATION)
                text, failed = await self._transport(name, args)
            elif failed and ENTER_TIMEOUT in text:  # keep the error; spare the next call its wait
                await self._transport(EVALUATE_TOOL, CLEAR_NAVIGATION)
            elif (failed and name == CLICK_TOOL and INTERCEPTED in text and profile.click_fallback
                  and self.on_click_fallback):
                text, failed = await click_fallback(
                    args, text, call=self._transport, browser=self._browser,
                    inline=lambda result: self._iface.inline_snapshot(result, self._work),
                    report=self.on_click_fallback)
            if FILE_CHOOSER in text:
                text = await self._close_file_chooser(text)
        self._follow_tab(text)
        return text, failed

    async def _close_file_chooser(self, text: str) -> str:
        """Cancel the chooser; keep the call's own result, then the note, then the page state after it."""
        head = re.split(rf"{S.PAGE_HEADER}|{MODAL_STATE}|{S.SNAPSHOT_HEADER}", text, maxsplit=1)[0].rstrip()
        after, _ = await self._transport(FILE_UPLOAD_TOOL, {})
        state = re.search(rf"{S.PAGE_HEADER}|{S.SNAPSHOT_HEADER}", after)
        return f"{head}\n{FILE_CHOOSER_NOTE}" + (after[state.start():] if state else "")

    def _follow_tab(self, text: str) -> None:
        """Point the browser at the tab the tool server reports as current: the result's page URL, or the
        current row of a tab listing. When several tabs, or none, are at that URL the active page is unknown
        until a later result names one."""
        match = PAGE_URL.search(text) or CURRENT_TAB.search(text)
        if not match or self._browser.context is None:
            return
        url = match.group(1)
        pages = [page for page in self._browser.context.pages if not page.is_closed()]
        same = [page for page in pages if page.url == url]
        rows = TAB_ROW.findall(text)
        # A tab listing that matches the open tabs one to one (both follow creation order) names the current
        # one even among tabs at the same URL.
        if len(same) > 1 and len(rows) == len(pages) and all(row[2] == page.url for row, page in zip(rows, pages)):
            same = [page for row, page in zip(rows, pages) if row[1]]
        self._browser.set_synced(len(same) == 1)
        if same:
            self._browser.page = same[-1]


def _decoded(arguments: Any) -> dict | None:
    try:
        return S.parse_arguments(arguments)
    except (TypeError, ValueError):
        return None
