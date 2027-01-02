"""A minimal protocol handshake with the model of a profile: connect, configure a session with one harmless
tool, close. No benchmark content, no audio and no page is sent; nothing is scored."""
from __future__ import annotations

import asyncio
import contextlib
import os
from typing import Any, Callable

from duplexcua.agents.transport import recording_refusals
from duplexcua.api import AgentSession, SessionConfig, SessionError, ToolSpec
from duplexcua.runner import model_profile
from duplexcua.runner.model_profile import ModelProfile

PROBE_TOOL = ToolSpec("observe", "Read the simulated probe screen. No real computer is connected.",
                      {"type": "object", "properties": {}})
PROBE_INSTRUCTIONS = "This is a connection test."
START_TIMEOUT_S, CLOSE_TIMEOUT_S = 35.0, 10.0


def failure_text(exc: BaseException) -> str:
    """Why a handshake failed, in words that never repeat the provider's message (it may quote credentials or
    account details). ``doctor --verbose`` shows that message next to these words."""
    status = getattr(exc, "status", None)
    kind = getattr(exc, "kind", None)
    if isinstance(exc, SessionError) and "is not set" in str(exc):
        return str(exc)
    if status in (401, 403) or kind == "quota":
        return "the server refused the credentials (authentication, permission or quota)"
    if status == 429 or kind == "rate_limit":
        return "the server answered with a rate limit"
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "no answer in time"
    if isinstance(exc, ImportError):
        return f"a Python package this protocol needs is not installed ({exc.name})"
    if isinstance(exc, SessionError) and exc.where == "connect":
        if isinstance(status, int):
            return f"the endpoint answered the connection request with HTTP {status} (address, model id or key)"
        return ("no connection to the endpoint (address or network; a host that reaches the internet through a "
                "proxy needs HTTPS_PROXY or a system proxy that is an HTTP proxy)")
    if isinstance(exc, SessionError):
        return f"the session could not be set up ({exc.kind} failure while trying to {exc.where})"
    if isinstance(exc, OSError):
        return "the connection failed"
    return f"the session setup failed ({type(exc).__name__})"


async def handshake(profile: ModelProfile, session_factory: Callable[[], AgentSession] | None = None,
                    *, verbose: bool = False) -> dict[str, Any]:
    """Start and close one session. Returns ``{"ok": True, "model", "endpoint", "tools"}`` or
    ``{"ok": False, "error", "refused"}``; ``refused`` says that the server answered and turned the session
    down. With ``verbose``, a refusal also carries ``server_text``, the server's own answer."""
    try:
        session = (session_factory or profile.create_session)()
    except Exception as exc:
        return {"ok": False, "error": failure_text(exc), "refused": False}
    with recording_refusals() if verbose else contextlib.nullcontext([]) as notes:
        result = await _start_and_close(session, notes, verbose)
    if "server_text" in result:  # the adapters remove the key from their messages; this is a second guard
        variable = model_profile.credential(profile)[0]
        key = os.environ.get(variable or "", "")
        if len(key) >= 8:
            result["server_text"] = result["server_text"].replace(key, "***")
    return result


async def _start_and_close(session: AgentSession, notes: list[str], verbose: bool) -> dict[str, Any]:
    try:
        record = await asyncio.wait_for(session.start(SessionConfig(
            instructions=PROBE_INSTRUCTIONS, tools=(PROBE_TOOL,), initial_observation=None)), START_TIMEOUT_S)
        return {"ok": True, "model": record.model, "endpoint": record.endpoint, "tools": list(record.tools)}
    except Exception as exc:
        # The server said something: it refused the handshake with an HTTP status, or it accepted the
        # connection and then sent an error (a rejected key often arrives this way).
        refused = isinstance(exc, SessionError) and "is not set" not in str(exc) and (
            exc.where != "connect" or isinstance(getattr(exc, "status", None), int))
        failure = {"ok": False, "error": failure_text(exc), "refused": refused}
        if verbose and refused:
            # the body of an HTTP refusal, else the session's error message, which quotes the server's event
            body = next((note for note in reversed(notes) if note), "")
            failure["server_text"] = f"the server said: {body}" if body else f"details: {exc}"
        return failure
    finally:
        try:
            await asyncio.wait_for(session.close(), CLOSE_TIMEOUT_S)
        except Exception:
            pass
