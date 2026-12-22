"""Evidence, preservation and output checks on a collected file listing."""
import pytest

from duplexcua.scoring.checks import collected_files  # noqa: F401 - registers the functions
from duplexcua.scoring.checks.collected_files import under
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
ROOT = "/work"
NAME_TIER = {"Team Link": {"tier": "name"}}


def f(digest="a", ino=1, **more):
    return {"type": "file", "sha256": digest, "ino": ino, "dev": 7, **more}


def state(final, initial, **section):
    return {"collect_ok": True, "collect_errors": [],
            "app": {"running": True, "windows": ["w"], "files": final, **section},
            "initial": {"app": {"files": initial}}}


def run(fn, collected, on_error=True, **params):
    entry = {"fn": fn, "params": {"section": "app", **params}}
    if on_error:
        entry["on_error"] = "required_evidence"
    return {c["name"]: c["ok"] for c in RUNNER.run("x", collected, [entry], "")["checks"]}


def preserved(final, initial, section=None, **params):
    return run("collected_files.preserved", state(final, initial, **(section or {})), owned_roots=[ROOT], **params)


def test_under():
    assert under("/a/b", "/a") and under("/a", "/a") and not under("/ab", "/a")


def test_evidence_checks():
    good = state({}, {"/a": f()})
    assert run("collected_files.evidence", good) == {
        "collection_complete": True, "initial_evidence": True, "application_running": True}
    bad = {"collect_ok": True, "collect_errors": ["e"], "app": {"running": 1, "windows": ["w"]}, "initial": {}}
    assert run("collected_files.evidence", bad) == {
        "collection_complete": False, "initial_evidence": False, "application_running": False}
    assert not run("collected_files.evidence", {**good, "app": {"running": True, "windows": []}})["application_running"]


def test_readable_raises_only_on_an_initial_state_that_is_no_mapping():
    assert run("collected_files.readable", {"app": None}, on_error=False) == {}
    assert run("collected_files.readable", {"initial": {"app": 5}}, on_error=False) == {}
    with pytest.raises(AttributeError):
        run("collected_files.readable", {"initial": None}, on_error=False)


def test_evidence_is_all_or_none():
    assert run("collected_files.evidence", {"collect_ok": True, "app": None}) == {"required_evidence": False}


def test_preserved_and_extras():
    assert preserved({"/a": f(ino=9)}, {"/a": f()}) == {"unrelated_files_preserved": True, "no_unrequested_files": True}
    assert preserved({"/a": f("b")}, {"/a": f()})["unrelated_files_preserved"] is False
    assert preserved({}, {"/a": f()})["unrelated_files_preserved"] is False
    assert preserved({"/a": f("b")}, {"/a": f()}, mutable=["/a"])["unrelated_files_preserved"] is True
    assert preserved({"/p/x": f("b")}, {"/p/x": f()}, mutable_prefixes=["/p"])["unrelated_files_preserved"] is True
    assert preserved({"/px": f("b")}, {"/px": f()}, mutable_prefixes=["/p"])["unrelated_files_preserved"] is False


def test_new_files_count_only_below_owned_roots():
    assert preserved({"/work/new": f()}, {})["no_unrequested_files"] is False
    assert preserved({"/work": f()}, {})["no_unrequested_files"] is False
    assert preserved({"/elsewhere/new": f()}, {})["no_unrequested_files"] is True
    assert preserved({"/work/new": f()}, {}, mutable=["/work/new"])["no_unrequested_files"] is True
    assert preserved({"/work/out/new": f()}, {}, mutable_prefixes=["/work/out"])["no_unrequested_files"] is True


def test_open_documents_and_library_tracks_are_exempt_only_when_asked():
    documents = {"documents": [{"url": "file:///work/new%20doc.odt"}]}
    files = {"/work/new doc.odt": f()}
    assert preserved(files, {}, documents)["no_unrequested_files"] is False
    assert preserved(files, {}, documents, open_documents_exempt=True)["no_unrequested_files"] is True
    library = {"native": {"tracks": [{"location": "/work/t.wav"}]}}
    assert preserved({"/work/t.wav": f()}, {}, library)["no_unrequested_files"] is False
    assert preserved({"/work/t.wav": f()}, {}, library, library_tracks_exempt=True)["no_unrequested_files"] is True
    assert preserved({"/work/u.wav": f()}, {}, library, library_tracks_exempt=True)["no_unrequested_files"] is False


def test_unreadable_listing_keeps_the_first_check():
    broken = state({"/work/new": f()}, {}, documents=[{}])
    assert run("collected_files.preserved", broken, owned_roots=[ROOT], open_documents_exempt=True) == {
        "unrelated_files_preserved": True, "required_evidence": False}
    assert run("collected_files.preserved", state(None, {"/a": f()})) == {"required_evidence": False}


def test_one_near_named_new_file_stands_in_for_the_output():
    params = {"output": "/work/Team Link", "mutable": ["/work/Team Link"], "text_tiers": NAME_TIER}
    assert preserved({"/work/team-link": f()}, {}, **params)["no_unrequested_files"] is True
    two = {"/work/team-link": f(), "/work/TEAM LINK": f()}
    assert preserved(two, {}, **params)["no_unrequested_files"] is False
    assert preserved({"/work/sub/team-link": f()}, {}, **params)["no_unrequested_files"] is False
    assert preserved({"/work/team-link": f()}, {}, **{**params, "text_tiers": {}})["no_unrequested_files"] is False
    existed = preserved({"/work/team-link": f("b")}, {"/work/team-link": f()}, **params)
    assert existed["unrelated_files_preserved"] is False


def alias(final, initial=None, tiers=NAME_TIER):
    return run("collected_files.alias", state(final, initial or {}), source="/docs/Team", output="/work/Team Link",
               text_tiers=tiers)["native_alias_target"]


def test_alias_target():
    link = f(alias_target="/docs/Team")
    assert alias({"/work/Team Link": link}) and alias({"/work/team_link": link})
    assert not alias({"/work/Team Link": f(alias_target="/docs/Other")})
    assert not alias({"/work/Team Link": {**link, "type": "dir"}})
    assert not alias({"/work/team_link": link, "/work/TeamLink": link})
    assert not alias({})


def test_alias_without_a_name_tier_needs_the_declared_path():
    link = f(alias_target="/docs/Team")
    assert alias({"/work/Team Link": link}, tiers={}) and not alias({"/work/team_link": link}, tiers={})
    # With the name tier the output must be new: a file that was already there does not count.
    assert not alias({"/work/Team Link": link}, {"/work/Team Link": link})
    assert alias({"/work/Team Link": link}, {"/work/Team Link": link}, tiers={})


def moved(final, initial):
    return run("collected_files.moved", state(final, initial), source="/bin/a.txt", output="/work/b.txt",
               old_path="/work/a.txt", moved_check="same_file_moved", removed_check="left_nothing_behind")


def test_moved_file_keeps_content_and_identity():
    assert moved({"/work/b.txt": f()}, {"/bin/a.txt": f()}) == {"same_file_moved": True, "left_nothing_behind": True}
    assert moved({"/work/b.txt": f(ino=2)}, {"/bin/a.txt": f()})["same_file_moved"] is False
    assert moved({"/work/b.txt": f("z")}, {"/bin/a.txt": f()})["same_file_moved"] is False
    assert moved({"/work/b.txt": f()}, {})["same_file_moved"] is False
    assert moved({}, {"/bin/a.txt": f()})["same_file_moved"] is False


def test_moved_file_leaves_no_copy():
    assert moved({"/work/b.txt": f(), "/bin/a.txt": f()}, {"/bin/a.txt": f()})["left_nothing_behind"] is False
    assert moved({"/work/b.txt": f(), "/work/a.txt": f()}, {"/bin/a.txt": f()})["left_nothing_behind"] is False
