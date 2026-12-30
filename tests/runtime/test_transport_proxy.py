"""Model connections follow the host's proxy setting."""
import asyncio

import pytest

from duplexcua.agents.transport import ConnectError, WebSocketTransport, proxy_for


@pytest.fixture
def proxy_env(monkeypatch):
    for name in ("http_proxy", "https_proxy", "no_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
                 "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:7891")
    return monkeypatch


def test_secure_sockets_follow_the_https_proxy(proxy_env):
    assert proxy_for("wss://api.example.com/v1/realtime?model=m") == "http://127.0.0.1:7890"
    assert proxy_for("ws://server.example.com:8000/v1/realtime") == "http://127.0.0.1:7891"


@pytest.mark.parametrize("url", ["ws://localhost:8000/v1", "ws://127.0.0.1:8000/v1", "ws://[::1]:8000/v1"])
def test_loopback_is_never_proxied(proxy_env, url):
    assert proxy_for(url) is None


def test_no_proxy_is_honoured(proxy_env):
    proxy_env.setenv("NO_PROXY", "example.com")
    assert proxy_for("wss://api.example.com/v1/realtime") is None


def test_a_proxy_that_cannot_carry_the_connection_is_an_error(proxy_env):
    proxy_env.setenv("HTTPS_PROXY", "socks5://127.0.0.1:7890")
    with pytest.raises(ConnectError, match="not an HTTP proxy"):
        proxy_for("wss://api.example.com/v1/realtime")


class _Http:
    def __init__(self):
        self.options = None

    async def ws_connect(self, url, **options):
        self.options = options
        return object()

    async def close(self):
        pass


def test_the_default_client_is_given_the_proxy(proxy_env):
    http = _Http()
    transport = WebSocketTransport("wss://api.example.com/v1/realtime", {})
    transport._http_session = lambda: http
    asyncio.run(transport.connect())
    assert http.options["proxy"] == "http://127.0.0.1:7890"


def test_an_injected_client_decides_its_own_route(proxy_env):
    http = _Http()
    asyncio.run(WebSocketTransport("wss://api.example.com/v1/realtime", {}, http_session=lambda: http).connect())
    assert "proxy" not in http.options
