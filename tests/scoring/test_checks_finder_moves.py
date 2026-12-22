"""Checks on entries moved into a new folder or to the trash."""
import pytest

import duplexcua.scoring.checks.finder_moves  # noqa: F401 - registers the check functions
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
HASHES = {"a": "da", "b": "db"}


def f(digest, ino, **more):
    return {"type": "file", "sha256": digest, "ino": ino, "dev": 7, "tags": [], "locked": False, **more}


def folder(**more):
    return {"type": "dir", "ino": 50, "dev": 7, "tags": [], "locked": False, **more}


def run(fn, state, **params):
    return [(c["name"], c["ok"]) for c in RUNNER.run("x", state, [{"fn": fn, "params": params}], "")["checks"]]


INITIAL = {"a": f("da", 1), "b": f("db", 2), "g": f("dg", 3)}


def moved(final, initial=INITIAL, destination="Box", selected=("a", "b")):
    return run("finder.moved_into_folder", {"files": final, "initial": {"files": initial}}, destination=destination,
               selected=list(selected), initial_hashes=HASHES, literal_separator_names=[])


def test_moved_into_folder_all_checks_hold():
    final = {"box": folder(), "box/a": f("da", 1), "box/b": f("db", 2), "g": f("dg", 3)}
    assert moved(final) == [("destination_dir_exists", True), ("destination_exact_members", True),
                            ("source_removed_a", True), ("moved_bytes_exact_a", True), ("moved_same_identity_a", True),
                            ("source_removed_b", True), ("moved_bytes_exact_b", True), ("moved_same_identity_b", True)]


def test_moved_into_folder_failures():
    final = {"Box": folder(tags=["x"]), "Box/a": f("da", 9), "Box/c": f("dc", 5), "b": f("db", 2)}
    assert dict(moved(final)) == {
        "destination_dir_exists": False, "destination_exact_members": False, "source_removed_a": True,
        "moved_bytes_exact_a": True, "moved_same_identity_a": False, "source_removed_b": False,
        "moved_bytes_exact_b": False, "moved_same_identity_b": False}
    assert dict(moved({}))["destination_dir_exists"] is False


def test_identity_checks_need_the_initial_entry():
    final = {"Box": folder(), "Box/a": f("da", 1), "Box/b": f("db", 2)}
    names = [name for name, _ in moved(final, initial={"a": f("da", 1)})]
    assert "moved_same_identity_a" in names and "moved_same_identity_b" not in names
    assert [name for name, _ in moved(final, initial={}) if "identity" in name] == []


def test_moved_into_folder_raises_on_unknown_files_and_unreadable_entries():
    with pytest.raises(KeyError):
        moved({}, selected=["zz"])
    with pytest.raises(AttributeError):
        moved({"Box": folder(), "Box/a": "x"})
    with pytest.raises(AttributeError):
        moved({"Box": folder()}, initial={"a": None})


def trashed(state, **more):
    params = {"original": "a", "copy": "Keep/a", "sha256": "da", "copy_check": "copied", "removed_check": "removed",
              "trashed_check": "in_trash", "distinct_check": "distinct", **more}
    return run("finder.copied_then_trashed", state, **params)


def test_copied_then_trashed():
    state = {"files": {"Keep/a": f("da", 8)}, "trash": {"a": f("da", 1)}, "initial": {"files": {"a": f("da", 1)}}}
    assert trashed(state) == [("copied", True), ("removed", True), ("in_trash", True), ("distinct", True)]
    state["files"]["Keep/a"]["ino"] = 1
    assert trashed(state)[-1] == ("distinct", False)


def test_trashed_original_must_be_the_initial_object_when_known():
    state = {"files": {"a": f("da", 1)}, "trash": {"a": f("da", 6)}, "initial": {"files": {"a": f("da", 1)}}}
    assert trashed(state) == [("copied", False), ("removed", False), ("in_trash", False)]
    del state["initial"]
    assert trashed(state) == [("copied", False), ("removed", False), ("in_trash", True)]
    state["trash"]["a"]["locked"] = True
    assert trashed(state)[-1] == ("in_trash", False)


def test_copied_then_trashed_raises_on_an_unreadable_trash():
    with pytest.raises(AttributeError):
        trashed({"files": {}, "trash": ["a"]})
    with pytest.raises(AttributeError):
        trashed({"files": {}, "trash": {}, "initial": {"files": {"a": None}}})


def preserved(trash, initial_trash, initial_files=None):
    state = {"files": {}, "trash": trash, "initial": {"files": initial_files or {}, "trash": initial_trash}}
    originals = [{"path": "a", "sha256": "da"}, {"path": "b", "sha256": "db"}]
    return run("finder.trash_preserved", state, originals=originals)


def test_trash_preserved():
    old = {"o": f("do", 4, tags=["t"], locked=True)}
    both = {"a": f("da", 1), "b": f("db", 2)}
    assert preserved({**old, **both}, old) == [("preexisting_trash_preserved", True), ("no_extra_trash_items", True)]
    assert preserved({**old, **both, "x": f("dx", 9)}, old)[-1] == ("no_extra_trash_items", False)
    assert preserved({"o": f("do", 4), **both}, old)[0] == ("preexisting_trash_preserved", False)
    assert preserved(both, old) == [("preexisting_trash_preserved", False), ("no_extra_trash_items", False)]


def test_trash_checks_are_conditional():
    both = {"a": f("da", 1), "b": f("db", 2)}
    assert preserved(both, {}) == [("no_extra_trash_items", True)]
    assert preserved({"a": f("da", 1)}, {}) == []
    assert preserved({"a": f("da", 1)}, {"o": "not an entry"}) == [("preexisting_trash_preserved", True)]
    assert preserved(both, {}, initial_files={"a": f("da", 5)}) == []


def test_trash_preserved_raises_on_an_unreadable_initial_trash():
    with pytest.raises(AttributeError):
        preserved({}, ["o"])
