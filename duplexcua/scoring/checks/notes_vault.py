"""Checks on a vault of Markdown notes: the editor, and what a trial left alone in the vault and beside it.

The state lists, at its top level, the editor (``obsidian``: ``running``, ``open_files``, ``active_file``), the
notes (``vault_files``: ``{path relative to the vault: {"exists", "sha256", "text"}}``), watched files outside
the vault (``extra_files``, by absolute path, same entries) and the names in the download folder
(``downloads_files``); ``initial`` holds the same for the state before the trial.

A file the task creates is looked up by its expected path, else as the one new file of the same folder whose
name equals the expected name in the name tier. ``literal_separator_prefixes`` lists the beginnings of file
names whose separators are part of the name: such a name is compared as text instead.
"""
from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any, Iterator, Mapping

from ...matching.text_tiers import MACOS_RULES, name_equal
from .registry import Check, check, register

EDITOR = "obsidian"
VAULT_FILES = "vault_files"
EXTRA_FILES = "extra_files"
DOWNLOADS = "downloads_files"
INITIAL = "initial"
PRESERVED_CHECK_PREFIX = "preserved:"
# The editor's own settings folder inside the vault: it may change at any time.
_SETTINGS_PREFIX = ".obsidian/"
_SHOWN = 5


def files_of(state: Mapping[str, Any], key: str) -> Any:
    """The file listing ``key`` of a state; an absent or empty one is an empty mapping."""
    return state.get(key) or {}


def initial_files(state: Mapping[str, Any], key: str) -> Any:
    """The file listing ``key`` of the state before the trial; anything but a mapping there is an error."""
    return (state.get(INITIAL) or {}).get(key) or {}


def note_text(files: Any, path: str) -> str:
    """The text of the file ``path`` (empty when there is none), Windows line breaks rewritten."""
    entry = files.get(path) or {}
    return (entry.get("text") or "").replace("\r\n", "\n")


def literal_separators(name: str, params: Mapping[str, Any]) -> bool:
    """Whether the separators of the file name are part of it (``literal_separator_prefixes``)."""
    return name.startswith(tuple(params.get("literal_separator_prefixes", ())))


def new_path(files: Any, before: Any, expected: str, params: Mapping[str, Any]) -> str:
    """Where the file expected at ``expected`` is: that path when it exists, else the only file that is not
    in ``before``, lies in the same folder and has an equal name; ``expected`` when there is no such one."""
    if expected in files:
        return expected
    wanted = PurePosixPath(expected)
    matches = [path for path in files
               if path not in before and PurePosixPath(path).parent == wanted.parent
               and name_equal(wanted.name, PurePosixPath(path).name, rules=MACOS_RULES,
                              literal_separators=literal_separators(wanted.name, params))]
    return matches[0] if len(matches) == 1 else expected


@register("notes.editor_running")
def editor_running(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``obsidian_running``: the editor reports that it is running."""
    editor = state.get(EDITOR) or {}
    yield check("obsidian_running", bool(editor.get("running")), editor)


@register("notes.note_open")
def note_open(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``target_note_open``: the note ``note`` is among the editor's open files or is its active file."""
    editor = state.get(EDITOR) or {}
    yield check("target_note_open",
                params["note"] in editor.get("open_files", []) or editor.get("active_file") == params["note"], editor)


def _new_attachment_digest(params: Mapping[str, Any]) -> Any:
    """The digest a new attachment may have, read from the parameter that ``attachment.digest`` names."""
    return params[params["attachment"]["digest"]] if "attachment" in params else None


def is_attachment(path: str, params: Mapping[str, Any]) -> bool:
    """Whether a vault path is an attachment of the kind ``attachment`` describes: its ``extension`` in any
    case, outside the folder ``excluded_prefix``."""
    rule = params["attachment"]
    return path.lower().endswith("." + rule["extension"]) and not path.startswith(rule["excluded_prefix"])


def _vault_inventory(vault: Any, before: Mapping[str, Any], params: Mapping[str, Any]) -> Iterator[Check]:
    may_change = set(params.get("allowed_modified", ()))
    changed = []
    for path, entry in before.items():
        if path in may_change or path.startswith(_SETTINGS_PREFIX):
            continue
        current = vault.get(path)
        if not isinstance(current, dict) or current.get("sha256") != entry.get("sha256"):
            changed.append(path)
    yield check("other_vault_files_preserved", not changed, {"modified_or_missing": changed[:_SHOWN]})

    added = set(vault) - set(before)
    expected_new = set()
    for wanted in set(params.get("allowed_new", ())):
        hits = [path for path in added if PurePosixPath(path).parent == PurePosixPath(wanted).parent
                and name_equal(PurePosixPath(wanted).name, PurePosixPath(path).name, rules=MACOS_RULES)]
        if len(hits) == 1:
            expected_new.add(hits[0])
    digest = _new_attachment_digest(params)
    attachments = 0
    unexpected = []
    for path, current in vault.items():
        if path in before or path in expected_new or path.startswith(_SETTINGS_PREFIX):
            continue
        if (digest and is_attachment(path, params) and isinstance(current, dict)
                and current.get("sha256") == digest and attachments == 0):
            attachments += 1
            continue
        unexpected.append(path)
    yield check("no_extra_vault_files", not unexpected, {"extra": unexpected[:_SHOWN]})


@register("notes.vault_preserved")
def vault_preserved(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """The files a task must not touch are untouched.

    ``preserved:<path>``            per entry of ``preserved_hashes`` (``{path: sha256}``, in its order): the
                                    note of that path, else the watched file of that path, has that digest
    ``other_vault_files_preserved`` every note of the initial vault is there with its digest, except
                                    ``allowed_modified`` and the editor's settings
    ``no_extra_vault_files``        the vault has no new file besides the editor's settings, one file per
                                    path of ``allowed_new`` (found by name in its folder) and, with
                                    ``attachment``, one attachment with the expected digest

    The last two are emitted only when the initial state lists its notes as a mapping.
    Parameters: ``preserved_hashes``; optionally ``allowed_modified``, ``allowed_new`` (lists of vault paths)
    and ``attachment`` (``{"digest": name of the parameter holding the sha256, "extension",
    "excluded_prefix"}``).
    """
    vault = files_of(state, VAULT_FILES)
    extra = files_of(state, EXTRA_FILES)
    for path, digest in (params.get("preserved_hashes") or {}).items():
        if path in vault:
            actual = (vault.get(path) or {}).get("sha256")
        elif path in extra:
            actual = (extra.get(path) or {}).get("sha256")
        else:
            actual = None
        yield check(f"{PRESERVED_CHECK_PREFIX}{path}", actual == digest, {"expected": digest, "actual": actual})
    initial = state.get(INITIAL)
    if isinstance(initial, dict) and isinstance(initial.get(VAULT_FILES), dict):
        yield from _vault_inventory(vault, initial[VAULT_FILES], params)


@register("notes.downloads_inventory")
def downloads_inventory(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``no_extra_downloads_files``: the download folder has no new name besides one per name of
    ``new_downloads`` (equal in the name tier, or as text for a name with literal separators).

    Emitted only when both the state and the initial state list the folder. Parameters: optionally
    ``new_downloads`` (file names) and ``literal_separator_prefixes``.
    """
    initial = state.get(INITIAL)
    if not (isinstance(initial, dict) and isinstance(initial.get(DOWNLOADS), list)
            and isinstance(state.get(DOWNLOADS), list)):
        return
    added = set(state[DOWNLOADS]) - set(initial[DOWNLOADS])
    expected_new = set()
    for wanted in set(params.get("new_downloads", ())):
        hits = [name for name in added
                if name_equal(wanted, name, rules=MACOS_RULES, literal_separators=literal_separators(wanted, params))]
        if len(hits) == 1:
            expected_new.add(hits[0])
    unexpected = sorted(added - expected_new)
    yield check("no_extra_downloads_files", not unexpected, {"extra": unexpected[:_SHOWN]})
