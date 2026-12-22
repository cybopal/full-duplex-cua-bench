"""Archive of a folder."""
from duplexcua.scoring.checks import archives  # noqa: F401 - registers the functions
from duplexcua.scoring.checks.archives import expected_members
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
INITIAL = {"/d/Box": {"type": "dir"}, "/d/Box/a.txt": {"type": "file", "sha256": "A"},
           "/d/Box/sub": {"type": "dir"}, "/d/Box/sub/b.txt": {"type": "file", "sha256": "B"},
           "/d/Boxes": {"type": "dir"}, "/d/other.txt": {"type": "file", "sha256": "C"}}
MEMBERS = {"Box": {"type": "dir"}, "Box/a.txt": {"type": "file", "sha256": "A"}, "Box/sub": {"type": "dir"},
           "Box/sub/b.txt": {"type": "file", "sha256": "B"}}


def packed(final, initial=INITIAL):
    entry = {"fn": "archives.packed", "on_error": "required_evidence",
             "params": {"section": "app", "source": "/d/Box", "output": "/d/Out.zip", "default_suffix": ".zip"}}
    collected = {"app": {"files": final}, "initial": {"app": {"files": initial}}}
    return {c["name"]: c["ok"] for c in RUNNER.run("x", collected, [entry], "")["checks"]}


def archive(members):
    return {"/d/Out.zip": {"type": "file", "members": members}}


def test_expected_members_are_named_after_the_folder():
    assert expected_members(INITIAL, "/d/Box") == MEMBERS


def test_exact_tree():
    assert packed(archive(MEMBERS)) == {"no_unrenamed_archive": True, "zip_exact_tree": True}


def test_directory_members_are_optional_but_not_foreign():
    files_only = {k: v for k, v in MEMBERS.items() if v["type"] == "file"}
    assert packed(archive(files_only))["zip_exact_tree"] is True
    assert packed(archive({**MEMBERS, "Else": {"type": "dir"}}))["zip_exact_tree"] is False


def test_missing_extra_or_changed_file_members():
    assert packed(archive({k: v for k, v in MEMBERS.items() if k != "Box/a.txt"}))["zip_exact_tree"] is False
    assert packed(archive({**MEMBERS, "Box/c.txt": {"type": "file", "sha256": "C"}}))["zip_exact_tree"] is False
    assert packed(archive({**MEMBERS, "Box/a.txt": {"type": "file", "sha256": "Z"}}))["zip_exact_tree"] is False
    assert packed(archive({}))["zip_exact_tree"] is False and packed({})["zip_exact_tree"] is False


def test_archive_left_under_its_default_name():
    assert packed({**archive(MEMBERS), "/d/Box.zip": {"type": "file"}})["no_unrenamed_archive"] is False


def test_unreadable_member_keeps_the_first_check():
    assert packed(archive({"Box/a.txt": {}})) == {"no_unrenamed_archive": True, "required_evidence": False}
