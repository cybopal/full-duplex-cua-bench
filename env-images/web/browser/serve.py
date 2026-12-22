#!/usr/bin/env python3
"""The browser runtime of one Web trial: Chromium and the playwright-mcp tool server in one container.

Chromium is started headless in a fresh profile with a fixed viewport, locale and time zone, and with its
DevTools endpoint on the loopback interface. The tool server attaches to that browser and serves the Model
Context Protocol over HTTP. The evaluation code connects to both: to the DevTools endpoint for its own page
reads, and to the tool server for the agent's tool calls. The container is meant to run with the host's network
(the DevTools endpoint only ever listens on the loopback interface) and with the trial's tool directory
mounted at the same path as on the host, so file paths in tool results mean the same on both sides.

    serve.py --output-dir /path/of/the/trial/mcp [--cdp-port N] [--mcp-port N] [-- extra playwright-mcp arguments]

Without port arguments the kernel gives each server a free port, so containers that share a host never compete
for one. Once both servers listen, one line of JSON on standard output says where:

    {"env_api": "1", "cdp_port": 41233, "mcp_port": 37015}

The process ends when it gets SIGTERM or SIGINT, or when the browser or the tool server ends.
"""
import argparse
import asyncio
import json
import os
import re
import shutil
import signal
import sys
import tempfile

from playwright.async_api import async_playwright

ENV_API = "1"
CHROME = os.environ.get("DUPLEXCUA_BROWSER_CHROME", "/usr/bin/chromium")
TOOL_SERVER = os.environ.get("DUPLEXCUA_BROWSER_TOOL_SERVER", "playwright-mcp")
SERVER_LOG = "playwright-mcp.log"  # the tool server's standard error, inside the output directory
LOOPBACK = "127.0.0.1"
PORT_FILE = "DevToolsActivePort"  # Chromium writes the port of its DevTools endpoint here, inside the profile
PORT_FILE_TIMEOUT_S = 30
LISTENING = re.compile(rb"^Listening on http://[^/\s]+:(\d+)")  # the tool server's announcement
# Over HTTP the tool server pings its client and ends the session, and with it the trial, when an answer takes
# five seconds. Over standard input and output it does not; neither does it here.
TOOL_SERVER_ENV = {"PLAYWRIGHT_MCP_PING_TIMEOUT_MS": "0"}


def arguments(argv):
    extra = []
    if "--" in argv:
        at = argv.index("--")
        argv, extra = argv[:at], argv[at + 1:]
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cdp-port", type=int, default=0, help="port of Chromium's DevTools endpoint (0: any)")
    parser.add_argument("--mcp-port", type=int, default=0, help="port of the tool server (0: any)")
    parser.add_argument("--output-dir", required=True, help="directory the tool server works in and writes to")
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=800)
    parser.add_argument("--locale", default="en-US")
    parser.add_argument("--timezone", default="UTC")
    args = parser.parse_args(argv)
    args.extra = extra
    return args


async def devtools_port(profile):
    """The port of Chromium's DevTools endpoint."""
    path = os.path.join(profile, PORT_FILE)
    for _ in range(PORT_FILE_TIMEOUT_S * 20):
        try:
            with open(path) as handle:
                return int(handle.readline())
        except (OSError, ValueError):
            await asyncio.sleep(0.05)
    raise TimeoutError("Chromium did not open its DevTools endpoint")


async def copy_log(stream, log, listening):
    """Append the tool server's output to its log file; ``listening`` gets the port it announces."""
    async for line in stream:
        log.write(line)
        log.flush()
        match = LISTENING.match(line)
        if match and not listening.done():
            listening.set_result(int(match.group(1)))


async def serve(args):
    os.makedirs(args.output_dir, exist_ok=True)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(number, stop.set)
    profile = tempfile.mkdtemp(prefix="duplexcua-chrome-")
    server = None
    try:
        async with async_playwright() as playwright:
            # The tool server and the evaluation code attach to the browser's default context over the DevTools
            # protocol, so the context that carries the settings must be that one: a persistent context.
            context = await playwright.chromium.launch_persistent_context(
                profile, headless=True, executable_path=CHROME, args=["--remote-debugging-port=%d" % args.cdp_port],
                viewport={"width": args.width, "height": args.height}, device_scale_factor=1,
                locale=args.locale, timezone_id=args.timezone)
            # A native dialog nobody listens for would be dismissed by this process; the attached clients decide.
            context.on("dialog", lambda dialog: None)
            context.on("close", lambda *_: stop.set())
            cdp_port = await devtools_port(profile)
            with open(os.path.join(args.output_dir, SERVER_LOG), "ab") as log:
                server = await asyncio.create_subprocess_exec(
                    TOOL_SERVER, "--cdp-endpoint", "http://%s:%d" % (LOOPBACK, cdp_port),
                    "--output-dir", args.output_dir, "--host", LOOPBACK, "--port", str(args.mcp_port), *args.extra,
                    cwd=args.output_dir, env={**os.environ, **TOOL_SERVER_ENV}, stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
                listening = loop.create_future()
                copying = asyncio.ensure_future(copy_log(server.stdout, log, listening))
                ended = asyncio.ensure_future(server.wait())
                stopped = asyncio.ensure_future(stop.wait())
                await asyncio.wait([listening, ended, stopped], return_when=asyncio.FIRST_COMPLETED)
                if listening.done():
                    print(json.dumps({"env_api": ENV_API, "cdp_port": cdp_port, "mcp_port": listening.result()}),
                          flush=True)
                await asyncio.wait([ended, stopped], return_when=asyncio.FIRST_COMPLETED)
                stopped.cancel()
                if server.returncode is None:
                    server.terminate()
                    await ended
                await copying
            try:
                await context.close()
            except Exception:
                pass
    finally:
        if server is not None and server.returncode is None:
            server.kill()
        shutil.rmtree(profile, ignore_errors=True)
    return 0 if stop.is_set() else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(serve(arguments(sys.argv[1:]))))
