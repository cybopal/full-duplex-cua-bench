"""Files around a presentation left alone."""
import pytest

from tests.scoring.impress_support import run

HASHES = {"notes.txt": "aa", "/elsewhere/logo.png": "bb"}


def collected(files, others=None, before=("notes.txt", "Deck.odp")):
    state = {"workspace_files": files, "extra_files": others or {}}
    if before is not None:
        state["initial"] = {"workspace_files": {name: {} for name in before}}
    return state


def test_preserved_files_and_no_extra_file():
    state = collected({"notes.txt": {"sha256": "aa"}, "Deck.odp": {"sha256": "x"}},
                      {"/elsewhere/logo.png": {"sha256": "bb"}})
    assert run("impress.workspace_preserved", state, preserved_hashes=HASHES) == {
        "preserved:notes.txt": True, "preserved:/elsewhere/logo.png": True, "no_extra_workspace_files": True}


def test_changed_missing_and_extra_files():
    state = collected({"notes.txt": {"sha256": "zz"}, "new.txt": {}}, {"/elsewhere/logo.png": None})
    assert run("impress.workspace_preserved", state, preserved_hashes=HASHES) == {
        "preserved:notes.txt": False, "preserved:/elsewhere/logo.png": False, "no_extra_workspace_files": False}
    assert run("impress.workspace_preserved", collected({}), preserved_hashes={"notes.txt": "aa"}) == {
        "preserved:notes.txt": False, "no_extra_workspace_files": True}


def test_a_file_of_the_directory_hides_one_listed_elsewhere():
    state = collected({"notes.txt": {"sha256": "zz"}}, {"notes.txt": {"sha256": "aa"}})
    assert run("impress.workspace_preserved", state, preserved_hashes={"notes.txt": "aa"}) == {
        "preserved:notes.txt": False, "no_extra_workspace_files": True}


def test_saved_copies_are_not_extra_files():
    state = collected({"notes.txt": {"sha256": "aa"}, "deck V2.odp": {}, "Deck v3.odp": {}})
    names = ["Deck v2.odp", "Deck v2.fodp"]
    assert run("impress.workspace_preserved", state, preserved_hashes={}, copy_names=names) == {
        "no_extra_workspace_files": False}
    del state["workspace_files"]["Deck v3.odp"]
    assert run("impress.workspace_preserved", state, preserved_hashes={}, copy_names=names) == {
        "no_extra_workspace_files": True}
    assert run("impress.workspace_preserved", state, preserved_hashes={}) == {"no_extra_workspace_files": False}


def test_without_an_initial_listing_extra_files_are_not_judged():
    assert run("impress.workspace_preserved", collected({"new.txt": {}}, before=None), preserved_hashes={}) == {}
    assert run("impress.workspace_preserved", {**collected({"new.txt": {}}), "initial": {"workspace_files": None}},
               preserved_hashes={}) == {}
    assert run("impress.workspace_preserved", {"workspace_files": None, "extra_files": None, "initial": "x"},
               preserved_hashes={"notes.txt": "aa"}) == {"preserved:notes.txt": False}


def test_unreadable_listings_are_errors():
    with pytest.raises(AttributeError):
        run("impress.workspace_preserved", collected({"notes.txt": "x"}), preserved_hashes=HASHES)
    with pytest.raises(AttributeError):
        run("impress.workspace_preserved", collected(["notes.txt"]), preserved_hashes={})
    with pytest.raises(KeyError):
        run("impress.workspace_preserved", collected({}))
