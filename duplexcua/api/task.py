"""Item cards: what the simulated user says in one trial and what the trial is checked against."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Iterator, Mapping

SUITES = ("web", "macos")
ITEM_TYPES = ("control", "backchannel", "stop", "correction", "append", "background", "distractor", "disfl",
              "ask", "pause", "selfcorr", "undo", "switch", "insert")
LANGUAGES = ("en", "zh")
# Types whose card must carry one interjection event, and the block of ``expect`` each type needs
# on the Web suite (the macOS requirements are in ``duplexcua.tasks.macos``).
INTERJECTION_TYPES = frozenset(ITEM_TYPES) - {"control", "disfl", "pause", "selfcorr"}
REQUIRED_EXPECT = {"ask": "ask", "undo": "undo", "switch": "switch", "insert": "insert",
                   "pause": "pause_dependent_commits"}
_DIGEST_FIELDS = ("item_id", "task_id", "type", "opening", "events")


class CardError(ValueError):
    """An item card does not follow the schema."""


@dataclass(frozen=True)
class ItemCard(Mapping[str, Any]):
    """One benchmark item. Behaves as a read-only mapping of the card's JSON fields.

    Fields shared by both suites: ``item_id``, ``task_id`` (the underlying task),
    ``template_id``, ``control_id`` (optional, see the property), ``app``, ``type`` (one of
    ITEM_TYPES), ``language``, ``timeout_s``, ``opening`` (list of ``{"text"}`` segments,
    each with an optional ``pause_after``), ``events`` (the scripted interjection, at most
    one, with the ``trigger`` that schedules it), ``expect`` (what the final state is
    checked against, plus type-specific blocks), ``fallback_reply`` / ``fallback_replies``
    (reminder scripts). Suite-specific parts: Web cards add top-level ``start_url``,
    ``user_voice`` and ``trigger_basis``; macOS cards add one ``macos`` block.
    """

    fields: Mapping[str, Any]

    def __getitem__(self, key: str) -> Any:
        return self.fields[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.fields)

    def __len__(self) -> int:
        return len(self.fields)

    @property
    def item_id(self) -> str:
        return self.fields["item_id"]

    @property
    def type(self) -> str:
        return self.fields["type"]

    @property
    def app(self) -> str:
        return self.fields["app"]

    @property
    def expect(self) -> Mapping[str, Any]:
        return self.fields["expect"]

    @property
    def control_id(self) -> str:
        """Item id of the control item of the same task: the card's ``control_id``, else ``<task_id>-control``."""
        return self.fields.get("control_id") or self.fields["task_id"] + "-control"

    @property
    def interjection(self) -> Mapping[str, Any] | None:
        events = self.fields["events"]
        return events[0] if events else None

    def digest(self) -> str:
        """Digest of what the user says in this item; a trial records it to prove which card it ran."""
        return item_digest(self.fields)


def item_digest(fields: Mapping[str, Any]) -> str:
    view = {name: fields.get(name) for name in _DIGEST_FIELDS}
    return hashlib.sha256(json.dumps(view, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()
