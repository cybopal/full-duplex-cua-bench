"""The browser of a Web trial as part of the environment: Chromium and the browser-tool server in a container.

The environment package carries a browser image with the pinned Chromium and playwright-mcp. For every trial
:class:`BrowserContainer` starts one container from it; inside, Chromium runs with the benchmark's viewport,
locale and time zone, and the tool server is attached to it. The trial process connects from the host:

* :class:`ContainerBrowser` attaches to Chromium's DevTools endpoint for the benchmark's own work on the
  page (sign-in, page conditions, screenshots, dialogs). It is a :class:`~duplexcua.envs.web.browser.Browser`
  in every other respect.
* :class:`ContainerBrowserTools` talks to the tool server over its HTTP transport instead of starting one on
  the host. The tool calls, their results and the snapshots are those of the same server.

The container uses the host's network: the DevTools endpoint and the tool server listen on the loopback
interface only, on ports the kernel gives them, and the browser reaches the applications where the host does.
Any number of trials can therefore run on one host at once. The trial's tool directory is
mounted at its own path, so the files the tool server writes (snapshots, downloads) and the paths in its
results are valid on both sides.

Setting ``DUPLEXCUA_WEB_CHROME`` to a Chromium executable runs the browser and the tool server on the host
instead (:mod:`duplexcua.envs.web.browser`, :mod:`duplexcua.envs.web.tools`).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import subprocess
import time
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, Sequence

from playwright.async_api import Error as PlaywrightError

from duplexcua.envs.web.browser import CHROME_ENV, HEIGHT, WIDTH, Browser
from duplexcua.envs.web.deployment import Run
from duplexcua.envs.web.env import TOOLS_DIR, WebEnvironment
from duplexcua.envs.web.provider import SUPPORTED_ENV_API
from duplexcua.envs.web.tools import BrowserTools

CONTAINER_PREFIX = "duplexcua-browser-"
OWNER_LABEL = "org.duplexcua.browser-of"
SHM_SIZE = "2g"  # Chromium's shared memory
START_TIMEOUT_S = 60.0
START_POLL_S = 0.1
STOP_TIMEOUT_S = 20.0
LOOPBACK = "127.0.0.1"
MCP_HOST = "localhost"  # the only host name the tool server accepts in a request
MCP_PATH = "/mcp"  # the tool server's streamable HTTP endpoint
HTTP_TIMEOUT_S, STREAM_TIMEOUT_S = 30.0, 300.0  # the MCP client's own defaults
LOG_LINES = 40

Exec = Callable[..., Awaitable[tuple[int, str]]]
"""``await exec(*args) -> (exit status, output)``: run the ``docker`` command with these arguments."""


class BrowserContainerError(RuntimeError):
    """The browser container could not be started or did not become ready."""


def remove_left_over(owner: str | Path, run: Run) -> None:
    """Remove the browser containers of trials on the deployment ``owner`` whose process was killed. Errors
    are ignored."""
    with contextlib.suppress(subprocess.SubprocessError, OSError):
        names = run(["docker", "ps", "--all", "--quiet", "--filter", f"label={OWNER_LABEL}={owner}"], capture=True).split()
        if names:
            run(["docker", "rm", "--force", "--volumes", *names], capture=True)


def host_browser_requested(environ: Any = None) -> bool:
    """Whether the browser is to run on the host: ``DUPLEXCUA_WEB_CHROME`` is set."""
    return bool((os.environ if environ is None else environ).get(CHROME_ENV))


async def docker(*args: str) -> tuple[int, str]:
    """The default :data:`Exec`."""
    try:
        process = await asyncio.create_subprocess_exec(
            "docker", *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT)
    except FileNotFoundError:
        raise BrowserContainerError("the 'docker' command was not found") from None
    try:
        output, _ = await process.communicate()
    except BaseException:
        # A caller that stops waiting (a timeout cancels this task) must not leave the command running: its
        # pipes would outlive the event loop and Python would report "Event loop is closed" when it frees them.
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        await process.wait()
        raise
    return process.returncode, output.decode(errors="replace")


def announced_ports(logs: str) -> tuple[int, int] | None:
    """``(DevTools port, tool-server port)`` from the line the container prints once both servers listen
    (``env-images/web/browser/serve.py``), None while there is none. Raises :class:`BrowserContainerError`
    for an image with another interface version."""
    for line in logs.splitlines():
        try:
            record = json.loads(line)
            ports = int(record["cdp_port"]), int(record["mcp_port"])
        except (ValueError, KeyError, TypeError):
            continue
        if record.get("env_api") not in SUPPORTED_ENV_API:
            raise BrowserContainerError(f"the browser image reports interface version {record.get('env_api')!r}; "
                                        f"supported: {', '.join(SUPPORTED_ENV_API)}")
        return ports
    return None


class BrowserContainer:
    """One container of the browser image, for one trial.

    ``image``: the local id of the browser image. ``user_args``: ``docker run`` arguments that make the
    container write files as the caller (:func:`duplexcua.envs.web.deployment.container_user_args` without
    its pull flag); None: the caller's numeric ids. ``server_args``: extra arguments for the tool server. ``owner``: the deployment the trial belongs to
    (its work directory), written on the container as :data:`OWNER_LABEL`: a container that outlived a killed
    trial process is found by it.
    """

    def __init__(self, image: str, *, exec: Exec = docker, user_args: Sequence[str] | None = None,
                 server_args: Sequence[str] = (), owner: str | Path | None = None) -> None:
        self.image = image
        self._exec = exec
        self.user_args = list(user_args) if user_args is not None else [
            f"--user={os.geteuid()}:{os.getegid()}", "--env=HOME=/tmp"]
        self.server_args = tuple(server_args)
        self.owner = str(owner) if owner is not None else None
        self.name: str | None = None
        self.cdp_port = self.mcp_port = 0

    @property
    def cdp_endpoint(self) -> str:
        return f"http://{LOOPBACK}:{self.cdp_port}"

    @property
    def mcp_url(self) -> str:
        return f"http://{MCP_HOST}:{self.mcp_port}{MCP_PATH}"

    def command(self, work_dir: Path) -> list[str]:
        """The ``docker run`` arguments for a trial whose tool directory is ``work_dir``."""
        return ["run", "--detach", "--rm", "--init", "--pull=never", "--name", self.name, "--network", "host",
                f"--shm-size={SHM_SIZE}", *(["--label", f"{OWNER_LABEL}={self.owner}"] if self.owner else []),
                *self.user_args, "--volume", f"{work_dir}:{work_dir}",
                "--workdir", str(work_dir), self.image,
                "--output-dir", str(work_dir), *(["--", *self.server_args] if self.server_args else [])]

    async def start(self, work_dir: str | Path) -> None:
        """Start the container and return when the DevTools endpoint and the tool server answer."""
        work = Path(work_dir).resolve()
        work.mkdir(parents=True, exist_ok=True)
        self.name = CONTAINER_PREFIX + secrets.token_hex(6)
        status, output = await self._exec(*self.command(work))
        if status != 0:
            self.name = None
            raise BrowserContainerError(f"the browser container did not start: {output.strip()[-500:]}")
        deadline = time.monotonic() + START_TIMEOUT_S
        logs = ""
        try:
            while True:
                status, output = await self._exec("logs", "--tail", str(LOG_LINES), self.name)
                logs = output if status == 0 else logs  # a container that ended is gone, and its log with it
                ports = announced_ports(logs)
                if ports:
                    self.cdp_port, self.mcp_port = ports
                    return
                if status != 0 or time.monotonic() > deadline:
                    raise BrowserContainerError(
                        "the browser container " + ("ended" if status != 0 else f"was not ready after "
                                                    f"{START_TIMEOUT_S:g} s") + f": {logs.strip()[-1000:]}")
                await asyncio.sleep(START_POLL_S)
        except BaseException:
            await self.stop()
            raise

    async def stop(self) -> None:
        """Remove the container; errors are ignored (it removes itself when its process ends)."""
        name, self.name = self.name, None
        if name is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._exec("rm", "--force", "--volumes", name), STOP_TIMEOUT_S)


class ContainerBrowser(Browser):
    """A :class:`Browser` whose Chromium runs in a :class:`BrowserContainer`.

    Set ``work_dir`` (the trial's tool directory) before :meth:`start`; the environment does. The container
    is started by :meth:`start` and removed by :meth:`close`.
    """

    def __init__(self, container: BrowserContainer) -> None:
        super().__init__()
        self.browser: Any = None  # the connection to the container's Chromium
        self.container = container
        self.work_dir: str | Path | None = None

    async def start(self) -> Any:
        """Start the container, attach to its Chromium, install the accessibility helpers and return the
        first page."""
        from playwright.async_api import async_playwright

        from duplexcua.envs.web.apps.accessibility import install as install_accessibility

        if self.work_dir is None:
            raise BrowserContainerError("the browser container needs the trial's tool directory (work_dir)")
        await self.container.start(self.work_dir)
        self.cdp_port = self.container.cdp_port
        self._pw = await async_playwright().start()
        self.browser = await self._pw.chromium.connect_over_cdp(self.container.cdp_endpoint)
        self.context = self.browser.contexts[0]  # the persistent context the container launched
        await install_accessibility(self.context)
        self.context.on("page", self._on_page)
        page = self.context.pages[0]
        await self._know_viewport(page)
        self._watch(page)
        return self.page

    def _on_page(self, page: Any) -> None:
        super()._on_page(page)
        asyncio.ensure_future(self._know_viewport(page))

    async def _know_viewport(self, page: Any) -> None:
        """Tell this process's Playwright client the viewport the container set. A client that attached to a
        browser does not know it and asks the page before every screenshot, which waits for an animation frame
        of the page: the page would then be in another state at the agent's next call than with a browser this
        process launched. The size is the one the page has, so nothing changes for the page."""
        with contextlib.suppress(PlaywrightError):  # the page may be closed already
            await page.set_viewport_size({"width": WIDTH, "height": HEIGHT})

    async def close(self) -> None:
        """Detach from Chromium and remove the container. The context is not closed from here: it belongs to
        the container."""
        for closer in (self.browser and self.browser.close, self._pw and self._pw.stop):
            if closer:
                with contextlib.suppress(Exception):
                    await closer()
        self.browser = self.context = self._pw = None
        await self.container.stop()


class ContainerBrowserTools(BrowserTools):
    """:class:`BrowserTools` on the tool server of the browser's container."""

    @contextlib.asynccontextmanager
    async def session(self, browser: Any, work_dir: str | Path, app: Any = None) -> AsyncIterator["BrowserTools"]:
        """Connect to the tool server of ``browser``'s container for the whole trial. ``work_dir`` must be
        the directory the container was started with."""
        from mcp import ClientSession

        work = Path(work_dir)
        async with _transport(browser.container.mcp_url) as streams:
            async with ClientSession(streams[0], streams[1]) as mcp:
                async with self.attached(mcp, browser, work, app):
                    yield self


@contextlib.asynccontextmanager
async def _transport(url: str) -> AsyncIterator[Any]:
    """The MCP client streams of the streamable HTTP endpoint at ``url``."""
    import httpx2  # the HTTP library of the MCP client
    from mcp.client.streamable_http import streamable_http_client

    # The server is on this host: a proxy configured in the environment must not be asked for it.
    timeout = httpx2.Timeout(HTTP_TIMEOUT_S, read=STREAM_TIMEOUT_S)
    async with httpx2.AsyncClient(timeout=timeout, trust_env=False) as http:
        async with streamable_http_client(url, http_client=http) as streams:
            yield streams


class ContainerWebEnvironment(WebEnvironment):
    """A :class:`~duplexcua.envs.web.env.WebEnvironment` whose browser runs in a container: the container is
    started with the trial's tool directory, which is known only when the trial's output directory is."""

    async def reset(self, out_dir: str) -> Any:
        browser = self.parts.browser
        browser.work_dir = os.path.abspath(os.path.join(out_dir, TOOLS_DIR))
        try:
            return await super().reset(out_dir)
        except BaseException:
            await browser.close()  # a container started half-way must not outlive the attempt
            raise
