"""Checks every task with a collected file listing gets: the evidence is there, the files the task does not
write are unchanged, and nothing was added that the task did not ask for.

The section holds ``running``, ``windows`` and ``files``: ``{absolute path: {"type", "sha256", "data", ...}}``.
A task declares the paths it may write (``mutable``, and everything below a path of ``mutable_prefixes``) and
the roots that belong to it (``owned_roots``); a new file below such a root that the task may not write is an
unrequested file. A file is unchanged when its entry is: the identity on disk (inode, device) and the derived
views of the content (``data``, ``pdf``, ``image``, ``members``) do not count, the digest does.

The task's ``output`` may be written under a name that differs from the requested one only within the name
tier, when the task declares that tier for the output's file name (``text_tiers``): exactly one new file in
the output's directory with such a name stands in for the output and may be written. Two such files stand in
for nothing.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Iterator, Mapping

from .guest_files import local_path, unchanged
from .declared_tiers import DeclaredTiers
from .registry import Check, check, register
from .sections import collected, initial_state


def under(path: str, root: str) -> bool:
    """Whether ``path`` is ``root`` or lies below it."""
    return path == root or path.startswith(root + "/")


@dataclass(frozen=True)
class Output:
    """Where the task's output is looked for.

    ``path`` is the declared path or the one new file that stands in for it; ``stand_ins`` is ``None`` when
    the task declares no name tier for the output's file name, else the new files with a matching name.
    """

    declared: Any
    path: Any
    stand_ins: list[str] | None

    def written(self, files: Mapping[str, Any]) -> bool:
        """Whether the output exists: the one stand-in where stand-ins are accepted, else the declared path."""
        if self.stand_ins is None:
            return self.declared in files
        return len(self.stand_ins) == 1


def output_of(params: Mapping[str, Any], files: Any, before: Any) -> Output:
    """The task's output among the collected ``files``, given the files collected ``before`` the trial."""
    declared = params.get("output")
    if not declared:
        return Output(declared, declared, None)
    wanted = PurePosixPath(declared)
    tiers = DeclaredTiers(params)
    if not tiers.is_name(wanted.name):
        return Output(declared, declared, None)
    stand_ins = [path for path in files
                 if path not in before and PurePosixPath(path).parent == wanted.parent
                 and tiers.name_equal(wanted.name, PurePosixPath(path).name)]
    return Output(declared, stand_ins[0] if len(stand_ins) == 1 else declared, stand_ins)


class Writable:
    """The paths a task may write."""

    def __init__(self, params: Mapping[str, Any], output: Output) -> None:
        self._paths = set(params.get("mutable", []))
        self._prefixes = params.get("mutable_prefixes", [])
        if output.stand_ins is not None and len(output.stand_ins) == 1:
            self._paths.add(output.path)

    def __contains__(self, path: Any) -> bool:
        return path in self._paths or any(under(path, prefix) for prefix in self._prefixes)


@register("collected_files.readable")
def readable(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> tuple[Check, ...]:
    """No check: raises unless the state collected before the trial is a mapping (or absent).

    Meant to open a specification without ``on_error``: a trial whose initial state is not even a mapping
    cannot be scored. Parameters: ``section``.
    """
    collected(initial_state(state), params)
    return ()


@register("collected_files.evidence")
def evidence(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> list[Check]:
    """Three checks, all or none.

    ``collection_complete``   the collection succeeded and reported no error
    ``initial_evidence``      the section was collected before the trial as well
    ``application_running``   the application was running with at least one window

    Parameters: ``section``. Raises when the section cannot be read.
    """
    data, before = collected(state, params).data, collected(initial_state(state), params).data
    return [check("collection_complete", state.get("collect_ok") is True and not state.get("collect_errors")),
            check("initial_evidence", bool(before)),
            check("application_running", data.get("running") is True and bool(data.get("windows")))]


@register("collected_files.preserved")
def preserved(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """Two checks on the file listing.

    ``unrelated_files_preserved``   every initial file the task may not write is unchanged
    ``no_unrequested_files``        no new file below ``owned_roots`` except the ones the task may write; the
                                    detail lists the offending paths

    Parameters: ``section``; ``mutable``, ``mutable_prefixes``, ``owned_roots`` (lists of paths, each
    optional); ``output`` with ``text_tiers`` (see the module description); and two exemptions for new files:
    ``open_documents_exempt`` (the file of a document listed in the section's ``documents`` is no extra) and
    ``library_tracks_exempt`` (neither is the file of a track of the section's ``native`` library).
    Raises when a listing cannot be read.
    """
    data, initial = collected(state, params).data, collected(initial_state(state), params).data
    files, before = data.get("files", {}), initial.get("files", {})
    writable = Writable(params, output_of(params, files, before))
    yield check("unrelated_files_preserved",
                all(unchanged(entry, files.get(path)) for path, entry in before.items() if path not in writable))
    roots = params.get("owned_roots", [])
    extras = [path for path in files
              if path not in before and any(under(path, root) for root in roots) and path not in writable]
    if params.get("open_documents_exempt"):
        documents = {local_path(document["url"]) for document in data.get("documents", [])}
        extras = [path for path in extras if path not in documents]
    if params.get("library_tracks_exempt"):
        extras = [path for path in extras
                  if not any(track["location"] == path for track in (data.get("native") or {}).get("tracks", []))]
    yield check("no_unrequested_files", not extras, extras)


@register("collected_files.alias")
def alias(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``native_alias_target``: the output exists, is a file and is an alias of ``source``.

    Parameters: ``section``, ``source``, ``output`` with ``text_tiers`` (a stand-in is accepted as described
    in the module description).
    """
    data, initial = collected(state, params).data, collected(initial_state(state), params).data
    files = data.get("files", {})
    output = output_of(params, files, initial.get("files", {}))
    entry = files.get(output.path, {})
    yield check("native_alias_target", output.written(files) and entry.get("type") == "file"
                and entry.get("alias_target") == params["source"])


@register("collected_files.moved")
def moved(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """A file was moved from ``source`` to ``output`` rather than copied or written again.

    ``<moved_check>``     the file at ``output`` is the initial file at ``source``: unchanged, and the same
                          file on disk (inode and device)
    ``<removed_check>``   neither ``source`` nor ``old_path`` exists any more

    Parameters: ``section``, ``source``, ``output``, ``old_path``, and the two check names.
    """
    data, initial = collected(state, params).data, collected(initial_state(state), params).data
    files, before = data.get("files", {}), initial.get("files", {})
    original, entry = before.get(params["source"], {}), files.get(params["output"], {})
    yield check(params["moved_check"], unchanged(original, entry) and entry.get("ino") == original.get("ino")
                and entry.get("dev") == original.get("dev") and bool(original))
    yield check(params["removed_check"], params["source"] not in files and params["old_path"] not in files)
