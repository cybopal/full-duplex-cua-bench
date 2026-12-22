"""Open documents of a word processor state and the checks on a whole document."""
import pytest

from duplexcua.scoring.checks import writer_documents as documents
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
PATH = "/Users/admin/Desk/Plan one.odt"
URL = "file:///Users/admin/Desk/Plan%20one.odt"


def state(*final, initial=()):
    return {"uno": {"ok": True, "documents": list(final)}, "initial": {"uno": {"ok": True, "documents": list(initial)}}}


def run(fn, st, **params):
    return [(c["name"], c["ok"]) for c in RUNNER.run("x", st, [{"fn": fn, "params": params}], "")["checks"]]


def test_a_document_is_found_by_path_or_by_file_name():
    document = {"url": URL}
    assert documents.is_document(document, PATH) and documents.is_document(document, "~/Desk/Plan one.odt")
    assert documents.is_document(document, "Plan one.odt") and not documents.is_document(document, "one.odt")
    assert not documents.is_document(document, "/Users/admin/Other/Plan one.odt")
    assert not documents.is_document({"url": ""}, PATH) and not documents.is_document({}, "Plan one.odt")


def test_the_first_matching_document_is_the_task_document():
    first, second = {"url": URL, "n": 1}, {"url": PATH, "n": 2}
    st = state({"url": ""}, first, second, initial=[second])
    assert documents.task_document(st, {"source_path": PATH}) is first
    assert documents.task_document(st, {"source_file": "Plan one.odt", "source_path": ""}) is first
    assert documents.initial_document_at(st, PATH) is second
    assert documents.initial_document_at({"initial": None}, PATH) is None
    assert documents.document_at({"uno": None}, PATH) is None
    with pytest.raises(KeyError):
        documents.task_document(st, {})


def test_observed_reports_the_collection_of_the_office_state():
    assert run("writer.observed", state()) == [("uno_observed", True)]
    assert run("writer.observed", {"uno": {"ok": 0}}) == [("uno_observed", False)]
    assert run("writer.observed", {}) == [("uno_observed", False)]
    with pytest.raises(AttributeError):
        run("writer.observed", {"uno": "broken"})


def test_document_open():
    assert run("writer.document_open", state({"url": URL}), source_path=PATH) == [("doc_open", True)]
    assert run("writer.document_open", state({"url": URL}), source_file="Plan two.odt") == [("doc_open", False)]
    assert run("writer.document_open", state(), source_path=PATH, source_file="x") == [("doc_open", False)]


def test_document_open_needs_readable_document_lists():
    with pytest.raises(AttributeError):
        run("writer.document_open", state(None), source_path=PATH)
    with pytest.raises(AttributeError):
        run("writer.document_open", state({"url": URL}, initial=["broken"]), source_path=PATH)
    with pytest.raises(AttributeError):
        run("writer.document_open", state({"url": 7}), source_path=PATH)


def test_document_unmodified_only_speaks_of_an_open_document():
    params = {"guide_path": PATH, "name": "kept"}
    assert run("writer.document_unmodified", state({"url": URL, "modified": False}), **params) == [("kept", True)]
    assert run("writer.document_unmodified", state({"url": URL}), **params) == [("kept", True)]
    assert run("writer.document_unmodified", state({"url": URL, "modified": True}), **params) == [("kept", False)]
    assert run("writer.document_unmodified", state({"url": ""}), **params) == []
