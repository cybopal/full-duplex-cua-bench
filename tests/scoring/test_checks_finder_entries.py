"""Checks on a listing of file system entries."""
import pytest

import duplexcua.scoring.checks.finder_entries  # noqa: F401 - registers the check functions
from duplexcua.scoring.checks.finder_entries import entry_matches, new_root_name, same_identity, tags_of
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()


def f(digest="d1", ino=1, **more):
    return {"type": "file", "sha256": digest, "ino": ino, "dev": 7, "tags": [], "locked": False, **more}


def folder(**more):
    return {"type": "dir", "ino": 50, "dev": 7, "tags": [], "locked": False, **more}


def run(fn, state, **params):
    return [(c["name"], c["ok"]) for c in RUNNER.run("x", state, [{"fn": fn, "params": params}], "")["checks"]]


def one(fn, state, **params):
    ((name, ok),) = run(fn, state, name="n", **params)
    assert name == "n"
    return ok


def test_entry_matches_compares_what_is_given():
    assert entry_matches(f()) and entry_matches(f(), sha256="d1", tags=set(), locked=False)
    assert not entry_matches(f(), sha256="d2") and not entry_matches(f(), kind="dir")
    assert not entry_matches(f(tags=["a"]), tags=set()) and entry_matches(f(tags=["a"]))
    assert not entry_matches(f(locked=True)) and entry_matches(f(locked=True), locked=None)
    assert entry_matches(f(locked=1), locked=True) and not entry_matches(None) and not entry_matches("file")


def test_tags_and_identity_helpers():
    assert tags_of(f(tags=["a", "a"])) == {"a"} and tags_of(f(tags=None)) == set() and tags_of("x") == set()
    assert same_identity(f(ino=3), f(ino=3)) and not same_identity(f(ino=3), f(ino=4))
    assert not same_identity(f(ino=3), {**f(ino=3), "dev": 8})
    assert not same_identity(f(ino=None), f(ino=None)) and not same_identity(None, f())
    with pytest.raises(TypeError):
        tags_of(f(tags=[["a"]]))


def test_new_root_name_resolves_one_new_top_level_entry():
    files = {"Trip Photos": folder(), "old": f()}
    assert new_root_name(files, {"old": f()}, "trip-photos", []) == "Trip Photos"
    assert new_root_name(files, {"old": f()}, "old", []) == "old"
    assert new_root_name(files, {"Trip Photos": folder()}, "trip photos", []) == "trip photos"
    assert new_root_name({**files, "trip_photos": folder()}, {}, "trip photos", []) == "trip photos"
    assert new_root_name({"sub/Trip Photos": f()}, {}, "trip photos", []) == "trip photos"


def test_new_root_name_keeps_separators_of_listed_names():
    files = {"plan final.txt": f()}
    assert new_root_name(files, {}, "plan-final.txt", []) == "plan final.txt"
    assert new_root_name(files, {}, "plan-final.txt", ["plan-final.txt"]) == "plan-final.txt"
    assert new_root_name({"Plan-Final.txt": f()}, {}, "plan-final.txt", ["plan-final.txt"]) == "Plan-Final.txt"


def test_state_flag_reads_a_nested_value():
    assert one("finder.state_flag", {"ready": True}, key=["ready"])
    assert not one("finder.state_flag", {}, key=["ready"])
    assert one("finder.state_flag", {"audit": {"ok": 1}}, key=["audit", "ok"])
    assert not one("finder.state_flag", {"audit": None}, key=["audit", "ok"])
    with pytest.raises(AttributeError):
        one("finder.state_flag", {"audit": "x"}, key=["audit", "ok"])


def test_entry_by_path():
    state = {"files": {"a.txt": f(), "D": folder()}}
    assert one("finder.entry", state, path="a.txt", sha256="d1", tags=[], locked=False)
    assert not one("finder.entry", state, path="a.txt", sha256="d2", tags=[], locked=False)
    assert not one("finder.entry", state, path="b.txt", locked=False)
    assert one("finder.entry", state, path="D", type="dir", tags=[], locked=False)
    assert not one("finder.entry", state, path="D", locked=False)
    assert one("finder.entry", {"files": {"a.txt": f(tags=["t"], locked=True)}}, path="a.txt", locked=True)
    assert not one("finder.entry", {"files": {"a.txt": f(tags=["t"])}}, path="a.txt", tags=[], locked=False)


def test_entry_in_another_listing_and_by_new_name():
    state = {"files": {"Final Plan.txt": f()}, "audit": {"files": {"a.txt": f("d9")}}, "initial": {"files": {}}}
    assert one("finder.entry", state, path="a.txt", sha256="d9", locked=False, listing=["audit", "files"])
    assert not one("finder.entry", state, path="a.txt", sha256="d9", locked=False)
    assert one("finder.entry", state, new_name="final-plan.txt", literal_separator_names=[], locked=False)
    assert not one("finder.entry", state, new_name="final-plan.txt", literal_separator_names=["final-plan.txt"],
                   locked=False)


def test_unreadable_listing_raises():
    with pytest.raises(AttributeError):
        one("finder.entry", {"files": "x"}, path="a", locked=False)
    with pytest.raises(KeyError):
        one("finder.entry", {"files": {}}, path="a")


def test_entry_flag_needs_the_value_true():
    assert one("finder.entry_flag", {"files": {"a": f(locked=True)}}, path="a", key="locked")
    assert not one("finder.entry_flag", {"files": {"a": f(locked=1)}}, path="a", key="locked")
    assert not one("finder.entry_flag", {"files": {}}, path="a", key="locked")


def tags(found, exact=("Work",), named=("Done",)):
    return one("finder.entry_tags", {"files": {"a": f(tags=found)}}, path="a", tags=list(exact), named_tags=list(named))


def test_entry_tags_exact_and_named():
    assert tags(["Work", "Done"]) and tags(["Work", "done"]) and tags(["DONE", "Work"])
    assert not tags(["work", "Done"]) and not tags(["Work"]) and not tags(["Work", "Done", "x"])
    assert not tags(["Work", "Finished"]) and not tags(None) and not tags(["Done", "done"])
    assert tags(["Work"], named=()) and not tags([], named=())


def test_entry_tags_that_cannot_be_ordered_raise():
    with pytest.raises(TypeError):
        tags(["Work", 1])


def test_absent():
    assert one("finder.absent", {"files": {"b": f()}}, path="a")
    assert not one("finder.absent", {"files": {"a": f()}}, path="a")


def identity(final, initial, **params):
    return run("finder.same_identity", {"files": final, "initial": {"files": initial}}, name="same", **params)


def test_same_identity_is_emitted_only_with_an_initial_entry():
    assert identity({"b": f(ino=4)}, {"a": f(ino=4)}, initial_path="a", path="b") == [("same", True)]
    assert identity({"b": f(ino=5)}, {"a": f(ino=4)}, initial_path="a", path="b") == [("same", False)]
    assert identity({}, {"a": f(ino=4)}, initial_path="a", path="b") == [("same", False)]
    assert identity({"b": f(ino=4)}, {}, initial_path="a", path="b") == []
    assert run("finder.same_identity", {"files": {"b": f()}}, name="same", initial_path="a", path="b") == []
    assert identity({"B": f(ino=4)}, {"a": f(ino=4)}, initial_path="a", new_name="b",
                    literal_separator_names=[]) == [("same", True)]


def test_same_identity_raises_on_entries_that_are_not_mappings():
    with pytest.raises(AttributeError):
        identity({"b": f()}, {"a": None}, initial_path="a", path="b")
    with pytest.raises(AttributeError):
        identity({"b": "x"}, {"a": f()}, initial_path="a", path="b")


def test_inventory_of_paths_new_names_and_a_new_folder():
    state = {"files": {"keep": f(), "Out Box": folder(), "Out Box/a": f(), "Out Box/b": f()}, "initial": {"files": {}}}
    members = {"destination": "out-box", "selected": ["b", "a"], "literal_separator_names": []}
    assert one("finder.inventory", state, paths=["keep"], **members)
    assert not one("finder.inventory", state, paths=[], **members)
    assert not one("finder.inventory", state, paths=["keep"], **{**members, "selected": ["a"]})
    assert one("finder.inventory", {"files": {"z": f(), "a": f()}}, paths=["a", "z"])
    assert not one("finder.inventory", {"files": {"z": f(), "a": f(), "n": f()}}, paths=["a", "z"])
    renamed = {"files": {"New Name": f(), "k": f()}, "initial": {"files": {"k": f()}}}
    assert one("finder.inventory", renamed, paths=["k"], new_names=["new name"], literal_separator_names=[])
    assert one("finder.inventory", {"audit": {"files": {"a": f()}}}, paths=["a"], listing=["audit", "files"])
