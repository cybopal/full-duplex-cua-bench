"""Documents collected as snapshots: which saved document carries a task's result, and what became of the
documents that were open before the trial.

A section lists ``documents``: ``[{"url", "live", "disk", "modified", "source_only"?}]``. ``live`` is a
snapshot of the document as the application shows it, ``disk`` a snapshot of the file it was last saved to;
both are mappings with a ``kind`` and the content of that kind of document. ``source_only`` marks a file that
was read from disk without being open. The initial state lists the documents open before the trial.

An *audit* looks at one saved snapshot next to the snapshot the task's ``document`` had initially and returns
findings. :func:`document_checks` runs an audit on every saved document of the right kind, wherever it was
saved, and reports

* the findings of the first document that meets all of them, else of the one that meets most; a lone failed
  ``saved_document_found`` when no document of that kind was saved;
* ``source_preservation:<path>`` per initially open document: a document that is no longer open has an
  unchanged file; another task's document is unchanged; the task's own document is unchanged, or changed
  only as the task allows (the findings marked as preservation hold for it and it is saved as shown).
"""
from __future__ import annotations

from typing import Any, Callable, Iterable, Iterator, Mapping, NamedTuple

from .guest_files import local_path, unchanged
from .registry import Check, check
from .sections import collected, initial_state

SAVED_AS_SHOWN = "saved_live_matches_disk"
NOT_FOUND = "saved_document_found"
SOURCE_PREFIX = "source_preservation:"
DOCUMENT = "document"


class Finding(NamedTuple):
    """One result of an audit; ``preservation`` marks a finding about content the task must not change."""

    name: str
    ok: bool
    preservation: bool = False


Audit = Callable[[Any, Any, Mapping[str, Any], Mapping[str, Any]], Iterable[Finding]]
Projection = Callable[[Any], Any]
SourceRule = Callable[[Mapping[str, Any], Any, Mapping[str, Any]], bool]


def finding(name: str, ok: Any) -> Finding:
    """A finding about the task's result."""
    return Finding(name, bool(ok))


def preserved(name: str, ok: Any) -> Finding:
    """A finding about content the task must leave as it was."""
    return Finding(name, bool(ok), True)


def without(mapping: Mapping[str, Any], *keys: str) -> dict[str, Any]:
    """``mapping`` without ``keys``."""
    return {key: value for key, value in mapping.items() if key not in keys}


def single_spaced(text: Any) -> str:
    """``text`` with every run of whitespace written as one space."""
    return " ".join(str(text).split())


def audited(data: Mapping[str, Any], before: Mapping[str, Any], params: Mapping[str, Any], audit: Audit,
            projection: Projection | None = None) -> list[Finding]:
    """The findings of the saved document that best carries the task's result (module docstring).

    ``projection`` is applied to both snapshots of a document before they are compared for
    ``saved_live_matches_disk``. Raises when any candidate cannot be audited.
    """
    documents = data.get("documents", [])
    original = next((d["disk"] for d in before.get("documents", []) if local_path(d["url"]) == params[DOCUMENT]),
                    None)
    candidates = []
    for document in documents:
        if document.get("source_only"):
            continue
        saved = document.get("disk")
        if not saved or not original or saved.get("kind") != original.get("kind"):
            continue
        shown = document.get("live")
        as_shown = shown == saved if projection is None else projection(shown) == projection(saved)
        findings = [finding(SAVED_AS_SHOWN, as_shown and not document.get("modified"))]
        findings.extend(audit(saved, original, data, params))
        candidates.append(findings)
    best = max(candidates, key=lambda findings: sum(f.ok for f in findings), default=[finding(NOT_FOUND, False)])
    return next((findings for findings in candidates if all(f.ok for f in findings)), best)


def source_checks(data: Mapping[str, Any], before: Mapping[str, Any], params: Mapping[str, Any], audit: Audit,
                  projection: Projection | None = None, source_rule: SourceRule | None = None) -> Iterator[Check]:
    """``source_preservation:<path>`` for every document that was open before the trial.

    ``source_rule(document, original, params)`` replaces the audit as the judge of a changed task document.
    """
    files, initial_files = data.get("files", {}), before.get("files", {})
    originals = {local_path(d["url"]): d["disk"] for d in before.get("documents", [])}
    current = {local_path(d["url"]): d for d in data.get("documents", [])}
    for path, original in originals.items():
        document = current.get(path)
        if document is None:
            kept = unchanged(initial_files.get(path), files.get(path))
        elif path != params[DOCUMENT]:
            kept = document["disk"] == original and document["live"] == original
        elif document["disk"] == original and document["live"] == original:
            kept = True
        elif source_rule is not None:
            kept = source_rule(document, original, params)
        else:
            alone = dict(data, documents=[dict(document, source_only=False)])
            relevant = [f for f in audited(alone, before, params, audit, projection)
                        if f.preservation or f.name == SAVED_AS_SHOWN]
            kept = bool(relevant) and all(f.ok for f in relevant)
        yield check(SOURCE_PREFIX + path, kept)


def document_checks(state: Mapping[str, Any], params: Mapping[str, Any], audit: Audit, *,
                    projection: Projection | None = None, source_rule: SourceRule | None = None) -> Iterator[Check]:
    """The checks of one document task: the best candidate's findings, all or none, then one
    ``source_preservation:<path>`` per initially open document.

    Parameters read here: ``section``, ``document`` (path of the task's document).
    """
    data = collected(state, params).data
    before = collected(initial_state(state), params).data
    yield from [check(f.name, f.ok) for f in audited(data, before, params, audit, projection)]
    yield from source_checks(data, before, params, audit, projection, source_rule)
