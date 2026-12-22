"""File preservation checks."""
import pytest

from duplexcua.scoring.checks.files import same_file
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()


def f(digest="a", ino=1):
    return {"type": "file", "sha256": digest, "ino": ino, "dev": 7}


def state(final, initial):
    return {"app": {"files": final}, "initial": {"app": {"files": initial}}}


def preserved(final, initial, **params):
    entry = {"fn": "files.preserved", "params": {"section": "app", "preserved_check": "kept", "extra_check": "no_extra", **params}}
    return {c["name"]: c["ok"] for c in RUNNER.run("x", state(final, initial), [entry], "")["checks"]}


def inventory(final, initial, expected_files):
    entry = {"fn": "files.exact_inventory", "params": {"section": "app", "expected_files": expected_files}}
    return {c["name"]: c["ok"] for c in RUNNER.run("x", state(final, initial), [entry], "")["checks"]}


def test_same_file_ignores_the_identity_on_disk_only():
    assert same_file(f(ino=1), f(ino=2)) and not same_file(f("a"), f("b"))
    assert not same_file(f(), {**f(), "tags": ["x"]})


def test_preserved_names_its_checks_from_parameters():
    assert preserved({"/a": f(ino=9)}, {"/a": f()}) == {"kept": True, "no_extra": True}


def test_changed_removed_and_added_files():
    assert preserved({"/a": f("b")}, {"/a": f()}) == {"kept": False, "no_extra": True}
    assert preserved({}, {"/a": f()}) == {"kept": False, "no_extra": True}
    assert preserved({"/a": f(), "/new": f()}, {"/a": f()}) == {"kept": True, "no_extra": False}


def test_output_and_exports_may_be_written_but_not_removed():
    assert preserved({"/a": f(), "/out": f()}, {"/a": f()}, output="/out") == {"kept": True, "no_extra": True}
    assert preserved({"/a": f(), "/out": f("z")}, {"/a": f(), "/out": f()}, output="/out") == {"kept": True, "no_extra": True}
    assert preserved({"/a": f()}, {"/a": f(), "/out": f()}, output="/out") == {"kept": False, "no_extra": True}
    exports = {"One": "/one.m3u", "Two": "/two.m3u"}
    assert preserved({"/a": f(), "/one.m3u": f(), "/two.m3u": f()}, {"/a": f()}, exports=exports) == {"kept": True, "no_extra": True}
    assert preserved({"/a": f(), "/three.m3u": f()}, {"/a": f()}, exports=exports) == {"kept": True, "no_extra": False}


def test_missing_file_listing_is_an_error():
    entry = {"fn": "files.preserved", "params": {"section": "app", "preserved_check": "kept", "extra_check": "no_extra"}}
    with pytest.raises(KeyError):
        RUNNER.run("x", {"app": {"files": {}}, "initial": {"app": {}}}, [entry], "")
    with pytest.raises(KeyError):
        RUNNER.run("x", {"app": {}, "initial": {"app": {"files": {}}}}, [{**entry, "fn": "files.exact_inventory"}], "")


def test_exact_inventory():
    initial = {"/a": f(), "/b": f()}
    both = {"exact_file_inventory": True, "all_non_target_files_preserved": True}
    assert inventory({"/a": f(ino=5), "/b": f(), "/new": f()}, initial, {"/new": "text"}) == both
    assert inventory({"/a": f(), "/b": f()}, initial, {"/new": "text"}) == {**both, "exact_file_inventory": False}
    assert inventory({"/a": f(), "/b": f(), "/x": f()}, initial, {}) == {**both, "exact_file_inventory": False}
    assert inventory({"/a": f("z"), "/b": f()}, initial, {}) == {**both, "all_non_target_files_preserved": False}
    # A target that existed before may change or disappear; the inventory check notices the latter.
    assert inventory({"/a": f("z"), "/b": f()}, initial, {"/a": "text"}) == both
    assert inventory({"/b": f()}, initial, {"/a": "text"}) == {**both, "exact_file_inventory": False}
