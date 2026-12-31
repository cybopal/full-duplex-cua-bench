"""The browser container of a trial: its command line, start and end through a scripted ``docker``, and the tool
server over HTTP against a small MCP server of the test."""
import asyncio
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from duplexcua.envs.web import browser_container as C

READY = json.dumps({"env_api": "1", "cdp_port": 41001, "mcp_port": 41002})
IMAGE = "sha256:" + "a" * 64


class Docker:
    """``logs``: what the container has printed at each look; an exception status ends the container."""

    def __init__(self, logs=(READY,), run_status=0):
        self.logs, self.run_status, self.calls = list(logs), run_status, []

    async def __call__(self, *args):
        self.calls.append(args)
        if args[0] == "run":
            return self.run_status, "c0ffee" if self.run_status == 0 else "docker: no such image"
        if args[0] == "logs":
            entry = self.logs.pop(0) if len(self.logs) > 1 else self.logs[0]
            return (1, "No such container") if entry is None else (0, entry)
        return 0, ""

    def did(self, action):
        return [call for call in self.calls if call[0] == action]


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(C, "START_POLL_S", 0.0)


def test_a_container_is_started_for_the_trial_s_directory_and_removed(tmp_path):
    docker = Docker(logs=["", "Chromium starts\n", f"noise\n{READY}\n"])
    container = C.BrowserContainer(IMAGE, exec=docker, user_args=["--user=7:8"], server_args=["--config", "x.json"],
                                   owner="/srv/work")

    async def go():
        await container.start(tmp_path / "mcp")
        name = container.name
        await container.stop()
        await container.stop()  # nothing left to remove
        return name

    name = asyncio.run(go())
    work = str((tmp_path / "mcp").resolve())
    assert (tmp_path / "mcp").is_dir() and name.startswith("duplexcua-browser-")
    assert docker.did("run") == [(
        "run", "--detach", "--rm", "--init", "--pull=never", "--name", name, "--network", "host", "--shm-size=2g",
        "--label", "org.duplexcua.browser-of=/srv/work", "--user=7:8", "--volume", f"{work}:{work}",
        "--workdir", work, IMAGE, "--output-dir", work, "--", "--config", "x.json")]
    assert len(docker.did("logs")) == 3
    assert (container.cdp_endpoint, container.mcp_url) == ("http://127.0.0.1:41001", "http://localhost:41002/mcp")
    assert docker.did("rm") == [("rm", "--force", "--volumes", name)]


@pytest.mark.parametrize("docker, message, removed", [
    (Docker(run_status=125), "did not start: docker: no such image", 0),
    (Docker(logs=["Traceback: no Chromium", None]), "ended: Traceback: no Chromium", 1),
    (Docker(logs=[json.dumps({"env_api": "9", "cdp_port": 1, "mcp_port": 2})]), "interface version '9'", 1),
])
def test_a_container_that_does_not_get_ready(tmp_path, docker, message, removed):
    container = C.BrowserContainer(IMAGE, exec=docker)
    with pytest.raises(C.BrowserContainerError, match=message):
        asyncio.run(container.start(tmp_path))
    assert len(docker.did("rm")) == removed and container.name is None


def test_a_container_that_never_answers_is_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "START_TIMEOUT_S", 0.0)
    docker = Docker(logs=["waiting"])
    with pytest.raises(C.BrowserContainerError, match="was not ready after 0 s: waiting"):
        asyncio.run(C.BrowserContainer(IMAGE, exec=docker).start(tmp_path))
    assert len(docker.did("rm")) == 1


def test_left_over_containers_of_a_deployment_are_removed():
    calls = []

    def run(args, env=None, capture=False):
        calls.append(args)
        return "c1\nc2\n" if args[1] == "ps" else ""

    C.remove_left_over("/srv/work", run)
    assert calls == [["docker", "ps", "--all", "--quiet", "--filter", "label=org.duplexcua.browser-of=/srv/work"],
                     ["docker", "rm", "--force", "--volumes", "c1", "c2"]]

    def broken(args, env=None, capture=False):
        raise subprocess.CalledProcessError(1, args)

    C.remove_left_over("/srv/work", broken)


def test_the_environment_starts_the_browser_in_its_tool_directory_and_cleans_up_after_a_failed_reset(tmp_path):
    docker = Docker()
    browser = C.ContainerBrowser(C.BrowserContainer(IMAGE, exec=docker))
    started = []

    async def start():
        started.append(browser.work_dir)
        browser.container.name = "duplexcua-browser-x"
        raise RuntimeError("sign-in failed")

    browser.start = start
    app = SimpleNamespace()
    parts = SimpleNamespace(app=app, browser=browser, tools=None, dom=None, check=None, provider=None)
    environment = C.ContainerWebEnvironment({"app": "notes", "start_url": "/"}, parts, identity={"browser": 1})
    with pytest.raises(RuntimeError, match="sign-in failed"):
        asyncio.run(environment.reset(str(tmp_path)))
    assert started == [str(tmp_path / "mcp")] and docker.did("rm")[0][-1] == "duplexcua-browser-x"


def test_the_tool_server_is_reached_over_http_past_a_configured_proxy(monkeypatch):
    """A small MCP server; the client must send ``Host: localhost:<port>``, the only name the tool server takes."""
    pytest.importorskip("uvicorn")
    import uvicorn
    from mcp import ClientSession
    from mcp.server import MCPServer

    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    server = MCPServer("test")

    @server.tool()
    def echo(text: str) -> str:
        return text * 2

    async def go():
        web = uvicorn.Server(uvicorn.Config(server.streamable_http_app(), host="127.0.0.1", port=0, log_level="error"))
        serving = asyncio.ensure_future(web.serve())
        while not web.started:
            await asyncio.sleep(0.01)
        container = C.BrowserContainer(IMAGE)
        container.mcp_port = web.servers[0].sockets[0].getsockname()[1]
        try:
            async with C._transport(container.mcp_url) as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    return (await session.call_tool("echo", {"text": "ab"})).content[0].text
        finally:
            web.should_exit = True
            await serving

    assert asyncio.run(go()) == "abab"


def test_the_entrypoint_announces_what_the_client_reads():
    source = (Path(__file__).resolve().parents[3] / "env-images/web/browser/serve.py").read_text()
    assert 'json.dumps({"env_api": ENV_API, "cdp_port": cdp_port, "mcp_port": listening.result()})' in source
    assert C.announced_ports("x\n[1]\n" + READY) == (41001, 41002) and C.announced_ports("{}\nplain") is None


def test_the_host_browser_is_used_only_when_named():
    assert not C.host_browser_requested({}) and C.host_browser_requested({"DUPLEXCUA_WEB_CHROME": "/opt/chromium"})


def test_the_attached_client_knows_the_viewport_of_every_page():
    """Otherwise each screenshot asks the page first, which changes what later snapshots see."""
    browser, sizes = C.ContainerBrowser(C.BrowserContainer(IMAGE)), []

    class Page:
        def __init__(self, closed=False):
            self.closed = closed

        def on(self, event, handler):
            pass

        async def set_viewport_size(self, size):
            if self.closed:
                raise C.PlaywrightError("Target page has been closed")
            sizes.append(size)

    async def go():
        browser._on_page(Page())
        browser._on_page(Page(closed=True))
        await asyncio.sleep(0)

    asyncio.run(go())
    assert sizes == [{"width": 1280, "height": 800}]


def test_a_docker_command_whose_caller_stops_waiting_is_ended(monkeypatch, tmp_path):
    """`stop()` gives `docker rm` a time limit. A command that is still running then must be killed and reaped
    inside the event loop; left alone, its pipes outlive the loop and Python prints "Event loop is closed"."""
    import gc
    import os
    import stat
    import sys
    import time

    from duplexcua.envs.web import browser_container

    fake = tmp_path / "docker"
    fake.write_text(f"#!/bin/sh\necho $$ > {tmp_path}/pid\nexec sleep 30\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    unraisable = []
    monkeypatch.setattr(sys, "unraisablehook", unraisable.append)

    async def give_up():
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(browser_container.docker("rm", "x"), 0.5)

    started = time.monotonic()
    asyncio.run(give_up())
    gc.collect()
    assert not unraisable and time.monotonic() - started < 10
    with pytest.raises(ProcessLookupError):  # killed and reaped, not left running
        os.kill(int((tmp_path / "pid").read_text()), 0)
