"""One trial on disk: trace, final state, metadata and stored observations."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from ..api import Event, ItemCard
from ..trace import Trace, parse_trace

OBSERVATION_FILE = re.compile(r"observations/\d+\.txt")
OBSERVATION_DOCUMENT = re.compile(r"observations/\d+\.json")
TRACE_FILE, FINAL_STATE_FILE, META_FILE = "trace.jsonl", "final_state.json", "meta.json"


class Observations:
    """The stored observations of a trial, addressed by the reference written in the trace.

    Text observations (``observations/NNNN.txt``) are referenced by the ``file`` of an
    ``observation`` event; structured ones (``observations/NNNN.json``) by the
    ``observation`` of a ``tool_return`` event.
    """

    def __init__(self, directory: Path | None):
        self.directory = directory

    @staticmethod
    def is_reference(name: Any) -> bool:
        return isinstance(name, str) and bool(OBSERVATION_FILE.fullmatch(name))

    def lines(self, name: Any, *, lenient: bool = False) -> list[str] | None:
        """Lines of one observation, or None when it is not a valid reference or cannot be read.

        ``lenient`` replaces undecodable bytes instead of treating the file as unreadable.
        """
        if self.directory is None or not self.is_reference(name):
            return None
        path = self.directory / name
        try:
            if lenient:
                return path.read_text(encoding="utf-8", errors="replace").splitlines() if path.is_file() else None
            return path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError):
            return None

    def document(self, name: Any) -> Mapping[str, Any] | None:
        """One structured observation, or None when it is not a valid reference or cannot be read.

        The document holds what the tool returned to the model (``visible_response``) and the
        raw result it was rendered from (``guest_result``, with the element tree).
        """
        raw = self.document_bytes(name)
        if raw is None:
            return None
        try:
            loaded = json.loads(raw)
        except ValueError:
            return None
        return loaded if isinstance(loaded, dict) else None

    def document_bytes(self, name: Any) -> bytes | None:
        """The stored bytes of one structured observation (what its digest is taken over), or None."""
        if self.directory is None or not isinstance(name, str) or not OBSERVATION_DOCUMENT.fullmatch(name):
            return None
        try:
            return (self.directory / name).read_bytes()
        except OSError:
            return None


def check_passed(check: Mapping[str, Any] | None) -> bool | None:
    """Three-valued verdict of a final-state check: None when it is missing or did not run cleanly."""
    if not check or check.get("error") or any(str(d).startswith("ERROR") for d in check.get("details", [])):
        return None
    return check.get("passed")


@dataclass
class Trial:
    """Everything scoring reads about one completed trial."""

    card: ItemCard
    trace: Trace
    final_state: Mapping[str, Any]
    meta: Mapping[str, Any]
    observations: Observations
    directory: Path | None = None
    trace_sha256: str | None = None
    final_state_sha256: str | None = None

    @property
    def events(self) -> list[Event]:
        return self.trace.events

    @property
    def main_check(self) -> Mapping[str, Any] | None:
        return (self.final_state.get("checks") or {}).get("main")

    @property
    def secondary_check(self) -> Mapping[str, Any] | None:
        return (self.final_state.get("checks") or {}).get("secondary")

    @property
    def episode_end(self) -> Event | None:
        return next((e for e in reversed(self.events) if e["kind"] == "episode_end"), None)

    @classmethod
    def load(cls, directory: Path, card: ItemCard) -> "Trial":
        """Read ``trace.jsonl``, ``final_state.json`` and ``meta.json`` of a trial directory."""
        raw_trace = (directory / TRACE_FILE).read_bytes()
        raw_state = (directory / FINAL_STATE_FILE).read_bytes()
        meta_path = directory / META_FILE
        trace = parse_trace(raw_trace)
        if trace.header.item_id != card.item_id:
            raise ValueError(f"trace of {trace.header.item_id!r} found in the trial of {card.item_id!r}")
        return cls(card=card, trace=trace, final_state=json.loads(raw_state),
                   meta=json.loads(meta_path.read_bytes()) if meta_path.is_file() else {},
                   observations=Observations(directory), directory=directory,
                   trace_sha256=hashlib.sha256(raw_trace).hexdigest(),
                   final_state_sha256=hashlib.sha256(raw_state).hexdigest())
