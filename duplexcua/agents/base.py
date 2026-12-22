"""Implementation helpers for agent sessions. The interface itself is in :mod:`duplexcua.api.agent`."""
from __future__ import annotations

from typing import Any, Literal, Sequence

from duplexcua.api import AgentEvent, FrameLog, HeardAudio, PlaybackProbe, SessionInfo


class NoFrameLog:
    """A frame log that keeps nothing."""

    def write(self, direction: Literal["send", "receive"], frame: Any) -> None:
        return None


class BaseSession:
    """Defaults for the optional parts of :class:`duplexcua.api.AgentSession`."""

    info: SessionInfo
    key_env: str | None = None
    """Name of the environment variable the session reads its API key from when it starts: the profile's
    ``api_key_env``, else the protocol's own variable. None: the session, as configured, sends no key."""

    def __init__(self, *, frame_log: FrameLog | None = None, playback_probe: PlaybackProbe | None = None):
        self.frame_log: FrameLog = frame_log or NoFrameLog()
        self.playback_probe = playback_probe

    async def request_response(self) -> None:
        return None

    def accepts_response_request(self) -> bool:
        return True

    async def interrupt(self, heard: Sequence[HeardAudio]) -> None:
        return None

    async def cancel_response(self) -> None:
        return None

    def secrets(self) -> tuple[str, ...]:
        """Strings that must never be written to a trial's files (API keys)."""
        return ()

    def connection_seconds(self) -> float | None:
        """How long the connection has been open, for protocols budgeted by connection time."""
        return None

    def delivered_state(self, state_text: str, *, initial: bool = False) -> str | None:
        """The state text of an observation as the model received it (``initial``: the start observation).
        Sessions that rewrite or shorten observations override this, so that the stored observation and the
        conditions read from it match what the model was given. None: nothing of the state was delivered."""
        return state_text

    async def stop(self) -> Sequence[AgentEvent]:
        """The trial's outcome is decided and playback has stopped: stop generating. Returns the events that
        close what was in progress; they are recorded before the trial's end."""
        return ()
