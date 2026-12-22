"""Choosing the saved document that carries a result, and the preservation of the open documents."""
import pytest

from duplexcua.scoring.checks.snapshot_documents import (
    document_checks, finding, preserved, single_spaced, without)

PARAMS = {"section": "app", "document": "/w/plan.doc"}


def snapshot(text="old", kind="text", **more):
    return {"kind": kind, "text": text, **more}


def document(path="/w/plan.doc", live=None, disk=None, **more):
    disk = snapshot() if disk is None else disk
    return {"url": "file://" + path, "live": disk if live is None else live, "disk": disk, "modified": False, **more}


def state(documents, initial=None, files=None, initial_files=None):
    initial = [document()] if initial is None else initial
    return {"app": {"documents": documents, "files": files or {}},
            "initial": {"app": {"documents": initial, "files": initial_files or {}}}}


def audit(saved, original, data, params):
    """Toy audit: the text is ``new``; the ``extra`` value is as before."""
    yield finding("text_new", saved["text"] == "new")
    yield finding("second", saved.get("second", True))
    yield preserved("extra_preserved", saved.get("extra") == original.get("extra"))


def run(documents, **more):
    return [(c["name"], c["ok"]) for c in document_checks(state(documents, **more), PARAMS, audit)]


def named(checks):
    return dict(checks)


def test_helpers():
    assert without({"a": 1, "b": 2}, "b") == {"a": 1}
    assert single_spaced(" a \n b ") == "a b"


def test_findings_of_the_task_document_and_its_preservation():
    checks = run([document(disk=snapshot("new"))])
    assert checks == [("saved_live_matches_disk", True), ("text_new", True), ("second", True),
                      ("extra_preserved", True), ("source_preservation:/w/plan.doc", True)]


def test_no_saved_document_of_the_kind():
    for documents in ([], [document(disk=snapshot("new"), source_only=True)], [document(disk=snapshot("new", "sheet"))],
                      [{"url": "file:///w/plan.doc", "live": snapshot("new"), "disk": None}]):
        checks = [c for c in document_checks(state(documents, initial=[document()]), PARAMS, audit)]
        assert (checks[0]["name"], checks[0]["ok"]) == ("saved_document_found", False)
    unrelated = run([document(disk=snapshot("new"))], initial=[document("/w/other.doc")])
    assert unrelated[0] == ("saved_document_found", False)


def test_first_complete_candidate_wins_else_the_one_with_most_held():
    partial = document("/w/copy.doc", disk=snapshot("new", second=False))
    complete = document("/w/final.doc", disk=snapshot("new"))
    assert all(ok for _, ok in run([partial, complete])[:4])
    worse = document("/w/worse.doc", disk=snapshot("old", second=False))
    assert named(run([worse, partial]))["text_new"] is True
    assert named(run([partial, worse]))["text_new"] is True
    tie_a, tie_b = document("/w/a.doc", disk=snapshot("old")), document("/w/b.doc", disk=snapshot("new", second=False))
    assert named(run([tie_a, tie_b]))["text_new"] is False     # the first of equally good candidates


def test_saved_as_shown():
    assert named(run([document(live=snapshot("draft"), disk=snapshot("new"))]))["saved_live_matches_disk"] is False
    assert named(run([document(disk=snapshot("new"), modified=True)]))["saved_live_matches_disk"] is False
    shown = [document(live=snapshot("NEW"), disk=snapshot("new"))]
    lowered = lambda s: {**s, "text": s["text"].lower()}    # noqa: E731
    checks = list(document_checks(state(shown), PARAMS, audit, projection=lowered))
    assert checks[0] == {"name": "saved_live_matches_disk", "ok": True}


def test_an_unreadable_candidate_is_an_error_before_any_check():
    with pytest.raises(KeyError):
        run([document(disk=snapshot("new")), document("/w/b.doc", disk={"kind": "text"})])
    with pytest.raises(AttributeError):
        run([document(disk=snapshot("new")), "x"])


def test_closed_and_foreign_documents():
    other = document("/w/other.doc", disk=snapshot("o"))
    initial = [document(), other]
    done = document(disk=snapshot("new"))
    assert named(run([done, other], initial=initial))["source_preservation:/w/other.doc"] is True
    changed = document("/w/other.doc", disk=snapshot("o2"))
    assert named(run([done, changed], initial=initial))["source_preservation:/w/other.doc"] is False
    unsaved = document("/w/other.doc", live=snapshot("o2"), disk=snapshot("o"))
    assert named(run([done, unsaved], initial=initial))["source_preservation:/w/other.doc"] is False
    kept = {"/w/other.doc": {"sha256": "a", "ino": 1}}
    closed = run([done], initial=initial, files={"/w/other.doc": {"sha256": "a", "ino": 2}}, initial_files=kept)
    assert named(closed)["source_preservation:/w/other.doc"] is True
    assert named(run([done], initial=initial, files={"/w/other.doc": {"sha256": "b"}}, initial_files=kept))[
        "source_preservation:/w/other.doc"] is False
    assert named(run([done], initial=initial, initial_files=kept))["source_preservation:/w/other.doc"] is False


def test_changed_task_document_is_preserved_when_its_preservation_findings_hold():
    name = "source_preservation:/w/plan.doc"
    assert named(run([document()]))[name] is True                                       # untouched
    assert named(run([document(disk=snapshot("draft"))]))[name] is True                 # wrong, yet nothing lost
    assert named(run([document(disk=snapshot("new", extra=1))]))[name] is False         # something else changed
    assert named(run([document(live=snapshot("x"), disk=snapshot("new"))]))[name] is False   # not saved as shown
    assert named(run([document(disk=snapshot("new", "sheet"))]))[name] is False         # no longer that kind
    saved_elsewhere = [document(disk=snapshot("new", extra=1)), document("/w/copy.doc", disk=snapshot("new"))]
    checks = named(run(saved_elsewhere))
    assert checks["extra_preserved"] is True and checks[name] is False


def test_source_rule_judges_a_changed_task_document():
    calls = []

    def rule(doc, original, params):
        calls.append((doc["disk"]["text"], original["text"]))
        return True
    documents = [document(disk=snapshot("new", extra=1))]
    checks = list(document_checks(state(documents), PARAMS, audit, source_rule=rule))
    assert checks[-1] == {"name": "source_preservation:/w/plan.doc", "ok": True} and calls == [("new", "old")]
    calls.clear()
    list(document_checks(state([document()]), PARAMS, audit, source_rule=rule))
    assert calls == []


def test_checks_before_an_unreadable_document_are_kept():
    broken = {"url": "file:///w/other.doc", "source_only": True}
    initial = [document(), document("/w/other.doc")]
    got = []
    with pytest.raises(KeyError):
        for item in document_checks(state([document(disk=snapshot("new")), broken], initial=initial), PARAMS, audit):
            got.append(item["name"])
    assert got == ["saved_live_matches_disk", "text_new", "second", "extra_preserved",
                   "source_preservation:/w/plan.doc"]
    with pytest.raises(KeyError):
        list(document_checks(state([document()], initial=[{"url": "file:///w/plan.doc"}]), PARAMS, audit))
