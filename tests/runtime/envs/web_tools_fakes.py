"""Stand-ins for the tool server and the browser, for tests of the browser-tool executor. Everything is
invented: the page is a notebook application at ``http://notes.test``."""
import asyncio
import contextlib
from types import SimpleNamespace

START_URL = "http://notes.test/pages"
TOOL_NAMES = ("browser_snapshot", "browser_click", "browser_type", "browser_press_key", "browser_navigate",
              "browser_find", "browser_tabs", "browser_evaluate", "browser_file_upload", "browser_drag")
SELECTOR_DOC = "Exact target element reference from the page snapshot, or a unique element selector"


def page_text(url=START_URL, title="Pages"):
    return f"### Page\n- Page URL: {url}\n- Page Title: {title}\n"


def snapshot_text(body='- heading "Pages" [ref=e2]', url=START_URL):
    return f"{page_text(url)}### Snapshot\n```yaml\n{body}\n```\n"


def listed_tools():
    schema = {"$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
              "properties": {"target": {"type": "string", "description": SELECTOR_DOC}}}
    return [SimpleNamespace(name=name, description=f"{name}: {SELECTOR_DOC}.", input_schema=schema)
            for name in TOOL_NAMES]


class FakeServer:
    """An MCP client session whose tool results are scripted.

    ``script`` is a list of answers, used in order after the start page: a text, a ``(text, is_error)`` pair,
    or a callable ``(name, args) -> text or pair``. When the script is used up, ``browser_snapshot`` answers
    with ``default_snapshot`` and anything else fails the test.
    """

    def __init__(self, script=(), start=None, default_snapshot=None):
        self.script = list(script)
        self.start = snapshot_text() if start is None else start
        self.default_snapshot = snapshot_text() if default_snapshot is None else default_snapshot
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def initialize(self):
        return None

    async def list_tools(self):
        return SimpleNamespace(tools=listed_tools())

    async def call_tool(self, name, args, read_timeout_seconds=None):
        self.calls.append((name, args))
        if len(self.calls) == 1:
            answer = self.start
        elif self.script:
            answer = self.script.pop(0)
        elif name == "browser_snapshot":
            answer = self.default_snapshot
        else:
            raise AssertionError(f"unscripted call {name} {args}")
        if callable(answer):
            answer = answer(name, args)
        text, is_error = answer if isinstance(answer, tuple) else (answer, False)
        return SimpleNamespace(content=[SimpleNamespace(text=text)], is_error=is_error)


class FakePage:
    def __init__(self, url):
        self.url = url
        self.clicks = []
        self.mouse = SimpleNamespace(click=self._click)

    async def _click(self, x, y):
        self.clicks.append((x, y))

    def is_closed(self):
        return False


class FakeBrowser:
    def __init__(self, urls=(START_URL,)):
        pages = [FakePage(url) for url in urls]
        self.context = SimpleNamespace(pages=pages)
        self.page = pages[0]
        self.gate = asyncio.Lock()
        self.dialog_events = []
        self.synced = []
        self.gate_held = []  # whether the gate was held at each settle / dialog check
        self.settled = 0

    def active_page(self):
        return self.page

    def set_synced(self, ok):
        self.synced.append(ok)

    async def settle(self):
        self.settled += 1

    async def wait_loaded(self):
        return None

    def effects(self):
        """What the executor did to the browser."""
        return {"page": self.context.pages.index(self.page), "synced": list(self.synced),
                "clicks": [page.clicks for page in self.context.pages], "settled": self.settled}


@contextlib.contextmanager
def patched_server(monkeypatch, server):
    """Make the stdio client and client session of the ``mcp`` package hand out ``server``."""
    import mcp
    import mcp.client.stdio

    @contextlib.asynccontextmanager
    async def stdio_client(params, errlog=None):
        server.params = params
        yield None, None

    monkeypatch.setattr(mcp.client.stdio, "stdio_client", stdio_client)
    monkeypatch.setattr(mcp, "ClientSession", lambda read, write: server)
    yield server
