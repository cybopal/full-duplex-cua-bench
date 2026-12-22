"""Was the trial's infrastructure sound: did the run end cleanly and was the final state collected?

Two questions are answered from the errors the runner recorded at the end of the trial
(``episode_end.errors`` / ``infrastructure_errors``) and from the collection errors in the
final state:

* :func:`infrastructure_failed`: the runner reported an error that is not the agent's doing;
* the ``unstable_*`` readers: the only thing that went wrong is that the application's
  interface could not be read in a stable state while the final state was collected. For an
  application whose interface is known to do that, such a trial is a failed trial of the
  agent, not an invalid one.

The error texts are those the runner writes; they are matched as text.
"""
from __future__ import annotations

import ast
import json
import re
from typing import Any, Mapping, Sequence

from ...api import Event

# Prefixes of runner errors that always mean an infrastructure failure.
INFRASTRUCTURE_ERROR_PREFIXES = (
    "cancel:", "session_close:", "model catalog audit:", "Final guard/guest audit incomplete",
    "Final state collect_ok", "final collection:", "Final sealed guard log incomplete", "guest cleanup:",
    "Context compaction audit failed:", "Run interrupted by timeout during/after context compaction",
    "Frozen bench/adapter/config changed", "Source code changed:")
UNSTABLE_CODE = "UNSTABLE_OBSERVATION"
UNSTABLE_TEXT = re.compile(r"UNSTABLE_OBSERVATION(?::\s*[A-Za-z0-9 ,.'_-]+)?")
OTHER_CAUSE = re.compile(r"timeout|timed out|unavailable", re.I)
COLLECTION_PREFIX = "final collection: "
COLLECTION_FAILED_PREFIX = "Final collection failed: "
NOT_FOREGROUND_PREFIX = "Target application did not become foreground: "
RUNTIME_ERROR_NAME = "RuntimeError"
TRACEBACK_HEADER = "Traceback (most recent call last):"
CHAINED_EXCEPTION_MARKS = ("During handling of the above exception", "The above exception was the direct cause")
# A request timeout reported next to an unstable final collection is a consequence of it.
REQUEST_TIMEOUT_ERROR = "request timeout: TimeoutError"
UNSTABLE_REPLY_KEYS = frozenset({"ok", "error", "observation_invalidated", "observation_id", "elements", "screen"})
OTHER_FAILURE_KEYS = ("failed", "errors", "exception", "timeout_s", "traceback")
FINAL_COLLECTION_PHASE = "final_collection"


def episode_ends(events: Sequence[Event]) -> list[Event]:
    return [e for e in events if e["kind"] == "episode_end"]


def infrastructure_failed(events: Sequence[Event]) -> bool:
    """Whether the runner ended the trial with an infrastructure error."""
    return any(e.get("infrastructure_errors") or any(
        isinstance(error, str) and error.startswith(INFRASTRUCTURE_ERROR_PREFIXES) for error in e.get("errors", []))
        for e in episode_ends(events))


def _unstable_reply(reply: Any) -> bool:
    """A decoded tool reply that reports an unstable observation and nothing else."""
    if (not isinstance(reply, dict) or reply.get("ok") is not False
            or any(reply.get(key) for key in OTHER_FAILURE_KEYS) or not set(reply) <= UNSTABLE_REPLY_KEYS):
        return False
    error = reply.get("error")
    if not isinstance(error, dict) or error.get("code") != UNSTABLE_CODE or not set(error) <= {"code", "message"}:
        return False
    message = error.get("message", "")
    return (isinstance(message, str) and "\n" not in message and "\r" not in message
            and not re.search(OTHER_CAUSE.pattern + r"|[|;]", message, re.I))


def _unwrap_runtime_error(text: str) -> str:
    """The message inside the ``repr`` of a RuntimeError; the repr may have been cut short."""
    try:
        message = ast.literal_eval(text[len(RUNTIME_ERROR_NAME):])
    except (SyntaxError, ValueError):
        message = None
    if isinstance(message, str):
        return message.strip()
    text = text[len(RUNTIME_ERROR_NAME) + 1:-1].strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "'\"":
        text = text[1:-1]
    return text.replace("\\n", "\n").replace("\\'", "'").replace('\\"', '"')


def _last_line_of_traceback(text: str) -> str | None:
    marker = RUNTIME_ERROR_NAME + ": "
    offset = text.rfind("\n" + marker)
    if offset >= 0:
        text = text[offset + len(marker) + 1:]
    else:
        offset = text.rfind(marker)
        if offset < 0:
            return None
        text = text[offset + len(marker):]
    lines = text.splitlines()
    if not lines or any(line.strip() for line in lines[1:]):
        return None
    return lines[0].strip()


def _one_unstable_error(text: Any) -> bool:
    """One complete collection failure whose only cause is an unstable observation."""
    if not isinstance(text, str):
        return False
    text = text.strip()
    if text.startswith(COLLECTION_FAILED_PREFIX):
        text = text[len(COLLECTION_FAILED_PREFIX):].strip()
    if text.startswith(RUNTIME_ERROR_NAME + "(") and text.endswith(")"):
        text = _unwrap_runtime_error(text)
    if any(mark in text for mark in CHAINED_EXCEPTION_MARKS):
        return False
    if TRACEBACK_HEADER in text or " ... " in text:
        last = _last_line_of_traceback(text)
        if last is None:
            return False
        text = last
    if "\n" in text or "\r" in text:
        return False
    if text.startswith(NOT_FOREGROUND_PREFIX):
        text = text[len(NOT_FOREGROUND_PREFIX):].strip()
    if text.startswith("{"):
        try:
            reply = ast.literal_eval(text)
        except (SyntaxError, ValueError):
            try:
                reply = json.loads(text)
            except (ValueError, TypeError):
                return False
        return _unstable_reply(reply)
    if OTHER_CAUSE.search(text):
        return False
    return UNSTABLE_TEXT.fullmatch(text) is not None


def only_unstable(text: Any, *, runner_error: bool = False) -> bool:
    """Whether an error text reports unstable observations only.

    ``runner_error``: the text is an error of the runner about the final collection, which
    carries a fixed prefix and may join several failures with ``" | "``.
    """
    if not isinstance(text, str):
        return False
    parts = [text]
    if runner_error:
        if not text.startswith(COLLECTION_PREFIX):
            return False
        parts = text[len(COLLECTION_PREFIX):].split(" | ")
    return all(part.strip() and _one_unstable_error(part) for part in parts)


def unstable_collection_state(state: Mapping[str, Any]) -> bool:
    """The final state records collection errors, and all of them are unstable observations."""
    errors: list[Any] = []
    for part in (state, state.get("pair_b")):
        if isinstance(part, dict):
            errors.extend(part.get("collect_errors") or [])
            if part.get("error"):
                errors.append(part["error"])
    return bool(errors) and all(only_unstable(str(error)) for error in errors)


def unstable_collection_event(events: Sequence[Event]) -> bool:
    """The runner logged that the interface was unreadable during the final collection."""
    return any(e["kind"] == "error" and e.get("what") == "observation_unreadable"
               and e.get("phase") == FINAL_COLLECTION_PHASE for e in events)


def failed_beyond_unstable_collection(events: Sequence[Event]) -> bool:
    """An infrastructure failure that is more than an unstable final collection."""
    if not infrastructure_failed(events):
        return False
    ends = episode_ends(events)
    if not ends:
        return True
    seen = False
    for end in ends:
        reported = end.get("errors") or []
        if not isinstance(reported, list):
            return True
        unstable_reported = any(only_unstable(error, runner_error=True) for error in reported)
        for key in ("errors", "infrastructure_errors"):
            errors = end.get(key) or []
            if not isinstance(errors, list):
                return True
            for error in errors:
                if error == REQUEST_TIMEOUT_ERROR and unstable_reported:
                    continue
                if not only_unstable(error, runner_error=True):
                    return True
                seen = True
    return not seen
