"""Final-state checks by name: the registry, the check specification and the runner.

A *check function* is a pure function of the collected state, its parameters and the agent's spoken reply. It
yields zero or more *checks*, each ``{"name", "ok"}`` with an optional ``detail`` (anything JSON) and an optional
``evidence_missing: true`` (the state does not hold what the check needs, so a failure proves nothing)::

    @register("files.preserved")
    def files_preserved(state, params, reply):
        yield check("files_preserved", ...)

A *check specification* is the ordered list of entries a task is checked with::

    [{"fn": "files.preserved", "params": {...}}, {"fn": "records.after_changes", "params": {...}, "on_error": "required_evidence"}]

Entries run in order and their checks are concatenated. The names of the checks, their order and whether a
check is emitted at all are decided by the functions and their parameters, never by the runner. ``on_error``
names the failed check that stands for an entry whose function raised: the checks it had already yielded are
kept, the named check is added, and the remaining entries are skipped (the state is not what the following
functions expect either). Without ``on_error`` the exception propagates and the trial cannot be scored.
An entry with ``"after_error": true`` is not skipped: it reports on the collection itself and runs whatever
happened before it.
"""
from __future__ import annotations

import importlib
import json
from typing import Any, Callable, Iterable, Mapping, Protocol

Check = dict[str, Any]
CheckFunction = Callable[[Mapping[str, Any], Mapping[str, Any], str], Iterable[Check]]
# Modules of this package that register check functions when imported.
FUNCTION_MODULES: tuple[str, ...] = (
    "evidence",
    "files",
    "records",
    "documents",
    "contacts_cards",
    "contacts_database",
    "music",
    "vault",
    "notes_vault",
    "notes_edits",
    "notes_embeds",
    "finder_entries",
    "finder_moves",
    "finder_volumes",
    "code_workspace",
    "code_text",
    "code_typescript",
    "reminders_store",
    "reminders_tokens",
    "reminders_items",
    "collected_files",
    "archives",
    "text_files",
    "store_reminders",
    "store_music",
    "folder_listing",
    "writer_workspace",
    "writer_documents",
    "writer_paragraphs",
    "writer_structure",
    "writer_annotations",
    "writer_new_document",
    "calc_workbook",
    "calc_rows",
    "calc_formulas",
    "calc_conditional",
    "calc_charts",
    "calc_pivot",
    "calc_pdf",
    "calc_preservation",
    "impress_deck",
    "impress_slide",
    "impress_image",
    "impress_layout",
    "impress_saved",
    "impress_pdf",
    "impress_workspace",
    "snapshot_writer",
    "snapshot_calc",
    "snapshot_impress",
    "pdf_pages",
    "pdf_sequence",
    "pdf_annotations",
    "pdf_compressed",
    "pdf_preserved",
    "preview_app",
)

_FUNCTIONS: dict[str, CheckFunction] = {}


class UnknownCheck(LookupError):
    """A specification names a check function that is not registered."""


def register(name: str) -> Callable[[CheckFunction], CheckFunction]:
    """Register a check function under ``name`` (``<family>.<what it checks>``)."""
    def decorator(function: CheckFunction) -> CheckFunction:
        if name in _FUNCTIONS and _FUNCTIONS[name] is not function:
            raise ValueError(f"check function {name!r} is registered twice")
        _FUNCTIONS[name] = function
        return function
    return decorator


def load_functions() -> None:
    """Import the modules that register the package's check functions."""
    for module in FUNCTION_MODULES:
        importlib.import_module(f"{__package__}.{module}")


def registered(name: str) -> CheckFunction:
    """The function registered under ``name``."""
    try:
        return _FUNCTIONS[name]
    except KeyError:
        raise UnknownCheck(f"check function {name!r} is not registered") from None


def check(name: str, ok: Any, detail: Any = None) -> Check:
    """One check: its name, whether it holds, and optional supporting detail."""
    item: Check = {"name": name, "ok": bool(ok)}
    if detail is not None:
        item["detail"] = detail
    return item


def outcome(checks: Iterable[Check]) -> dict[str, Any]:
    """``{"passed", "checks"}``: passed when there is at least one check and every check holds.

    The checks are returned as plain JSON values, detached from the state they were computed from.
    """
    plain = json.loads(json.dumps(list(checks), ensure_ascii=False))
    return {"passed": bool(plain) and all(bool(c.get("ok")) for c in plain), "checks": plain}


def is_entry_list(spec: Any) -> bool:
    """Whether ``spec`` is a list of ``{"fn", "params"}`` entries."""
    return isinstance(spec, list) and all(isinstance(e, Mapping) and isinstance(e.get("fn"), str) for e in spec)


class CheckRunner(Protocol):
    """Runs a check specification on a collected state."""

    def run(self, app: str, state: Mapping[str, Any], spec: Any, reply: str) -> dict[str, Any]:
        """``{"passed", "checks"}`` for one task: ``app`` is the task's application family, ``spec`` its
        check specification, ``reply`` what the agent said aloud."""


class RegistryRunner:
    """The default runner: every entry of a specification must name a registered function."""

    def __init__(self) -> None:
        load_functions()

    def run(self, app: str, state: Mapping[str, Any], spec: Any, reply: str = "") -> dict[str, Any]:
        if not is_entry_list(spec):
            raise ValueError(f"the check specification of this {app} task is not a list of entries")
        checks: list[Check] = []
        failed = False
        for entry in spec:
            if failed and not entry.get("after_error"):
                continue
            try:
                for item in self.entry_checks(app, entry, state, reply):
                    checks.append(item)
            except UnknownCheck:
                raise
            except Exception as error:   # noqa: BLE001 - the entry declares how an unreadable state is reported
                if "on_error" not in entry:
                    raise
                checks.append(check(entry["on_error"], False, repr(error)))
                failed = True
        return outcome(checks)

    def entry_checks(self, app: str, entry: Mapping[str, Any], state: Mapping[str, Any], reply: str) -> Iterable[Check]:
        """The checks of one entry; ``app`` is the application family of the task being checked."""
        return registered(entry["fn"])(state, entry.get("params") or {}, reply)
