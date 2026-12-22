"""Checks on a listing of file system entries, as a file manager task leaves it.

A *listing* maps a path relative to the task's folder to ``{"type", "sha256", "tags", "locked", "ino", "dev"}``.
The collected state holds the folder's listing under ``files`` and the one taken before the trial under
``initial.files``; other listings (the audit of a disk image, for example) are named by the ``listing``
parameter, the keys that lead to them from the top of the state.

An entry is named by ``path`` or, for something the trial had to create at the top of the folder, by
``new_name``: the one new top-level entry whose name equals it in the name tier (case, separators and joined
writing do not count). A name listed in ``literal_separator_names`` keeps its separators in that comparison.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from ...matching.text_tiers import MACOS_RULES, name_equal
from .registry import Check, check, register

FILES = ("files",)
INITIAL = "initial"
_IDENTITY = ("ino", "dev")


def mapping_at(state: Mapping[str, Any], keys: Any) -> Any:
    """The mapping reached from ``state`` through ``keys``; a missing or empty step is an empty mapping."""
    found: Any = state
    for key in keys:
        found = found.get(key) or {}
    return found


def listing(state: Mapping[str, Any], params: Mapping[str, Any]) -> Any:
    """The listing the parameters name (``listing``), by default the task folder's."""
    return mapping_at(state, params.get("listing", FILES))


def initial_files(state: Mapping[str, Any]) -> Any:
    """The task folder's listing before the trial; empty when the state has no initial collection."""
    before = state.get(INITIAL)
    if isinstance(before, dict):
        return before.get(FILES[0]) or {}
    return {}


def tags_of(entry: Any) -> set:
    """The tags of an entry as a set; something that is not an entry has none."""
    if not isinstance(entry, dict):
        return set()
    return set(entry.get("tags") or [])


def entry_matches(entry: Any, *, kind: str = "file", sha256: str | None = None, tags: set | None = None,
                  locked: bool | None = False) -> bool:
    """Whether ``entry`` is of ``kind`` with that content digest, exactly those tags and that lock state.

    ``sha256``, ``tags`` and ``locked`` are not compared when ``None``.
    """
    if not isinstance(entry, dict) or entry.get("type") != kind:
        return False
    if sha256 is not None and entry.get("sha256") != sha256:
        return False
    if tags is not None and tags_of(entry) != tags:
        return False
    if locked is not None and bool(entry.get("locked")) != bool(locked):
        return False
    return True


def same_identity(first: Any, second: Any) -> bool:
    """Whether two entries are the same object on disk (inode and device), as far as both report one."""
    if not isinstance(first, dict) or not isinstance(second, dict):
        return False
    if first.get(_IDENTITY[0]) is None or second.get(_IDENTITY[0]) is None:
        return False
    return all(first.get(field) == second.get(field) for field in _IDENTITY)


def new_root_name(files: Any, before: Any, expected: str, literal_separator_names: Any) -> str:
    """The key of the one new top-level entry named ``expected`` in the name tier, else ``expected`` itself."""
    if expected in files:
        return expected
    literal = expected in literal_separator_names
    matches = [key for key in files if key not in before and "/" not in key
               and name_equal(expected, key, rules=MACOS_RULES, literal_separators=literal)]
    return matches[0] if len(matches) == 1 else expected


def located(state: Mapping[str, Any], params: Mapping[str, Any]) -> tuple[Any, str]:
    """``(listing, key)`` of the entry the parameters name by ``path`` or ``new_name``."""
    files = listing(state, params)
    if "new_name" in params:
        return files, new_root_name(files, initial_files(state), params["new_name"],
                                    params["literal_separator_names"])
    return files, params["path"]


@register("finder.state_flag")
def state_flag(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the value reached through ``key`` (a list of keys from the top of the state) is truthy."""
    *parents, last = params["key"]
    yield check(params["name"], bool(mapping_at(state, parents).get(last)))


@register("finder.entry")
def entry(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the entry exists with the expected type, content, tags and lock state.

    Parameters: ``name``; ``path`` or ``new_name`` (with ``literal_separator_names``); ``locked``; optionally
    ``type`` (``file`` when absent), ``sha256``, ``tags`` (the exact set; not compared when absent), ``listing``.
    """
    files, key = located(state, params)
    found = files.get(key)
    tags = set(params["tags"]) if "tags" in params else None
    yield check(params["name"], entry_matches(found, kind=params.get("type", "file"), sha256=params.get("sha256"),
                                              tags=tags, locked=params["locked"]), found)


@register("finder.entry_flag")
def entry_flag(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the entry at ``path`` exists and its field ``key`` is ``true``."""
    found = listing(state, params).get(params["path"])
    yield check(params["name"], isinstance(found, dict) and found.get(params["key"]) is True, found)


@register("finder.entry_tags")
def entry_tags(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the entry's tags are the tags of ``tags`` plus, for each tag of ``named_tags``, exactly one
    tag that equals it in the name tier, and nothing else.

    Parameters: ``name``; ``path`` or ``new_name``; ``tags``; ``named_tags``.
    """
    files, key = located(state, params)
    found = files.get(key)
    exact, named = params["tags"], params["named_tags"]
    ok = (len(tags_of(found)) == len(exact) + len(named) and all(tag in tags_of(found) for tag in exact)
          and all(sum(name_equal(wanted, tag, rules=MACOS_RULES) for tag in tags_of(found)) == 1
                  for wanted in named))
    yield check(params["name"], ok, {"actual_tags": sorted(tags_of(found))})


@register("finder.absent")
def absent(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the listing has no entry at ``path``."""
    files = listing(state, params)
    yield check(params["name"], params["path"] not in files, {"present": params["path"] in files})


@register("finder.same_identity")
def same_identity_check(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the entry is the object that was at ``initial_path`` before the trial (moved or renamed, not
    copied). No check when the initial listing does not hold ``initial_path``.

    Parameters: ``name``; ``initial_path``; ``path`` or ``new_name``.
    """
    before = initial_files(state)
    files, key = located(state, params)
    found = files.get(key)
    source = params["initial_path"]
    if source in before:
        yield check(params["name"], same_identity(before[source], found),
                    {"initial_ino": before[source].get("ino"), "final_ino": found and found.get("ino")})


@register("finder.inventory")
def inventory(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the listing holds exactly the expected paths.

    Expected are ``paths``, the entries named by ``new_names`` and, when ``destination`` is given, that new
    top-level folder with one member per name of ``selected``. Parameters: ``name``; any of ``paths``,
    ``new_names``, ``destination`` with ``selected``; ``literal_separator_names`` with the last two; ``listing``.
    """
    files = listing(state, params)
    before = initial_files(state)
    expected = list(params.get("paths", []))
    for name in params.get("new_names", []):
        expected.append(new_root_name(files, before, name, params["literal_separator_names"]))
    if "destination" in params:
        folder = new_root_name(files, before, params["destination"], params["literal_separator_names"])
        expected += [folder] + [f"{folder}/{name}" for name in params["selected"]]
    expected.sort()
    yield check(params["name"], sorted(files.keys()) == expected,
                {"expected": expected, "actual": sorted(files.keys())})
