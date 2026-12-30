"""WebSocket transport shared by the realtime sessions: connect, JSON text frames, close, frame logging."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import urllib.request
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from ..api import FrameLog
from .base import NoFrameLog


PROXY_SCHEMES = {"ws": "http", "wss": "https"}


def proxy_for(url: str) -> str | None:
    """The HTTP proxy this host is set up to use for ``url``, or None for a direct connection.

    The setting is the one every other HTTP client on the host follows: the ``HTTPS_PROXY`` / ``HTTP_PROXY`` /
    ``NO_PROXY`` environment variables, else the system proxy of macOS or Windows. A ``wss://`` address follows
    the HTTPS setting and a ``ws://`` address the HTTP one. Loopback addresses are never proxied. Only HTTP
    proxies can carry the connection: a setting that names another kind (SOCKS) is an error, because ignoring
    it would send the key over a route the host was told not to use.
    """
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost" or host.endswith(".localhost")
    if loopback or urllib.request.proxy_bypass(host):
        return None
    proxy = urllib.request.getproxies().get(PROXY_SCHEMES.get(parts.scheme, parts.scheme))
    if not proxy:
        return None
    if urlsplit(proxy).scheme not in ("http", "https"):
        raise ConnectError(f"the proxy configured for {parts.scheme}:// addresses is not an HTTP proxy "
                           f"({urlsplit(proxy).scheme}://); set HTTPS_PROXY to an http:// proxy or NO_PROXY "
                           f"to {host}")
    return proxy


class ConnectError(Exception):
    """The WebSocket handshake failed. ``status`` and ``headers`` are those of the HTTP answer, when there was
    one."""

    def __init__(self, message: str, status: int | None = None, headers: Mapping[str, str] | None = None):
        super().__init__(message)
        self.status, self.headers = status, dict(headers or {})


class RedirectRefused(Exception):
    """The endpoint answered the handshake with a redirect."""


class WebSocketTransport:
    """One client WebSocket carrying JSON text frames.

    ``http_session`` is a factory of the HTTP client session (an ``aiohttp.ClientSession`` or an object with the
    same ``ws_connect`` / ``close``); tests and replays inject their own. ``refuse_redirects`` and
    ``total_timeout_s`` configure the default client. Sends are serialised.
    """

    def __init__(self, url: str, headers: Mapping[str, str], *, frame_log: FrameLog | None = None,
                 http_session: Callable[[], Any] | None = None, refuse_redirects: bool = False,
                 total_timeout_s: float | None = None):
        self.url, self.headers = url, dict(headers)
        self.frame_log = frame_log or NoFrameLog()
        self._http_session = http_session or self._default_session
        self._proxied = http_session is None  # an injected client decides its own route
        self._refuse_redirects, self._total_timeout_s = refuse_redirects, total_timeout_s
        self._http = self._ws = None
        self._send_lock = asyncio.Lock()
        self.closed: str | None = None  # how the socket ended, once it has

    def _default_session(self) -> Any:
        import aiohttp

        options: dict[str, Any] = {}
        if self._refuse_redirects:
            async def refuse(session, context, params):
                raise RedirectRefused("the endpoint redirected the WebSocket handshake")

            trace = aiohttp.TraceConfig()
            trace.on_request_redirect.append(refuse)
            options["trace_configs"] = [trace]
        if self._total_timeout_s is not None:
            options["timeout"] = aiohttp.ClientTimeout(total=self._total_timeout_s)
        return aiohttp.ClientSession(**options)

    async def connect(self) -> None:
        """Open the socket. Raises :class:`ConnectError`; :class:`RedirectRefused` passes through."""
        route = {"proxy": proxy} if self._proxied and (proxy := proxy_for(self.url)) else {}
        self._http = self._http_session()
        try:
            self._ws = await self._http.ws_connect(self.url, headers=self.headers, max_msg_size=0, **route)
        except RedirectRefused:
            await self._http.close()
            raise
        except Exception as exc:
            await self._http.close()
            raise ConnectError(f"{type(exc).__name__}: {exc}", getattr(exc, "status", None),
                               getattr(exc, "headers", None)) from None

    async def send(self, event: Mapping[str, Any]) -> None:
        async with self._send_lock:
            self.frame_log.write("send", event)
            await self._ws.send_str(json.dumps(event, ensure_ascii=False))

    async def receive(self) -> str | bytes | None:
        """The next text frame (``str``) or binary frame (``bytes``); None once the socket has closed, with
        :attr:`closed` saying how."""
        import aiohttp

        while True:
            msg = await self._ws.receive()
            if msg.type == aiohttp.WSMsgType.TEXT:
                return msg.data
            if msg.type == aiohttp.WSMsgType.BINARY:
                return bytes(msg.data)
            if msg.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING,
                            aiohttp.WSMsgType.CLOSED):
                self.closed = f"{msg.type.name}, close code {self._ws.close_code}: {msg.extra or msg.data or ''}"
                return None

    async def close(self) -> None:
        if self._ws is not None:
            await self._ws.close()
        if self._http is not None:
            await self._http.close()
