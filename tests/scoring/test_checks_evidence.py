"""Evidence conditions, the initial-state condition and the evidence guard."""
import base64
import hashlib

import pytest

from duplexcua.scoring.checks.registry import RegistryRunner, UnknownCheck

RUNNER = RegistryRunner()


def file_entry(raw: bytes = b"x", **extra) -> dict:
    return {"type": "file", "sha256": hashlib.sha256(raw).hexdigest(), "data": base64.b64encode(raw).decode(), **extra}


def collection(**section) -> dict:
    data = {"complete": True, "running": True, "windows": ["w"], "files": {"/w": {"type": "dir"}, "/w/a": file_entry()}}
    data.update(section)
    return {"collect_ok": True, "collect_errors": [], "app": data}


def run(state, checks, initial_conditions=(), on_error=None, **params):
    entry = {"fn": "evidence.conditions",
             "params": {"section": "app", "checks": [{"name": n, "condition": c} for n, c in checks],
                        "initial_conditions": list(initial_conditions), **params}}
    if on_error:
        entry["on_error"] = on_error
    return [(c["name"], c["ok"]) for c in RUNNER.run("x", state, [entry], "")["checks"]]


def holds(state, condition, **params) -> bool:
    return run(state, [("c", condition)], **params)[0][1]


def test_checks_are_named_and_ordered_by_the_parameters():
    state = collection()
    assert run(state, [("b", "running"), ("a", "collected")]) == [("b", True), ("a", True)]


@pytest.mark.parametrize("edit, condition, expected", [
    ({}, "collected", True),
    ({"collect_ok": 1}, "collected", False),
    ({"collect_errors": ["e"]}, "collected", False),
    ({"collect_errors": None}, "collected", True),
    ({"collect_errors": None}, "collected_with_error_list", False),
    ({}, "collected_with_error_list", True),
])
def test_collected(edit, condition, expected):
    assert holds({**collection(), **edit}, condition) is expected


def test_collected_needs_a_complete_section():
    assert not holds(collection(complete=False), "collected")
    assert not holds(collection(complete=False), "collected_with_error_list")


def test_running_and_committed():
    assert holds(collection(), "running") and holds(collection(), "committed")
    assert not holds(collection(windows=[]), "running") and not holds(collection(running="yes"), "running")
    assert not holds(collection(terminal_unavailable="dialog open"), "committed")


def test_file_receipts():
    assert holds(collection(), "file_receipts") and holds(collection(), "file_receipts_strict")
    tampered = collection(files={"/w/a": {**file_entry(), "sha256": "0"}})
    assert not holds(tampered, "file_receipts") and not holds(tampered, "file_receipts_strict")
    assert not holds(collection(files={}), "file_receipts") and not holds(collection(files=None), "file_receipts_strict")
    assert not holds(collection(files={"/w/a": {"type": "socket"}}), "file_receipts")
    assert holds(collection(files={"/w/l": {"type": "symlink"}}), "file_receipts_strict")


def test_strict_receipts_fail_where_plain_receipts_cannot_be_read():
    undecodable = collection(files={"/w/a": {"type": "file", "data": "***", "sha256": "0"}})
    assert not holds(undecodable, "file_receipts_strict")
    assert run(undecodable, [("c", "file_receipts")], on_error="required_evidence") == [("required_evidence", False)]
    assert not holds(collection(files={"relative": {"type": "dir"}}), "file_receipts_strict")
    assert holds(collection(files={"relative": {"type": "dir"}}), "file_receipts")
    assert not holds(collection(files={"/w/a": "x"}), "file_receipts_strict")


def test_fixture_and_output_conditions():
    state = collection()
    digest = state["app"]["files"]["/w/a"]["sha256"]
    assert holds(state, "fixtures", hashes={"/w/a": digest}) and not holds(state, "fixtures", hashes={"/w/b": digest})
    assert not holds(state, "fixtures", hashes={"/w/a": "0"})
    assert holds(state, "output_absent", output="/w/out") and not holds(state, "output_absent", output="/w/a")
    assert holds(state, "outputs_absent", expected_files={"/w/a": "", "/w/new": ""}, hashes={"/w/a": digest})
    assert not holds(state, "outputs_absent", expected_files={"/w/a": ""}, hashes={})
    assert holds(state, "owned_inventory", owned_roots=["/w"], initial_paths=["/w", "/w/a"])
    assert not holds(state, "owned_inventory", owned_roots=["/w"], initial_paths=["/w"])
    assert holds(collection(files={"/w": {}, "/wx": {}}), "owned_inventory", owned_roots=["/w"], initial_paths=["/w"])


def test_initial_valid_reads_the_initial_state_and_never_raises():
    initial = collection()
    state = {**collection(complete=False), "initial": initial}
    checks = [("initial_valid", "initial_valid"), ("now", "collected")]
    assert run(state, checks, ["collected", "running", "committed"]) == [("initial_valid", True), ("now", False)]
    initial["app"]["windows"] = []
    assert run(state, checks, ["collected", "running"]) == [("initial_valid", False), ("now", False)]
    assert run({**collection(), "initial": {"app": None}}, checks, ["collected"]) == [("initial_valid", False), ("now", True)]
    assert run(collection(), checks, ["collected"]) == [("initial_valid", False), ("now", True)]


def test_initial_valid_uses_the_normalised_record_texts():
    initial = collection(items=[{"title": "T", "text": 5}])
    state = {**collection(), "initial": initial}
    checks = [("initial_valid", "initial_valid")]
    assert run(state, checks, ["collected"]) == [("initial_valid", True)]
    assert run(state, checks, ["collected"], title_blank_line_ignored=True) == [("initial_valid", False)]


def test_unreadable_final_section_yields_nothing_but_the_error():
    state = {"collect_ok": True, "collect_errors": [], "app": None}
    checks = [("a", "collected"), ("b", "running")]
    assert run(state, checks, on_error="required_evidence") == [("required_evidence", False)]
    with pytest.raises(AttributeError):
        run(state, checks)


def test_unknown_condition_is_a_specification_error():
    with pytest.raises(UnknownCheck):
        run(collection(), [("a", "no_such_condition")], on_error="required_evidence")
    with pytest.raises(UnknownCheck):
        run(collection(), [("a", "initial_valid")], ["no_such_condition"], on_error="required_evidence")


def test_requires_yields_nothing_and_raises_without_the_keys():
    entry = {"fn": "evidence.requires", "params": {"section": "app", "keys": ["files"]}}
    follow = {"fn": "evidence.conditions", "params": {"section": "app", "checks": [{"name": "a", "condition": "running"}]}}
    state = {**collection(), "initial": collection()}
    assert [c["name"] for c in RUNNER.run("x", state, [entry, follow], "")["checks"]] == ["a"]
    for broken in ({**collection(), "initial": {"app": {}}}, {**collection()}, {"initial": collection()}):
        with pytest.raises(KeyError):
            RUNNER.run("x", broken, [entry], "")
        guarded = RUNNER.run("x", broken, [{**entry, "on_error": "required_evidence"}, follow], "")
        assert [(c["name"], c["ok"]) for c in guarded["checks"]] == [("required_evidence", False)]
