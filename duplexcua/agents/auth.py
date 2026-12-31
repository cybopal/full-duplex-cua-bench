"""Request authentication shared by the sessions.

A model profile says how the key is presented, never the key itself: the key is read from an environment
variable when the session starts and is not written anywhere.

``api_key_env``
    Name of the environment variable that holds the key (default: the protocol's own variable).
``auth_header``
    Name of the header that carries the key (default ``Authorization``).
``auth_format``
    The header's value with ``{key}`` where the key goes (default ``Bearer {key}``; ``{key}`` sends it bare).
``headers``
    Further headers sent with every request, as a mapping of names to values. They are stored with the profile,
    so they must not hold secrets.
"""
from __future__ import annotations

import re
from typing import Any, Mapping
from urllib.parse import urlsplit

DEFAULT_AUTH_HEADER = "Authorization"
DEFAULT_AUTH_FORMAT = "Bearer {key}"
KEY_PLACEHOLDER = "{key}"
PROFILE_FIELDS = frozenset({"api_key_env", "auth_header", "auth_format", "headers"})
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def validate_auth(profile: Mapping[str, Any]) -> None:
    """Raise ``ValueError`` for authentication fields that cannot be used."""
    variable = profile.get("api_key_env")
    if variable is not None and not (isinstance(variable, str) and ENV_NAME.fullmatch(variable)):
        raise ValueError("api_key_env is the NAME of an environment variable (for example MY_MODEL_API_KEY), not "
                         "the key itself")
    header = profile.get("auth_header", DEFAULT_AUTH_HEADER)
    if not isinstance(header, str) or not header or not header.isascii() or any(c in header for c in " :\r\n"):
        raise ValueError("auth_header must be an HTTP header name")
    template = profile.get("auth_format", DEFAULT_AUTH_FORMAT)
    if not isinstance(template, str) or template.count(KEY_PLACEHOLDER) != 1 or "\n" in template or "\r" in template:
        raise ValueError("auth_format must contain {key} exactly once")
    extra = profile.get("headers", {})
    if not isinstance(extra, Mapping) or not all(isinstance(k, str) and isinstance(v, str) for k, v in extra.items()):
        raise ValueError("headers must map header names to strings")


def key_variable(profile: Mapping[str, Any], default: str) -> str:
    """The environment variable a session reads its key from: the profile's ``api_key_env``, else the
    protocol's ``default``."""
    return profile.get("api_key_env", default)


def auth_headers(profile: Mapping[str, Any], key: str | None) -> dict[str, str]:
    """The request headers for ``profile``: its extra headers, and the key header when there is a key."""
    headers = dict(profile.get("headers", {}))
    if key:
        template = profile.get("auth_format", DEFAULT_AUTH_FORMAT)
        headers[profile.get("auth_header", DEFAULT_AUTH_HEADER)] = template.replace(KEY_PLACEHOLDER, key)
    return headers


def endpoint_problem(endpoint: str, *, query: bool = False) -> str:
    """What is wrong with a realtime ``endpoint`` a protocol refused, in words a profile's author can act on.
    ``query``: the protocol accepts a query string."""
    parsed = urlsplit(endpoint)
    if parsed.scheme in ("http", "https"):
        return (f"endpoint starts with {parsed.scheme}://, but a realtime endpoint is a WebSocket address: write "
                f"{'wss' if parsed.scheme == 'https' else 'ws'}:// and the path of the realtime interface, for "
                f"example wss://your-server.example/v1/realtime")
    if parsed.scheme not in ("ws", "wss") or not parsed.hostname:
        return "endpoint must be a WebSocket address such as wss://your-server.example/v1/realtime"
    if parsed.username is not None:
        return "endpoint must not contain a user name or password; the key goes into the variable api_key_env names"
    if not query and "?" in endpoint:
        return ("endpoint must not contain a query string (the part from '?' on): leave it out, the model is taken "
                "from the profile's model field")
    if not query and "#" in endpoint:
        return "endpoint must not contain a fragment (the part from '#' on)"
    return "endpoint contains a space or another character a WebSocket address cannot have"
