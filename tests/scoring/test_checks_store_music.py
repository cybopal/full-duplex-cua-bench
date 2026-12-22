"""Music library: a playlist created, filled, trimmed and exported."""
import base64

import pytest

from duplexcua.scoring.checks import store_music  # noqa: F401 - registers the functions
from duplexcua.scoring.checks.registry import RegistryRunner
from duplexcua.scoring.checks.store_music import listed_paths

RUNNER = RegistryRunner()
DIGEST = "pcm-1"


def track(ident, title, **fields):
    return {"id": ident, "title": title, "location": f"/lib/{ident}.wav", "duration": 3, **fields}


def playlist(ident, name, members, **fields):
    return {"id": ident, "name": name, "members": members, "smart": False, **fields}


def f(digest="a", **more):
    return {"type": "file", "sha256": digest, **more}


def text_file(raw: bytes):
    return {"type": "file", "data": base64.b64encode(raw).decode()}


TRACKS = [track("t1", "Blue Waltz"), track("t2", "Red March"), track("t3", "Blue Hymn")]
FILES = {t["location"]: f(t["id"]) for t in TRACKS}
SOURCE = playlist("p1", "Shelf", ["t1", "t2", "t3"])


def library(playlists, tracks=TRACKS):
    return {"complete": True, "tracks": list(tracks), "playlists": list(playlists)}


def run(fn, params, final, files=None, initial=None):
    entry = {"fn": fn, "params": {"section": "app", **params}, "on_error": "required_evidence"}
    collected = {"app": {"native": final, "files": FILES if files is None else files},
                 "initial": {"app": {"native": initial or library([SOURCE]), "files": FILES}}}
    return {c["name"]: c["ok"] for c in RUNNER.run("x", collected, [entry], "")["checks"]}


SELECTION = {"playlist_name": "Blues",
             "selection": {"playlist": "Shelf", "title_contains": "Blue", "check": "blue_only"}}


def selected(new, **more):
    return run("store_music.playlist_created", SELECTION, library([SOURCE, *new]), **more)


def test_incomplete_library_is_one_failed_check():
    assert run("store_music.playlist_created", SELECTION, {"complete": None}) == {"native_complete": False}


def test_playlist_created_from_a_selection():
    assert selected([playlist("p2", "Blues", ["t3", "t1"])]) == {
        "native_complete": True, "library_tracks_preserved": True, "audio_preserved:t1": True,
        "audio_preserved:t2": True, "audio_preserved:t3": True, "existing_playlists_preserved": True,
        "one_target_playlist": True, "blue_only": True}


def test_playlist_name_in_the_name_tier_and_exactly_one_new():
    assert selected([playlist("p2", "blues", ["t1", "t3"])])["one_target_playlist"] is True
    assert selected([playlist("p2", "Greens", ["t1", "t3"])]) == {**selected([playlist("p2", "Blues", ["t1", "t3"])]),
                                                                  "one_target_playlist": False}
    two = selected([playlist("p2", "Blues", ["t1", "t3"]), playlist("p3", "Blues", ["t1", "t3"])])
    assert two["one_target_playlist"] is False and two["blue_only"] is False
    assert selected([])["one_target_playlist"] is False


def test_selection_members():
    assert selected([playlist("p2", "Blues", ["t1"])])["blue_only"] is False
    assert selected([playlist("p2", "Blues", ["t1", "t2"])])["blue_only"] is False
    assert selected([playlist("p2", "Blues", ["t1", "t1"])])["blue_only"] is False


def test_library_and_audio_preserved():
    changed = run("store_music.playlist_created", SELECTION,
                  library([SOURCE], [{**TRACKS[0], "title": "x"}, *TRACKS[1:]]))
    assert changed["library_tracks_preserved"] is False
    assert selected([], files={**FILES, "/lib/t2.wav": f("other")})["audio_preserved:t2"] is False
    assert run("store_music.playlist_created", SELECTION, library([{**SOURCE, "members": []}]))[
        "existing_playlists_preserved"] is False


def test_unknown_source_playlist_yields_no_check_of_the_function():
    params = {**SELECTION, "selection": {**SELECTION["selection"], "playlist": "Attic"}}
    assert run("store_music.playlist_created", params, library([SOURCE])) == {"required_evidence": False}


IMPORT = {"playlist_name": "Live", "audio_pcm_sha256": DIGEST}
NEW_TRACK = track("t9", "Take")


def imported(new_tracks=(NEW_TRACK,), members=("t9",), audio=DIGEST, params=IMPORT, more=()):
    files = {**FILES, "/lib/t9.wav": f("n", audio={"pcm_sha256": audio})}
    return run("store_music.playlist_created", params,
               library([SOURCE, playlist("p2", "Live", list(members)), *more], [*TRACKS, *new_tracks]), files=files)


def test_imported_audio_is_the_only_member():
    assert imported()["real_audio_import"] is True and "blue_only" not in imported()
    assert imported(audio="pcm-2")["real_audio_import"] is False
    assert imported(new_tracks=[])["real_audio_import"] is False
    assert imported(new_tracks=[NEW_TRACK, track("t8", "Other")])["real_audio_import"] is False
    assert imported(new_tracks=[{**NEW_TRACK, "duration": 0}])["real_audio_import"] is False
    assert imported(members=["t9", "t1"])["real_audio_import"] is False


BOTH = {**IMPORT, "empty_playlist": "Next Live", "empty_check": "next_is_empty"}
EMPTY = playlist("p3", "next live", [])


def import_and_empty(playlists, tracks=(NEW_TRACK,), complete=True):
    final = {**library([SOURCE, *playlists], [*TRACKS, *tracks]), "complete": complete}
    return run("store_music.import_and_empty_playlist", BOTH, final,
               files={**FILES, "/lib/t9.wav": f("n", audio={"pcm_sha256": DIGEST})})


def test_an_import_and_an_empty_playlist():
    filled = playlist("p2", "Live", ["t9"])
    good = {"one_target_playlist": True, "real_audio_import": True, "next_is_empty": True}
    assert import_and_empty([filled, EMPTY]) == good
    assert import_and_empty([filled, {**EMPTY, "members": ["t1"]}]) == {**good, "next_is_empty": False}
    assert import_and_empty([filled, {**EMPTY, "smart": True}]) == {
        **good, "one_target_playlist": False, "next_is_empty": False}
    assert import_and_empty([filled]) == {**good, "one_target_playlist": False, "next_is_empty": False}
    assert import_and_empty([filled, EMPTY, playlist("p4", "Live", [])]) == {
        "one_target_playlist": False, "real_audio_import": False, "next_is_empty": True}
    assert import_and_empty([filled, EMPTY], tracks=[]) == {**good, "real_audio_import": False}


def test_an_unreadable_library_is_an_error():
    failed = {"required_evidence": False}
    assert import_and_empty([EMPTY], complete=None) == failed
    assert import_and_empty([EMPTY, EMPTY]) == failed
    assert import_and_empty([{**EMPTY, "id": ""}]) == failed


TRIM = {"playlist_name": "Shelf", "removed_titles": ["Red March"], "output": "/out/list.m3u"}


def trimmed(members=("t1", "t3"), export=b"/lib/t1.wav\n/lib/t3.wav\n", more=()):
    files = dict(FILES) if export is None else {**FILES, "/out/list.m3u": text_file(export)}
    final = library([{**SOURCE, "members": list(members)}, *more])
    return run("store_music.playlist_trimmed", TRIM, final, files=files)


def test_playlist_trimmed_and_exported():
    result = trimmed()
    assert result["playlist_removal_only"] is True and result["m3u_members_order"] is True
    assert trimmed(members=["t1"])["playlist_removal_only"] is False
    assert trimmed(members=["t3", "t1"])["playlist_removal_only"] is False
    assert trimmed(more=[playlist("p5", "New", [])])["playlist_removal_only"] is False


def test_export_lists_the_remaining_tracks_in_order():
    assert trimmed(export=b"/lib/t3.wav\n/lib/t1.wav\n")["m3u_members_order"] is False
    assert trimmed(export=None)["m3u_members_order"] is False
    assert trimmed(export=b"#EXTM3U\r\n../lib/t1.wav\r\nfile:///lib/t3.wav\r\n")["m3u_members_order"] is True
    assert trimmed(export=b"\x00\x01") == {"required_evidence": False}


def test_listed_paths_encodings():
    assert listed_paths(text_file("a b.wav\n".encode("utf-16")), "/out/l.m3u") == ["/out/a b.wav"]
    assert listed_paths(text_file(b"\xef\xbb\xbf/x/./y.wav"), "/out/l.m3u") == ["/x/y.wav"]
    assert listed_paths(text_file(b"/x/caf\x8e.wav"), "/out/l.m3u") == ["/x/caf\u00e9.wav"]
    assert listed_paths(text_file(b"file:///x/a%20b.wav"), "/out/l.m3u") == ["/x/a b.wav"]
    with pytest.raises(UnicodeDecodeError):
        listed_paths(text_file(b"\xff\xfe\x00\xd8"), "/out/l.m3u")
    with pytest.raises(ValueError):
        listed_paths(text_file(b"a\x00b"), "/out/l.m3u")
