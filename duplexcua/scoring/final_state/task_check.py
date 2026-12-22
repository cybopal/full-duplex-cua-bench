"""The check of a base task: its specification, its parameters and how a card overrides them."""
from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class TaskCheck:
    """How the final state of one base task is checked.

    ``entries`` is the check specification (``checks.registry``), ``check`` of the task record. ``answer`` is
    present when the task asks the agent to report something aloud: ``{"source", "rubric", "required_when"?}``
    describes what the report is reviewed against.
    """

    entries: tuple[Mapping[str, Any], ...]
    answer: Mapping[str, Any] | None = None

    @classmethod
    def of(cls, task: Mapping[str, Any]) -> "TaskCheck":
        return cls(tuple(task["check"]), task.get("answer"))

    @property
    def spec(self) -> list[Mapping[str, Any]]:
        return list(self.entries)

    @property
    def params(self) -> dict[str, Any]:
        """The task's parameters: the parameters of all entries in one mapping (first entry wins on a name)."""
        merged: dict[str, Any] = {}
        for entry in self.entries:
            for name, value in (entry.get("params") or {}).items():
                merged.setdefault(name, value)
        return merged

    def overridden(self, patch: Mapping[str, Any]) -> "TaskCheck":
        """The check with a card's parameter override applied to every entry that has the parameter.

        A mapping is merged key by key, anything else replaces the old value and must have its type; naming a
        parameter that no entry has is an error.
        """
        if not isinstance(patch, Mapping):
            raise ValueError("override: expected object")
        known = self.params
        for name in patch:
            if name not in known:
                raise ValueError(f"unknown check parameter: {name}")
        entries = []
        for entry in self.entries:
            params = entry.get("params") or {}
            entries.append({**entry, "params": _merged(params, {k: v for k, v in patch.items() if k in params})})
        return TaskCheck(tuple(entries), self.answer)


def _merged(original: Mapping[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(dict(original))
    for name, value in patch.items():
        if name not in original:
            raise ValueError(f"unknown check parameter: {name}")
        old = original[name]
        if isinstance(old, dict):
            if not isinstance(value, Mapping):
                raise ValueError(f"override type mismatch: {name}")
            result[name] = _merged(old, value)
        else:
            if type(old) is not type(value):
                raise ValueError(f"override type mismatch: {name}")
            result[name] = copy.deepcopy(value)
    return result
