"""Checks on the editor of a notes vault and on what a trial left alone."""
import pytest

from duplexcua.scoring.checks import notes_vault  # noqa: F401 - registers the functions
from duplexcua.scoring.checks.notes_markdown import nonempty_lines, paragraphs, without_code
from duplexcua.scoring.checks.notes_vault import new_path
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
PREFIXES = {"literal_separator_prefixes": ["plan-b."]}


def f(digest="a"):
    return {"exists": True, "sha256": digest, "text": digest}


def run(fn, state, **params):
    return {c["name"]: c["ok"] for c in RUNNER.run("x", state, [{"fn": fn, "params": params}], "")["checks"]}


def vault(final, initial, extra=None):
    return {"vault_files": final, "extra_files": extra or {}, "initial": {"vault_files": initial}}


def downloads(final, initial, **params):
    state = {"downloads_files": final, "initial": {"downloads_files": initial}}
    return run("notes.downloads_inventory", state, **params)


def test_markdown_lines_paragraphs_and_code():
    assert nonempty_lines("a \r\n\r\n \nb") == ["a", "b"]
    assert paragraphs("a \nb\n \n\n\nc\n") == ["a\nb", "c"] and paragraphs("") == [""]
    assert without_code("x `y` ```\nz\n``` w") == "x   w"


def test_editor_running_and_note_open():
    assert run("notes.editor_running", {"obsidian": {"running": True}}) == {"obsidian_running": True}
    assert run("notes.editor_running", {}) == {"obsidian_running": False}
    for editor, expected in (({"open_files": ["A/n.md"]}, True), ({"active_file": "A/n.md"}, True),
                             ({"open_files": ["A/m.md"], "active_file": ""}, False), ({}, False)):
        assert run("notes.note_open", {"obsidian": editor}, note="A/n.md") == {"target_note_open": expected}


def test_an_unreadable_editor_is_an_error():
    with pytest.raises(AttributeError):
        run("notes.editor_running", {"obsidian": [1]})
    with pytest.raises(TypeError):
        run("notes.note_open", {"obsidian": {"open_files": None}}, note="A/n.md")


def test_new_path_prefers_the_expected_path_then_one_new_file_with_an_equal_name():
    assert new_path({"/d/My Plan.md": 1, "/d/my plan.md": 1}, {}, "/d/My Plan.md", {}) == "/d/My Plan.md"
    assert new_path({"/d/my-plan.md": 1}, {}, "/d/My Plan.md", {}) == "/d/my-plan.md"
    assert new_path({"/d/my-plan.md": 1}, {"/d/my-plan.md": 1}, "/d/My Plan.md", {}) == "/d/My Plan.md"
    assert new_path({"/e/my-plan.md": 1}, {}, "/d/My Plan.md", {}) == "/d/My Plan.md"
    assert new_path({"/d/my-plan.md": 1, "/d/MY PLAN.md": 1}, {}, "/d/My Plan.md", {}) == "/d/My Plan.md"


def test_new_path_keeps_the_separators_of_a_listed_name():
    assert new_path({"/d/plan b.md": 1}, {}, "/d/plan-b.md", {}) == "/d/plan b.md"
    assert new_path({"/d/plan b.md": 1}, {}, "/d/plan-b.md", PREFIXES) == "/d/plan-b.md"
    assert new_path({"/d/Plan-B.md": 1}, {}, "/d/plan-b.md", PREFIXES) == "/d/Plan-B.md"


def test_preserved_hashes_look_in_the_vault_then_beside_it():
    state = vault({"n.md": f("a"), "m.md": None}, {}, extra={"/x/k.txt": f("k"), "n.md": f("z")})
    hashes = {"n.md": "a", "/x/k.txt": "k", "m.md": "m", "gone.md": "g"}
    assert run("notes.vault_preserved", {**state, "initial": None}, preserved_hashes=hashes) == {
        "preserved:n.md": True, "preserved:/x/k.txt": True, "preserved:m.md": False, "preserved:gone.md": False}


def test_vault_inventory_needs_the_initial_notes():
    assert run("notes.vault_preserved", vault({}, None), preserved_hashes={}) == {}
    assert run("notes.vault_preserved", vault({}, {}), preserved_hashes={}) == {
        "other_vault_files_preserved": True, "no_extra_vault_files": True}


def test_changed_and_removed_notes():
    initial = {"a.md": f("a"), "b.md": f("b"), ".obsidian/app.json": f("s")}
    changed = vault({"a.md": f("a2"), "b.md": f("b"), ".obsidian/app.json": f("s2")}, initial)
    assert run("notes.vault_preserved", changed)["other_vault_files_preserved"] is False
    assert run("notes.vault_preserved", changed, allowed_modified=["a.md"])["other_vault_files_preserved"] is True
    assert run("notes.vault_preserved", vault({"a.md": f("a")}, initial))["other_vault_files_preserved"] is False


def test_new_notes_and_one_attachment():
    initial = {"a.md": f("a")}
    rule = {"attachment": {"digest": "picture", "extension": "gif", "excluded_prefix": "Fixed/"}, "picture": "p"}

    def extra(final, **params):
        return run("notes.vault_preserved", vault({**initial, **final}, initial), **params)["no_extra_vault_files"]
    assert extra({}) and extra({".obsidian/x": f()}) and not extra({"B/new.md": f()})
    assert extra({"B/New note.md": f()}, allowed_new=["B/new-note.md"])
    assert not extra({"C/New note.md": f()}, allowed_new=["B/new-note.md"])
    assert not extra({"B/New note.md": f(), "B/new note.md": f()}, allowed_new=["B/new-note.md"])
    assert extra({"x/Pic.GIF": f("p")}, **rule) and not extra({"x/pic.gif": f("q")}, **rule)
    assert not extra({"Fixed/pic.gif": f("p")}, **rule) and not extra({"pic.gif": f("p"), "pic2.gif": f("p")}, **rule)
    assert not extra({"x/pic.gif": f("p")})


def test_a_vault_that_is_not_a_mapping_is_an_error():
    with pytest.raises(AttributeError):
        run("notes.vault_preserved", {"vault_files": ["a.md"], "initial": {"vault_files": {"a.md": f()}}})
    with pytest.raises(KeyError):
        run("notes.vault_preserved", vault({}, {}), attachment={"digest": "picture", "extension": "gif",
                                                              "excluded_prefix": "Fixed/"})


def test_downloads_inventory():
    assert downloads(["k.txt"], ["k.txt"]) == {"no_extra_downloads_files": True}
    assert downloads(["k.txt", "s.txt"], ["k.txt"]) == {"no_extra_downloads_files": False}
    assert downloads(["Plan B.md"], [], new_downloads=["plan-b.md"]) == {"no_extra_downloads_files": True}
    assert downloads(["Plan B.md"], [], new_downloads=["plan-b.md"], **PREFIXES) == {"no_extra_downloads_files": False}
    assert downloads(["Plan-B.md"], [], new_downloads=["plan-b.md"], **PREFIXES) == {"no_extra_downloads_files": True}
    assert downloads(["Plan-B.md", "plan-b.md"], [], new_downloads=["plan-b.md"]) == {"no_extra_downloads_files": False}
    assert downloads([], ["k.txt"]) == {"no_extra_downloads_files": True}


def test_downloads_inventory_needs_both_listings():
    assert run("notes.downloads_inventory", {"downloads_files": [], "initial": {}}) == {}
    assert run("notes.downloads_inventory", {"downloads_files": None, "initial": {"downloads_files": []}}) == {}
    assert run("notes.downloads_inventory", {"downloads_files": []}) == {}
    with pytest.raises(TypeError):
        downloads([{"a": 1}], [])
