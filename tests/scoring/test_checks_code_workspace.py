"""Checks on the project folder of a code editor task."""
import pytest

import duplexcua.scoring.checks.code_workspace  # noqa: F401 - registers the check functions
from duplexcua.scoring.checks.code_workspace import file_text
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()


def run(fn, state, **params):
    return [(c["name"], c["ok"]) for c in RUNNER.run("x", state, [{"fn": fn, "params": params}], "")["checks"]]


def unchanged(final, initial, modified=(), new=(), **sides):
    state = {"workspace_files": final, "initial": {"workspace_files": initial}}
    state.update({k: v for k, v in sides.items() if k == "workspace_dirs"})
    if "initial_dirs" in sides:
        state["initial"]["workspace_dirs"] = sides["initial_dirs"]
    return run("code.workspace_unchanged", state, allowed_modified=list(modified), allowed_new=list(new))


def test_file_text_normalises_line_ends_and_missing_files():
    assert file_text({"workspace_files": {"a": {"text": "x\r\ny"}}}, "a") == "x\ny"
    assert file_text({}, "a") == "" and file_text({"workspace_files": {"a": None}}, "a") == ""
    with pytest.raises(AttributeError):
        file_text({"workspace_files": {"a": {"text": 5}}}, "a")


def test_running():
    assert run("code.running", {"editor": {"running": True}}, name="up", key="editor") == [("up", True)]
    assert run("code.running", {"editor": {"running": False}}, name="up", key="editor") == [("up", False)]
    assert run("code.running", {}, name="up", key="editor") == [("up", False)]
    with pytest.raises(AttributeError):
        run("code.running", {"editor": "x"}, name="up", key="editor")


def test_unchanged_workspace():
    files = {"a": {"sha256": "1"}, "b": {"sha256": "2"}}
    assert unchanged(files, files) == [("other_files_preserved", True), ("no_extra_workspace_files", True)]


def test_changed_missing_and_new_files():
    initial = {"a": {"sha256": "1"}, "b": {"sha256": "2"}}
    assert unchanged({"a": {"sha256": "9"}, "b": {"sha256": "2"}}, initial)[0] == ("other_files_preserved", False)
    assert unchanged({"a": {"sha256": "9"}, "b": {"sha256": "2"}}, initial, modified=["a"])[0][1] is True
    assert unchanged({"a": {"sha256": "1"}}, initial)[0][1] is False
    assert unchanged({"a": {"sha256": "1"}, "b": None}, initial)[0][1] is False
    assert unchanged({**initial, "n": {}}, initial)[1] == ("no_extra_workspace_files", False)
    assert unchanged({**initial, "n": {}}, initial, new=["n"])[1] == ("no_extra_workspace_files", True)


def test_file_checks_need_initial_files_and_folder_check_needs_both_lists():
    assert unchanged({"a": {}}, {}) == []
    files = {"a": {"sha256": "1"}}
    assert unchanged(files, files, workspace_dirs=["d"], initial_dirs=["d"])[-1] == ("no_extra_workspace_dirs", True)
    added = unchanged(files, files, workspace_dirs=["d", "e"], initial_dirs=["d"])
    assert added[-1] == ("no_extra_workspace_dirs", False)
    assert unchanged(files, files, workspace_dirs=[], initial_dirs=["d"])[-1] == ("no_extra_workspace_dirs", True)
    assert len(unchanged(files, files, workspace_dirs=["d"])) == 2
    assert len(unchanged(files, files, workspace_dirs=None, initial_dirs=["d"])) == 2


def test_state_without_initial_collection_yields_nothing():
    assert run("code.workspace_unchanged", {"workspace_files": {"a": {}}}, allowed_modified=[], allowed_new=[]) == []


def test_unreadable_states_raise():
    with pytest.raises(AttributeError):
        unchanged({"a": {"sha256": "1"}}, {"a": None})
    with pytest.raises(AttributeError):
        unchanged("x", {"a": {"sha256": "1"}})
    with pytest.raises(TypeError):
        unchanged({}, {"a": {}}, workspace_dirs=[["x"]], initial_dirs=[])
