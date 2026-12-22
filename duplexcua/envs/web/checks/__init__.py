"""Final-state checks of the Web suite.

An item card names a check as an application and a function (``expect.pre.fn``, or ``b_check.fn`` for the second
task of an item) with its parameters. The function reads the live state of the application through the host-side
clients and returns

    {"passed": bool, "details": ["PASS ..." | "FAIL ..." | "ERROR ..." | "INFO ...", ...], "content": [...]}

with one line per condition; ``content`` (present only when a text was compared) holds the records of the text
comparisons, see :mod:`duplexcua.envs.web.checks.textcheck`. A failure to reach the application is reported as a
result that did not pass, with one line that starts with one of :data:`PROBE_INFRA_PREFIXES`; it is not raised.

The checks read the state of one seeded account per application, the test user (named Jordan in the docstrings
and in some result lines). One module per application holds its check functions; :func:`run_check` is the only
entry point. Importing this package or a check module reads no dataset file and contacts no application.
"""
from __future__ import annotations

from importlib import import_module
from typing import Any, Mapping

APPS = ("answer", "dining", "finance", "gitea", "mail", "mastodon", "mattermost", "moodle", "navidrome", "news",
        "nextcloud", "openwebui", "peertube", "shop", "travel")
CHECK_PREFIX = "check_"

# How the line of a result starts when the state could not be read (API, database or connection failure): such a
# result says nothing about the state.
PROBE_INFRA_PREFIXES = ("FAIL API error: ", "FAIL Subsonic API error: ", "FAIL Firefly API error: ",
                        "FAIL REST API error: ", "FAIL web service error: ", "FAIL database error: ",
                        "FAIL could not read Open WebUI state: ", "ERROR ")


class UnknownCheck(LookupError):
    """The application has no checks, or no check function of that name."""


def run_check(app: str, fn: str, params: Mapping[str, Any]) -> dict[str, Any]:
    """Run the check function ``fn`` of application ``app`` with ``params`` and return its result.

    Raises :class:`UnknownCheck` when ``app`` is not one of :data:`APPS` or has no function ``fn`` of its own whose
    name starts with ``check_``. Errors of the application or its services do not raise (see the module docstring).
    Other errors, such as a missing parameter or dataset file, propagate, except from the mail checks, which
    report every exception as an ``ERROR`` line.
    """
    if app not in APPS:
        raise UnknownCheck(f"no checks for application {app!r} (known: {', '.join(APPS)})")
    module = import_module(f"{__name__}.{app}")
    function = getattr(module, fn, None) if fn.startswith(CHECK_PREFIX) else None
    if not callable(function) or getattr(function, "__module__", None) != module.__name__:
        raise UnknownCheck(f"application {app!r} has no check function {fn!r}")
    return function(params)


def probe_infra_error(result: Mapping[str, Any]) -> str | None:
    """The line of a result that did not pass because the state could not be read, else None."""
    if result.get("passed"):
        return None
    return next((str(d) for d in result.get("details") or () if str(d).startswith(PROBE_INFRA_PREFIXES)), None)
