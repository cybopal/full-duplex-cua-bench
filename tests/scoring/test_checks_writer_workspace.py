"""Files of the working directory of a word processor task."""
import pytest

from duplexcua.scoring.checks import writer_workspace
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
PATH = "/Users/admin/Desk/Plan.odt"
HASHES = {"notes.txt": "aa", "old plan.odt": "bb"}
FILES = {"notes.txt": {"sha256": "aa"}, "old plan.odt": {"sha256": "bb"}, "Plan.odt": {"sha256": "cc"}}


def state(files, initial=FILES, documents=({"url": "file://" + PATH},)):
    st = {"uno": {"documents": list(documents)}, "workspace_files": files}
    if initial is not None:
        st["initial"] = {"workspace_files": initial}
    return st


def run(st, **params):
    entry = {"fn": "writer.workspace_preserved", "params": {"preserved_hashes": HASHES, **params}}
    return [(c["name"], c["ok"]) for c in RUNNER.run("x", st, [entry], "")["checks"]]


def test_one_check_per_declared_file_in_declared_order_then_the_inventory():
    assert run(state(FILES)) == [("preserved_notes.txt", True), ("preserved_old plan.odt", True),
                                 ("no_extra_workspace_files", True)]
    changed = {**FILES, "notes.txt": {"sha256": "zz"}, "Plan.odt": {"sha256": "dd"}}
    assert run(state(changed)) == [("preserved_notes.txt", False), ("preserved_old plan.odt", True),
                                   ("no_extra_workspace_files", True)]
    assert run(state({"notes.txt": "aa"}))[:2] == [("preserved_notes.txt", False), ("preserved_old plan.odt", False)]
    assert run(state(None))[:2] == [("preserved_notes.txt", False), ("preserved_old plan.odt", False)]


def test_added_files():
    assert run(state({**FILES, "copy.odt": {"sha256": "cc"}}))[-1] == ("no_extra_workspace_files", False)
    assert run(state(FILES, initial={}))[-1] == ("no_extra_workspace_files", False)


def test_no_inventory_check_without_an_initial_listing():
    names = [writer_workspace.PRESERVED_PREFIX + "notes.txt", "preserved_old plan.odt"]
    assert [n for n, _ in run(state(FILES, initial=None))] == names
    assert [n for n, _ in run(state(FILES, initial=["notes.txt"]))] == names
    assert [n for n, _ in run({"workspace_files": FILES, "initial": "broken"})] == names


def test_silent_when_the_named_document_is_not_open():
    assert run(state(FILES, documents=()), source_path=PATH) == []
    assert run(state(FILES, documents=()), source_file="Plan.odt", source_path="") == []
    assert len(run(state(FILES), source_path=PATH, source_file="Plan.odt")) == 3
    assert len(run(state(FILES, documents=()))) == 3


def test_unreadable_listing():
    with pytest.raises(AttributeError):
        run(state(["notes.txt"]))
    with pytest.raises(AttributeError):
        run(state("x"))
