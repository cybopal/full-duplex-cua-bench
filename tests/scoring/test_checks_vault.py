"""Markdown vault: saved buffers, the editor's inventory and exact outputs."""
import base64

import pytest

from duplexcua.scoring.checks.registry import RegistryRunner
from duplexcua.scoring.checks.vault import canonical_markdown

RUNNER = RegistryRunner()
VAULT = "/w/Vault"


def entry(text):
    return {"type": "file", "data": base64.b64encode(text.encode()).decode()}


def section(**edit):
    files = {"/w": {"type": "dir"}, VAULT: {"type": "dir"}, f"{VAULT}/Log.md": entry("- [ ] one\n"),
             f"{VAULT}/Sub/Old.md": entry("old"), "/w/outside.txt": entry("x")}
    data = {"files": files, "buffers": [{"path": f"{VAULT}/Log.md", "live": "- [ ] one\u200b\n", "bar": 0, "index": 0}],
            "tab_count": 1, "open_files": [f"{VAULT}/Log.md"], "visible_titles": ["Log"],
            "vault_files": {"Log.md": files[f"{VAULT}/Log.md"], "Sub/Old.md": files[f"{VAULT}/Sub/Old.md"]}}
    data.update(edit)
    return data


def run(fn, data, on_error=None, **params):
    spec = {"fn": fn, "params": {"section": "app", "vault": VAULT, **params}}
    if on_error:
        spec["on_error"] = on_error
    return [(c["name"], c["ok"]) for c in RUNNER.run("notes", {"app": data}, [spec], "")["checks"]]


def test_canonical_markdown_unifies_task_markers_only():
    assert canonical_markdown("* [X] a\n+ [ ] b\n- [x] c\n  * [X] nested\n") == "- [x] a\n- [ ] b\n- [x] c\n  * [X] nested"
    assert canonical_markdown("-[x] a") == "-[x] a" and canonical_markdown("a\n\n") == "a\n"


def test_buffers_saved_all_hold():
    path = f"{VAULT}/Log.md"
    assert run("vault.buffers_saved", section()) == [
        ("full_buffers_inventory", True), (f"saved_buffer:0:{path}", True), ("all_tabs_audited", True),
        ("open_paths_complete", True), ("vault_files_complete", True)]


def test_buffers_saved_failures():
    path = f"{VAULT}/Log.md"
    unsaved = section(buffers=[{"path": path, "live": "typed", "bar": 0, "index": 0}])
    assert dict(run("vault.buffers_saved", unsaved))[f"saved_buffer:0:{path}"] is False
    gone = section(buffers=[{"path": "/w/Vault/Gone.md", "live": "", "bar": 0, "index": 0}])
    assert dict(run("vault.buffers_saved", gone)) == {
        "full_buffers_inventory": True, "saved_buffer:0:/w/Vault/Gone.md": False, "all_tabs_audited": True,
        "open_paths_complete": False, "vault_files_complete": True}
    assert dict(run("vault.buffers_saved", section(tab_count=2)))["all_tabs_audited"] is False
    twice = section(buffers=section()["buffers"] * 2, tab_count=2)
    assert dict(run("vault.buffers_saved", twice))["all_tabs_audited"] is False
    assert dict(run("vault.buffers_saved", section(vault_files={})))["vault_files_complete"] is False
    assert run("vault.buffers_saved", section(buffers=[])) == [
        ("full_buffers_inventory", False), ("all_tabs_audited", False), ("open_paths_complete", False),
        ("vault_files_complete", True)]
    assert run("vault.buffers_saved", section(buffers=None)) == [("full_buffers_inventory", False)]


def test_buffers_saved_raises_before_any_check():
    unreadable = section(buffers=[{"path": f"{VAULT}/Log.md", "live": None, "bar": 0, "index": 0}])
    assert run("vault.buffers_saved", unreadable, on_error="required_evidence") == [("required_evidence", False)]
    with pytest.raises(KeyError):
        run("vault.buffers_saved", {"buffers": []})


def test_exact_outputs():
    new = f"{VAULT}/New.md"
    expected = {new: "- [ ] a\n- [x] b\n"}
    data = section()
    assert run("vault.exact_outputs", data, expected_files=expected) == [("exact_output:" + new, False)]
    data["files"][new] = entry("* [ ] a\n- [X] b")
    assert run("vault.exact_outputs", data, expected_files=expected) == [("exact_output:" + new, True)]
    data["files"][new] = entry("- [ ] a\n\n- [x] b\n")
    assert run("vault.exact_outputs", data, expected_files=expected) == [("exact_output:" + new, False)]
    data["files"][new] = {"type": "dir"}
    assert run("vault.exact_outputs", data, expected_files=expected) == [("exact_output:" + new, False)]
    assert run("vault.exact_outputs", data, expected_files={}) == []
    data["files"][new] = entry("{\\rtf1}")
    assert run("vault.exact_outputs", data, expected_files=expected, on_error="required_evidence") == [("required_evidence", False)]


def test_vault_opened_condition():
    def valid(initial, active="Sub/Log.md"):
        spec = {"fn": "evidence.conditions",
                "params": {"section": "app", "vault": VAULT, "initial_active": active, "initial_conditions": ["vault_opened"],
                           "checks": [{"name": "initial_valid", "condition": "initial_valid"}]}}
        return RUNNER.run("notes", {"app": {}, "initial": {"app": initial}}, [spec], "")["checks"][0]["ok"]
    assert valid(section()) and not valid(section(), "Other.md") and not valid(section(tab_count=3))
    assert not valid(section(buffers=None)) and not valid({})
