"""Views of a collected Writer or Calc state that the checks and the card predicates read.

``office_view`` returns the state with

* the document list limited to the task's own documents (its workspace and its input paths), so a second
  task's documents in the same trial are not mistaken for this task's work;
* for tasks whose documents are collected as native snapshots, the keys the checks expect (``uno``,
  ``workspace_files``, ``pdfs``, ``extra_files``) filled from those snapshots;
* ``office``: derived facts for predicates (below), and ``initial_office.persistent`` when the final and the
  initial collection can be compared.

Facts under ``office``: ``pdfs`` (the collected PDF records; a PDF that was looked for and not found is
``{"exists": false}``), ``persistent`` (everything that must survive an undo: documents, workspace files,
PDFs, other files; absent when a read failed), ``comments_count`` and ``comment`` (first comment, text
stripped) of the task's document, and for native snapshots ``tail_text`` (text of the last body element) and
``milestones`` (named facts configured per task in the dataset).
"""
from __future__ import annotations

import copy
import hashlib
import re
from typing import Any, Mapping
from urllib.parse import unquote

from . import odf_flat

OFFICE_APPS = ("writer", "calc")
# Parameters that name the document a task works on, in order of preference.
DOCUMENT_PARAMETERS = ("document", "copy_path", "source_path", "workbook_path", "csv_path")
_VOLATILE_FIELDS = frozenset({"runtime_uid", "modified", "view_data", "active_url", "active_sheet", "word_count",
                              "page_count", "page_number", "actual_page_style", "page_styles_by_page", "index",
                              "list_id"})
_FLAT_ODF = "odf-flat-v1"
_DISK_BUCKETS = ("workspace_files", "pdfs", "extra_files")
_TWO_DECIMALS = re.compile(r"[#0,]+\.00")
_MILESTONE_READ_ERRORS = (KeyError, IndexError, TypeError, ValueError)


def file_path(url: str) -> str:
    """The path of a ``file://`` URL."""
    return unquote(url).removeprefix("file://")


def _native_snapshot_view(state: dict, params: Mapping[str, Any], workspace: str) -> dict:
    """Fill the keys the checks read from the native snapshots of the open documents (in place)."""
    if "batch3" not in state:
        return state
    data = state["batch3"]
    exports = {d.get("url"): d for d in state.get("preservation_documents", [])}
    documents = []
    for raw in data.get("documents", []):
        if raw.get("source_only"):
            continue
        row = {"url": raw["url"], "modified": raw.get("modified"), "native": copy.deepcopy(raw.get("live"))}
        if raw["url"] in exports:
            row.update({k: v for k, v in exports[raw["url"]].items() if k in ("full_document", "runtime_uid")})
        documents.append(row)
    state["uno"] = {"ok": state.get("collect_ok") is True and bool(documents), "documents": documents}
    files = data.get("files")
    state["workspace_files"] = ({path[len(workspace) + 1:]: copy.deepcopy(info) for path, info in files.items()
                                 if path.startswith(workspace + "/")} if isinstance(files, dict) else None)
    output = params.get("output")
    state["pdfs"] = {output: copy.deepcopy(files.get(output))} if output and isinstance(files, dict) else {}
    state["extra_files"] = {}
    if isinstance(state.get("initial"), dict):
        _native_snapshot_view(state["initial"], params, workspace)
    return state


def _own_documents(state: dict, params: Mapping[str, Any], workspace: str, unsaved_document: bool) -> dict:
    """Limit the open documents to the task's own (in place); keep the full exports for preservation."""
    documents = state.get("uno", {}).get("documents", [])
    if "preservation_documents" not in state and documents and all(d.get("full_document") for d in documents):
        state["preservation_documents"] = copy.deepcopy(documents)
    if "preservation_documents" in state and "pair_b" in state:
        other = {(d.get("url", ""), d.get("runtime_uid", ""))
                 for d in state["pair_b"].get("uno", {}).get("documents", [])}
        state["preservation_documents"] = [d for d in state["preservation_documents"]
                                           if (d.get("url", ""), d.get("runtime_uid", "")) not in other]
    inputs = {value for name, value in params.items()
              if name.endswith("_path") and isinstance(value, str) and not name.startswith("pdf")}

    def own(document: Mapping[str, Any]) -> bool:
        path = file_path(document.get("url", ""))
        return (path in inputs or bool(workspace and path.startswith(workspace + "/"))
                or (not path and unsaved_document))
    if isinstance(state.get("uno"), dict):
        state["uno"]["documents"] = [d for d in state["uno"].get("documents", []) if own(d)]
    if isinstance(state.get("initial"), dict):
        _own_documents(state["initial"], params, workspace, unsaved_document)
    return state


def _task_document(state: Mapping[str, Any], params: Mapping[str, Any], unsaved_document: bool) -> Mapping | None:
    documents = state.get("uno", {}).get("documents", [])
    if unsaved_document:
        unsaved = [d for d in documents if not d.get("url")]
        return unsaved[0] if len(unsaved) == 1 else None
    target = next((params[name] for name in DOCUMENT_PARAMETERS if params.get(name)), None)
    return next((d for d in documents if file_path(d.get("url", "")) == target), None)


def _native_document(state: Mapping[str, Any], params: Mapping[str, Any]) -> Mapping | None:
    """The native snapshot of the task's document, when exactly one open document is that file."""
    target = params.get("document")
    if not state.get("collect_ok"):
        return None
    matches = [d for d in state.get("batch3", {}).get("documents", [])
               if file_path(d.get("url", "")) == target and not d.get("source_only")]
    if len(matches) == 1:
        return matches[0].get("live")
    documents = state.get("uno", {}).get("documents", []) if state.get("uno", {}).get("ok") else []
    matches = [d for d in documents if file_path(d.get("url", "")) == target]
    return matches[0].get("native") if len(matches) == 1 else None


def _two_decimal_format(document: Mapping[str, Any], rule: Mapping[str, Any]) -> bool | None:
    """Whether a cell of the first sheet shows two decimals; None when the cell, or the named-range inventory
    that is read with it, is not in the snapshot."""
    try:
        sheet = document["sheets"][0]
        scope = sheet if rule["named_range"] in sheet["names"] else document
        if rule["named_range"] in scope["names"]:
            scope["name_ranges"].get(rule["named_range"])
        cell = sheet["cells"][rule["cell"]]
        cell["type"]
        if "format" not in cell:
            return None
    except _MILESTONE_READ_ERRORS:
        return None
    return bool(_TWO_DECIMALS.fullmatch(cell["format"].split(";")[0]))


MILESTONE_RULES = {"two_decimal_format": _two_decimal_format}


def _milestones(document: Any, rules: list[Mapping[str, Any]]) -> dict[str, bool]:
    if not isinstance(document, dict) or not document:
        return {}
    values = {rule["name"]: MILESTONE_RULES[rule["rule"]](document, rule) for rule in rules}
    return {name: value for name, value in values.items() if value is not None}


def disk_incomplete(state: Mapping[str, Any], workspace: str = "") -> bool:
    """Whether some file record of the state is a failed read (as opposed to a file that is absent)."""
    for bucket in _DISK_BUCKETS:
        values = state.get(bucket, {})
        if values is None and bucket == "workspace_files" and state.get("collect_ok") and not workspace:
            continue    # a task without a workspace
        if not isinstance(values, dict):
            return True
        for value in values.values():
            if value is None and bucket == "pdfs" and state.get("collect_ok"):
                continue    # a PDF that was looked for and is not there
            if not isinstance(value, dict) or value.get("read_error"):
                return True
    return False


def _without_volatile(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _without_volatile(v) for k, v in value.items() if k not in _VOLATILE_FIELDS}
    if isinstance(value, list):
        return [_without_volatile(v) for v in value]
    return value


def _preserved_document(document: Mapping[str, Any]) -> dict:
    if not document.get("full_document"):
        return _without_volatile(document)
    full = copy.deepcopy(document["full_document"])
    if full.get("format") == _FLAT_ODF and isinstance(full.get("canonical_xml"), str):
        try:
            xml = odf_flat.normalized(full["canonical_xml"])
        except odf_flat.PARSE_ERRORS:
            pass    # keep the export and its digest as collected
        else:
            full.update(canonical_xml=xml, sha256=hashlib.sha256(xml.encode("utf-8")).hexdigest())
    identity = {} if document.get("url") else {"runtime_uid": document.get("runtime_uid")}
    return {"url": document.get("url", ""), **identity, "full_document": full}


def persistent_content(state: Mapping[str, Any]) -> dict:
    """Everything of an Office state that an undo must restore: every open document (its full export when
    there is one, else its collected properties without session fields) and every collected file."""
    def files(bucket: Any, *, pdf: bool = False, external: bool = False) -> dict:
        if bucket is None:
            return {}
        out = {}
        for name, info in bucket.items():
            if info is None and pdf and state.get("collect_ok"):
                out[name] = {"exists": False}
            elif not isinstance(info, dict):
                out[name] = info
            elif pdf or external:
                out[name] = {"exists": info.get("exists", True),
                             **({"sha256": info["sha256"]} if "sha256" in info else {}),
                             **({"read_error": info["read_error"]} if info.get("read_error") else {})}
            else:
                out[name] = {k: info[k] for k in ("type", "sha256", "format", "read_error") if k in info}
        return out
    documents = state.get("preservation_documents", state.get("uno", {}).get("documents", []))
    return {"documents": sorted((_preserved_document(d) for d in documents),
                                key=lambda d: (d.get("url", ""), d.get("runtime_uid", ""))),
            "workspace_files": files(state.get("workspace_files")),
            "pdfs": files(state.get("pdfs"), pdf=True),
            "extra_files": files(state.get("extra_files"), external=True)}


def comparable(left: Mapping[str, Any], right: Mapping[str, Any], workspace: str) -> bool:
    """Whether two collections of the same trial can be compared for preservation at all."""
    for state in (left, right):
        if (not state.get("collect_ok") or not state.get("uno", {}).get("ok")
                or state.get("full_preservation_error") or disk_incomplete(state, workspace if state else "")):
            return False
    documents = [d for state in (left, right)
                 for d in state.get("preservation_documents", state.get("uno", {}).get("documents", []))]
    return not (any(d.get("full_document") for d in documents) and any(not d.get("full_document") for d in documents))


def _facts(state: Mapping[str, Any], params: Mapping[str, Any], notes: Mapping[str, Any], workspace: str) -> dict:
    pdfs = copy.deepcopy(state.get("pdfs", {}))
    if state.get("collect_ok"):
        pdfs = {path: ({"exists": False} if info is None else info) for path, info in pdfs.items()}
    facts: dict[str, Any] = {"pdfs": pdfs}
    if notes.get("native"):
        native = _native_document(state, params)
        if native is not None:
            facts["milestones"] = _milestones(native, notes.get("milestones", []))
            if isinstance(native.get("body"), list):
                facts["tail_text"] = native["body"][-1].get("text", "") if native["body"] else ""
    if not disk_incomplete(state, workspace if state else "") and not state.get("full_preservation_error"):
        facts["persistent"] = persistent_content(state)
    document = _task_document(state, params, bool(notes.get("unsaved_document")))
    if document:
        comments = document.get("comments") or [{}]
        facts["comments_count"] = len(document.get("comments", []))
        facts["comment"] = copy.deepcopy(comments[0])
        for key in ("content", "anchor_text"):
            if isinstance(facts["comment"].get(key), str):
                facts["comment"][key] = facts["comment"][key].strip()
    return facts


# Keys of ``office`` this module derives; a predicate must not read any other.
OFFICE_FACTS = ("pdfs", "persistent", "comments_count", "comment", "tail_text", "milestones")


def office_view(state: Mapping[str, Any], params: Mapping[str, Any], workspace: str,
                notes: Mapping[str, Any]) -> dict:
    """The state as the checks and predicates of an Office task read it (module docstring).

    ``params`` are the task's check parameters, ``workspace`` its collected directory (may be empty),
    ``notes`` the task's row of the dataset's Office table (may be empty).
    """
    view = copy.deepcopy(dict(state))
    workspace = workspace.rstrip("/")
    if notes.get("native"):
        _native_snapshot_view(view, params, workspace)
    _own_documents(view, params, workspace, bool(notes.get("unsaved_document")))
    view["office"] = _facts(view, params, notes, workspace)
    initial = view.get("initial", {})
    view["initial_office"] = {}
    if comparable(view, initial, workspace) and not disk_incomplete(initial, workspace if initial else "") \
            and not initial.get("full_preservation_error"):
        view["initial_office"]["persistent"] = persistent_content(initial)
    return view
