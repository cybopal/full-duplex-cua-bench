"""Check that a disk image volume was ejected."""
import copy

import pytest

import duplexcua.scoring.checks.finder_volumes  # noqa: F401 - registers the check functions
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
IMAGE = "/tmp/disk.dmg"
BEFORE = {"mounted": ["Vol", "System"], "volume_uuids": {"Vol": "U1", "System": "U0"},
          "attached_images": [{"image_path": IMAGE, "mount_points": ["/Volumes/Vol"]}]}
AFTER = {"mounted": ["System"], "volume_uuids": {"System": "U0"}, "attached_images": []}


def ejected(final=AFTER, initial=BEFORE, **edit):
    state = {"volumes": copy.deepcopy(final), "initial": {"volumes": copy.deepcopy(initial)}, **edit}
    spec = [{"fn": "finder.volume_ejected", "params": {"name": "gone", "volume_name": "Vol", "dmg_path": IMAGE}}]
    ((name, ok),) = [(c["name"], c["ok"]) for c in RUNNER.run("x", state, spec, "")["checks"]]
    assert name == "gone"
    return ok


def test_ejected_and_still_mounted():
    assert ejected()
    assert not ejected(BEFORE)
    assert not ejected({**AFTER, "mounted": ["Vol", "System"]})


def test_image_still_attached_under_any_spelling_or_mount_point():
    for image in ({"image_path": IMAGE}, {"image_path": "/private" + IMAGE}, {"image_path": "file://" + IMAGE},
                  {"image_path": "/tmp/other.dmg", "mount_points": ["/Volumes/Vol"]}):
        assert not ejected({**AFTER, "attached_images": [image]})
    assert ejected({**AFTER, "attached_images": [{"image_path": "/tmp/other.dmg", "mount_points": ["/Volumes/V2"]}]})


def test_the_image_mounted_before_counts_without_a_configured_path():
    before = {**BEFORE, "attached_images": [{"image_path": "/tmp/second.dmg", "mount_points": ["/Volumes/Vol"]}]}
    assert not ejected({**AFTER, "attached_images": [{"image_path": "/private/tmp/second.dmg"}]}, before)


def test_identifier_and_other_volumes():
    assert not ejected({**AFTER, "volume_uuids": {"Renamed": "U1"}})
    assert ejected({**AFTER, "volume_uuids": {"Renamed": "U1"}}, {**BEFORE, "volume_uuids": {}})
    assert not ejected({**AFTER, "mounted": []})
    assert ejected({**AFTER, "mounted": []}, {**BEFORE, "mounted": ["Vol"]})


def test_missing_sections_and_unreadable_ones():
    spec = [{"fn": "finder.volume_ejected", "params": {"name": "gone", "volume_name": "Vol"}}]
    assert RUNNER.run("x", {}, spec, "")["checks"] == [{"name": "gone", "ok": True, "detail": {
        "mounted": [], "still_attached": False, "identifier_gone": True, "others_mounted": True}}]
    with pytest.raises(AttributeError):
        RUNNER.run("x", {"volumes": AFTER, "initial": "x"}, spec, "")
    with pytest.raises(TypeError):
        ejected({**AFTER, "attached_images": [{"image_path": "/tmp/q.dmg", "mount_points": None}]})
    with pytest.raises(AttributeError):
        ejected({**AFTER, "attached_images": [None]})
