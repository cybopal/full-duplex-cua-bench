"""The web applications of the suite, one module each.

An application module is used as an object (see :class:`AppModule`): it signs the test user in, opens an item's
start page, names conditions on the current URL and on the page, reads the application state and turns two
consecutive state readings into the changes between them.

A module may also define:

``DISPLAY_NAME``, ``ACCOUNT``
    The site's name and the account the test user is signed in with (see :func:`context_line`).
``BASE_URL``
    The origin the browser uses for the application.
``DOM_PREDICATES``
    ``{name: rule}``: conditions on the rendered page (rules of :mod:`duplexcua.envs.web.dom_state`), named by
    triggers like ``PREDICATES``. They quote seeded content, so they are read from the dataset on first use.
``LOADING_MARKERS``, ``is_loading(snapshot)``
    Texts that mark a page as still loading, or a test on a page snapshot that replaces the marker test.
``POST_EPISODE_WAIT_S``
    Seconds to wait after the trial before the browser closes.
``INSTALLS_CLOCK``
    True when ``login`` installs the browser clock.
``final_media_state(browser)``
    The media playback state at the end of a trial.

A module keeps nothing between calls in a module variable. What reading the state needs for longer than one
call (a client with its session or token, a connection, a thread pool, ids read once, what ``commits`` remembers
between digests) is declared with :func:`duplexcua.envs.web.trial_state.per_trial` and lasts for one trial: all
trials of a run share one process, and resetting the application ends sessions and re-issues tokens. Only
facts of the seed (the manifest of the image build, the dataset) may be cached for the process;
``tests/runtime/test_web_process_state.py`` lists them.
"""
from __future__ import annotations

import importlib
from typing import Any, Awaitable, Callable, Mapping, Protocol

APP_NAMES = ("answer", "dining", "finance", "gitea", "mail", "mastodon", "mattermost", "moodle", "navidrome", "news",
             "nextcloud", "openwebui", "peertube", "shop", "travel")
USER_NAME = "Jordan Lee"

Digest = Mapping[str, Any]


class AppModule(Protocol):
    """What every application module provides."""

    PREDICATES: Mapping[str, Callable[[str], bool]]
    """``{name: fn(url) -> bool}``: conditions on the current URL, named ``<app>.<condition>``."""

    def login(self, page: Any) -> Awaitable[None]:
        """Sign the test user in through the application's own login page."""

    def start(self, page: Any, start_url: str) -> Awaitable[None]:
        """Open an item's start page; ``start_url`` is written against the canonical origin."""

    def state_digest(self) -> dict[str, Any]:
        """The user-visible application state, read from the live application without changing it."""

    def commits(self, prev: Digest, cur: Digest) -> list[dict[str, Any]]:
        """The changes between two consecutive digests: ``[{"kind": "<app>.<change>", "object": ..., ...}]``."""


def get_app(name: str) -> AppModule:
    """The module of the application called ``name``."""
    return importlib.import_module(f"{__name__}.{name}")


def flat_diff(prev: Digest, cur: Digest) -> dict[str, dict[str, Any]]:
    """``{key: {"before", "after"}}`` for the top-level keys whose value changed."""
    keys = set(prev) | set(cur)
    return {k: {"before": prev.get(k), "after": cur.get(k)} for k in sorted(keys) if prev.get(k) != cur.get(k)}


def context_line(app: AppModule) -> str:
    """First line of the agent's first user message: whom it works for and where that person is signed in."""
    name = getattr(app, "DISPLAY_NAME", app.__name__.rsplit(".", 1)[-1])
    account = getattr(app, "ACCOUNT", None)
    site = f"{name} as {account}" if account else name
    return f"[Context] You are operating this computer for {USER_NAME}, who is signed in to {site}."
