"""Music library conditions, playlist files and the export check."""
import base64
import copy
import hashlib

import pytest

from duplexcua.scoring.checks.music import playlist_file_paths, well_formed
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
LIBRARY_DIR = "/lib"


def file_entry(raw: bytes):
    return {"type": "file", "sha256": hashlib.sha256(raw).hexdigest(), "data": base64.b64encode(raw).decode()}


def library():
    tracks = [{"id": i, "title": title, "artist": "", "location": f"{LIBRARY_DIR}/{title}.wav", "duration": 2.0}
              for i, title in enumerate(["One", "Two", "Three"], 1)]
    playlists = [{"id": 10, "name": "Mix", "members": [2, 1], "smart": False},
                 {"id": 11, "name": "Keep", "members": [3], "smart": False}]
    return {"complete": True, "tracks": tracks, "playlists": playlists}


def section(**files):
    base = {f"{LIBRARY_DIR}/{t}.wav": file_entry(t.encode()) for t in ("One", "Two", "Three")}
    base.update({f"/w/{t}.wav": file_entry(t.encode()) for t in ("One", "Two", "Three")})
    base.update(files)
    return {"native": library(), "files": base}


def m3u(*lines, encoding="utf-8"):
    return file_entry("\n".join(lines).encode(encoding))


def test_well_formed_library():
    assert well_formed(library())
    for edit in (lambda l: l.update(complete=False), lambda l: l["tracks"][0].pop("duration"),
                 lambda l: l["tracks"][1].update(id=1), lambda l: l["playlists"][0].update(members=[9]),
                 lambda l: l["playlists"][0].update(smart=0), lambda l: l.update(playlists=None)):
        broken = library()
        edit(broken)
        assert not well_formed(broken)


def test_playlist_file_paths():
    entry = m3u("#EXTM3U", "", "#EXTINF:2,One", "/lib/One.wav", "sub/../Two.wav", "file:///lib/Thr%20ee.wav", "file://localhost/x")
    assert playlist_file_paths(entry, "/out/mix.m3u") == ["/lib/One.wav", "/out/Two.wav", "/lib/Thr ee.wav", "/x"]
    assert playlist_file_paths(m3u("/lib/One.wav", encoding="utf-16"), "/out/mix.m3u") == ["/lib/One.wav"]
    assert playlist_file_paths(file_entry(b"/lib/caf\x8e.wav"), "/o.m3u") == ["/lib/caf\u00e9.wav"]
    for bad in (m3u("http://host/a.mp3"), m3u("file://host/a.mp3"), file_entry(b"a\x00b")):
        with pytest.raises(ValueError):
            playlist_file_paths(bad, "/out/mix.m3u")


def run(final, initial=None, on_error=None, exports=None):
    spec = {"fn": "music.playlists_exported", "params": {"section": "app", "exports": exports or {"Mix": "/out/mix.m3u"}}}
    if on_error:
        spec["on_error"] = on_error
    state = {"app": final, "initial": {"app": initial or section()}}
    return [(c["name"], c["ok"]) for c in RUNNER.run("music", state, [spec], "")["checks"]]


def test_exported_playlist_lists_the_tracks_in_order():
    good = section(**{"/out/mix.m3u": m3u("/lib/Two.wav", "/lib/One.wav")})
    assert run(good) == [("native_inventory", True), ("whole_library_preserved", True), ("all_lists_preserved", True),
                         ("m3u_exact_name_order:Mix", True)]
    assert run(section(**{"/out/mix.m3u": m3u("/lib/One.wav", "/lib/Two.wav")}))[-1] == ("m3u_exact_name_order:Mix", False)
    assert run(section())[-1] == ("m3u_exact_name_order:Mix", False)
    both = run(good, exports={"Keep": "/out/keep.m3u", "Mix": "/out/mix.m3u"})
    assert both[-2:] == [("m3u_exact_name_order:Keep", False), ("m3u_exact_name_order:Mix", True)]


def test_library_changes_are_noticed():
    final = section(**{"/out/mix.m3u": m3u("/lib/Two.wav", "/lib/One.wav")})
    final["native"]["playlists"][0]["members"] = [1, 2]
    final["native"]["tracks"][2]["title"] = "Renamed"
    assert dict(run(final)) == {"native_inventory": True, "whole_library_preserved": False, "all_lists_preserved": False,
                                "m3u_exact_name_order:Mix": True}
    final["native"]["complete"] = False
    assert dict(run(final))["native_inventory"] is False


def test_unreadable_evidence_raises_after_the_checks_already_made():
    assert run(section(), exports={"Gone": "/o.m3u"}, on_error="required_evidence")[-1] == ("required_evidence", False)
    remote = section(**{"/out/mix.m3u": m3u("http://host/a")})
    assert run(remote, on_error="required_evidence") == [
        ("native_inventory", True), ("whole_library_preserved", True), ("all_lists_preserved", True), ("required_evidence", False)]
    with pytest.raises(KeyError):
        run({"files": {}})


def initial_valid(initial, *names, **params):
    digests = {f"/w/{t}.wav": hashlib.sha256(t.encode()).hexdigest() for t in ("One", "Two", "Three")}
    spec = {"fn": "evidence.conditions",
            "params": {"section": "app", "checks": [{"name": "initial_valid", "condition": "initial_valid"}],
                       "initial_conditions": list(names), "hashes": digests,
                       "playlists": {"Mix": ["Two", "One"], "Keep": ["Three"]},
                       "track_fixtures": {t: f"/w/{t}.wav" for t in ("One", "Two", "Three")},
                       "exports": {"Mix": "/out/mix.m3u"}, **params}}
    return RUNNER.run("music", {"app": {}, "initial": {"app": initial}}, [spec], "")["checks"][0]["ok"]


def test_initial_library_conditions():
    assert initial_valid(section(), "playlists_as_declared", "exports_absent")
    assert not initial_valid(section(**{"/out/mix.m3u": m3u()}), "exports_absent")
    for edit in (lambda s: s["native"]["playlists"][0].update(members=[1, 2]),
                 lambda s: s["native"]["playlists"][0].update(smart=True),
                 lambda s: s["native"]["playlists"].pop(1),
                 lambda s: s["native"]["tracks"][0].update(duration=0),
                 lambda s: s["files"].update({"/lib/One.wav": file_entry(b"other")}),
                 lambda s: s["files"].pop("/lib/Three.wav"),
                 lambda s: s["native"].update(complete=None),
                 lambda s: s.pop("native")):
        initial = copy.deepcopy(section())
        edit(initial)
        assert not initial_valid(initial, "playlists_as_declared")
    extra = section(**{"/lib/Four.wav": {"type": "dir"}})
    extra["native"]["tracks"].append({"id": 4, "title": "Four", "artist": "", "location": "/lib/Four.wav", "duration": 1})
    assert not initial_valid(extra, "playlists_as_declared")
